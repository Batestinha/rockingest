import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("deploy", Path(__file__).parents[2] / "ops/direct-release/deploy.py")
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)


class RuntimeBaseQualificationTests(unittest.TestCase):
    def setUp(self):
        self.revision = "a" * 40
        self.image = {"Id": "sha256:" + "b" * 64, "Os": "linux", "Architecture": "amd64",
                      "Config": {"Labels": {"org.opencontainers.image.revision": self.revision}}}

    def source(self, _root, _command, revision_path):
        revision, path = revision_path.split(":", 1)
        if path.endswith("package.json"):
            return '{"dependencies":{"a":"1"},"scripts":{"build":"' + revision + '"}}'
        return "unchanged pinned inputs"

    def qualify(self, role="automation", source=None, image=None):
        with patch.object(deploy, "image_identity", return_value=image or self.image), \
             patch.object(deploy, "git", side_effect=source or self.source):
            return deploy.qualify_runtime_base(Path("/repo"), role, "retained:image")

    def test_script_only_changes_preserve_dependency_identity(self):
        self.assertEqual(self.qualify(), (self.image["Id"], self.revision))

    def test_any_dependency_change_requires_full_build(self):
        for changed in ("package-lock.json", "workers/ingestion/pyproject.toml",
                        "workers/auto_patch/Dockerfile", "apps/api/package.json"):
            def source(root, command, ref):
                value = self.source(root, command, ref)
                return value.replace('"a":"1"', '"a":"2"') if ref == f"HEAD:{changed}" and changed.endswith("package.json") else (
                    value + " changed" if ref == f"HEAD:{changed}" else value)
            with self.subTest(changed=changed), self.assertRaisesRegex(RuntimeError, "dependency input changed"):
                self.qualify(source=source)

    def test_database_dependency_change_is_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "dependency input changed"):
            self.qualify("database", source=lambda root, cmd, ref: ref)

    def test_ingestion_keeps_its_exact_runtime_and_rejects_dependency_changes(self):
        self.assertEqual(self.qualify("ingestion"), (self.image["Id"], self.revision))
        for changed in ("workers/ingestion/Dockerfile", "workers/ingestion/pyproject.toml",
                        "workers/ingestion/requirements-torch-cpu.txt"):
            with self.subTest(changed=changed), self.assertRaisesRegex(RuntimeError, "dependency input changed"):
                self.qualify("ingestion", source=lambda root, cmd, ref:
                    ref if ref.endswith(":" + changed) else "unchanged")

    def test_missing_identity_and_wrong_architecture_are_rejected(self):
        for image in ({**self.image, "Config": {}}, {**self.image, "Architecture": "arm64"}):
            with self.subTest(image=image), self.assertRaisesRegex(RuntimeError, "source identity"):
                self.qualify(image=image)

    def test_other_roles_have_no_implicit_incremental_path(self):
        with self.assertRaisesRegex(RuntimeError, "only for"):
            self.qualify("api")


if __name__ == "__main__":
    unittest.main()
