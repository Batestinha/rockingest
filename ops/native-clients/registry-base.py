"""Combine one verified scratch layer with an existing registry runtime."""
import gzip
import hashlib
import http.client
import json
from pathlib import Path, PurePosixPath
import re
import ssl
import tarfile
from urllib.parse import quote, urlsplit

DIGEST = r"[a-f0-9]{64}"
def require(ok, why):
    if not ok: raise ValueError(why)

REGISTRY_HOST = "169.254.74.1"
REGISTRY_PORT = 5055
REGISTRY = f"{REGISTRY_HOST}:{REGISTRY_PORT}"
SERVER = f"https://{REGISTRY}"
TRUST = Path("/etc/docker/certs.d") / REGISTRY
OCI_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
DOCKER_MANIFEST = "application/vnd.docker.distribution.manifest.v2+json"
OCI_INDEX = "application/vnd.oci.image.index.v1+json"
DOCKER_INDEX = "application/vnd.docker.distribution.manifest.list.v2+json"
CONFIG = {
    OCI_MANIFEST: "application/vnd.oci.image.config.v1+json",
    DOCKER_MANIFEST: "application/vnd.docker.container.image.v1+json",
}
GZIP_LAYER = {
    OCI_MANIFEST: "application/vnd.oci.image.layer.v1.tar+gzip",
    DOCKER_MANIFEST: "application/vnd.docker.image.rootfs.diff.tar.gzip",
}
GZIP_ACCEPT = set(GZIP_LAYER.values())
BASE_LAYER_TYPES = GZIP_ACCEPT | {
    "application/vnd.oci.image.layer.v1.tar",
    "application/vnd.oci.image.layer.v1.tar+zstd",
}
MANIFEST_ACCEPT = ", ".join((OCI_MANIFEST, DOCKER_MANIFEST, OCI_INDEX, DOCKER_INDEX))
MAX_METADATA = 2 * 1024 * 1024
MAX_OVERLAY = 192 * 1024 * 1024
PLATFORM = {"os": "linux", "architecture": "amd64"}


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(raw):
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def descriptor(kind, raw):
    return {"mediaType": kind, "digest": digest(raw), "size": len(raw)}


def checked_digest(value):
    require(isinstance(value, str) and re.fullmatch("sha256:" + DIGEST, value), "invalid registry digest")
    return value


def check_descriptor(value, types, cap):
    require(isinstance(value, dict) and value.get("mediaType") in types, "unexpected OCI descriptor media type")
    checked_digest(value.get("digest"))
    require(type(value.get("size")) is int and 0 < value["size"] <= cap, "unexpected OCI descriptor size")
    require("urls" not in value and "data" not in value and "artifactType" not in value,
            "external or embedded OCI descriptor is not supported")
    return value


