# Autonomous Self-Improvement Implementation Plan

## Goal

Add an autonomous, test-gated parser improvement loop that turns reviewed extraction failures into deterministic parser patches without allowing runtime self-modifying code.

The ingestion worker should never edit itself while processing documents. Autonomy belongs in a separate engineering loop:

1. Collect reviewed evidence.
2. Cluster repeated parser gaps.
3. Generate fixtures and tests.
4. Generate a narrowly scoped patch.
5. Run verification and eval gates.
6. Open a PR or auto-merge only low-risk passing changes.
7. Roll out behind a new parser version with rollback.

## Current Foundation

Already implemented:

- Runtime review of deterministic extraction.
- Human acceptance/rejection of LLM findings.
- Human status updates for deterministic parser feedback.
- Parser gap clustering from accepted/useful evidence.
- `parser_gap_clusters`, `parser_gap_evidence`, and `auto_patch_runs` tables.
- UI surfaces for runtime reviews and parser gaps.
- Auto patch run lifecycle fields, metrics, rollback reports, and shadow reports.
- Auto patch API routes for queueing, listing, cancellation, auto-merge approval, rollback, and metrics.
- Parser fixture export and eval harness.
- Isolated auto-patch worker using git worktrees, strict file allowlists, parser-version bump enforcement, verification gates, PR creation, low-risk auto-merge, deployment queueing, and rollback processing.
- Runtime controls for enabling the worker, autonomous eligible-gap queueing, provider selection, PR creation, auto-merge, autonomous low-risk merge approval, risk level, daily run limits, base branch, poll interval, and shadow reports.
- Parser Gaps UI controls for creating patch runs, viewing generated fixtures/changed files/reports, deployment reports, approving auto-merge, requesting rollback, and viewing patch-run metrics.

Still intentionally operator-gated:

- `autoPatch.enabled` defaults to `false`.
- `autoPatch.autoQueueEligible` defaults to `false`.
- `autoPatch.provider` defaults to `disabled`.
- `autoPatch.autoMergeEnabled` defaults to `false`.
- `autoPatch.autoApproveLowRisk` defaults to `false`.
- PR creation and auto-merge require GitHub CLI authentication in the auto-patch environment.
- OpenAI patch synthesis requires an OpenAI API key in runtime settings or `AUTO_PATCH_OPENAI_API_KEY`.
- Deployment requires the separate host-side deployer; the code-writing worker does not get Docker socket access by default.

## Non-Negotiable Safety Boundaries

- No parser code mutation inside the ingestion worker process.
- No automatic DB schema changes.
- No automatic changes to canonical promotion logic.
- No automatic promotion of access or hazard behavior.
- No automatic dependency changes.
- No broad refactors.
- No merge without generated regression tests and full test pass.
- Every accepted patch must link to parser-gap evidence, generated fixtures, eval output, and a new parser version.

## Phase 1: Job Lifecycle

### Data Model

Extend `auto_patch_runs` with:

- `risk_level`: `low`, `medium`, `high`
- `trigger_reason`
- `generated_test_paths`
- `changed_file_paths`
- `verification_report_json`
- `rollback_commit_sha`
- `parser_version_before`
- `parser_version_after`
- `approved_for_auto_merge`
- `started_at`
- `completed_at`

Keep `status`, `branch_name`, `commit_sha`, `test_report_json`, `eval_report_json`, `pr_url`, and `error_message`.

### API

Add routes:

- `POST /api/parser-gaps/:id/patch-runs`
- `GET /api/auto-patch-runs`
- `GET /api/auto-patch-runs/:id`
- `GET /api/auto-patch-runs/metrics`
- `POST /api/auto-patch-runs/:id/cancel`
- `POST /api/auto-patch-runs/:id/approve-auto-merge`
- `POST /api/auto-patch-runs/:id/rollback`

Initial route behavior should only enqueue jobs and expose status. The patch worker owns execution.

### Queueing Policy

Create runs only when:

