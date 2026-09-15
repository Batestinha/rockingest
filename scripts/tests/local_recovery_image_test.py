from __future__ import annotations
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
from unittest import mock

SPEC = importlib.util.spec_from_file_location("recovery_image", Path(__file__).resolve().parents[2] / "ops/production/local-recovery-image.py")
recovery = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(recovery)


class LocalRecoveryImageTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.trust = {"registry": "127.0.0.1:5055/topomare", "principal": "production-host-release",
                      "namespace": "topomare-local-release-v1"}
        self.reference = self.trust["registry"] + "/rockingest-database@sha256:" + "a" * 64
        self.config = b'{"architecture":"amd64","os":"linux"}'
        self.manifest = {"schemaVersion": "rockingest.recovery-image.v1", "reference": self.reference,
                         "source": {"commit": "b" * 40, "tree": "c" * 40}, "kind": "local_build",
                         "imageId": "sha256:" + hashlib.sha256(self.config).hexdigest(),
                         "archiveSha256": "d" * 64, "archiveBytes": 100}
        original_trust, original_runtime = recovery.TRUST, recovery.RUNTIME
        self.addCleanup(setattr, recovery, "TRUST", original_trust)
        self.addCleanup(setattr, recovery, "RUNTIME", original_runtime)

    def tearDown(self):
        self.temporary.cleanup()

    def archive(self, *, extra_image=False, indirect=False):
        archive = self.root / "image.tar"
        with tarfile.open(archive, "w") as output:
            images = [{"Config": "config.json", "RepoTags": None, "Layers": []}]
            if extra_image:
                images.append(images[0])
            for name, data in [("manifest.json", json.dumps(images).encode()), ("config.json", self.config)]:
                member = tarfile.TarInfo(name)
                member.size = len(data)
                output.addfile(member, io.BytesIO(data))
            if indirect:
                member = tarfile.TarInfo("link")
                member.type = tarfile.SYMTYPE
                member.linkname = "/etc/passwd"
                output.addfile(member)
        self.manifest["archiveBytes"] = archive.stat().st_size
        self.manifest["archiveSha256"] = hashlib.sha256(archive.read_bytes()).hexdigest()
        return archive

    def test_exact_local_image_is_validated_without_registry_access(self):
        recovery.validate_manifest(self.manifest, self.reference, self.trust)
        recovery.verify_archive(self.archive(), self.manifest)

    def test_foreign_roles_signer_scope_and_size_are_rejected(self):
        for changed in [dict(reference=self.reference.replace("database", "api")), dict(archiveBytes=0),
                        dict(archiveBytes=3 * 1024**3), dict(imageId="latest"), dict(kind="retained_legacy")]:
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                recovery.validate_manifest(self.manifest | changed, self.reference, self.trust)

    def test_exact_endpoint_migration_preserves_both_historical_reference_names(self):
        aliases = ["127.0.0.1:5055/topomare", "169.254.74.1:5055/topomare"]
        for configured in aliases:
            for registry in aliases:
                reference = registry + "/rockingest-database@sha256:" + "a" * 64
                with self.subTest(configured=configured, reference=reference):
                    recovery.validate_manifest(self.manifest | {"reference": reference}, reference,
                                               self.trust | {"registry": configured})
            for registry in ["169.254.74.2:5055/topomare", "169.254.74.1:5056/topomare",
                             "127.0.0.1:5056/topomare", "169.254.74.1:5055/another-project"]:
                reference = registry + "/rockingest-database@sha256:" + "a" * 64
                with self.subTest(configured=configured, rejected=reference), self.assertRaises(ValueError):
                    recovery.validate_manifest(self.manifest | {"reference": reference}, reference,
                                               self.trust | {"registry": configured})
        other = "127.0.0.1:5056/topomare"
        exact = other + "/rockingest-database@sha256:" + "a" * 64
        recovery.validate_manifest(self.manifest | {"reference": exact}, exact, self.trust | {"registry": other})
        with self.assertRaises(ValueError):
            recovery.validate_manifest(self.manifest, self.reference, self.trust | {"registry": other})

    def test_changed_or_truncated_archive_is_rejected_before_docker_load(self):
        archive = self.archive()
        archive.write_bytes(archive.read_bytes()[:-1])
        with self.assertRaisesRegex(ValueError, "archive changed"):
            recovery.verify_archive(archive, self.manifest)

    def test_extra_images_links_and_wrong_config_digest_are_rejected(self):
        for options in [dict(extra_image=True), dict(indirect=True)]:
            with self.subTest(options=options), self.assertRaises(ValueError):
                recovery.verify_archive(self.archive(**options), self.manifest)
        archive = self.archive()
        with self.assertRaisesRegex(ValueError, "configuration digest"):
            recovery.verify_archive(archive, self.manifest | {"imageId": "sha256:" + "f" * 64})

    def signing_key(self):
        key = self.root / "signer"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
        recovery.TRUST = self.root / "allowed-signers"
        recovery.TRUST.write_text(self.trust["principal"] + " " + key.with_suffix(".pub").read_text())
        return key

    def sign(self, key, manifest):
        signed = subprocess.run(["ssh-keygen", "-Y", "sign", "-f", str(key), "-n", self.trust["namespace"]],
                                input=recovery.canonical(manifest), capture_output=True, check=True).stdout.decode()
        return {"manifest": manifest, "signature": signed}

    def test_local_ssh_signature_is_required_and_binds_every_manifest_byte(self):
        envelope = self.sign(self.signing_key(), self.manifest)
        recovery.verify_signature(envelope, self.reference, self.trust, self.root)
        with self.assertRaises(ValueError):
            recovery.verify_signature(envelope, self.reference, self.trust | {"principal": "another-authority"}, self.root)
        with self.assertRaises(ValueError):
            recovery.verify_signature(envelope | {"manifest": self.manifest | {"archiveBytes": 101}},
                                      self.reference, self.trust, self.root)

    def test_signed_old_receipt_survives_new_image_stage_and_rollback_lookup(self):
        key = self.signing_key()
        archive = self.archive().read_bytes()
        old_envelope = self.sign(key, self.manifest)
        new_reference = self.reference.replace("127.0.0.1", "169.254.74.1")
        new_envelope = self.sign(key, self.manifest | {"reference": new_reference})
        recovery.RUNTIME = self.root / "runtime"
        cache = recovery.RUNTIME / "images"
        cache.mkdir(parents=True)
        old_receipt = cache / (hashlib.sha256(self.reference.encode()).hexdigest() + ".json")
        old_bytes = recovery.canonical(old_envelope)
        old_receipt.write_bytes(old_bytes)
        staging = self.root / "staging"
        staging.mkdir()
        original_command = recovery.command
        calls = []

        def command(args, **kwargs):
            if args[0] != "/usr/bin/docker":
                return original_command(args, **kwargs)
            calls.append(args)
            if args[1:3] == ["image", "load"]:
                self.assertEqual(kwargs["stdin"].read(), archive)
                return b"Loaded image"
            self.assertEqual(args[1:3], ["image", "inspect"])
            return json.dumps([{"Id": self.manifest["imageId"], "Os": "linux", "Architecture": "amd64",
                "Config": {"Labels": {"org.opencontainers.image.revision": self.manifest["source"]["commit"],
                                       "de.topomare.source.tree": self.manifest["source"]["tree"]}}}]).encode()

        original_read_text = Path.read_text

        def read_text(path, *args, **kwargs):
            return "MemAvailable: 4194304 kB\n" if str(path) == "/proc/meminfo" else original_read_text(path, *args, **kwargs)

        trust = self.trust | {"registry": "169.254.74.1:5055/topomare"}
        stream = io.TextIOWrapper(io.BytesIO(recovery.canonical(new_envelope) + archive))
        with mock.patch.object(recovery, "command", side_effect=command), \
                mock.patch.object(recovery.sys, "stdin", stream), mock.patch.object(Path, "read_text", read_text):
            self.assertEqual(recovery.stage(new_reference, trust, staging), self.manifest["imageId"])
            self.assertEqual(recovery.cached(self.reference, trust, staging), self.manifest["imageId"])
            # An old installed trust policy can resolve the new signed receipt.
            self.assertEqual(recovery.cached(new_reference, self.trust, staging), self.manifest["imageId"])
        self.assertEqual(old_receipt.read_bytes(), old_bytes)
        self.assertEqual(len(list(cache.glob("*.json"))), 2)
        self.assertEqual(sum(args[1:3] == ["image", "load"] for args in calls), 1)
        for configured in [self.trust, trust]:
            for envelope in [old_envelope, new_envelope]:
                with self.subTest(registry=configured["registry"]), self.assertRaises(ValueError):
                    recovery.verify_signature(envelope, envelope["manifest"]["reference"],
                                              configured | {"principal": "another-authority"}, staging)


if __name__ == "__main__":
    unittest.main()