def checked_reference(reference):
    parts = reference.split("/", 1)
    require(len(parts) == 2 and parts[0] == REGISTRY and parts[1].startswith("topomare/"),
            "registry reference must use the installed release authority")
    separator = "@" if "@" in parts[1] else ":"
    repository, tag = parts[1].rsplit(separator, 1)
    require(re.fullmatch(r"[a-z0-9._/-]{1,140}", repository) and all(
        part not in {"", ".", ".."} for part in repository.split("/")
    ), "unsafe registry repository")
    if separator == "@":
        checked_digest(tag)
    else:
        require(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", tag), "unsafe registry tag")
    return repository, tag


class Registry:
    def __init__(self):
        context = ssl.create_default_context(cafile=str(TRUST / "ca.crt"))
        context.load_cert_chain(str(TRUST / "client.cert"), str(TRUST / "client.key"))
        self.connection = http.client.HTTPSConnection(REGISTRY_HOST, REGISTRY_PORT, timeout=10, context=context)

    def close(self):
        self.connection.close()

    def request(self, method, path, *, headers=None, body=None):
        require(path.startswith("/v2/topomare/"), "registry request escaped its namespace")
        self.connection.request(method, path, body=body, headers=headers or {})
        return self.connection.getresponse()

    def metadata(self, method, path, *, headers=None, body=None, cap=MAX_METADATA):
        response = self.request(method, path, headers=headers, body=body)
        raw = response.read(cap + 1)
        require(len(raw) <= cap, "registry metadata exceeds its size limit")
        return response.status, dict((key.lower(), val) for key, val in response.getheaders()), raw

    def head_manifest(self, repository, name):
        status, headers, _ = self.metadata("HEAD", f"/v2/{repository}/manifests/{name}",
                                           headers={"Accept": MANIFEST_ACCEPT})
        if status == 404:
            return None
        require(status == 200, "registry manifest availability was not established")
        return checked_digest(headers.get("docker-content-digest"))

    def read_manifest(self, repository, sha, expected=None):
        checked_digest(sha)
        status, headers, raw = self.metadata("GET", f"/v2/{repository}/manifests/{sha}",
                                            headers={"Accept": MANIFEST_ACCEPT})
        require(status == 200 and headers.get("docker-content-digest") == sha and digest(raw) == sha,
                "registry manifest differs from its address")
        value = json.loads(raw)
        kind = value.get("mediaType")
        require(headers.get("content-type", "").split(";", 1)[0] == kind and value.get("schemaVersion") == 2,
                "registry image manifest media or schema is unsupported")
        if expected is not None:
            require(expected["size"] == len(raw) and expected["mediaType"] == kind,
                    "platform manifest differs from the index")
        return value

    def head_blob(self, repository, entry):
        status, headers, _ = self.metadata("HEAD", f"/v2/{repository}/blobs/{entry['digest']}")
        if status == 404:
            return False
        require(status == 200 and headers.get("docker-content-digest") == entry["digest"] and
                headers.get("content-length") == str(entry["size"]), "registry blob descriptor is unavailable or differs")
        return True

    def read_config(self, repository, entry):
        require(entry["mediaType"] in CONFIG.values(), "only configuration blobs may be read as metadata")
        status, headers, raw = self.metadata("GET", f"/v2/{repository}/blobs/{entry['digest']}")
        require(status == 200 and len(raw) == entry["size"] and digest(raw) == entry["digest"] and
                headers.get("docker-content-digest") == entry["digest"], "registry image configuration differs")
        return json.loads(raw)

    def read_overlay_layer(self, repository, entry):
        require(entry["mediaType"] in GZIP_ACCEPT and entry["size"] <= MAX_OVERLAY, "invalid scratch overlay blob")
        response = self.request("GET", f"/v2/{repository}/blobs/{entry['digest']}")
        require(response.status == 200 and response.getheader("Docker-Content-Digest") == entry["digest"] and
                response.getheader("Content-Length") == str(entry["size"]), "scratch overlay blob response differs")
        return response

    def upload_config(self, repository, entry, raw):
        if self.head_blob(repository, entry):
            return
        status, headers, _ = self.metadata("POST", f"/v2/{repository}/blobs/uploads/", body=b"")
        require(status == 202, "registry config upload was refused")
        location = urlsplit(headers.get("location", ""))
        path_prefix = f"/v2/{repository}/blobs/uploads/"
        require((not location.netloc and not location.scheme or
                 location.netloc == REGISTRY and location.scheme == "https") and
                not location.fragment and re.fullmatch(re.escape(path_prefix) + r"[A-Za-z0-9_-]+", location.path),
                "registry upload returned an unexpected destination")
        upload = location.path + ("?" + location.query if location.query else "")
        finish = upload + ("&" if location.query else "?") + "digest=" + quote(entry["digest"], safe=":")
        succeeded = False
        try:
            status, headers, _ = self.metadata("PUT", finish, headers={"Content-Type": "application/octet-stream"},
                                              body=raw)
            succeeded = status == 201 and headers.get("docker-content-digest") == entry["digest"]
            require(succeeded, "registry did not admit the exact configuration")
        finally:
            if not succeeded:
                self.metadata("DELETE", upload)
        require(self.head_blob(repository, entry), "published registry configuration is unavailable")

    def publish_manifest(self, repository, name, kind, raw):
        expected = digest(raw)
        current = self.head_manifest(repository, name)
        require(current is None or current == expected,
                f"refusing to overwrite an existing manifest ({current}, expected {expected})")
        if current == expected:
            return False
        status, headers, _ = self.metadata("PUT", f"/v2/{repository}/manifests/{name}",
                                           headers={"Content-Type": kind}, body=raw)
        require(status == 201 and headers.get("docker-content-digest") == expected and
                self.head_manifest(repository, name) == expected, "registry manifest publication did not verify")
        return True


def read_base(registry, reference):
    repo, address = checked_reference(reference)
    checked_digest(address)
    top = registry.read_manifest(repo, address)
    kind = top["mediaType"]
    if kind in (OCI_INDEX, DOCKER_INDEX):
        entries = top["manifests"]
        require(1 <= len(entries) <= 8, "base index has an unexpected descriptor roster")
        chosen = [entry for entry in entries if entry.get("platform") == PLATFORM]
        require(len(chosen) == 1, "base index does not select exactly one linux/amd64 runtime")
        selected = check_descriptor(chosen[0], set(CONFIG), MAX_METADATA)
        for entry in entries:
            if entry is selected:
                continue
            check_descriptor(entry, {OCI_MANIFEST}, MAX_METADATA)
            marks = entry.get("annotations", {})
            require(entry.get("platform") == {"architecture": "unknown", "os": "unknown"} and
                    marks.get("vnd.docker.reference.type") == "attestation-manifest" and
                    marks.get("vnd.docker.reference.digest") == selected["digest"],
                    "base index contains a second platform or unrecognized provenance")
        return top, selected, registry.read_manifest(repo, selected["digest"], selected)
    require(kind in CONFIG, "unsupported base media format")
    return top, None, top


def image_config(registry, repo, manifest, *, overlay=False):
    kind = manifest["mediaType"]
    require(kind in CONFIG and "artifactType" not in manifest and "subject" not in manifest,
            "expected one runtime manifest")
    config_desc = check_descriptor(manifest["config"], {CONFIG[kind]}, MAX_METADATA)
    raw_layers = manifest["layers"]
    require(1 <= len(raw_layers) <= 126 and (not overlay or len(raw_layers) == 1),
            "image layer count exceeds the supported layout")
    layers = [check_descriptor(layer, GZIP_ACCEPT if overlay else BASE_LAYER_TYPES, 32 * 1024**3)
              for layer in raw_layers]
    config = registry.read_config(repo, config_desc)
    require(all(config.get(key) == value for key, value in PLATFORM.items()) and not config.get("variant"),
            "image config specifies an unsupported runtime platform")
    rootfs = config["rootfs"]
    history = config["history"]
    require(rootfs.get("type") == "layers" and len(rootfs["diff_ids"]) == len(layers) and
            len(history) <= 256 and len([entry for entry in history if not entry.get("empty_layer")]) == len(layers),
            "image diff IDs, layer descriptors and history disagree")
    for item in rootfs["diff_ids"]:
        checked_digest(item)
    return config, layers


class MeasuredStream:
    def __init__(self, stream, limit):
        self.stream, self.limit = stream, limit
        self.count = 0
        self.hash = hashlib.sha256()

    def read(self, length=-1):
        wanted = self.limit - self.count + 1
        data = self.stream.read(wanted if length < 0 else min(length, wanted))
        self.count += len(data)
        require(self.count <= self.limit, "scratch layer exceeded its byte limit")
        self.hash.update(data)
        return data

    def address(self):
        return "sha256:" + self.hash.hexdigest()


def verify_overlay_layer(stream, layer, diff_id, expected_files, admit=lambda: None):
    total = sum(entry["bytes"] for entry in expected_files.values())
    require(0 < total <= MAX_OVERLAY and layer["size"] <= MAX_OVERLAY and 0 < len(expected_files) <= 20_000,
            "scratch layer has no bounded file manifest")
    directories = {str(parent) for name in expected_files for parent in PurePosixPath(name).parents}
    compressed = MeasuredStream(stream, layer["size"])
    seen = set()
    seen_dirs = set()
    next_guard = 0
    with gzip.GzipFile(fileobj=compressed) as archive:
        plain = MeasuredStream(archive, total + 12 * 1024 * 1024)
        with tarfile.open(fileobj=plain, mode="r|") as files:
            for entry in files:
                if compressed.count >= next_guard:
                    admit()
                    next_guard = compressed.count + 2 * 1024 * 1024
                rel = PurePosixPath(entry.name)
                path = rel.as_posix()
                require(not rel.is_absolute() and ".." not in rel.parts and
                        not any(part.startswith(".wh.") for part in rel.parts) and
                        entry.uid == 0 and entry.gid == 0 and
                        not any("xattr" in key.lower() or "sparse" in key.lower() for key in entry.pax_headers),
                        "unsafe scratch layer member")
                if entry.isdir():
                    require(path in directories and path not in seen_dirs and entry.mode & 0o7777 == 0o755,
                            "scratch layer contains an unexpected directory")
                    seen_dirs.add(path)
                    continue
                require(entry.isfile() and path in expected_files and path not in seen,
                        "scratch layer contains an unexpected or duplicate file")
                expected = expected_files[path]
                require(entry.size == expected["bytes"] and entry.mode & 0o7777 == expected["mode"],
                        "scratch layer file size or mode differs: " + path)
                with files.extractfile(entry) as source:
                    require("sha256:" + hashlib.file_digest(source, "sha256").hexdigest() == "sha256:" + expected["sha256"],
                            "scratch layer file differs: " + path)
                seen.add(path)
        while chunk := plain.read(64 * 1024):
            require(not any(chunk), "unexpected scratch tar trailer")
        require(plain.address() == diff_id, "scratch layer uncompressed digest differs")
    require(compressed.count == layer["size"] and compressed.address() == layer["digest"] and
            seen == set(expected_files), "scratch layer bytes or complete file scope differ")
    return {"compressedBytes": compressed.count, "uncompressedBytes": plain.count, "files": len(seen)}


def assemble(base_config, base_manifest, scratch_config, scratch_manifest, labels):
    base_kind = base_manifest["mediaType"]
    overlay_layer = dict(scratch_manifest["layers"][0], mediaType=GZIP_LAYER[base_kind])
    config = dict(base_config)
    config["config"] = dict(base_config["config"], Labels={**(base_config["config"].get("Labels") or {}), **labels})
    config["rootfs"] = dict(base_config["rootfs"],
                            diff_ids=base_config["rootfs"]["diff_ids"] + scratch_config["rootfs"]["diff_ids"])
    config["history"] = base_config["history"] + scratch_config["history"]
    raw_config = encoded(config)
    result = dict(base_manifest, config=descriptor(CONFIG[base_kind], raw_config),
                  layers=base_manifest["layers"] + [overlay_layer])
    return raw_config, encoded(result)


def compose_rebase(registry, *, base, scratch_tag, target, scratch_labels, artifact_labels, files, admit=lambda: None):
    repository, target_name = checked_reference(target)
    base_repo, base_digest = checked_reference(base)
    scratch_repo, scratch_name = checked_reference(scratch_tag)
    require(repository == base_repo == scratch_repo and not target_name.startswith("sha256:"),
            "scratch, retained base and candidate must share one existing repository")
    admit()
    top, selected, base_manifest = read_base(registry, base)
    base_config, original_layers = image_config(registry, repository, base_manifest)
    candidate_scratch = registry.head_manifest(repository, scratch_name)
    require(candidate_scratch is not None, "content-addressed scratch image is unavailable")
    scratch_manifest = registry.read_manifest(repository, candidate_scratch)
    require(scratch_manifest["mediaType"] == OCI_MANIFEST, "scratch result includes an index or unexpected provenance")
    scratch_config, scratch_layers = image_config(registry, repository, scratch_manifest, overlay=True)
    require(scratch_config["config"].get("Labels") == scratch_labels, "scratch image lacks the approved role identity")
    effective_scratch = scratch_config["config"]
    standard_path = ["PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"]
    require(all(key == "Labels" or key == "Env" and value == standard_path or value in (None, "", [], {}, False)
                for key, value in effective_scratch.items()), "scratch image contains an unexpected runtime configuration")
    layer_history = [entry for entry in scratch_config["history"] if not entry.get("empty_layer")]
    require(len(layer_history) == 1, "scratch image contains unexpected filesystem build history")
    operation = layer_history[0].get("created_by", "").split(" # buildkit")[0].split()
    flags = operation[1:-2]
    require(operation[:1] == ["COPY"] and operation[-2:] == ["layer/", "/"] and
            set(flags) <= {"--link", "--chown=0:0"} and len(flags) == len(set(flags)),
            "scratch image contains unexpected filesystem build history")
    require(all(registry.head_blob(repository, entry) for entry in original_layers),
            "one or more exact retained base layers are absent")
    overlay = scratch_layers[0]
    with registry.read_overlay_layer(repository, overlay) as stream:
        counts = verify_overlay_layer(stream, overlay, scratch_config["rootfs"]["diff_ids"][0], files, admit)
    config, manifest = assemble(base_config, base_manifest, scratch_config, scratch_manifest, artifact_labels)
    manifest_kind = base_manifest["mediaType"]
    image_digest = digest(manifest)
    if selected is not None:
        platform = {"mediaType": manifest_kind, "digest": image_digest, "size": len(manifest), "platform": PLATFORM}
        index = encoded({"schemaVersion": 2, "mediaType": top["mediaType"], "manifests": [platform]})
        expected = digest(index)
    else:
        index, expected = None, image_digest
    existing = registry.head_manifest(repository, target_name)
    require(existing is None or existing == expected,
            f"pre-existing candidate tag differs ({existing}, expected {expected})")
    if existing is None:
        admit()
        registry.upload_config(repository, descriptor(CONFIG[manifest_kind], config), config)
        registry.publish_manifest(repository, image_digest, manifest_kind, manifest)
        if index is None:
            registry.publish_manifest(repository, target_name, manifest_kind, manifest)
        else:
            registry.publish_manifest(repository, expected, top["mediaType"], index)
            registry.publish_manifest(repository, target_name, top["mediaType"], index)
    final = registry.read_manifest(repository, expected)
    require(final == json.loads(index if index is not None else manifest), "published candidate manifest differs")
    leaf = registry.read_manifest(repository, image_digest) if index is not None else final
    require(leaf == json.loads(manifest) and
            registry.read_config(repository, leaf["config"]) == json.loads(config), "published candidate configuration differs")
    return {"containerimage.digest": expected, "runtimeManifestDigest": image_digest,
            "originalBaseDigest": base_digest, "originalBaseManifestDigest": selected["digest"] if selected else base_digest,
            "scratchManifestDigest": candidate_scratch, "baseLayers": len(original_layers),
            "scratchLayerDigest": overlay["digest"], "scratchDiffId": scratch_config["rootfs"]["diff_ids"][0],
            "preservedBaseLayerBytes": sum(entry["size"] for entry in original_layers),
            "overlayVerification": counts, "reused": existing is not None}
