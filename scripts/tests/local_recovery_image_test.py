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

    def test_local_ssh_signature_is_required_and_binds_every_manifest_byte(self):
        key = self.root / "signer"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
        recovery.TRUST = self.root / "allowed-signers"
        recovery.TRUST.write_text(self.trust["principal"] + " " + key.with_suffix(".pub").read_text())
        signed = subprocess.run(["ssh-keygen", "-Y", "sign", "-f", str(key), "-n", self.trust["namespace"]],
                                input=recovery.canonical(self.manifest), capture_output=True, check=True).stdout.decode()
        envelope = {"manifest": self.manifest, "signature": signed}
        recovery.verify_signature(envelope, self.reference, self.trust, self.root)
        with self.assertRaises(ValueError):
            recovery.verify_signature(envelope, self.reference, self.trust | {"principal": "another-authority"}, self.root)
        with self.assertRaises(ValueError):
            recovery.verify_signature(envelope | {"manifest": self.manifest | {"archiveBytes": 101}},
                                      self.reference, self.trust, self.root)


if __name__ == "__main__":
    unittest.main()
