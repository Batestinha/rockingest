# Parser self-improvement operating contract

## Outcome

Rockingest has a test-gated parser-improvement loop that turns accepted review
evidence into narrowly scoped parser pull requests. It is autonomous engineering
assistance, not runtime self-modification: ingestion containers never edit their
own code, generated patches never deploy themselves, and parser/model output
never becomes Catalog truth.

## Evidence-to-release flow

1. Human-reviewed deterministic/model feedback is clustered into a parser gap.
2. Only an eligible cluster with useful accepted evidence and no active run is
   queued.
3. The controller exports positive/negative fixtures into an isolated worktree.
4. It runs the baseline tests/eval and records a shadow comparison.
5. Codex `gpt-5.6-sol` proposes a minimal patch through the metered proxy.
6. The controller rejects any path outside the exact parser/test allowlist,
   requires a deterministic parser-version bump, and reruns all verification
   and eval gates.
7. A passing patch is committed to an automation branch and opened as a GitHub
   pull request with evidence, fixture, test, eval, risk, and rollback details.
8. Only an approved low-risk parser-only PR can ask GitHub to auto-merge after
   required checks. Medium/high-risk work remains draft/human-reviewed. Local
   merges are disabled.
9. A merged commit goes through the ordinary seven-image signed release and
   forced host deployment. The new parser version is marked deployed only after
   the ten-minute gate creates its digest-bound deployment receipt.

## Hard code boundary

Generated changes may touch only:

- `workers/ingestion/src/climbing_ingest_worker/candidates.py`
- `workers/ingestion/src/climbing_ingest_worker/parsers.py`
- `workers/ingestion/src/climbing_ingest_worker/parser_version.py`
- `workers/ingestion/src/climbing_ingest_worker/rendered_tables.py`
- their three exact unit-test files
- generated eval fixtures under `workers/ingestion/evals/generated/`

Migrations, contracts, IAM/auth, proposal/Final Stamp logic, operations,
workflows, dependency manifests/locks, Dockerfiles, secret handling, and all
other paths are rejected mechanically. Access, closure, and hazard behavior is
never a low-risk auto-merge.

The controller works from image-contained release code. It receives a
release-specific `.git` volume and a separate generated-work volume, never a
host source checkout or Docker socket. Review controllers see immutable
evidence read-only. The fine-grained bot PAT is mounted only into auto-patch.

## Model and cost boundary

Codex CLI is pinned to `0.152.1` and launched as UID/GID 10002 with an empty
temporary home. No child receives an OpenAI key or reusable host authentication.
It receives only the internal `model-budget-proxy` URL and client token. Only
the proxy decrypts the active credential and reaches `api.openai.com`.

Patch synthesis has a 16,000-token output ceiling and fixed
`gpt-5.6-sol` assignment. It shares the global €20/day and €200/month
Europe/Lisbon ledgers with recurring reviews. Every attempt is reserved before
upstream work and independently cross-checked against the Codex JSON event
stream. Stale price data, absent credential, invalid usage, or exhausted budget
blocks the run; there is no fallback provider/model.

## Host-safety boundary

Automation run count is unlimited, but work is serialized with ingestion,
capture, review, backup, and restore via the global PostgreSQL advisory lease.
A run starts only when one-minute host load is below 6 and `MemAvailable` is at
least 1.5 GiB. The controller is capped at 1.5 GiB/one CPU and has a PID limit.
Pressure, lease contention, OOM, interruption, and verification failure are
recorded and retried without taking down the API/review UI.

Interrupted pre-PR states are safely requeued. Once a commit/PR exists, the
worker reconciles external state instead of generating an unrelated duplicate.
Branches/worktrees are eligible for scoped cleanup only after merge/closure and
the relevant deployment receipt; incident-held or active release state remains
protected.

## Required verification

Every generated patch must pass, in its isolated worktree:

```bash
python -m unittest discover -s workers/ingestion/tests
npm run typecheck
npm test
npm run build
PYTHONPATH=workers/ingestion/src python -m climbing_ingest_worker.eval_parser \
  --fixtures workers/ingestion/evals/fixtures workers/ingestion/evals/generated
```

The stored report must show generated positive/negative fixtures, no new
negative-fixture candidate, no duplicate regression, allowed entity types only,
changed files, parser versions before/after, command results, and baseline vs
patched metrics. Failed or ambiguous evidence remains visible and never gets
silently promoted.

## Acceptance drills

Before enabling repository auto-merge, exercise three isolated fixtures:

- low-risk parser-only: PR opens, required checks pass, GitHub merges, ordinary
  signed deployment succeeds, and the parser version links to its receipt;
- medium-risk: draft PR remains unmerged until a human acts;
- high-risk/safety-sensitive or forbidden-path: automatic merge is impossible
  and the run records the refusal.

Also verify that the child environment/image/bundle/logs contain neither the
plaintext OpenAI key nor GitHub PAT, that workers cannot reach model egress
directly, that budget concurrency stays within both ceilings, and that a forced
deployment rollback never reverses an applied migration.
