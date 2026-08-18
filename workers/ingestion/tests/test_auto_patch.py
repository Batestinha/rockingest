from __future__ import annotations

import json
import os
import shutil
import signal
import stat
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from climbing_ingest_worker.auto_patch import (
    AutoPatchConfig,
    AutoPatchRuntimeSettings,
    FileReplacement,
    PatchRun,
    active_campaign_blocking_cluster_sql,
    active_campaign_eligible_cluster_exists_sql,
    active_patch_run_suppresses_queue_sql,
    apply_file_replacements,
    assert_read_only_dependency_tree,
    build_file_replacement_prompt,
    build_patch_prompt,
    candidate_expectation,
    changed_files,
    codex_feedback_decision,
    codex_exec_args,
    create_verification_report_file,
    enforce_parser_version_bump,
    ensure_parser_version_bump,
    eval_report_path,
    expectation_target,
    git_apply_args,
    git_apply_check_args,
    git_safe_directory_args,
    git_status_path,
    is_runtime_worktree_path,
    next_parser_version,
    normalize_patch_diff,
    parse_file_replacements,
    is_requeueable_interrupted_run,
    retryable_patch_synthesis_error,
    read_verification_report_file,
    reap_child_uid_processes,
    resolve_verification_executable,
    risk_level_for_parser_gap,
    run_command,
    run_verification,
    shadow_report,
    should_queue_local_merge,
    slug,
    synthesize_patch,
    worktree_paths_for_branch_from_porcelain,
)
from climbing_ingest_worker.codex_environment import CodexChildProcessConfig, codex_popen_kwargs


def make_patch_run(
    parser_version_before: str = "worker-heuristic-v1",
    *,
    risk_level: str = "low",
    approved_for_auto_merge: bool = False,
) -> PatchRun:
    return PatchRun(
        id="11111111-1111-1111-1111-111111111111",
        cluster_id="22222222-2222-2222-2222-222222222222",
        base_branch="main",
        branch_name="auto/parser-gap/22222222/route-parser",
        risk_level=risk_level,
        parser_version_before=parser_version_before,
        approved_for_auto_merge=approved_for_auto_merge,
        status="queued",
        commit_sha=None,
        pr_url=None,
        generated_test_paths=[],
        component="route_parser",
        gap_key="finding:route_parser:missing:sport_route",
        summary="missed route row",
    )


def write_parser_version(root: Path, version: str) -> None:
    path = root / "workers" / "ingestion" / "src" / "climbing_ingest_worker" / "parser_version.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'DETERMINISTIC_PARSER_VERSION = "{version}"\n', encoding="utf-8")


