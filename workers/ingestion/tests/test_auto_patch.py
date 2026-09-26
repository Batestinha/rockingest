from __future__ import annotations

import json
import hashlib
import os
import shutil
import signal
import stat
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from climbing_ingest_worker.auto_patch import (
    AutoPatchConfig,
    AutoPatchRuntimeSettings,
    FileReplacement,
    PatchRun,
    active_campaign_blocking_cluster_sql,
    active_campaign_eligible_cluster_exists_sql,
    active_patch_run_suppresses_queue_sql,
    apply_file_replacements,
    apply_patch_diff,
    assert_read_only_dependency_tree,
    build_file_replacement_prompt,
    build_patch_prompt,
    candidate_expectation,
    capture_allowed_tracked_patch,
    cited_source_text_supported,
    cited_source_columns_supported,
    cited_table_row_identity_supported,
    changed_files,
    codex_feedback_decision,
    codex_exec_args,
    commit_verified_changes,
    create_verification_report_file,
    enforce_allowed_changes,
    enforce_parser_version_bump,
    ensure_parser_version_bump,
    eval_report_path,
    fixture_prompt_summary,
    expectation_target,
    git_apply_args,
    git_apply_check_args,
    git_safe_directory_args,
    git_status_path,
    git_status_paths,
    interrupted_run_resume_status,
    is_cleanup_safe_automation_branch,
    is_runtime_worktree_path,
    next_parser_version,
    normalize_patch_diff,
    parse_file_replacements,
    patch_verification_feedback,
    parser_regression_score,
    prior_agent_patch,
    pull_request_rollout_state,
    queue_deployment_request,
    is_requeueable_interrupted_run,
    retryable_patch_synthesis_error,
    read_verification_report_file,
    reap_child_uid_processes,
    requeue_deferred_claim,
    require_trusted_pull_request_url,
    retained_run_worktree_paths,
    resolve_worktree_base,
    resolve_verification_executable,
    restore_failed_patch_worktree,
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
    def test_human_pull_request_rollout_requires_exact_branch_and_merge_identity(self) -> None:
        branch = "auto/parser-gap/22222222/route-parser"
        base = "main"
        self.assertEqual(
            pull_request_rollout_state(
                json.dumps({
                    "state": "OPEN",
                    "mergeCommit": None,
                    "headRefName": branch,
                    "baseRefName": base,
                }),
                expected_branch=branch,
                expected_base_branch=base,
            ),
            ("open", None),
        )
        self.assertEqual(
            pull_request_rollout_state(
                json.dumps({
                    "state": "MERGED",
                    "mergeCommit": {"oid": "a" * 40},
                    "headRefName": branch,
                    "baseRefName": base,
                }),
                expected_branch=branch,
                expected_base_branch=base,
            ),
            ("merged", "a" * 40),
        )
        with self.assertRaisesRegex(RuntimeError, "branch identity"):
            pull_request_rollout_state(
                json.dumps({
                    "state": "MERGED",
                    "mergeCommit": {"oid": "a" * 40},
                    "headRefName": "attacker/branch",
                    "baseRefName": base,
                }),
                expected_branch=branch,
                expected_base_branch=base,
            )
        with self.assertRaisesRegex(RuntimeError, "exact merge commit"):
            pull_request_rollout_state(
                json.dumps({
                    "state": "MERGED",
                    "mergeCommit": {"oid": "a" * 12},
                    "headRefName": branch,
                    "baseRefName": base,
                }),
                expected_branch=branch,
                expected_base_branch=base,
            )

    @patch("climbing_ingest_worker.auto_patch.write_auto_patch_campaign_event")
    @patch("climbing_ingest_worker.auto_patch.connect")
    def test_deployment_request_is_exact_and_compare_and_set(self, mocked_connect, mocked_event) -> None:
        connection = MagicMock()
        mocked_connect.return_value.__enter__.return_value = connection
        updated = MagicMock()
        updated.fetchone.return_value = {"id": "11111111-1111-1111-1111-111111111111"}
        connection.execute.return_value = updated
        commit_sha = "a" * 40

        queued = queue_deployment_request(
            AutoPatchConfig("postgres://test", Path("/repo"), Path("/work"), True, "python", ["codex"], 60),
            run_id="11111111-1111-1111-1111-111111111111",
            cluster_id="22222222-2222-2222-2222-222222222222",
            branch_name="auto/parser-gap/22222222/route-parser",
            base_branch="main",
            commit_sha=commit_sha,
            pr_url="https://github.com/Batestinha/rockingest/pull/1",
            requested_by="test",
        )

        self.assertTrue(queued)
        statement, parameters = connection.execute.call_args.args
        self.assertIn("deployment_status = 'not_requested'", statement)
        self.assertIn("commit_sha = %s", statement)
        self.assertIn("RETURNING id", statement)
        self.assertEqual(parameters[0], commit_sha)
        self.assertEqual(json.loads(parameters[1])["sourceCommitSha"], commit_sha)
        self.assertEqual(parameters[2:], ["11111111-1111-1111-1111-111111111111", commit_sha])
        mocked_event.assert_called_once()

    @patch("climbing_ingest_worker.auto_patch.connect")
    def test_deployment_request_rejects_abbreviated_commit_before_database_access(self, mocked_connect) -> None:
        with self.assertRaisesRegex(RuntimeError, "exact merged commit"):
            queue_deployment_request(
                AutoPatchConfig("postgres://test", Path("/repo"), Path("/work"), True, "python", ["codex"], 60),
                run_id="11111111-1111-1111-1111-111111111111",
                cluster_id="22222222-2222-2222-2222-222222222222",
                branch_name="auto/parser-gap/22222222/route-parser",
                base_branch="main",
                commit_sha="abc123",
                pr_url=None,
                requested_by="test",
            )
        mocked_connect.assert_not_called()

    @patch("climbing_ingest_worker.local_promotion.git")
    def test_worktree_main_uses_the_canonical_local_reference(self, mocked_git) -> None:
        mocked_git.return_value = "a" * 40
        self.assertEqual(resolve_worktree_base(Path("/repo"), "main"), ("refs/heads/main", "a" * 40))
        mocked_git.assert_called_once_with(Path("/repo"), "rev-parse", "--verify", "refs/heads/main^{commit}")

    @patch("climbing_ingest_worker.local_promotion.git")
    def test_worktree_base_has_no_fetch_or_head_fallback(self, mocked_git) -> None:
        mocked_git.side_effect = subprocess.CalledProcessError(128, ["git"])
        with self.assertRaises(subprocess.CalledProcessError):
            resolve_worktree_base(Path("/repo"), "b" * 40)
        mocked_git.assert_called_once()
        self.assertNotIn("HEAD", repr(mocked_git.call_args_list))

    @patch("climbing_ingest_worker.local_promotion.git")
    def test_worktree_commit_base_must_resolve_to_requested_identity(self, mocked_git) -> None:
        mocked_git.return_value = "c" * 40
        with self.assertRaisesRegex(ValueError, "resolve exactly"):
            resolve_worktree_base(Path("/repo"), "b" * 40)

    def test_remote_branch_cleanup_accepts_only_the_generated_namespace(self) -> None:
        self.assertTrue(is_cleanup_safe_automation_branch("auto/parser-gap/c71a1cd5/route-parser"))
        for branch in [
            "main",
            "auto/rollback/c71a1cd5/run",
            "auto/parser-gap/../main",
            "auto/parser-gap/c71a1cd5//route-parser",
            "auto/parser-gap/C71A1CD5/route-parser",
        ]:
            self.assertFalse(is_cleanup_safe_automation_branch(branch))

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

    def test_git_status_paths_preserves_renamed_source_and_destination(self) -> None:
        self.assertEqual(
            git_status_paths("R  forbidden/path.py -> workers/ingestion/tests/test_candidates.py"),
            ["forbidden/path.py", "workers/ingestion/tests/test_candidates.py"],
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

    def test_allowed_changes_must_remain_regular_files_inside_worktree(self) -> None:
        relative = "workers/ingestion/src/climbing_ingest_worker/candidates.py"
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            target = root / relative
            target.parent.mkdir(parents=True)
            target.write_text("candidate = True\n", encoding="utf-8")

            enforce_allowed_changes(root, [relative])

            outside = root.parent / f"{root.name}-outside-secret"
            outside.write_text("secret\n", encoding="utf-8")
            self.addCleanup(outside.unlink, missing_ok=True)
            target.unlink()
            target.symlink_to(outside)
            with self.assertRaisesRegex(RuntimeError, "regular non-symlink"):
                enforce_allowed_changes(root, [relative])

            target.unlink()
            with self.assertRaisesRegex(RuntimeError, "regular non-symlink"):
                enforce_allowed_changes(root, [relative])

            target.write_text("candidate = True\n", encoding="utf-8")
            os.link(target, root / "unexpected-hardlink.py")
            with self.assertRaisesRegex(RuntimeError, "regular non-symlink"):
                enforce_allowed_changes(root, [relative])

            with self.assertRaisesRegex(RuntimeError, "disallowed path"):
                enforce_allowed_changes(root, ["ops/production/compose.yaml"])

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

    def test_interrupted_rollout_resumes_its_exact_prior_operation(self) -> None:
        commit_sha = "a" * 40
        self.assertEqual(
            interrupted_run_resume_status(
                status="claimed",
                commit_sha=commit_sha,
                pr_url="https://github.com/Batestinha/rockingest/pull/1",
                rollback_requested_at=None,
            ),
            "auto_merge_queued",
        )
        self.assertEqual(
            interrupted_run_resume_status(
                status="claimed",
                commit_sha=commit_sha,
                pr_url="https://github.com/Batestinha/rockingest/pull/2",
                rollback_requested_at="2026-09-03T12:00:00Z",
            ),
            "rollback_queued",
        )
        self.assertIsNone(
            interrupted_run_resume_status(
                status="claimed",
                commit_sha="abbreviated",
                pr_url=None,
                rollback_requested_at="2026-09-03T12:00:00Z",
            )
        )

    @patch("climbing_ingest_worker.auto_patch.write_auto_patch_campaign_event")
    @patch("climbing_ingest_worker.auto_patch.connect")
    def test_heavy_job_deferral_restores_exact_claim_state(self, mocked_connect, mocked_event) -> None:
        connection = MagicMock()
        mocked_connect.return_value.__enter__.return_value = connection
        connection.execute.return_value.fetchone.return_value = {"id": make_patch_run().id}
        run = make_patch_run()

        self.assertTrue(
            requeue_deferred_claim(
                AutoPatchConfig("postgres://test", Path("/repo"), Path("/work"), True, "python", ["codex"], 60),
                run,
            )
        )

        statement, parameters = connection.execute.call_args.args
        self.assertIn("AND status = 'claimed'", statement)
        self.assertIn("RETURNING id", statement)
        self.assertEqual(parameters, ["queued", run.id])
        mocked_event.assert_called_once()

    def test_heavy_job_deferral_rejects_non_queue_state(self) -> None:
        run = make_patch_run()
        run = PatchRun(**{**run.__dict__, "status": "verifying"})

        with self.assertRaisesRegex(RuntimeError, "Cannot defer"):
            requeue_deferred_claim(
                AutoPatchConfig("postgres://test", Path("/repo"), Path("/work"), True, "python", ["codex"], 60),
                run,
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

    def test_retained_worktree_paths_are_exactly_run_owned(self) -> None:
        run_id = "11111111-1111-4111-8111-111111111111"
        self.assertEqual(
            retained_run_worktree_paths(Path("/work"), run_id),
            (Path("/work") / run_id, Path("/work") / f"{run_id}-auto-merge"),
        )
        with self.assertRaisesRegex(RuntimeError, "exact run UUID"):
            retained_run_worktree_paths(Path("/work"), "../another-release")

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
            target = root / "workers/ingestion/tests/test_candidates.py"
            target.parent.mkdir(parents=True)
            apply_file_replacements(
                root,
                [
                    FileReplacement(
                        path="workers/ingestion/tests/test_candidates.py",
                        content="print('ok')\n",
                    )
                ],
            )

            self.assertEqual(target.read_text(encoding="utf-8"), "print('ok')\n")

    def test_apply_file_replacements_does_not_follow_target_symlink(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            target = root / "workers/ingestion/tests/test_candidates.py"
            target.parent.mkdir(parents=True)
            outside = root / "outside.py"
            outside.write_text("preserve\n", encoding="utf-8")
            target.symlink_to(outside)

            with self.assertRaisesRegex(RuntimeError, "not a safe regular file"):
                apply_file_replacements(
                    root,
                    [FileReplacement(path="workers/ingestion/tests/test_candidates.py", content="replace\n")],
                )

            self.assertEqual(outside.read_text(encoding="utf-8"), "preserve\n")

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

    def test_local_merge_all_risk_levels_use_machine_eligibility(self) -> None:
        settings = AutoPatchRuntimeSettings(
            enabled=True,
            auto_merge_enabled=True,
            local_merge_enabled=True,
            auto_approve_low_risk=True,
        )

        self.assertTrue(should_queue_local_merge(settings, make_patch_run(approved_for_auto_merge=True)))
        self.assertTrue(should_queue_local_merge(settings, make_patch_run(risk_level="medium", approved_for_auto_merge=True)))
        self.assertTrue(should_queue_local_merge(settings, make_patch_run(risk_level="high", approved_for_auto_merge=True)))
        self.assertTrue(should_queue_local_merge(settings, make_patch_run(approved_for_auto_merge=False)))
        self.assertFalse(
            should_queue_local_merge(
                AutoPatchRuntimeSettings(enabled=True, auto_merge_enabled=True, local_merge_enabled=False),
                make_patch_run(approved_for_auto_merge=True),
            )
        )

    def test_rejects_prose_and_unbound_candidate_expectations(self) -> None:
        for text in ['SECTOR 2', '"1 Tinta Roaz 5º 3"', '"2 ? 5º 3"',
                     'The table contains "22 Canzana CS V+"',
                     'Codex proposal 123 for Fight Simulater grade 6c EXPO!']:
            self.assertIsNone(candidate_expectation({}, 'sport_route', text))
        self.assertIsNone(candidate_expectation({'entityType':'sport_route','name':{'value':'SECTOR'},
            'grade':{'value':'2'}},'sport_route','SECTOR 2'))

    def test_accepts_only_structured_source_bound_expected_facts(self) -> None:
        fact={'entityType':'sport_route','displayName':'São João ?','grade':'6a+',
              'sourcePageId':'page-1','sourceText':'1 São João ? 6a+', 'extractionVersion':'parser-42'}
        result=candidate_expectation({'expectedFact':fact},'sport_route',None)
        self.assertEqual(result,{'entityType':'sport_route','displayName':'São João ?',
            'grade':'6a+','sourceTextContains':'1 São João ? 6a+'})
        for field in ['sourcePageId','sourceText','extractionVersion']:
            self.assertIsNone(candidate_expectation({'expectedFact':{k:v for k,v in fact.items() if k!=field}},'sport_route',None))
        self.assertIsNone(candidate_expectation({'expectedFact':{**fact,'displayName':'SECTOR','grade':'2'}},'sport_route',None))

    def test_route_field_fixture_requires_exact_source_row_support(self) -> None:
        fact = {'entityType':'boulder_problem','displayName':'Trikini','grade':'6c+',
                'sourcePageId':'page-2','sourceText':'3 Trikini 6c+ EXPO! Sair pela direita. Ricardo Alves',
                'extractionVersion':'parser-42','description':'Sair pela direita.',
                'firstAscent':'Ricardo Alves','safetyWarnings':['EXPO']}
        expectation = candidate_expectation({'expectedFact':fact}, 'boulder_problem', None)
        self.assertEqual(expectation['rawPayloadTextContains'],
                         {'description':'Sair pela direita.','firstAscent':'Ricardo Alves'})
        self.assertEqual(expectation['normalizedPayloadContains'], {'safetyWarnings':['EXPO']})
        for change in ({'description':'Invented beta'}, {'firstAscent':'Invented climber'},
                       {'safetyWarnings':['HAZARD']}):
            self.assertIsNone(candidate_expectation({'expectedFact':{**fact,**change}}, 'boulder_problem', None))

    def test_route_sector_fixture_requires_a_separate_printed_heading(self) -> None:
        fact = {'entityType': 'boulder_problem', 'displayName': 'Sensual Visions',
                'sourcePageId': 'page-2', 'sourceText': '1 Sensual Visions 6a+',
                'extractionVersion': 'parser-42', 'sectorName': 'Bikini',
                'sourceContextText': 'SECTOR 1: BIKINI'}
        expectation = candidate_expectation({'expectedFact': fact}, 'boulder_problem', None)
        self.assertEqual(expectation['rawPayloadTextContains'], {'sectorName': 'Bikini'})
        self.assertIsNone(candidate_expectation({'expectedFact': {**fact, 'sectorName': 'Endomorfismo'}},
                                                'boulder_problem', None))
        self.assertIsNone(candidate_expectation({'expectedFact': {k: v for k, v in fact.items()
                                                                   if k != 'sourceContextText'}},
                                                'boulder_problem', None))

    def test_source_placeholder_fixture_preserves_uncertainty_provenance(self) -> None:
        fact = {'entityType':'boulder_problem','displayName':'?','grade':'6c',
                'sourcePageId':'page-2','sourceText':'10 ? 6c Placa alta com buracos. EXPO!',
                'extractionVersion':'parser-42','sourceNameState':'source_placeholder',
                'safetyWarnings':['EXPO']}
        expectation = candidate_expectation({'expectedFact': fact}, 'boulder_problem', None)
        self.assertEqual(expectation['normalizedPayloadContains'],
                         {'safetyWarnings':['EXPO'], 'sourceNameState':'source_placeholder'})
        self.assertIsNone(candidate_expectation({'expectedFact': {**fact, 'sourceNameState':'invented'}}, 'boulder_problem', None))

    def test_pdf_route_label_start_and_stars_are_source_bound(self) -> None:
        fact = {'entityType':'boulder_problem','displayName':'Sensual Visions','grade':'6a+',
                'sourcePageId':'page-2','sourceText':'1    Sensual Visions    CS    6a+    ∗∗    CS com duas mãos',
                'extractionVersion':'parser-42','sourceLabel':'1','sitStart':True,'classification':'∗∗'}
        result = candidate_expectation({'expectedFact':fact}, 'boulder_problem', None)
        self.assertEqual(result['rawPayloadFieldEquals'],
                         {'sourceLabel':'1','sitStart':True,'classification':'∗∗'})
        for change in ({'sourceLabel':'2'}, {'sitStart':False}, {'classification':'∗∗∗'}):
            self.assertIsNone(candidate_expectation({'expectedFact':{**fact,**change}}, 'boulder_problem', None))

    def test_visually_verified_blank_pdf_name_keeps_printed_row_number(self) -> None:
        fact = {'entityType':'boulder_problem','displayName':'?', 'sourceNameState':'source_placeholder',
                'sourceBlankNameVerified':True,'sourceLabel':'8','grade':'Proj.',
                'sourcePageId':'page-3','sourceText':'8                      Proj.   Arranque sobre o bloco',
                'extractionVersion':'parser-42'}
        result = candidate_expectation({'expectedFact':fact}, 'boulder_problem', None)
        self.assertEqual(result['rawPayloadFieldEquals'], {'sourceLabel':'8'})
        self.assertEqual(result['normalizedPayloadContains'], {'sourceNameState':'source_placeholder'})
        self.assertIsNone(candidate_expectation({'expectedFact':{**fact,'sourceBlankNameVerified':False}},
                                                'boulder_problem', None))

    def test_shared_pdf_row_number_needs_explicit_visual_verification(self) -> None:
        fact = {'entityType':'boulder_problem','displayName':'Portuguesóide','grade':'7c+',
                'sourcePageId':'page-3','sourceText':'Portuguesóide  CS  7c+  ∗∗∗∗∗',
                'extractionVersion':'parser-42','sourceLabel':'7','sourceSharedLabelVerified':True}
        self.assertEqual(candidate_expectation({'expectedFact':fact}, 'boulder_problem', None)['rawPayloadFieldEquals'],
                         {'sourceLabel':'7'})
        self.assertIsNone(candidate_expectation({'expectedFact':{**fact,'sourceSharedLabelVerified':False}},
                                                'boulder_problem', None))

    def test_false_route_claim_can_be_a_negative_source_bound_fixture(self) -> None:
        fact = {'entityType':'sport_route','displayName':'Restrições',
                'sourcePageId':'page-1','sourceText':'Restrições de escalada',
                'extractionVersion':'parser-42'}
        self.assertEqual(candidate_expectation({'expectedFact':fact}, 'sport_route', None, negative=True),
                         {'entityType':'sport_route','displayName':'Restrições',
                          'sourceTextContains':'Restrições de escalada'})

    def test_false_placeholder_from_diagram_label_needs_visual_negative_fact(self) -> None:
        fact = {'entityType':'boulder_problem','displayName':'?',
                'sourcePageId':'page-1','sourceText':'       7       6',
                'extractionVersion':'parser-42','sourceNonRouteAnnotationVerified':True}
        self.assertEqual(candidate_expectation({'expectedFact':fact}, 'boulder_problem', None, negative=True),
                         {'entityType':'boulder_problem','displayName':'?',
                          'sourceTextContains':'       7       6'})
        self.assertIsNone(candidate_expectation({'expectedFact':fact}, 'boulder_problem', None))
        self.assertIsNone(candidate_expectation({'expectedFact':{**fact,
            'sourceNonRouteAnnotationVerified':False}}, 'boulder_problem', None, negative=True))

    def test_web_source_fact_binds_to_exact_immutable_table_row(self) -> None:
        row = {'text_content':'Cova da Estreia ? 2 Traditional',
               'artifact':{'tables':[{'rows':[{'text':'3 | Cova da Estreia | ? | 2 | Traditional'}]}]}}
        self.assertTrue(cited_source_text_supported(row, '3 | Cova da Estreia | ? | 2 | Traditional'))
        self.assertFalse(cited_source_text_supported(row, '3 | Invented route | ? | 2 | Traditional'))

    def test_web_column_fact_must_equal_captured_headers_and_cells(self) -> None:
        row = {'artifact': {'tables': [{'headers': ['#', 'Route Name', 'Grade'],
                'rows': [{'text': '3 | Cova da Estreia | ?', 'cells': [
                    {'columnIndex': 0, 'text': '3'}, {'columnIndex': 1, 'text': 'Cova da Estreia'},
                    {'columnIndex': 2, 'text': '?'}]}]}]}}
        columns = [{'columnIndex': 0, 'header': '#', 'rawValue': '3'},
                   {'columnIndex': 1, 'header': 'Route Name', 'rawValue': 'Cova da Estreia'},
                   {'columnIndex': 2, 'header': 'Grade', 'rawValue': '?'}]
        fact = {'entityType': 'sport_route', 'displayName': 'Cova da Estreia',
                'sourcePageId': 'page-1', 'sourceText': '3 | Cova da Estreia | ?',
                'extractionVersion': 'parser-42', 'sourceColumns': columns}
        self.assertTrue(cited_source_columns_supported(row, fact))
        self.assertEqual(candidate_expectation({'expectedFact': fact}, 'sport_route', None)['rawPayloadSourceColumns'], columns)
        changed = {**fact, 'sourceColumns': [{**columns[0], 'rawValue': '4'}, *columns[1:]]}
        self.assertFalse(cited_source_columns_supported(row, changed))

    def test_identical_source_rows_require_the_cited_table_row_identity(self) -> None:
        text = '2 | Sector Maminhas | ? | ? | Traditional | Single'
        row = {'artifact': {'source': {'kind': 'web_snapshot'}, 'tables': [
            {'tableKey': 'routes', 'rows': [{'rowIndex': 2, 'text': text},
                                           {'rowIndex': 6, 'text': text}]}]}}
        fact = {'entityType': 'sport_route', 'displayName': '?', 'sourcePageId': 'page-1',
                'sourceText': text, 'extractionVersion': 'v30',
                'tableKey': 'routes', 'renderedTableRowIndex': 6}
        self.assertTrue(cited_table_row_identity_supported(row, fact))
        self.assertEqual(candidate_expectation({'expectedFact': fact}, 'sport_route', None)
                         ['normalizedPayloadContains'],
                         {'tableKey': 'routes', 'renderedTableRowIndex': 6})
        self.assertFalse(cited_table_row_identity_supported(row,
            {**fact, 'renderedTableRowIndex': 5}))
        self.assertIsNone(candidate_expectation({'expectedFact':
            {**fact, 'renderedTableRowIndex': -1}}, 'sport_route', None))

    def test_rejects_structured_expectation_not_supported_by_its_citation(self):
        fact={'entityType':'sport_route','displayName':'Invented','grade':'8a',
            'sourcePageId':'page-1','sourceText':'1 São João 6a','extractionVersion':'v1'}
        self.assertIsNone(candidate_expectation({'expectedFact':fact},'sport_route',None))
        self.assertEqual(expectation_target({'human_status':'useful','problem':'false-positive invented prose'}),'mustInclude')

    def test_detects_codex_feedback_decision(self) -> None:
        self.assertEqual(
            codex_feedback_decision(
                "Codex proposal 123 (proposed/rejected) for boulder_problem Unnamed boulder V: "
                "candidate invents a placeholder name."
            ),
            "rejected",
        )

    def test_structured_wrong_candidate_targets_must_not_include(self) -> None:
        self.assertEqual(
            expectation_target(
                {
                    "human_status": "useful",
                    "finding_type": "wrong_candidate",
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

    def test_ocr_layout_and_topo_changes_require_parser_version_bump(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            write_parser_version(root, "worker-heuristic-v1")
            for module in ("parsers", "rendered_tables", "ocr_regions", "topo_extraction", "map_extraction", "pdf_objects", "guidebook_observations"):
                with self.subTest(module=module), self.assertRaisesRegex(RuntimeError, "without bumping"):
                    enforce_parser_version_bump(make_patch_run("worker-heuristic-v1"), root,
                        [f"workers/ingestion/src/climbing_ingest_worker/{module}.py"])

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

    def test_stale_gap_still_bumps_current_base_version(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            write_parser_version(root, "worker-heuristic-v31")
            self.assertEqual(
                ensure_parser_version_bump(make_patch_run("worker-heuristic-v30"), root,
                                           ["workers/ingestion/src/climbing_ingest_worker/candidates.py"],
                                           base_version="worker-heuristic-v31"),
                "worker-heuristic-v32",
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

    def test_verification_report_handoff_sets_mode_before_transferring_ownership(self) -> None:
        with TemporaryDirectory() as temp_dir:
            events: list[str] = []
            child = CodexChildProcessConfig(12002, 12003, {})
            with patch(
                "climbing_ingest_worker.auto_patch.os.fchmod",
                side_effect=lambda *_args: events.append("chmod"),
            ), patch(
                "climbing_ingest_worker.auto_patch.os.fchown",
                side_effect=lambda *_args: events.append("chown"),
            ):
                report = create_verification_report_file(Path(temp_dir), child)

            self.assertEqual(events, ["chmod", "chown"])
            self.assertTrue(report.is_file())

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
                    "PATH": "/usr/local/bin:/usr/bin:/bin",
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
                "climbing_ingest_worker.auto_patch.resolve_verification_executable",
                side_effect=lambda command, _environment, _child: Path("/usr/bin") / command,
            ), patch(
                "climbing_ingest_worker.auto_patch.require_child_uid_reaped",
            ):
                report = run_verification(config, root, [fixture], full=True)

            self.assertTrue(report["ok"])
            self.assertEqual(len(invocations), 4)
            self.assertEqual(source.read_text(encoding="utf-8"), "controller-owned model output\n")
            self.assertEqual(
                eval_report_path(config, root).read_text(encoding="utf-8"),
                '{"ok": true}\n',
            )
            self.assertEqual(stat.S_IMODE(eval_report_path(config, root).stat().st_mode), 0o600)

    @unittest.skipUnless(os.geteuid() == 0, "requires privilege to launch a distinct UID/GID")
    def test_verification_child_cannot_read_controller_environment(self) -> None:
        with TemporaryDirectory(dir=os.environ.get("ROCKINGEST_TEST_PRIVATE_ROOT", "/opt")) as temp_dir:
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
            # The fixture is a read-only dependency for the unprivileged child.
            # Git inherits the controller's private umask; make only this
            # disposable fixture readable without granting the child writes.
            for directory, _, filenames in os.walk(root):
                Path(directory).chmod(0o755)
                for filename in filenames:
                    (Path(directory) / filename).chmod(0o644)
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
if [ "${PLATFORM_API_ORIGIN+x}" = x ]; then exit 25; fi
if [ "${ROCKDB_API_ORIGIN+x}" = x ]; then exit 26; fi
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
                    "PLATFORM_API_ORIGIN": "https://controller.invalid",
                    "ROCKDB_API_ORIGIN": "https://controller.invalid",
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
        with TemporaryDirectory(dir=os.environ.get("ROCKINGEST_TEST_PRIVATE_ROOT", "/opt")) as temp_dir:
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
                root,
                output,
                denied_read_paths=(credentials,),
            )

        self.assertEqual(args[:4], ["codex", "--ask-for-approval", "never", "exec"])
        self.assertNotIn("--sandbox", args)
        self.assertIn("--ignore-user-config", args)
        self.assertIn("--strict-config", args)
        self.assertIn('default_permissions="rockingest-auto-patch"', args)
        self.assertTrue(
            any(
                value.startswith("permissions.rockingest-auto-patch=")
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
        self.assertIn("gpt-5.6-sol", args)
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
                environment={"PATH": "/usr/bin:/bin"},
            )
            canonical_auth_dir = root / "canonical-subscription-auth"
            canonical_auth_dir.mkdir()
            canonical_auth_file = canonical_auth_dir / "auth.json"
            staged_codex_home: Path | None = None

            def fake_stage(
                _child: CodexChildProcessConfig,
                runtime_root: Path,
            ) -> dict[str, str]:
                codex_home = runtime_root / "home" / ".codex"
                codex_home.mkdir(parents=True)
                (codex_home / "auth.json").write_text(
                    '{"auth_mode":"chatgpt","tokens":{"account_id":"test"}}',
                    encoding="utf-8",
                )
                return {
                    **_child.environment,
                    "HOME": str(codex_home.parent),
                    "CODEX_HOME": str(codex_home),
                }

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
                self.assertNotEqual(output_path.parent, isolated_worktree.parent)
                self.assertEqual(stat.S_IMODE(isolated_worktree.parent.stat().st_mode), 0o770)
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
                self.assertEqual(staged_codex_home.parent, Path(environment["HOME"]))
                self.assertEqual(Path(environment["TMPDIR"]), isolated_worktree / "agent-scratch")
                self.assertTrue(Path(environment["TMPDIR"]).is_dir())
                self.assertEqual(
                    [path.name for path in staged_codex_home.iterdir()],
                    ["auth.json"],
                )
                self.assertNotIn("ROCKINGEST_MODEL_PROXY_TOKEN", environment)
                self.assertNotIn("OPENAI_API_KEY", environment)
                self.assertIn("--json", args)
                self.assertIn("gpt-5.6-sol", args)
                self.assertTrue(any(
                    str(staged_codex_home.resolve()) in value and '="deny"' in value
                    for value in args
                ))
                self.assertTrue(any(
                    str(canonical_auth_dir.resolve()) in value and '="deny"' in value
                    for value in args
                ))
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
                "climbing_ingest_worker.auto_patch.stage_codex_home",
                side_effect=fake_stage,
            ), patch(
                "climbing_ingest_worker.auto_patch.CANONICAL_CODEX_AUTH_FILE",
                canonical_auth_file,
            ), patch(
                "climbing_ingest_worker.auto_patch.prepare_codex_workspace",
            ), patch(
                "climbing_ingest_worker.auto_patch.os.fchown",
            ), patch(
                "climbing_ingest_worker.auto_patch.os.chown",
            ), patch(
                "climbing_ingest_worker.auto_patch.read_child_handoff_file",
                side_effect=lambda path, _child, **_kwargs: path.read_bytes(),
            ), patch(
                "climbing_ingest_worker.auto_patch.require_child_uid_reaped",
            ), patch(
                "climbing_ingest_worker.auto_patch.synchronize_refreshed_codex_auth",
            ), patch("climbing_ingest_worker.auto_patch.run_command", side_effect=fake_run):
                diff = synthesize_patch(
                    config,
                    AutoPatchRuntimeSettings(),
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

            self.assertIn("Previous patch attempt failed", prompt)
        self.assertIn("error: corrupt patch at line 23", prompt)

    def test_patch_prompt_exposes_pdf_rows_and_all_public_web_tables(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            pdf = root / "pdf.json"
            pdf.write_text(json.dumps({
                "id": "pdf", "schemaVersion": "adjudicated-route-fixture.v1",
                "page": {"pageNumber": 2, "text": "5 Atrofia Cerebral 6c+",
                         "artifact": {"nativeLayoutText": "5 Atrofia Cerebral 6c+ CS com 2 mãos na fenda.",
                                      "ocrRegionSet": {"regions": [{"role": "text"}, {"role": "table"}]}}},
                "expected": {"mustInclude": [{"displayName": "Atrofia Cerebral", "sourceTextContains": "5 Atrofia Cerebral 6c+ CS com 2 mãos na fenda."}]},
            }), encoding="utf-8")
            web_paths = []
            for number in range(8):
                path = root / f"web-{number}.json"
                row = f"{number} | Cova da Estreia | Route {number} | 6a"
                path.write_text(json.dumps({
                    "id": f"web-{number}", "schemaVersion": "captured-route-fixture.v1",
                    "page": {"pageNumber": number + 1, "text": "Sector description",
                             "artifact": {"tables": [{"headers": ["#", "Sector", "Name", "Grade"],
                                                       "rows": [{"text": row, "cells": [{"columnIndex": 2, "text": f"Route {number}"}]}]}]}},
                    "expected": {"mustInclude": [{"displayName": f"Route {number}", "sourceTextContains": row}]},
                }), encoding="utf-8")
                web_paths.append(path)
            held_out = root / "held-out.json"
            held_out.write_text(json.dumps({"partition": "held_out", "expected": {"mustInclude": [{"displayName": "private route"}]}}), encoding="utf-8")

            prompt = build_patch_prompt(make_patch_run(), [pdf, *web_paths, held_out], root, {"ok": False})
            pdf_summary = fixture_prompt_summary(pdf)

        self.assertIn("CS com 2 mãos na fenda", prompt)
        self.assertIn("matchedSourceTables", prompt)
        self.assertIn("Route 7", prompt)
        self.assertIn("'Proj.'", prompt)
        self.assertNotIn("private route", prompt)
        self.assertIn("nativeLayoutText", pdf_summary)

    def test_plain_unified_diff_gets_allowed_git_headers_only(self) -> None:
        allowed = "workers/ingestion/src/climbing_ingest_worker/parser_version.py"
        plain = f"--- a/{allowed}\n+++ b/{allowed}\n@@ -1 +1 @@\n-old\n+new\n"
        self.assertEqual(normalize_patch_diff(plain), f"diff --git a/{allowed} b/{allowed}\n" + plain)
        forbidden = plain.replace(allowed, "apps/api/src/server.ts")
        self.assertEqual(normalize_patch_diff(forbidden), forbidden)

    def test_verification_feedback_lists_all_public_failures_without_held_out_facts(self) -> None:
        report = {"commands": [{"name": "parser-eval", "ok": False, "exitCode": 1,
            "stdout": json.dumps({"totals": {"missedExpected": 3}, "fixtures": [
                {"id": "page-2", "ok": False, "missedExpected": [{"displayName": "First route"}]},
                {"id": "held-out", "partition": "held_out", "ok": False,
                 "missedExpected": [{"displayName": "private holdout route"}]},
                {"id": "page-5", "ok": False, "missedExpected": [{"displayName": "Last route"}]},
            ]})}]}
        feedback = patch_verification_feedback(report, "diff --git a/file b/file")
        self.assertIn("First route", feedback)
        self.assertIn("Last route", feedback)
        self.assertNotIn("private holdout route", feedback)

    def test_parser_regression_score_prefers_fewer_total_errors(self) -> None:
        first = {"totals": {"missedExpected": 3, "unexpectedCandidates": 0, "duplicateFingerprints": 3}}
        second = {"totals": {"missedExpected": 16, "unexpectedCandidates": 0, "duplicateFingerprints": 0}}
        self.assertLess(parser_regression_score(first), parser_regression_score(second))
        self.assertIsNone(parser_regression_score({"totals": {"missedExpected": 1}}))

    def test_best_parser_patch_survives_worktree_restore(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            relative = Path("workers/ingestion/src/climbing_ingest_worker/parser_version.py")
            target = root / relative
            target.parent.mkdir(parents=True)
            target.write_text('DETERMINISTIC_PARSER_VERSION = "worker-heuristic-v1"\n', encoding="utf-8")
            for command in (["git", "init", "-b", "main"],
                            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "add", str(relative)],
                            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "base"]):
                subprocess.run(command, cwd=root, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            improved = 'DETERMINISTIC_PARSER_VERSION = "worker-heuristic-v2"\n'
            target.write_text(improved, encoding="utf-8")
            best_patch = capture_allowed_tracked_patch(root)
            restore_failed_patch_worktree(root, set())
            self.assertIn("worker-heuristic-v1", target.read_text(encoding="utf-8"))
            apply_patch_diff(root, best_patch)
            self.assertEqual(target.read_text(encoding="utf-8"), improved)

    @patch("climbing_ingest_worker.auto_patch.connect")
    def test_prior_agent_patch_requires_verified_provenance_and_unchanged_parser_base(self, mocked_connect) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "repo"
            work_dir = Path(temp_dir) / "work"
            root.mkdir()
            work_dir.mkdir()
            relative = Path("workers/ingestion/src/climbing_ingest_worker/parser_version.py")
            target = root / relative
            target.parent.mkdir(parents=True)
            target.write_text('DETERMINISTIC_PARSER_VERSION = "worker-heuristic-v1"\n', encoding="utf-8")
            subprocess.run(["git", "init", "-b", "main"], cwd=root, check=True, stdout=subprocess.DEVNULL)
            def git(*args: str) -> str:
                return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args], cwd=root, text=True).strip()
            git("add", str(relative))
            git("commit", "-m", "base")
            old_base = git("rev-parse", "HEAD")
            target.write_text('DETERMINISTIC_PARSER_VERSION = "worker-heuristic-v2"\n', encoding="utf-8")
            artifact = subprocess.check_output(["git", "diff", "--binary", "HEAD", "--", str(relative)], cwd=root)
            git("restore", "--", str(relative))
            prior_id = "33333333-3333-3333-3333-333333333333"
            patch_file = work_dir / f"{prior_id}-codex-diff.txt"
            patch_file.write_bytes(artifact)
            patch_file.chmod(0o600)
            (root / "README.md").write_text("QA note\n", encoding="utf-8")
            git("add", "README.md")
            git("commit", "-m", "non parser change")
            current_base = git("rev-parse", "HEAD")
            mocked_connect.return_value.__enter__.return_value.execute.return_value.fetchall.return_value = [{
                "id": prior_id, "base_sha": old_base,
                "eval_report_json": {"ok": True, "totals": {"missedExpected": 0, "unexpectedCandidates": 0, "duplicateFingerprints": 0}},
                "verification_report_json": {"patched": {"commands": [
                    {"name": name, "ok": True} for name in ("parser-eval", "worker-tests", "typecheck")
                ]}},
            }]
            config = AutoPatchConfig("postgres://test", root, work_dir, True, "python", ["codex"], 60)
            result = prior_agent_patch(config, make_patch_run(), current_base)
            self.assertIsNotNone(result)
            self.assertEqual(result.run_id, prior_id)
            self.assertEqual(result.sha256, hashlib.sha256(artifact).hexdigest())
            apply_patch_diff(root, result.diff)
            self.assertIn("worker-heuristic-v2", target.read_text(encoding="utf-8"))
            git("add", str(relative))
            git("commit", "-m", "parser changed")
            self.assertIsNone(prior_agent_patch(config, make_patch_run(), git("rev-parse", "HEAD")))
            patch_file.chmod(0o644)
            self.assertIsNone(prior_agent_patch(config, make_patch_run(), current_base))

    def test_verified_commit_has_automation_identity_without_host_git_config(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            relative = Path("workers/ingestion/src/climbing_ingest_worker/parser_version.py")
            write_parser_version(root, "worker-heuristic-v1")
            subprocess.run(["git", "init", "-b", "main"], cwd=root, check=True, stdout=subprocess.DEVNULL)
            environment = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
            with patch.dict(os.environ, environment):
                subprocess.run(["git", "add", str(relative)], cwd=root, check=True)
                subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                                "commit", "-m", "base"], cwd=root, check=True, stdout=subprocess.DEVNULL)
                write_parser_version(root, "worker-heuristic-v2")
                config = AutoPatchConfig("postgres://test", root, root, True, "python", ["codex"], 60)
                commit = commit_verified_changes(config, make_patch_run(), root, [str(relative)])
                author = subprocess.check_output(["git", "show", "-s", "--format=%an <%ae>", commit],
                                                 cwd=root, text=True).strip()
            self.assertEqual(author, "Rockingest-Automation <rockingest-automation@invalid>")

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
