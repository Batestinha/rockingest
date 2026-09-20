from __future__ import annotations

import hashlib
import json
import os
import stat
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from climbing_ingest_worker.codex_auth import _install_new_account, extract_device_code
from climbing_ingest_worker.codex_environment import CodexChildProcessConfig


def auth_document(account_id: str) -> str:
    return json.dumps({
        "auth_mode": "chatgpt",
        "tokens": {"account_id": account_id, "access_token": "test", "refresh_token": "test"},
    })


class CodexAccountLoginTest(unittest.TestCase):
    def test_extracts_only_the_fixed_device_uri_and_bounded_code(self) -> None:
        transcript = "Open \x1b[94mhttps://auth.openai.com/codex/device\x1b[0m and enter \x1b[94mAB12-34CDE\x1b[0m"
        self.assertEqual(extract_device_code(transcript), "AB12-34CDE")
        self.assertIsNone(extract_device_code("https://example.test/codex/device AB12-34CDE"))
        self.assertIsNone(extract_device_code("https://auth.openai.com/codex/device malformed"))

    def test_explicit_account_install_replaces_identity_atomically(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "new-auth.json"
            canonical = root / "auth.json"
            source.write_text(auth_document("new-account"), encoding="utf-8")
            source.chmod(0o600)
            canonical.write_text(auth_document("old-account"), encoding="utf-8")
            canonical.chmod(0o400)
            child = CodexChildProcessConfig(os.geteuid(), os.getegid(), {})

            fingerprint = _install_new_account(source, child, canonical_auth_path=canonical)

            installed = json.loads(canonical.read_text(encoding="utf-8"))
            self.assertEqual(installed["tokens"]["account_id"], "new-account")
            self.assertEqual(fingerprint, hashlib.sha256(b"new-account").hexdigest()[:16])
            self.assertEqual(stat.S_IMODE(canonical.stat().st_mode), 0o400)


if __name__ == "__main__":
    unittest.main()
