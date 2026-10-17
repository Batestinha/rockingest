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
    MAX_CODEX_AUTH_BYTES,
    CodexChildProcessConfig,
    child_uid_process_ids,
    codex_child_process_config,
    codex_popen_kwargs,
    codex_review_exec_args,
    codex_review_permission_profile_override,
    copy_storage_file_into_workspace,
    create_child_handoff_file,
    disposable_codex_directory,
    prepare_codex_workspace,
    reap_child_uid_processes,
    require_child_uid_reaped,
    stage_codex_home,
    synchronize_refreshed_codex_auth,
    validate_codex_auth_file,
)


def subscription_auth(account_id: str, refresh_token: str = "refresh-one") -> str:
    return json.dumps({
        "auth_mode": "chatgpt",
        "OPENAI_API_KEY": None,
        "tokens": {
            "account_id": account_id,
            "access_token": "access",
            "refresh_token": refresh_token,
            "id_token": "identity",
        },
    })


def write_subscription_auth(root: Path, account_id: str = "account-stable") -> Path:
    path = root / "auth.json"
    path.write_text(subscription_auth(account_id), encoding="utf-8")
    path.chmod(0o400)
    return path


class CodexChildEnvironmentTest(unittest.TestCase):
    def test_child_environment_is_an_exact_runtime_allowlist(self) -> None:
        source = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": "/home/codex-child",
            "CODEX_HOME": "/home/codex-child/.codex",
            "TMPDIR": "/tmp/codex-child",
            "SSL_CERT_FILE": "/etc/ssl/cert.pem",
            "LANG": "C.UTF-8",
            "HTTPS_PROXY": "http://forbidden-proxy.invalid:8080",
            "CODEX_CHILD_UID": "12002",
            "CODEX_CHILD_GID": "12003",
            "DATABASE_URL": "postgres://controller-secret",
            "GH_TOKEN": "github-controller-secret",
            "POSTGRES_PASSWORD": "database-controller-secret",
            "PLATFORM_API_ORIGIN": "https://controller.invalid",
            "ROCKDB_API_ORIGIN": "https://controller.invalid",
            "CONTROLLER_SECRET": "must-not-leak",
            "ROCKINGEST_MODEL_PROXY_TOKEN": "must-not-leak",
            "OPENAI_API_KEY": "must-not-leak",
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
                parent_uid=4242,
                parent_gid=4242,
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
            )
            topo_args = codex_review_exec_args(
                ["codex"], cwd=root, output_path=output_path,
                codex_home=codex_home, model="gpt-5.6-sol", reasoning_effort="high",
            )
            self.assertIn('model_reasoning_effort="high"', topo_args)
            self.assertEqual(topo_args[topo_args.index('-m') + 1], 'gpt-5.6-sol')

        self.assertEqual(args[:5], ["codex", "--wrapper-flag", "--ask-for-approval", "never", "exec"])
        self.assertNotIn("--sandbox", args)
        self.assertIn("--ignore-user-config", args)
        self.assertIn("--strict-config", args)
        self.assertIn("--json", args)
        self.assertIn('forced_login_method="chatgpt"', args)
        self.assertIn('allow_login_shell=false', args)
        self.assertIn('features.shell_snapshot=false', args)
        self.assertFalse(any("model_provider" in value for value in args))
        self.assertFalse(any("API_KEY" in value for value in args))
        self.assertIn(f'default_permissions="{CODEX_REVIEW_PERMISSION_PROFILE}"', args)
        self.assertTrue(
            any(
                value.startswith(f"permissions.{CODEX_REVIEW_PERMISSION_PROFILE}=")
                and 'extends=":read-only"' in value
                and f'{json.dumps(str(root.resolve()))}="deny"' in value
                and "network={ enabled=false }" in value
                for value in args
            )
        )
        self.assertIn("--ephemeral", args)
        self.assertEqual(args[-3:], ["-m", "gpt-5.6-luna", "-"])

    def test_disposable_codex_home_is_staged_with_validated_subscription_auth(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            runtime_root = root / "runtime"
            auth_path = write_subscription_auth(root)
            child = CodexChildProcessConfig(
                os.geteuid(),
                os.getegid(),
                {"PATH": "/usr/bin:/bin", "HOME": "/root"},
            )

            environment = stage_codex_home(
                child,
                runtime_root,
                canonical_auth_path=auth_path,
                expected_auth_uid=os.geteuid(),
                expected_auth_gid=os.getegid(),
            )
            staged_home = Path(environment["CODEX_HOME"])

            self.assertEqual(staged_home.parent, Path(environment["HOME"]))
            self.assertEqual([item.name for item in staged_home.iterdir()], ["auth.json"])
            self.assertEqual(
                json.loads((staged_home / "auth.json").read_text(encoding="utf-8")),
                json.loads(subscription_auth("account-stable")),
            )
            self.assertFalse((staged_home / "config.toml").exists())
            self.assertNotIn("OPENAI_API_KEY", environment)

    def test_image_scratch_cannot_overlap_auth_or_follow_a_symlink(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            home = root / "private" / "runtime" / "home" / ".codex"
            home.mkdir(parents=True)
            scratch = root / "scratch"
            scratch.mkdir()
            linked = root / "linked"
            linked.symlink_to(scratch, target_is_directory=True)
            for invalid in (root, home, root / "private", linked):
                with self.subTest(path=invalid), self.assertRaisesRegex(RuntimeError, "separate from protected"):
                    codex_review_permission_profile_override(home, scratch=invalid)

    def test_auth_validation_rejects_symlinks_ownership_modes_links_size_and_malformed_caches(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            auth_path = write_subscription_auth(root)
            self.assertEqual(
                validate_codex_auth_file(
                    auth_path,
                    expected_uid=os.geteuid(),
                    expected_gid=os.getegid(),
                ).account_id,
                "account-stable",
            )
            symlinked = root / "symlinked-auth.json"
            symlinked.symlink_to(auth_path)
            with self.assertRaisesRegex(RuntimeError, "canonical|symlink"):
                validate_codex_auth_file(
                    symlinked,
                    expected_uid=os.geteuid(),
                    expected_gid=os.getegid(),
                )
            with self.assertRaisesRegex(RuntimeError, "unexpected owner"):
                validate_codex_auth_file(
                    auth_path,
                    expected_uid=os.geteuid() + 1,
                    expected_gid=os.getegid(),
                )
            auth_path.chmod(0o600)
            with self.assertRaisesRegex(RuntimeError, "exact private mode"):
                validate_codex_auth_file(
                    auth_path,
                    expected_uid=os.geteuid(),
                    expected_gid=os.getegid(),
                )
            auth_path.chmod(0o400)
            linked = root / "linked.json"
            os.link(auth_path, linked)
            with self.assertRaisesRegex(RuntimeError, "one link"):
                validate_codex_auth_file(
                    auth_path,
                    expected_uid=os.geteuid(),
                    expected_gid=os.getegid(),
                )
            linked.unlink()
            for value, expected in (
                ("not-json", "malformed"),
                (json.dumps({"auth_mode": "apikey", "tokens": {"account_id": "account-stable"}}), "ChatGPT"),
                (json.dumps({"auth_mode": "chatgpt", "OPENAI_API_KEY": "sk-no", "tokens": {"account_id": "account-stable"}}), "API-key"),
                (json.dumps({"auth_mode": "chatgpt", "tokens": {}}), "stable account"),
            ):
                auth_path.chmod(0o600)
                auth_path.write_text(value, encoding="utf-8")
                auth_path.chmod(0o400)
                with self.assertRaisesRegex(RuntimeError, expected):
                    validate_codex_auth_file(
                        auth_path,
                        expected_uid=os.geteuid(),
                        expected_gid=os.getegid(),
                    )
            auth_path.chmod(0o600)
            auth_path.write_text(subscription_auth("account-stable"), encoding="utf-8")
            os.truncate(auth_path, MAX_CODEX_AUTH_BYTES + 1)
            auth_path.chmod(0o400)
            with self.assertRaisesRegex(RuntimeError, "invalid size"):
                validate_codex_auth_file(
                    auth_path,
                    expected_uid=os.geteuid(),
                    expected_gid=os.getegid(),
                )

    def test_refresh_is_atomic_account_bound_and_preserves_concurrent_refresh(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            auth_path = write_subscription_auth(root)
            child = CodexChildProcessConfig(os.geteuid(), os.getegid(), {"PATH": "/usr/bin:/bin"})
            kwargs = {
                "canonical_auth_path": auth_path,
                "expected_auth_uid": os.geteuid(),
                "expected_auth_gid": os.getegid(),
            }
            first = stage_codex_home(child, root / "runtime-one", **kwargs)
            staged = Path(first["CODEX_HOME"]) / "auth.json"
            staged.write_text(subscription_auth("account-stable", "refresh-two"), encoding="utf-8")
            self.assertTrue(synchronize_refreshed_codex_auth(first, child))
            self.assertIn("refresh-two", auth_path.read_text(encoding="utf-8"))
            self.assertEqual(stat.S_IMODE(auth_path.stat().st_mode), 0o400)

            second = stage_codex_home(child, root / "runtime-two", **kwargs)
            auth_path.chmod(0o600)
            auth_path.write_text(subscription_auth("account-stable", "concurrent"), encoding="utf-8")
            auth_path.chmod(0o400)
            self.assertFalse(synchronize_refreshed_codex_auth(second, child))
            self.assertIn("concurrent",auth_path.read_text(encoding="utf-8"))

            third = stage_codex_home(child, root / "runtime-three", **kwargs)
            (Path(third["CODEX_HOME"]) / "auth.json").write_text(
                subscription_auth("different-account"), encoding="utf-8"
            )
            with self.assertRaisesRegex(RuntimeError, "account identity"):
                synchronize_refreshed_codex_auth(third, child)

            fourth = stage_codex_home(child, root / "runtime-four", **kwargs)
            (Path(fourth["CODEX_HOME"]) / "unexpected.json").write_text(
                "{}", encoding="utf-8"
            )
            self.assertFalse(synchronize_refreshed_codex_auth(fourth, child))

    def test_staged_home_parents_remain_searchable_with_restrictive_umask(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            auth_path = write_subscription_auth(root)
            child = CodexChildProcessConfig(os.geteuid(), os.getegid(), {"PATH": "/usr/bin:/bin"})
            previous = os.umask(0o077)
            try:
                environment = stage_codex_home(
                    child, root / "runtime",
                    canonical_auth_path=auth_path,
                    expected_auth_uid=os.geteuid(),
                    expected_auth_gid=os.getegid(),
                )
            finally:
                os.umask(previous)
            self.assertEqual(stat.S_IMODE((root / "runtime").stat().st_mode), 0o711)
            self.assertEqual(stat.S_IMODE((root / "runtime/home").stat().st_mode), 0o711)
            self.assertEqual(stat.S_IMODE(Path(environment["CODEX_HOME"]).stat().st_mode), 0o700)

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

    @unittest.skipUnless(os.geteuid() == 0 and shutil.which("codex"),
                         "requires the Codex sandbox executable and distinct child UID/GID")
    def test_permission_profile_denies_recursive_tool_reads_of_codex_home(self) -> None:
        with disposable_codex_directory(prefix="codex-boundary-auth-") as auth_root, \
             disposable_codex_directory(prefix="codex-boundary-evidence-") as workspace, \
             disposable_codex_directory(prefix="codex-boundary-image-scratch-") as scratch:
            codex_home = auth_root / "runtime" / "home" / ".codex"
            nested = codex_home / "nested"
            nested.mkdir(parents=True)
            (workspace / "evidence.txt").write_text("public evidence\n", encoding="utf-8")
            secret = nested / "auth-copy.json"
            secret.write_text("must-not-be-readable-by-tools\n", encoding="utf-8")
            override = next(
                value
                for value in codex_review_exec_args(
                    ["codex"],
                    cwd=workspace,
                    output_path=workspace / "output.txt",
                    codex_home=codex_home,
                    model="gpt-5.6-luna",
                    scratch=scratch,
                )
                if value.startswith(f"permissions.{CODEX_REVIEW_PERMISSION_PROFILE}=")
            )
            self.assertIn(f'{json.dumps(str(auth_root))}="deny"', override)
            child = codex_child_process_config()
            prepare_codex_workspace(auth_root, child, writable=True)
            prepare_codex_workspace(workspace, child, writable=False)
            prepare_codex_workspace(scratch, child, writable=True)
            environment = {**child.environment, "HOME": str(auth_root),
                           "CODEX_HOME": str(codex_home)}
            sandbox = [
                    shutil.which("codex") or "codex",
                    "sandbox",
                    "-c",
                    override,
                    "-P",
                    CODEX_REVIEW_PERMISSION_PROFILE,
                    "-C",
                    str(workspace),
                ]
            kwargs = {**codex_popen_kwargs(child), "env": environment}
            # A denial is meaningful only after the same sandbox can read
            # its intended evidence. Runtime initialization failures must fail
            # this test rather than masquerade as successful credential denial.
            allowed = subprocess.run(
                [*sandbox, "/bin/sh", "-c", 'cat "$1/evidence.txt"', "probe", str(workspace)],
                text=True, capture_output=True, timeout=20, **kwargs,
            )
            self.assertEqual(allowed.returncode, 0, allowed.stderr)
            self.assertEqual(allowed.stdout.strip(), "public evidence")
            crop = subprocess.run(
                [*sandbox, "/bin/sh", "-c", 'printf crop > "$1/crop.txt" && cat "$1/crop.txt"', "probe", str(scratch)],
                text=True, capture_output=True, timeout=20, **kwargs,
            )
            self.assertEqual(crop.returncode, 0, crop.stderr)
            self.assertEqual(crop.stdout, "crop")
            result = subprocess.run(
                [*sandbox, "/bin/sh", "-c", 'cat "$CODEX_HOME/nested/auth-copy.json"'],
                text=True,
                capture_output=True,
                check=False,
                timeout=20,
                **kwargs,
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("must-not-be-readable-by-tools", result.stdout)
            escaped = subprocess.run(
                [*sandbox, "/bin/sh", "-c", 'ln -s "$2" "$1/auth-link" && cat "$1/auth-link"',
                 "probe", str(scratch), str(secret)],
                text=True, capture_output=True, timeout=20, **kwargs,
            )
            self.assertNotEqual(escaped.returncode, 0)
            self.assertNotIn("must-not-be-readable-by-tools", escaped.stdout)
            denied_write = subprocess.run(
                [*sandbox, "/bin/sh", "-c", 'printf altered > "$1/evidence.txt"', "probe", str(workspace)],
                text=True, capture_output=True, timeout=20, **kwargs,
            )
            self.assertNotEqual(denied_write.returncode, 0)

    def test_uid_reaper_stops_and_kills_every_matching_non_zombie_process(self) -> None:
        with TemporaryDirectory() as temp_dir:
            proc_root = Path(temp_dir)
            target_uid = 62010 if os.getuid() != 62010 else 62011
            for process_id, process_uid, state in (
                (31, target_uid, "S"),
                (32, target_uid, "R"),
                (33, target_uid, "Z"),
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

            self.assertEqual(child_uid_process_ids(target_uid, proc_root=proc_root), [31, 32])
            with patch("climbing_ingest_worker.codex_environment.os.kill", side_effect=fake_kill):
                self.assertTrue(reap_child_uid_processes(target_uid, proc_root=proc_root))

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
        child = CodexChildProcessConfig(62010, 62010, {})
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
            self.assertNotEqual(stat.S_IMODE(workspace.stat().st_mode) & stat.S_IXOTH, 0)
            self.assertEqual(stat.S_IMODE(evidence.stat().st_mode) & 0o077, 0)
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

    def test_output_handoff_sets_mode_before_transferring_ownership(self) -> None:
        with TemporaryDirectory() as temp_dir:
            events: list[str] = []
            child = CodexChildProcessConfig(12002, 12003, {})
            with patch(
                "climbing_ingest_worker.codex_environment.os.fchmod",
                side_effect=lambda *_args: events.append("chmod"),
            ), patch(
                "climbing_ingest_worker.codex_environment.os.fchown",
                side_effect=lambda *_args: events.append("chown"),
            ):
                output = create_child_handoff_file(Path(temp_dir), child)

            self.assertEqual(events, ["chmod", "chown"])
            self.assertTrue(output.is_file())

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
