from __future__ import annotations

import os
import json
import shutil
import signal
import stat
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from climbing_ingest_worker.codex_environment import (
    CODEX_REVIEW_PERMISSION_PROFILE,
    CodexChildProcessConfig,
    child_uid_process_ids,
    codex_child_process_config,
    codex_popen_kwargs,
    codex_model_provider_override,
    codex_review_exec_args,
    copy_storage_file_into_workspace,
    prepare_codex_workspace,
    parse_codex_jsonl_usage,
    reap_child_uid_processes,
    require_child_uid_reaped,
    stage_codex_home,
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
            "PLATFORM_API_ORIGIN": "https://controller.invalid",
            "ROCKDB_API_ORIGIN": "https://controller.invalid",
            "CONTROLLER_SECRET": "must-not-leak",
            "ROCKINGEST_MODEL_PROXY_TOKEN": "scoped-proxy-token-value",
            "ROCKINGEST_MODEL_PROXY_BASE_URL": "http://model-budget-proxy:4101/v1",
        }

        child = codex_child_process_config(source, parent_uid=0, parent_gid=0)

        self.assertEqual(child.uid, 12002)
        self.assertEqual(child.gid, 12003)
        self.assertEqual(
            child.environment,
            {
                "PATH": "/usr/local/bin:/usr/bin:/bin",
                "HOME": "/home/codex-child",
                "TMPDIR": "/tmp/codex-child",
                "SSL_CERT_FILE": "/etc/ssl/cert.pem",
                "LANG": "C.UTF-8",
                "HTTPS_PROXY": "http://model-proxy.invalid:8080",
                "ROCKINGEST_MODEL_PROXY_TOKEN": "scoped-proxy-token-value",
                "ROCKINGEST_MODEL_PROXY_BASE_URL": "http://model-budget-proxy:4101/v1",
            },
        )
        self.assertTrue(
            {
                "DATABASE_URL",
                "GH_TOKEN",
                "POSTGRES_PASSWORD",
                "PLATFORM_API_ORIGIN",
                "ROCKDB_API_ORIGIN",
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
        with self.assertRaisesRegex(RuntimeError, "controller must run as root"):
            codex_child_process_config(
                {"CODEX_CHILD_UID": "12002", "CODEX_CHILD_GID": "12003"},
                parent_uid=1000,
                parent_gid=1000,
            )

    def test_review_argv_uses_strict_read_only_profile_with_auth_and_network_denied(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            codex_home = root / "runtime" / "home" / ".codex"
            codex_home.mkdir(parents=True)
            output_path = root / "last-message.txt"
            args = codex_review_exec_args(
                ["codex", "--wrapper-flag"],
                cwd=root,
                output_path=output_path,
                codex_home=codex_home,
                model="gpt-5.6-luna",
                proxy_base_url="http://model-budget-proxy:4101/v1",
                workload="runtime_review",
                run_id="00000000-0000-4000-8000-000000000001",
            )

        self.assertEqual(args[:5], ["codex", "--wrapper-flag", "--ask-for-approval", "never", "exec"])
        self.assertNotIn("--sandbox", args)
        self.assertIn("--ignore-user-config", args)
        self.assertIn("--strict-config", args)
        self.assertIn("--json", args)
        self.assertIn('model_provider="rockingest"', args)
        self.assertTrue(any('env_key="ROCKINGEST_MODEL_PROXY_TOKEN"' in value for value in args))
        self.assertTrue(any('"x-rockingest-workload"="runtime_review"' in value for value in args))
        self.assertTrue(any('exclude=["ROCKINGEST_MODEL_PROXY_TOKEN"]' in value for value in args))
        self.assertIn(f'default_permissions="{CODEX_REVIEW_PERMISSION_PROFILE}"', args)
        self.assertTrue(
            any(
                value.startswith(f"permissions.{CODEX_REVIEW_PERMISSION_PROFILE}=")
                and 'extends=":read-only"' in value
                and f'{json.dumps(str(codex_home.resolve()))}="deny"' in value
                and "network={ enabled=false }" in value
                for value in args
            )
        )
        self.assertIn("--ephemeral", args)
        self.assertEqual(args[-3:], ["-m", "gpt-5.6-luna", "-"])

    def test_empty_codex_home_is_staged_with_only_proxy_authentication(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            runtime_root = root / "runtime"
            child = CodexChildProcessConfig(
                12002,
                12003,
                {
                    "PATH": "/usr/bin:/bin",
                    "HOME": "/root",
                    "ROCKINGEST_MODEL_PROXY_TOKEN": "scoped-proxy-token-value",
                    "ROCKINGEST_MODEL_PROXY_BASE_URL": "http://model-budget-proxy:4101/v1",
                },
            )

            environment = stage_codex_home(child, runtime_root)
            staged_home = Path(environment["CODEX_HOME"])

            self.assertEqual(staged_home.parent, Path(environment["HOME"]))
            self.assertEqual(list(staged_home.iterdir()), [])
            self.assertFalse((staged_home / "auth.json").exists())
            self.assertFalse((staged_home / "config.toml").exists())
            self.assertNotIn("OPENAI_API_KEY", environment)

    def test_staging_rejects_missing_or_malformed_proxy_boundary(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            child = CodexChildProcessConfig(
                os.geteuid(),
                os.getegid(),
                {},
            )

            with self.assertRaisesRegex(RuntimeError, "model-proxy token is required"):
                stage_codex_home(child, root / "runtime")
            with self.assertRaisesRegex(RuntimeError, "base URL is invalid"):
                stage_codex_home(
                    CodexChildProcessConfig(
                        12002,
                        12003,
                        {
                            "ROCKINGEST_MODEL_PROXY_TOKEN": "scoped-proxy-token-value",
                            "ROCKINGEST_MODEL_PROXY_BASE_URL": "file:///controller-secret",
                        },
                    ),
                    root / "runtime-two",
                )

    def test_provider_override_and_jsonl_usage_are_strict(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "base URL is invalid"):
            codex_model_provider_override(
                proxy_base_url="http://user:secret@proxy.invalid/v1",
                workload="runtime_review",
                run_id="run-1",
            )
        with self.assertRaisesRegex(RuntimeError, "run identifier is invalid"):
            codex_model_provider_override(
                proxy_base_url="http://proxy.invalid/v1",
                workload="runtime_review",
                run_id="run-1\nheader",
            )
        self.assertEqual(
            parse_codex_jsonl_usage(
                json.dumps({"type": "turn.started"})
                + "\n"
                + json.dumps({
                    "type": "turn.completed",
                    "usage": {"input_tokens": 10, "cached_input_tokens": 2, "output_tokens": 3},
                })
            ),
            {"input_tokens": 10, "cached_input_tokens": 2, "output_tokens": 3},
        )
        self.assertIsNone(parse_codex_jsonl_usage("not-json"))

    def test_storage_evidence_copy_is_contained_and_rejects_all_symlink_paths(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            storage = root / "storage"
            workspace = root / "workspace"
            nested = storage / "pages"
            nested.mkdir(parents=True)
            workspace.mkdir()
            image = nested / "page.png"
            image.write_bytes(b"trusted-image")

            copied = workspace / "copied.png"
            copy_storage_file_into_workspace(storage, image, copied)
            self.assertEqual(copied.read_bytes(), b"trusted-image")
            self.assertEqual(stat.S_IMODE(copied.stat().st_mode), 0o600)
            with self.assertRaises(FileExistsError):
                copy_storage_file_into_workspace(storage, image, copied)
            self.assertEqual(copied.read_bytes(), b"trusted-image")

            outside = root / "controller-auth.json"
            outside.write_text("must-not-stage", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "outside STORAGE_DIR"):
                copy_storage_file_into_workspace(storage, outside, workspace / "outside.png")
            self.assertFalse((workspace / "outside.png").exists())

            direct_link = nested / "linked.png"
            direct_link.symlink_to(image)
            with self.assertRaises(OSError):
                copy_storage_file_into_workspace(storage, direct_link, workspace / "linked.png")
            self.assertFalse((workspace / "linked.png").exists())

            linked_directory = storage / "linked-pages"
            linked_directory.symlink_to(nested, target_is_directory=True)
            with self.assertRaisesRegex(RuntimeError, "symbolic links"):
                copy_storage_file_into_workspace(
                    storage,
                    linked_directory / image.name,
                    workspace / "linked-directory.png",
                )
            self.assertFalse((workspace / "linked-directory.png").exists())

    @unittest.skipUnless(shutil.which("codex"), "requires the Codex sandbox executable")
    def test_permission_profile_denies_recursive_tool_reads_of_codex_home(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            codex_home = root / "codex-home"
            nested = codex_home / "nested"
            workspace = root / "workspace"
            nested.mkdir(parents=True)
            workspace.mkdir()
            secret = nested / "auth-copy.json"
            secret.write_text("must-not-be-readable-by-tools\n", encoding="utf-8")
            override = next(
                value
                for value in codex_review_exec_args(
                    ["codex"],
                    cwd=workspace,
                    output_path=root / "output.txt",
                    codex_home=codex_home,
                    model="gpt-5.6-luna",
                    proxy_base_url="http://model-budget-proxy:4101/v1",
                    workload="runtime_review",
                    run_id="00000000-0000-4000-8000-000000000001",
                )
                if value.startswith(f"permissions.{CODEX_REVIEW_PERMISSION_PROFILE}=")
            )
            environment = {
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "HOME": str(root),
                "CODEX_HOME": str(codex_home),
            }
            result = subprocess.run(
                [
                    shutil.which("codex") or "codex",
                    "sandbox",
                    "-c",
                    override,
                    "-P",
                    CODEX_REVIEW_PERMISSION_PROFILE,
                    "-C",
                    str(workspace),
                    "/bin/sh",
                    "-c",
                    'cat "$CODEX_HOME/nested/auth-copy.json"',
                ],
                env=environment,
                text=True,
                capture_output=True,
                check=False,
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("must-not-be-readable-by-tools", result.stdout)

    def test_uid_reaper_stops_and_kills_every_matching_non_zombie_process(self) -> None:
        with TemporaryDirectory() as temp_dir:
            proc_root = Path(temp_dir)
            for process_id, process_uid, state in (
                (31, 10002, "S"),
                (32, 10002, "R"),
                (33, 10002, "Z"),
                (34, 10003, "S"),
            ):
                process_dir = proc_root / str(process_id)
                process_dir.mkdir()
                (process_dir / "status").write_text(
                    f"State:\t{state} (test)\nUid:\t{process_uid}\t{process_uid}\t{process_uid}\t{process_uid}\n",
                    encoding="utf-8",
                )

            signals: list[tuple[int, signal.Signals]] = []

            def fake_kill(process_id: int, sent_signal: signal.Signals) -> None:
                signals.append((process_id, sent_signal))
                if sent_signal == signal.SIGKILL:
                    (proc_root / str(process_id) / "status").unlink()

            self.assertEqual(child_uid_process_ids(10002, proc_root=proc_root), [31, 32])
            with patch("climbing_ingest_worker.codex_environment.os.kill", side_effect=fake_kill):
                self.assertTrue(reap_child_uid_processes(10002, proc_root=proc_root))

            self.assertEqual(
                signals,
                [
                    (31, signal.SIGSTOP),
                    (32, signal.SIGSTOP),
                    (31, signal.SIGKILL),
                    (32, signal.SIGKILL),
                ],
            )

    def test_unprovable_uid_cleanup_terminates_the_controller_closed(self) -> None:
        child = CodexChildProcessConfig(10002, 10002, {})
        with patch(
            "climbing_ingest_worker.codex_environment.reap_child_uid_processes",
            return_value=False,
        ), patch(
            "climbing_ingest_worker.codex_environment.os._exit",
            side_effect=SystemExit(70),
        ) as terminate:
            with self.assertRaisesRegex(SystemExit, "70"):
                require_child_uid_reaped(child)
        terminate.assert_called_once_with(70)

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

    def test_workspace_handoff_transfers_descendants_before_private_parents(self) -> None:
        with TemporaryDirectory() as temp_dir:
            workspace = Path(temp_dir) / "workspace"
            nested = workspace / "nested"
            evidence = nested / "evidence.txt"
            nested.mkdir(parents=True)
            evidence.write_text("evidence", encoding="utf-8")
            child = CodexChildProcessConfig(12002, 12003, {})
            transfer_order: list[tuple[str, Path]] = []

            with patch(
                "climbing_ingest_worker.codex_environment.os.chown",
                side_effect=lambda path, *_args, **_kwargs: transfer_order.append(("chown", Path(path))),
            ), patch(
                "climbing_ingest_worker.codex_environment.os.chmod",
                side_effect=lambda path, *_args, **_kwargs: transfer_order.append(("chmod", Path(path))),
            ):
                prepare_codex_workspace(workspace, child, writable=False)

            self.assertEqual(
                transfer_order,
                [
                    ("chmod", evidence),
                    ("chown", evidence),
                    ("chmod", nested),
                    ("chown", nested),
                    ("chmod", workspace),
                    ("chown", workspace),
                ],
            )

    def test_workspace_handoff_rejects_non_controller_owned_nodes_before_mutation(self) -> None:
        with TemporaryDirectory() as temp_dir:
            workspace = Path(temp_dir) / "workspace"
            workspace.mkdir()
            (workspace / "evidence.txt").write_text("evidence", encoding="utf-8")
            child = CodexChildProcessConfig(12002, 12003, {})

            with patch(
                "climbing_ingest_worker.codex_environment.os.geteuid",
                return_value=os.geteuid() + 1,
            ), patch("climbing_ingest_worker.codex_environment.os.chmod") as chmod, patch(
                "climbing_ingest_worker.codex_environment.os.chown"
            ) as chown:
                with self.assertRaisesRegex(RuntimeError, "controller-owned before handoff"):
                    prepare_codex_workspace(workspace, child, writable=False)

            chmod.assert_not_called()
            chown.assert_not_called()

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
if [ "${CODEX_HOME+x}" = x ]; then exit 24; fi
test "$HOME" = /tmp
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
