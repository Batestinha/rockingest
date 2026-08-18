from __future__ import annotations

import os
import stat
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from climbing_ingest_worker.codex_environment import (
    CodexChildProcessConfig,
    codex_child_process_config,
    codex_popen_kwargs,
    prepare_codex_workspace,
)


class CodexChildEnvironmentTest(unittest.TestCase):
    def test_child_environment_is_an_exact_runtime_allowlist(self) -> None:
        source = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": "/home/codex-child",
            "CODEX_HOME": "/home/codex-child/.codex",
            "TMPDIR": "/tmp/codex-child",
            "SSL_CERT_FILE": "/etc/ssl/cert.pem",
            "LANG": "C.UTF-8",
            "HTTPS_PROXY": "http://model-proxy.invalid:8080",
            "CODEX_CHILD_UID": "12002",
            "CODEX_CHILD_GID": "12003",
            "DATABASE_URL": "postgres://controller-secret",
            "GH_TOKEN": "github-controller-secret",
            "POSTGRES_PASSWORD": "database-controller-secret",
            "TOPOMARE_API_ORIGIN": "https://controller.invalid",
            "TAILSCALE_AUTHKEY": "tailscale-controller-secret",
            "CONTROLLER_SECRET": "must-not-leak",
        }

        child = codex_child_process_config(source, parent_uid=0, parent_gid=0)

        self.assertEqual(child.uid, 12002)
        self.assertEqual(child.gid, 12003)
        self.assertEqual(
            child.environment,
            {
                "PATH": "/usr/local/bin:/usr/bin:/bin",
                "HOME": "/home/codex-child",
                "CODEX_HOME": "/home/codex-child/.codex",
                "TMPDIR": "/tmp/codex-child",
                "SSL_CERT_FILE": "/etc/ssl/cert.pem",
                "LANG": "C.UTF-8",
                "HTTPS_PROXY": "http://model-proxy.invalid:8080",
            },
        )
        self.assertTrue(
            {
                "DATABASE_URL",
                "GH_TOKEN",
                "POSTGRES_PASSWORD",
                "TOPOMARE_API_ORIGIN",
                "TAILSCALE_AUTHKEY",
            }.isdisjoint(child.environment)
        )
        self.assertEqual(
            codex_popen_kwargs(child),
            {
                "env": child.environment,
                "user": 12002,
                "group": 12003,
                "extra_groups": (),
                "umask": 0o077,
            },
        )

    def test_child_identity_must_be_positive_and_distinct(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "positive decimal"):
            codex_child_process_config(
                {"CODEX_CHILD_UID": "0", "CODEX_CHILD_GID": "12003"},
                parent_uid=0,
                parent_gid=0,
            )
        with self.assertRaisesRegex(RuntimeError, "distinct child UID and GID"):
            codex_child_process_config(
                {"CODEX_CHILD_UID": "12002", "CODEX_CHILD_GID": "12003"},
                parent_uid=12002,
                parent_gid=12003,
            )

    def test_read_only_workspace_does_not_follow_external_symlinks(self) -> None:
        with TemporaryDirectory() as temp_dir:
            parent = Path(temp_dir)
            workspace = parent / "workspace"
            workspace.mkdir()
            evidence = workspace / "evidence.txt"
            evidence.write_text("review evidence", encoding="utf-8")
            external = parent / "controller-secret.txt"
            external.write_text("controller secret", encoding="utf-8")
            external.chmod(0o600)
            (workspace / "external-link").symlink_to(external)
            child = CodexChildProcessConfig(os.geteuid(), os.getegid(), {})

            prepare_codex_workspace(workspace, child, writable=False)

            self.assertEqual(stat.S_IMODE(workspace.stat().st_mode) & 0o222, 0)
            self.assertEqual(stat.S_IMODE(evidence.stat().st_mode) & 0o222, 0)
            self.assertEqual(stat.S_IMODE(external.stat().st_mode), 0o600)

    @unittest.skipUnless(os.geteuid() == 0, "requires privilege to launch a distinct UID/GID")
    def test_distinct_child_cannot_read_controller_file_or_parent_proc_environment(self) -> None:
        with TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            directory.chmod(0o711)
            fixture = directory / "controller-secret.txt"
            fixture.write_text("controller-only", encoding="utf-8")
            fixture.chmod(0o600)
            child = codex_child_process_config(
                {
                    "PATH": "/usr/bin:/bin",
                    "HOME": "/tmp",
                    "CODEX_HOME": "/tmp/codex-home",
                    "CODEX_CHILD_UID": "12002",
                    "CODEX_CHILD_GID": "12003",
                    "DATABASE_URL": "postgres://controller-secret",
                },
                parent_uid=0,
                parent_gid=0,
            )
            command = """
if [ -r "$1" ]; then exit 21; fi
if cat "/proc/$PPID/environ" >/dev/null 2>&1; then exit 22; fi
if [ "${DATABASE_URL+x}" = x ]; then exit 23; fi
test "$HOME" = /tmp
test "$CODEX_HOME" = /tmp/codex-home
"""

            result = subprocess.run(
                ["/bin/sh", "-eu", "-c", command, "codex-child", str(fixture)],
                text=True,
                capture_output=True,
                check=False,
                **codex_popen_kwargs(child),
            )

            self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