- cluster status is `eligible`
- no active run exists for the cluster
- parser version matches the current deterministic parser version
- evidence includes accepted/useful examples
- rejected/ignored examples are within configured limits

## Phase 2: Fixture And Eval Harness

### Fixture Format

Create `workers/ingestion/evals/fixtures/*.json`:

```json
{
  "id": "parser-gap-cluster-id",
  "sourceDocumentId": "...",
  "sourcePageId": "...",
  "parserVersion": "worker-heuristic-v1",
  "page": {
    "pageNumber": 1,
    "text": "...",
    "artifact": {}
  },
  "expected": {
    "mustInclude": [],
    "mustNotInclude": []
  },
  "evidence": []
}
```

Store positive examples from accepted findings and useful feedback. Store rejected/ignored examples as negative fixtures.

### Eval Command

Add a worker eval command:

```bash
PYTHONPATH=workers/ingestion/src python -m climbing_ingest_worker.eval_parser --fixtures workers/ingestion/evals/fixtures
```

Eval output should include:

- fixture count
- pass/fail by fixture
- precision-like false-positive count
- recall-like missed-expected count
- duplicate count
- parser version
- changed entity-type distribution

### Required Gate

A patch can proceed only if:

- all generated fixtures pass
- existing worker unit tests pass
- no new duplicate candidates appear in fixtures
- no new candidates appear in negative fixtures
- changed behavior is limited to allowed entity types for the cluster component

## Phase 3: Auto Patch Worker

Add a new service, for example `workers/auto_patch`.

Responsibilities:

1. Poll queued `auto_patch_runs`.
2. Create an isolated git worktree or temporary clone.
3. Export parser-gap evidence into fixture files.
4. Commit fixture/test changes first.
5. Ask a code-generation provider for a minimal parser patch.
6. Apply the patch.
7. Run verification commands.
8. Score risk.
9. Commit passing changes.
10. Open PR or auto-merge when allowed.
11. Update `auto_patch_runs`.

The worker should never run inside the production ingestion container.

## Phase 4: Patch Generation Contract

The patch worker should generate a strict prompt from:

- parser-gap summary
- accepted/useful evidence
- rejected/ignored counterexamples
- generated failing fixtures
- current parser file snippets
- allowed file list
- prohibited change list

Allowed files for low-risk route/parser fixes:

- `workers/ingestion/src/climbing_ingest_worker/candidates.py`
- `workers/ingestion/tests/test_candidates.py`
- `workers/ingestion/evals/fixtures/*.json`

Medium-risk changes may include:

- `packages/core/src/normalization.ts`
- `packages/core/src/normalization.test.ts`
- API display or review-only code

High-risk changes must never auto-merge.

Patch generation must be constrained to unified diffs. The worker should reject patches that touch disallowed paths.

## Phase 5: Verification Gates

Run these commands for every patch:

```bash
.venv/bin/python -m unittest discover -s workers/ingestion/tests
npm run typecheck
npm test
npm run build
PYTHONPATH=workers/ingestion/src python -m climbing_ingest_worker.eval_parser --fixtures workers/ingestion/evals/fixtures
```

Optional later:

- Run deterministic extraction against a larger held-out guide corpus.
- Compare old parser vs new parser.
- Enforce cost and latency limits.

Verification output must be stored in `auto_patch_runs.test_report_json` and `auto_patch_runs.eval_report_json`.

## Phase 6: Risk Scoring And Merge Policy

### Low Risk

Can auto-merge if all gates pass.

Examples:

- Narrow route-table regex fix.
- Boulder grade parsing fix.
- OCR cleanup rule with negative fixtures.
- Duplicate suppression improvement.

Requirements:

- One or two parser/test files changed.
- No schema, dependency, API contract, or promotion changes.
- Entity types are not safety-sensitive.
- Generated fixtures include negative examples.

### Medium Risk

Open PR, do not auto-merge.

Examples:

- Normalization behavior change.
- Broader parser heuristic change.
- Review UI or API representation changes.

### High Risk

Open PR only if explicitly requested, never auto-merge.

Examples:

