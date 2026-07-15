from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from climbing_ingest_worker.auto_patch import (
    AutoPatchConfig,
    PatchRun,
    candidate_expectation,
    enforce_parser_version_bump,
    eval_report_path,
    risk_level_for_parser_gap,
    shadow_report,
    slug,
)


def make_patch_run(parser_version_before: str = "worker-heuristic-v1") -> PatchRun:
    return PatchRun(
        id="11111111-1111-1111-1111-111111111111",
        cluster_id="22222222-2222-2222-2222-222222222222",
        base_branch="main",
        branch_name="auto/parser-gap/22222222/route-parser",
        risk_level="low",
        parser_version_before=parser_version_before,
        approved_for_auto_merge=False,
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
                "sourceTextContains": "1 Midnight Arete 6b+",
            },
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
                openai_api_key=None,
                python_executable="python",
            )

            self.assertEqual(eval_report_path(config, worktree), work_dir / "run-1-eval-report.json")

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
