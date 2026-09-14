from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from climbing_ingest_worker.local_promotion import export_candidate, git, resolve_local_base, retain_trigger_fixtures


class LocalPromotionTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.work = self.root / "work"
        self.run_id = "11111111-1111-4111-8111-111111111111"
        git(self.repo, "init", "-b", "main")
        git(self.repo, "config", "user.name", "Fixture")
        git(self.repo, "config", "user.email", "fixture@invalid")
        self.parser = self.repo / "parser.py"
        self.parser.write_text("value = 1\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "base")
        self.base = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "checkout", "-b", "candidate")
        self.parser.write_text("value = 2\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "candidate")
        self.candidate = git(self.repo, "rev-parse", "HEAD")
        self.fixture = self.root / "trigger.json"
        self.fixture.write_text('{"schemaVersion":1,"failure":"retained trigger"}\n')

    def tearDown(self):
        self.temporary.cleanup()

    def test_export_binds_exact_parent_tree_bundle_and_preexisting_trigger(self):
        retain_trigger_fixtures(self.work, self.run_id, [self.fixture])
        self.fixture.write_text('{"changedByCandidate":true}\n')
        report = export_candidate(self.repo, self.work, self.run_id, self.candidate)
        directory = self.work / "promotions" / self.run_id
        self.assertEqual(report["baseCommit"], self.base)
        self.assertEqual(report["candidateTree"], git(self.repo, "rev-parse", "HEAD^{tree}"))
        self.assertEqual(report["bundleSha256"], hashlib.sha256((directory / "candidate.bundle").read_bytes()).hexdigest())
        self.assertNotEqual(report["fixtures"][0]["sha256"], hashlib.sha256(self.fixture.read_bytes()).hexdigest())
        git(self.repo, "bundle", "verify", str(directory / "candidate.bundle"))
        self.assertEqual(json.loads((directory / "request.json").read_bytes()), report)
        self.assertEqual(export_candidate(self.repo, self.work, self.run_id, self.candidate), report)

    def test_changed_trigger_and_reused_run_identity_are_rejected(self):
        retain_trigger_fixtures(self.work, self.run_id, [self.fixture])
        export_candidate(self.repo, self.work, self.run_id, self.candidate)
        self.fixture.write_text('{"changed":true}\n')
        with self.assertRaisesRegex(ValueError, "evidence changed"):
            retain_trigger_fixtures(self.work, self.run_id, [self.fixture])
        self.parser.write_text("value = 3\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "--amend", "--no-edit")
        with self.assertRaisesRegex(ValueError, "identity is immutable"):
            export_candidate(self.repo, self.work, self.run_id, git(self.repo, "rev-parse", "HEAD"))

    def test_missing_trigger_dirty_source_and_foreign_head_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "no protected triggering"):
            export_candidate(self.repo, self.work, self.run_id, self.candidate)
        with self.assertRaisesRegex(ValueError, "differs from"):
            export_candidate(self.repo, self.work, self.run_id, self.base)
        self.parser.write_text("value = 4\n")
        with self.assertRaisesRegex(ValueError, "uncommitted"):
            export_candidate(self.repo, self.work, self.run_id, self.candidate)

    def test_base_resolution_uses_local_refs_without_a_remote(self):
        self.assertEqual(git(self.repo, "remote"), "")
        self.assertEqual(resolve_local_base(self.repo, "main"), ("refs/heads/main", self.base))
        self.assertEqual(resolve_local_base(self.repo, self.base), (self.base, self.base))
        for value in ["origin/main", "https://github.com/repo", "HEAD", "--help"]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                resolve_local_base(self.repo, value)