- Access or hazard extraction behavior.
- Canonical promotion behavior.
- Database migrations.
- Dependency changes.
- Large refactors.

## Phase 7: PR And Auto-Merge Flow

Use a branch naming pattern:

```text
auto/parser-gap/<cluster-id-short>/<component>
```

The PR body should include:

- gap summary
- accepted/useful evidence count
- rejected/ignored evidence count
- fixture files generated
- changed files
- verification summary
- eval summary
- parser version before/after
- rollback instructions

Auto-merge requires:

- `risk_level = low`
- `approved_for_auto_merge = true`
- clean git status after patch worker run
- all gates passing
- no disallowed files changed

Start with `autoPatch.autoApproveLowRisk = false` globally. Enable it after the first several PR-only runs prove reliable.

Deployment is a separate host-owned stage. When a low-risk run reaches `merged`, the auto-patch worker sets `deployment_status = 'queued'` and stores the source commit plus PR metadata. A host-side deployer claims queued deployments, verifies the worktree is clean, fast-forwards the configured base branch, and rebuilds only allowlisted Compose services.

## Phase 8: Parser Versioning And Rollout

Each accepted parser change must bump `DETERMINISTIC_PARSER_VERSION`.

Rollout process:

1. Merge patch.
2. Build and deploy.
3. Worker writes the new parser version to runtime artifacts and candidates.
4. Parser gap clusters remain tied to the old parser version.
5. New gaps are collected against the new version.

Optional shadow mode:

- Run old and new parser on recent page artifacts.
- Store diff artifacts without changing review queues.
- Promote to default only if diff quality passes configured thresholds.

## Phase 9: UI Changes

Extend the Parser Gaps tab:

- Button: "Create Patch Run"
- Patch run timeline.
- Risk level tag.
- Changed files list.
- Generated fixture list.
- Test/eval report summaries.
- PR link.
- Cancel action for queued/running jobs.
- Approval action for auto-merge when allowed.

Keep the UI honest: show "eligible for patch generation", not "fixed", until a patch passes verification.

## Phase 10: Observability And Controls

Add runtime settings:

- `autoPatch.enabled`
- `autoPatch.autoQueueEligible`
- `autoPatch.autoMergeEnabled`
- `autoPatch.autoApproveLowRisk`
- `autoPatch.maxRunsPerDay`
- `autoPatch.allowedRiskLevel`
- `autoPatch.provider`
- `autoPatch.model`
- `autoPatch.baseBranch`

Track metrics:

- patch runs created
- patch runs passing tests
- patch runs failing tests
- PRs opened
- auto-merges completed
- rollbacks
- fixture pass rate over time
- parser gap recurrence after merge

## Suggested Implementation Order

1. Add `auto_patch_runs` lifecycle fields and API routes.
2. Add fixture export from a parser gap.
3. Add parser eval command and fixture tests.
4. Add patch worker shell with queued-run claiming and status updates.
5. Add isolated worktree setup and generated fixture commit.
6. Add verification runner.
7. Add patch generation with allowed-file enforcement.
8. Add PR creation.
9. Add UI patch-run controls and status display.
10. Add risk scoring.
11. Enable PR-only operation.
12. Enable low-risk auto-merge behind explicit settings.
13. Add shadow parser rollout.
14. Add rollback automation.

## First Milestone

The first useful milestone should be PR-only autonomy:

- A human marks runtime-review feedback as useful.
- Parser gaps become eligible.
- A user clicks "Create Patch Run".
- The worker creates fixtures, generates a parser patch, runs tests/evals, and opens a PR.
- Nothing auto-merges yet.

That milestone proves the loop end to end while preserving human control over code entering the main branch.

The autonomous-flight target is the same loop with `autoPatch.autoQueueEligible = true` and, after PR-only confidence is established, `autoPatch.autoApproveLowRisk = true` plus `autoPatch.autoMergeEnabled = true`. Human intervention remains available through cancel, rollback, and manual merge controls, but low-risk parser patches no longer require a per-run approval click.