class AutoPatchFixtureTest(unittest.TestCase):
    def test_scores_route_parser_gaps_as_low_risk(self) -> None:
        self.assertEqual(
            risk_level_for_parser_gap(
                "route_parser",
                "finding:route_parser:missing_candidate:sport_route:missed table row",
                "missing_candidate / sport_route: route table line missed",
                "medium",
            ),
            "low",
        )

    def test_scores_route_table_candidate_detection_as_low_risk(self) -> None:
        self.assertEqual(
            risk_level_for_parser_gap(
                "route_parser",
                "finding:route_parser:route_table_candidate_detection",
                "Route table rows with labels, names, grades, or project status should produce candidate rows.",
                "high",
            ),
            "low",
        )

    def test_scores_safety_sensitive_gaps_as_high_risk(self) -> None:
        self.assertEqual(
            risk_level_for_parser_gap(
                "route_parser",
                "finding:route_parser:missing_candidate:access_note:restricted access missed",
                "restricted access missed",
                "medium",
            ),
            "high",
        )

    def test_slug_keeps_branch_component_names_stable(self) -> None:
        self.assertEqual(slug("Route Parser / Tables"), "route-parser-tables")

    def test_git_safe_directory_args_targets_repo_root(self) -> None:
        self.assertEqual(
            git_safe_directory_args(Path("/app")),
            ["git", "config", "--global", "--add", "safe.directory", "/app"],
        )

    def test_run_command_reports_timeouts(self) -> None:
        result = run_command(
            ["sh", "-c", "sleep 2"],
            cwd=Path("/"),
            timeout_seconds=1,
        )

        self.assertFalse(result["ok"])
        self.assertEqual(result["exitCode"], -9)
        self.assertIn("timed out", str(result["stderr"]))

    def test_git_apply_args_use_recount_for_model_generated_diffs(self) -> None:
        patch = Path("/tmp/generated.diff")
        self.assertEqual(git_apply_check_args(patch), ["git", "apply", "--recount", "--check", "/tmp/generated.diff"])
        self.assertEqual(git_apply_args(patch), ["git", "apply", "--recount", "--whitespace=fix", "/tmp/generated.diff"])

    def test_git_status_path_returns_renamed_destination(self) -> None:
        self.assertEqual(
            git_status_path("R  old/path.py -> workers/ingestion/tests/test_candidates.py"),
            "workers/ingestion/tests/test_candidates.py",
        )

    def test_git_status_path_handles_compact_modified_line(self) -> None:
        self.assertEqual(
            git_status_path("M workers/ingestion/src/climbing_ingest_worker/candidates.py"),
            "workers/ingestion/src/climbing_ingest_worker/candidates.py",
        )

    def test_runtime_worktree_paths_ignore_node_modules_symlink(self) -> None:
        self.assertTrue(is_runtime_worktree_path("node_modules"))
        self.assertTrue(is_runtime_worktree_path("node_modules/.bin/tsx"))
        self.assertFalse(is_runtime_worktree_path("workers/ingestion/evals/generated/example.json"))

    def test_active_campaign_priority_sql_targets_current_blocked_feedback(self) -> None:
        sql = active_campaign_blocking_cluster_sql("c")

        self.assertIn("e.cluster_id = c.id", sql)
        self.assertIn("e.source_kind = 'deterministic_feedback'", sql)
        self.assertIn("rr.provider = 'codex-candidate-feedback'", sql)
        self.assertIn("m.status = 'awaiting_parser_patch'", sql)
        self.assertIn("tc.current_iteration_id = m.iteration_id", sql)
        self.assertIn("tc.status = 'running'", sql)
        self.assertIn("tc.auto_run_enabled IS TRUE", sql)

    def test_active_campaign_eligible_cluster_sql_ignores_already_active_work(self) -> None:
        sql = active_campaign_eligible_cluster_exists_sql("eligible_cluster")

        self.assertIn("eligible_cluster.status = 'eligible'", sql)
        self.assertIn("er.cluster_id = eligible_cluster.id", sql)
        self.assertIn("er.status = ANY(%s)", sql)
        self.assertIn("er.status <> 'verified'", sql)
        self.assertIn("freshness_evidence.cluster_id = eligible_cluster.id", sql)
        self.assertIn("e.cluster_id = eligible_cluster.id", sql)

    def test_verified_patch_runs_only_suppress_current_evidence(self) -> None:
        sql = active_patch_run_suppresses_queue_sql("c", "r")

        self.assertIn("r.status = ANY(%s)", sql)
        self.assertIn("r.status <> 'verified'", sql)
        self.assertIn("parser_gap_evidence freshness_evidence", sql)
        self.assertIn("freshness_evidence.cluster_id = c.id", sql)
        self.assertIn("COALESCE(r.completed_at, r.updated_at, r.created_at)", sql)

    def test_changed_files_expands_generated_fixture_files(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            subprocess.run(["git", "init"], cwd=root, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            fixture = root / "workers" / "ingestion" / "evals" / "generated" / "fixture.json"
            fixture.parent.mkdir(parents=True, exist_ok=True)
            fixture.write_text("{}\n", encoding="utf-8")

            self.assertEqual(
                changed_files(root),
                ["workers/ingestion/evals/generated/fixture.json"],
            )

    def test_requeues_interrupted_patch_run_statuses(self) -> None:
        self.assertTrue(
            is_requeueable_interrupted_run(
                status="verifying",
                commit_sha=None,
                pr_url=None,
                rollback_requested_at=None,
            )
        )
        self.assertTrue(
            is_requeueable_interrupted_run(
                status="patched",
                commit_sha=None,
                pr_url=None,
                rollback_requested_at=None,
            )
        )

    def test_claimed_requeue_does_not_capture_rollout_work(self) -> None:
        self.assertTrue(
            is_requeueable_interrupted_run(
                status="claimed",
                commit_sha=None,
                pr_url=None,
                rollback_requested_at=None,
            )
        )
        self.assertFalse(
            is_requeueable_interrupted_run(
                status="claimed",
                commit_sha="abc123",
                pr_url=None,
                rollback_requested_at=None,
            )
        )
        self.assertFalse(
            is_requeueable_interrupted_run(
                status="claimed",
                commit_sha=None,
                pr_url="https://example.invalid/pr/1",
                rollback_requested_at=None,
            )
        )

    def test_worktree_paths_for_branch_from_porcelain_filters_target_branch(self) -> None:
        output = """
worktree /repo
HEAD abc
branch refs/heads/main

worktree /tmp/climbing-auto-patch/run-1
HEAD def
branch refs/heads/auto/parser-gap/c71a1cd5/route-parser
prunable gitdir file points to non-existent location

worktree /tmp/climbing-auto-patch/run-2
HEAD ghi
branch refs/heads/auto/parser-gap/other/route-parser
"""

        self.assertEqual(
            worktree_paths_for_branch_from_porcelain(output, "auto/parser-gap/c71a1cd5/route-parser"),
            ["/tmp/climbing-auto-patch/run-1"],
        )

    def test_normalize_patch_diff_extracts_diff_from_markdown_response(self) -> None:
        response = """Here is the patch:

```diff
diff --git a/workers/ingestion/tests/test_candidates.py b/workers/ingestion/tests/test_candidates.py
--- a/workers/ingestion/tests/test_candidates.py
+++ b/workers/ingestion/tests/test_candidates.py
@@ -1 +1 @@
-old
+new
```
"""

        self.assertTrue(normalize_patch_diff(response).startswith("diff --git "))
        self.assertNotIn("```", normalize_patch_diff(response))

    def test_normalize_patch_diff_preserves_trailing_newline_for_git_apply(self) -> None:
        response = """diff --git a/workers/ingestion/tests/test_candidates.py b/workers/ingestion/tests/test_candidates.py
--- a/workers/ingestion/tests/test_candidates.py
+++ b/workers/ingestion/tests/test_candidates.py
@@ -1 +1 @@
-old
+new"""

        self.assertTrue(normalize_patch_diff(response).endswith("\n"))

    def test_only_patch_format_errors_are_retryable(self) -> None:
        self.assertTrue(retryable_patch_synthesis_error("Patch synthesis did not return a unified git diff."))
        self.assertFalse(retryable_patch_synthesis_error("Auto-patch synthesis requires Codex-local execution."))

    def test_parse_file_replacements_extracts_fenced_json(self) -> None:
        replacements = parse_file_replacements(
            """```json
{"files":[{"path":"workers/ingestion/tests/test_candidates.py","content":"print('ok')\\n"}]}
```"""
        )

        self.assertEqual(
            replacements,
            [FileReplacement(path="workers/ingestion/tests/test_candidates.py", content="print('ok')\n")],
        )

    def test_apply_file_replacements_rejects_disallowed_paths(self) -> None:
        with TemporaryDirectory() as temp_dir:
            with self.assertRaisesRegex(RuntimeError, "disallowed path"):
                apply_file_replacements(
                    Path(temp_dir),
                    [FileReplacement(path="package.json", content="{}")],
                )

    def test_apply_file_replacements_writes_allowed_file(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            apply_file_replacements(
                root,
                [
                    FileReplacement(
                        path="workers/ingestion/tests/test_candidates.py",
                        content="print('ok')\n",
                    )
                ],
            )

            self.assertEqual((root / "workers/ingestion/tests/test_candidates.py").read_text(encoding="utf-8"), "print('ok')\n")

    def test_file_replacement_prompt_uses_full_file_context_and_preservation_guardrails(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            candidates_path = root / "workers" / "ingestion" / "src" / "climbing_ingest_worker" / "candidates.py"
            tests_path = root / "workers" / "ingestion" / "tests" / "test_candidates.py"
            parser_version_path = root / "workers" / "ingestion" / "src" / "climbing_ingest_worker" / "parser_version.py"
            candidates_path.parent.mkdir(parents=True, exist_ok=True)
            tests_path.parent.mkdir(parents=True, exist_ok=True)
            parser_version_path.parent.mkdir(parents=True, exist_ok=True)
            candidates_path.write_text("def existing_parser_behavior():\n    return 'preserve me'\n", encoding="utf-8")
            tests_path.write_text("def test_existing_parser_behavior():\n    assert True\n", encoding="utf-8")
            parser_version_path.write_text('DETERMINISTIC_PARSER_VERSION = "worker-heuristic-v3"\n', encoding="utf-8")

            prompt = build_file_replacement_prompt(
                make_patch_run(),
                [],
                root,
                {"ok": False},
                prior_patch_failure="corrupt patch",
            )

        self.assertIn("preserve all unrelated functions, tests, and behavior exactly", prompt)
        self.assertIn("def existing_parser_behavior", prompt)
        self.assertIn("def test_existing_parser_behavior", prompt)

    def test_local_merge_allows_any_approved_risk_level(self) -> None:
        settings = AutoPatchRuntimeSettings(
            enabled=True,
            auto_merge_enabled=True,
            local_merge_enabled=True,
            auto_approve_low_risk=True,
        )

        self.assertTrue(should_queue_local_merge(settings, make_patch_run(approved_for_auto_merge=True)))
        self.assertTrue(should_queue_local_merge(settings, make_patch_run(risk_level="medium", approved_for_auto_merge=True)))
        self.assertTrue(should_queue_local_merge(settings, make_patch_run(risk_level="high", approved_for_auto_merge=True)))
        self.assertFalse(should_queue_local_merge(settings, make_patch_run(approved_for_auto_merge=False)))
        self.assertFalse(
            should_queue_local_merge(
                AutoPatchRuntimeSettings(enabled=True, auto_merge_enabled=True, local_merge_enabled=False),
                make_patch_run(approved_for_auto_merge=True),
            )
        )

    def test_builds_candidate_expectation_from_payload(self) -> None:
        expectation = candidate_expectation(
            {
                "entityType": "sport_route",
                "name": {"value": "Midnight Arete"},
                "grade": {"value": "6b+"},
            },
            None,
            "1 Midnight Arete 6b+",
        )

        self.assertEqual(
            expectation,
            {
                "entityType": "sport_route",
                "displayName": "Midnight Arete",
                "grade": "6b+",
            },
        )

    def test_builds_candidate_expectation_from_quoted_evidence_row(self) -> None:
        expectation = candidate_expectation(
            {},
            "sport_route",
            "The rendered table lists named entries including \"Cardeal da Tapada — 6b Cs\".",
        )

        self.assertEqual(
            expectation,
            {
                "entityType": "sport_route",
                "displayName": "Cardeal da Tapada",
                "grade": "6b",
            },
        )

    def test_builds_candidate_expectation_from_ordinal_grade_row(self) -> None:
        expectation = candidate_expectation(
            {},
            "sport_route",
            'Rendered table rows include: "1 Tinta Roaz 5º 3"; "3 Escova Mágica 6a+ 4".',
        )

        self.assertEqual(
            expectation,
            {
                "entityType": "sport_route",
                "displayName": "Tinta Roaz",
                "grade": "5",
            },
        )

    def test_builds_candidate_expectation_from_unknown_route_name(self) -> None:
        expectation = candidate_expectation(
            {},
            "sport_route",
            'Rendered table row 2 reads "2 ? 5º 3".',
        )

        self.assertEqual(
            expectation,
            {
                "entityType": "sport_route",
                "displayName": "Unnamed route 2",
                "grade": "5",
            },
        )

    def test_builds_candidate_expectation_from_cs_boulder_row(self) -> None:
        expectation = candidate_expectation(
            {},
            "boulder_problem",
            "The table contains the named row “22 Canzana CS V+ ** CS na fenda horizontal.”",
        )

        self.assertEqual(
            expectation,
            {
                "entityType": "boulder_problem",
                "displayName": "Canzana",
                "grade": "V+",
            },
        )

    def test_builds_candidate_expectation_from_codex_feedback_with_safety_warning(self) -> None:
        expectation = candidate_expectation(
            {},
            None,
            "Codex proposal 123 (proposed/needs_more_context) for boulder_problem Fight Simulater: "
            "Citation matches source label 4, name Fight Simulater, and grade 6c, but the cited source text includes EXPO!.",
        )

        self.assertEqual(
            expectation,
            {
                "entityType": "boulder_problem",
                "displayName": "Fight Simulater",
                "grade": "6c",
                "normalizedPayloadContains": {"safetyWarnings": ["EXPO"]},
            },
        )

    def test_detects_codex_feedback_decision(self) -> None:
        self.assertEqual(
            codex_feedback_decision(
                "Codex proposal 123 (proposed/rejected) for boulder_problem Unnamed boulder V: "
                "candidate invents a placeholder name."
            ),
            "rejected",
        )

    def test_rejected_codex_feedback_targets_must_not_include(self) -> None:
        self.assertEqual(
            expectation_target(
                {
                    "human_status": "useful",
                    "problem": "Codex rejected false-positive parser output for boulder_problem Unnamed boulder V.",
                    "evidence_text": (
                        "Codex proposal 123 (proposed/rejected) for boulder_problem Unnamed boulder V: "
                        "candidate invents a placeholder name."
                    ),
                }
            ),
            "mustNotInclude",
        )

    def test_needs_context_codex_feedback_targets_must_include(self) -> None:
        self.assertEqual(
            expectation_target(
                {
                    "human_status": "useful",
                    "problem": "Codex could not verify parser output for boulder_problem Fight Simulater.",
                    "evidence_text": (
                        "Codex proposal 123 (proposed/needs_more_context) for boulder_problem Fight Simulater: "
                        "Citation matches source label 4, name Fight Simulater, and grade 6c, but EXPO is missing."
                    ),
                }
            ),
            "mustInclude",
        )

    def test_returns_none_without_entity_type(self) -> None:
        self.assertIsNone(candidate_expectation({}, None, "route text"))

    def test_requires_parser_version_bump_when_parser_changes(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            write_parser_version(root, "worker-heuristic-v1")

            with self.assertRaisesRegex(RuntimeError, "without bumping"):
                enforce_parser_version_bump(
                    make_patch_run("worker-heuristic-v1"),
                    root,
                    ["workers/ingestion/src/climbing_ingest_worker/candidates.py"],
                )

    def test_accepts_parser_version_bump_when_parser_changes(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            write_parser_version(root, "worker-heuristic-v2")

            self.assertEqual(
                enforce_parser_version_bump(
                    make_patch_run("worker-heuristic-v1"),
                    root,
                    ["workers/ingestion/src/climbing_ingest_worker/candidates.py"],
                ),
                "worker-heuristic-v2",
            )

    def test_next_parser_version_increments_v_suffix(self) -> None:
        self.assertEqual(next_parser_version("worker-heuristic-v7"), "worker-heuristic-v8")
        self.assertEqual(next_parser_version("worker-heuristic"), "worker-heuristic-v2")

    def test_ensure_parser_version_bump_updates_parser_version_when_parser_changes(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            write_parser_version(root, "worker-heuristic-v7")

            self.assertEqual(
                ensure_parser_version_bump(
                    make_patch_run("worker-heuristic-v7"),
                    root,
                    ["workers/ingestion/src/climbing_ingest_worker/candidates.py"],
                ),
                "worker-heuristic-v8",
            )
            parser_version_path = root / "workers" / "ingestion" / "src" / "climbing_ingest_worker" / "parser_version.py"
            self.assertEqual(
                parser_version_path.read_text(encoding="utf-8"),
                'DETERMINISTIC_PARSER_VERSION = "worker-heuristic-v8"\n',
            )

    def test_eval_report_path_stays_outside_git_worktree(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            work_dir = root / "auto-patch-work"
            worktree = work_dir / "run-1"
            config = AutoPatchConfig(
                database_url="postgres://user:pass@localhost:5432/test",
                repo_root=root,
                work_dir=work_dir,
                run_once=True,
                python_executable="python",
                codex_command=["codex"],
                codex_timeout_seconds=60,
            )

            self.assertEqual(eval_report_path(config, worktree), work_dir / "run-1-eval-report.json")

    def test_verification_report_handoff_accepts_only_the_precreated_regular_file(self) -> None:
        with TemporaryDirectory() as temp_dir:
            parent = Path(temp_dir)
            child = CodexChildProcessConfig(os.geteuid(), os.getegid(), {})
            report = create_verification_report_file(parent, child)
            report.write_text('{"ok": true}\n', encoding="utf-8")

            self.assertEqual(read_verification_report_file(report, child), b'{"ok": true}\n')

            controller_secret = parent / "controller-secret.txt"
            controller_secret.write_text("controller secret\n", encoding="utf-8")
            report.unlink()
            report.symlink_to(controller_secret)
            with self.assertRaises(OSError):
                read_verification_report_file(report, child)

    def test_verification_executable_is_absolute_even_for_relative_path_entries(self) -> None:
        child = CodexChildProcessConfig(12002, 12003, {})
        with patch(
            "climbing_ingest_worker.auto_patch.shutil.which",
            return_value="relative-tool",
        ), patch(
            "climbing_ingest_worker.auto_patch.assert_read_only_dependency_tree",
        ) as validate:
            executable = resolve_verification_executable("tool", {"PATH": ".:/usr/bin"}, child)

        self.assertTrue(Path(executable).is_absolute())
        validate.assert_called_once_with(Path(executable), child)

    def test_verification_uses_secret_free_child_and_disposable_build_tree(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            subprocess.run(
                ["git", "init"],
                cwd=root,
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            source = root / "workers" / "ingestion" / "tests" / "test_candidates.py"
            source.parent.mkdir(parents=True)
            source.write_text("controller-owned model output\n", encoding="utf-8")
            fixture = root / "workers" / "ingestion" / "evals" / "generated" / "fixture.json"
            fixture.parent.mkdir(parents=True)
            fixture.write_text("{}\n", encoding="utf-8")
            dependency = root / "node_modules" / "example" / "index.js"
            dependency.parent.mkdir(parents=True)
            dependency.write_text("module.exports = {};\n", encoding="utf-8")
            subprocess.run(
                ["git", "add", str(source.relative_to(root))],
                cwd=root,
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            config = AutoPatchConfig(
                database_url="postgres://controller-secret",
                repo_root=root,
                work_dir=root / "artifacts",
                run_once=True,
                python_executable="python",
                codex_command=["codex"],
                codex_timeout_seconds=60,
            )
            child = CodexChildProcessConfig(
                uid=os.geteuid(),
                gid=os.getegid(),
                environment={
                    "PATH": "/usr/bin:/bin",
                    "HOME": "/root",
                    "CODEX_HOME": "/root/.codex",
                    "LANG": "C.UTF-8",
                    "HTTPS_PROXY": "http://controller:secret@proxy.invalid:8080",
                },
            )
            invocations: list[str] = []

            def fake_run(args: list[str], **kwargs: object) -> dict[str, object]:
                name = args[2] if args[:2] == ["npm", "run"] else args[1] if args[:1] == ["npm"] else args[-1]
                invocations.append(name)
                isolated_worktree = Path(str(kwargs["cwd"]))
                command_root = isolated_worktree.parent
                read_only_workspace = (
                    "unittest" in args or "climbing_ingest_worker.eval_parser" in args
                )
                self.assertNotEqual(isolated_worktree, root)
                self.assertTrue((isolated_worktree / "node_modules").is_symlink())
                self.assertEqual((isolated_worktree / "node_modules").resolve(), (root / "node_modules").resolve())
                self.assertEqual(
                    (isolated_worktree / source.relative_to(root)).read_text(encoding="utf-8"),
                    "controller-owned model output\n",
                )
                environment = kwargs["env"]
                self.assertIsInstance(environment, dict)
                assert isinstance(environment, dict)
                self.assertNotIn("DATABASE_URL", environment)
                self.assertNotIn("GH_TOKEN", environment)
                self.assertNotIn("CODEX_HOME", environment)
                self.assertNotIn("HTTPS_PROXY", environment)
                self.assertEqual(environment["HOME"], str(command_root / "runtime" / "home"))
                self.assertEqual(environment["TMPDIR"], str(command_root / "runtime" / "tmp"))
                self.assertEqual(environment["ROCKDEV_ISOLATED_VERIFICATION"], "1")
                self.assertFalse(kwargs["inherit_environment"])
                self.assertEqual(kwargs["user"], child.uid)
                self.assertEqual(kwargs["group"], child.gid)
                self.assertEqual(kwargs["extra_groups"], ())
                self.assertEqual(kwargs["umask"], 0o077)
                self.assertTrue(kwargs["kill_process_group_on_exit"])
                isolated_source = isolated_worktree / source.relative_to(root)
                if read_only_workspace:
                    self.assertEqual(stat.S_IMODE(isolated_source.stat().st_mode) & 0o222, 0)
                    self.assertEqual(
                        stat.S_IMODE(isolated_source.parent.stat().st_mode) & 0o022,
                        0,
                    )
                else:
                    isolated_source.write_text(
                        "untrusted verification edit\n",
                        encoding="utf-8",
                    )
                if "--output" in args:
                    output = Path(args[args.index("--output") + 1])
                    output.write_text('{"ok": true}\n', encoding="utf-8")
                return {"ok": True, "stdout": "", "stderr": "", "exitCode": 0}

            with patch(
                "climbing_ingest_worker.auto_patch.codex_child_process_config",
                return_value=child,
            ), patch(
                "climbing_ingest_worker.auto_patch.assert_read_only_dependency_tree",
                side_effect=lambda path, _child: path.resolve(),
            ), patch(
                "climbing_ingest_worker.auto_patch.run_command",
                side_effect=fake_run,
            ), patch(
                "climbing_ingest_worker.auto_patch.verification_exec_path",
                return_value=Path("/usr/bin/true"),
            ), patch(
                "climbing_ingest_worker.auto_patch.require_child_uid_reaped",
            ):
                report = run_verification(config, root, [fixture], full=True)

            self.assertTrue(report["ok"])
            self.assertEqual(len(invocations), 5)
            self.assertEqual(source.read_text(encoding="utf-8"), "controller-owned model output\n")
            self.assertEqual(
                eval_report_path(config, root).read_text(encoding="utf-8"),
                '{"ok": true}\n',
            )
            self.assertEqual(stat.S_IMODE(eval_report_path(config, root).stat().st_mode), 0o600)

    @unittest.skipUnless(os.geteuid() == 0, "requires privilege to launch a distinct UID/GID")
    def test_verification_child_cannot_read_controller_environment(self) -> None:
        with TemporaryDirectory(dir="/opt") as temp_dir:
            root = Path(temp_dir)
            root.chmod(0o755)
            subprocess.run(
                ["git", "init"],
                cwd=root,
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            marker = root / "tracked.txt"
            marker.write_text("tracked\n", encoding="utf-8")
            fixture = root / "fixture.json"
            fixture.write_text("{}\n", encoding="utf-8")
            verifier = root / "verification_exec.py"
            shutil.copy2(
                Path(__file__).parents[1] / "src" / "climbing_ingest_worker" / "verification_exec.py",
                verifier,
            )
            subprocess.run(
                ["git", "add", "tracked.txt", "fixture.json"],
                cwd=root,
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            config = AutoPatchConfig(
                database_url="postgres://controller-secret",
                repo_root=root,
                work_dir=root / "artifacts",
                run_once=True,
                python_executable="python",
                codex_command=["codex"],
                codex_timeout_seconds=60,
            )
            command = """
test "$(id -u)" = 12002
test "$(id -g)" = 12003
if [ "${DATABASE_URL+x}" = x ]; then exit 21; fi
if [ "${GH_TOKEN+x}" = x ]; then exit 23; fi
if [ "${POSTGRES_PASSWORD+x}" = x ]; then exit 24; fi
if [ "${TOPOMARE_API_ORIGIN+x}" = x ]; then exit 25; fi
if [ "${TAILSCALE_AUTHKEY+x}" = x ]; then exit 26; fi
if [ "${HTTPS_PROXY+x}" = x ]; then exit 27; fi
if cat "/proc/$PPID/environ" >/dev/null 2>&1; then exit 22; fi
if python -c 'import socket; socket.socket()' >/dev/null 2>&1; then exit 28; fi
if printf unsafe > tracked.txt 2>/dev/null; then exit 29; fi
if rm tracked.txt 2>/dev/null; then exit 30; fi
printf '{"ok": true}\n' > "$1"
"""
            with patch.dict(
                os.environ,
                {
                    "CODEX_CHILD_UID": "12002",
                    "CODEX_CHILD_GID": "12003",
                    "DATABASE_URL": "postgres://controller-secret",
                    "GH_TOKEN": "github-controller-secret",
                    "POSTGRES_PASSWORD": "database-controller-secret",
                    "TOPOMARE_API_ORIGIN": "https://controller.invalid",
                    "TAILSCALE_AUTHKEY": "tailscale-controller-secret",
                    "HTTPS_PROXY": "http://controller:secret@proxy.invalid:8080",
                    "PATH": "/usr/bin:/bin",
                },
                clear=True,
            ), patch(
                "climbing_ingest_worker.auto_patch.verification_commands",
                side_effect=lambda _config, _worktree, _fixtures, *, eval_output: [
                    (
                        "parser-eval",
                        ["/bin/sh", "-eu", "-c", command, "verification-child", str(eval_output)],
                        None,
                        30,
                    )
                ],
            ), patch(
                "climbing_ingest_worker.auto_patch.verification_exec_path",
                return_value=verifier,
            ):
                report = run_verification(config, root, [fixture], full=False)

            self.assertTrue(report["ok"], report)

    @unittest.skipUnless(os.geteuid() == 0, "requires root-owned dependency fixtures")
    def test_dependency_validator_rejects_child_owned_input(self) -> None:
        with TemporaryDirectory(dir="/opt") as temp_dir:
            root = Path(temp_dir)
            dependency = root / "dependency.js"
            dependency.write_text("module.exports = {};\n", encoding="utf-8")
            root.chmod(0o755)
            dependency.chmod(0o644)
            child = CodexChildProcessConfig(12002, 12003, {})

            self.assertEqual(assert_read_only_dependency_tree(root, child), root.resolve())
            write_attempt = subprocess.run(
                ["/bin/sh", "-c", 'printf unsafe >> "$1"', "verification-child", str(dependency)],
                check=False,
                capture_output=True,
                text=True,
                **codex_popen_kwargs(child),
            )
            self.assertNotEqual(write_attempt.returncode, 0)
            self.assertEqual(dependency.read_text(encoding="utf-8"), "module.exports = {};\n")
            os.chown(dependency, child.uid, child.gid)
            with self.assertRaisesRegex(RuntimeError, "owned by the child UID"):
                assert_read_only_dependency_tree(root, child)

    @unittest.skipUnless(os.geteuid() == 0, "requires privilege to launch a distinct UID/GID")
    def test_uid_reaper_kills_a_detached_child(self) -> None:
        child = CodexChildProcessConfig(12042, 12043, {})
        process = subprocess.Popen(
            ["/bin/sleep", "60"],
            start_new_session=True,
            **codex_popen_kwargs(child),
        )
        try:
            self.assertTrue(reap_child_uid_processes(child.uid))
            self.assertEqual(process.wait(timeout=5), -signal.SIGKILL)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)

    def test_codex_exec_args_use_workspace_write_noninteractive_mode(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = AutoPatchConfig(
                database_url="postgres://user:pass@localhost:5432/test",
                repo_root=root,
                work_dir=root / "work",
                run_once=True,
                python_executable="python",
                codex_command=["codex"],
                codex_timeout_seconds=60,
            )
            output = root / "codex-output.txt"
            credentials = root / "credentials"
            credentials.mkdir()

            args = codex_exec_args(
                config,
                AutoPatchRuntimeSettings(provider="codex_local", model="gpt-test"),
                root,
                output,
                denied_read_paths=(credentials,),
            )

        self.assertEqual(args[:4], ["codex", "--ask-for-approval", "never", "exec"])
        self.assertNotIn("--sandbox", args)
        self.assertIn("--ignore-user-config", args)
        self.assertIn("--strict-config", args)
        self.assertIn('default_permissions="rockdev-auto-patch"', args)
        self.assertTrue(
            any(
                value.startswith("permissions.rockdev-auto-patch=")
                and f'{json.dumps(str(credentials.resolve()))}="deny"' in value
                and "network={ enabled=false }" in value
                for value in args
            )
        )
        self.assertIn("--ask-for-approval", args)
        self.assertIn("never", args)
        self.assertIn("--ephemeral", args)
        self.assertIn("--skip-git-repo-check", args)
        self.assertIn("-m", args)
        self.assertIn("gpt-test", args)
        self.assertEqual(args[-1], "-")

    def test_synthesize_patch_invokes_codex_command(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            subprocess.run(
                ["git", "init"],
                cwd=root,
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            source_path = (
                root
                / "workers"
                / "ingestion"
                / "src"
                / "climbing_ingest_worker"
                / "candidates.py"
            )
            source_path.parent.mkdir(parents=True)
            source_path.write_text("controller-owned source\n", encoding="utf-8")
            git_marker = root / ".git" / "controller-marker"
            git_marker.write_text("controller-owned git metadata\n", encoding="utf-8")
            dependency_shim = root / "node_modules" / ".bin" / "npm"
            dependency_shim.parent.mkdir(parents=True)
            dependency_shim.write_text("controller-owned dependency\n", encoding="utf-8")
            (root / "controller-secret.txt").write_text("untracked controller secret\n", encoding="utf-8")
            (root / "controller-link").symlink_to(git_marker)
            controller_codex_home = root / "controller-codex-home"
            controller_codex_home.mkdir()
            controller_auth = controller_codex_home / "auth.json"
            controller_auth.write_text('{"token":"model-only"}\n', encoding="utf-8")
            controller_auth.chmod(0o600)
            subprocess.run(
                ["git", "add", str(source_path.relative_to(root)), "controller-link"],
                cwd=root,
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            config = AutoPatchConfig(
                database_url="postgres://user:pass@localhost:5432/test",
                repo_root=root,
                work_dir=root / "work",
                run_once=True,
                python_executable="python",
                codex_command=["codex"],
                codex_timeout_seconds=60,
            )
            child = CodexChildProcessConfig(
                uid=12002,
                gid=12003,
                environment={
                    "PATH": "/usr/bin:/bin",
                    "HOME": "/root",
                    "CODEX_HOME": str(controller_codex_home),
                },
            )
            staged_codex_home: Path | None = None

            def fake_run(args: list[str], **kwargs: object) -> dict[str, object]:
                nonlocal staged_codex_home
                isolated_worktree = Path(str(kwargs["cwd"]))
                self.assertNotEqual(isolated_worktree, root)
                self.assertEqual(args[0], "codex")
                self.assertEqual(Path(args[args.index("-C") + 1]), isolated_worktree)
                self.assertFalse((isolated_worktree / ".git").exists())
                self.assertFalse((isolated_worktree / "node_modules").exists())
                self.assertFalse((isolated_worktree / "controller-link").exists())
                self.assertFalse((isolated_worktree / "controller-secret.txt").exists())
                isolated_source = isolated_worktree / source_path.relative_to(root)
                isolated_source.write_text("untrusted direct edit\n", encoding="utf-8")
                (isolated_worktree / ".git").mkdir()
                output_index = args.index("--output-last-message") + 1
                output_path = Path(args[output_index])
                self.assertEqual(stat.S_IMODE(output_path.parent.stat().st_mode), 0o711)
                output_path.write_text(
                    """diff --git a/workers/ingestion/tests/test_candidates.py b/workers/ingestion/tests/test_candidates.py
--- a/workers/ingestion/tests/test_candidates.py
+++ b/workers/ingestion/tests/test_candidates.py
@@ -1 +1 @@
-old
+new
""",
                    encoding="utf-8",
                )
                environment = kwargs["env"]
                self.assertIsInstance(environment, dict)
                assert isinstance(environment, dict)
                staged_codex_home = Path(environment["CODEX_HOME"])
                self.assertNotEqual(staged_codex_home, controller_codex_home)
                self.assertEqual(staged_codex_home.parent, Path(environment["HOME"]))
                self.assertEqual(
                    (staged_codex_home / "auth.json").read_text(encoding="utf-8"),
                    '{"token":"model-only"}\n',
                )
                self.assertEqual(stat.S_IMODE((staged_codex_home / "auth.json").stat().st_mode), 0o600)
                self.assertFalse(kwargs["inherit_environment"])
                self.assertEqual(kwargs["user"], child.uid)
                self.assertEqual(kwargs["group"], child.gid)
                self.assertEqual(kwargs["extra_groups"], ())
                self.assertEqual(kwargs["umask"], 0o077)
                self.assertTrue(kwargs["kill_process_group_on_exit"])
                return {"ok": True, "stdout": "", "stderr": "", "exitCode": 0}

            with patch(
                "climbing_ingest_worker.auto_patch.codex_child_process_config",
                return_value=child,
            ), patch(
                "climbing_ingest_worker.auto_patch.prepare_codex_workspace",
            ), patch(
                "climbing_ingest_worker.auto_patch.os.fchown",
            ), patch(
                "climbing_ingest_worker.auto_patch.read_child_handoff_file",
                side_effect=lambda path, _child, **_kwargs: path.read_bytes(),
            ), patch(
                "climbing_ingest_worker.auto_patch.require_child_uid_reaped",
            ), patch("climbing_ingest_worker.auto_patch.run_command", side_effect=fake_run):
                diff = synthesize_patch(
                    config,
                    AutoPatchRuntimeSettings(provider="codex_local", model="gpt-test"),
                    make_patch_run(),
                    [],
                    root,
                    {"ok": False},
                )

            self.assertEqual(source_path.read_text(encoding="utf-8"), "controller-owned source\n")
            self.assertIsNotNone(staged_codex_home)
            assert staged_codex_home is not None
            self.assertFalse(staged_codex_home.exists())
            self.assertEqual(git_marker.read_text(encoding="utf-8"), "controller-owned git metadata\n")
            self.assertEqual(dependency_shim.read_text(encoding="utf-8"), "controller-owned dependency\n")
            artifact = config.work_dir / f"{make_patch_run().id}-codex-diff.txt"
            self.assertEqual(stat.S_IMODE(artifact.stat().st_mode), 0o600)

        self.assertTrue(diff.startswith("diff --git "))
        self.assertIn("+new", diff)

    def test_patch_prompt_includes_prior_apply_error_for_retry(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            prompt = build_patch_prompt(
                make_patch_run(),
                [],
                root,
                {"ok": False},
                prior_patch_failure="error: corrupt patch at line 23",
            )

        self.assertIn("Previous generated diff failed git apply validation", prompt)
        self.assertIn("error: corrupt patch at line 23", prompt)

    def test_shadow_report_keeps_baseline_and_patched_summaries(self) -> None:
        report = shadow_report(
            {"ok": False, "fixtureCount": 2, "totals": {"missed": 1}, "entityTypes": {"sport_route": 1}},
            {"ok": True, "fixtureCount": 2, "totals": {"missed": 0}, "entityTypes": {"sport_route": 2}},
            ["workers/ingestion/src/climbing_ingest_worker/candidates.py"],
        )

        self.assertEqual(report["mode"], "generated-fixture-shadow")
        self.assertEqual(report["baseline"]["ok"], False)
        self.assertEqual(report["patched"]["ok"], True)
        self.assertEqual(report["changedFiles"], ["workers/ingestion/src/climbing_ingest_worker/candidates.py"])


if __name__ == "__main__":
    unittest.main()
