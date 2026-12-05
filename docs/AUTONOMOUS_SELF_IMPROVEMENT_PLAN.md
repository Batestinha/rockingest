# Parser self-improvement operating contract

## Outcome

Rockingest has a test-gated parser-improvement loop that turns accepted review
evidence into narrowly scoped, independently verified local parser releases. It is autonomous engineering
assistance, not runtime self-modification: ingestion containers never edit their
own code, generated patches never deploy themselves, and parser/model output
never becomes Catalog truth.

The [product promise](../README.md#product-promise) assigns technical repair
needed to bring an accepted source to human review and approval to the
application. That includes arranging independent verification, merge, release,
and resumption through the existing controlled boundaries without a human
technical task. A generated patch still cannot deploy itself or modify running
application code. The `promotion_queued` handoff is consumed by the independent
root-only `ops/direct-release/promote-parser.py` timer after its acceptance drills
and deployment commissioning have passed.

## Evidence-to-release flow

1. Human-reviewed deterministic/model feedback is clustered into a parser gap.
2. Only an eligible cluster with useful accepted evidence and no active run is
   queued.
3. The controller exports positive/negative fixtures into an isolated worktree.
4. It freezes the triggering fixtures before synthesis.
5. The provider-neutral parser-repair controller proposes a bounded structured
   patch. Its preserved initial model assignment is `gpt-5.6-sol`.
6. The controller rejects any path outside the exact parser/test allowlist,
   requires a deterministic parser-version bump, and exports the exact candidate
   bundle and immutable promotion request.
7. The independent root consumer checks exact bundle/fixture hashes, the current
   clean parent, allowed paths, imports and parser-version bump, then runs its
   installed checks against candidate code in an isolated container. It records
   a durable verified receipt before merging the exact candidate.
8. That consumer releases the verified change with the direct deployer,
   selecting only `ingestion` and `automation` if both images use the changed
   code. Completed image builds are reused after a later failure. Restart can
   finish receipt binding without deploying a completed candidate again. Human
   fact approval and RockDB canonical curation remain separate authorities.

See [Direct releases](DIRECT_RELEASES.md) for the deployment command.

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
other paths are rejected mechanically. Risk classification remains visible in
the evidence; it does not bypass independent checks or human Final Stamp.

The controller works from image-contained release code. It receives a
release-specific `.git` volume and a separate generated-work volume, never a
host source checkout or Docker socket. Review controllers see immutable
evidence read-only. No GitHub credential is mounted into auto-patch.

## Provider boundary

Native APIs and official subscription clients share a strict read-only context
and structured-output contract. The manifest in `ops/native-clients/pins.json` records the official packages, versions and Linux artifact hashes for each image.
Subscription children use UID/GID 62010 and private
tmpfs homes; they never receive the canonical host cache. A refreshed cache is
synchronized back only after schema and same-account identity validation.
Configure-authorized account replacement uses a separate fresh device-login
session and never exposes credential bytes to the browser.

Patch synthesis has a configurable, attempt-pinned assignment and bounded context,
output, runtime, processes, memory, and CPU. It is one of exactly three
sequential technical queues. Provider egress permits public HTTPS and denies
private destinations and host access. A commissioned local model uses a separate
internal bridge and exact port. Auth failure and rate
limiting are recorded with bounded backoff and do not disable deterministic
ingestion or human review. Processing settings pin exact models and reasoning,
and may order preferred accounts without changing that assignment. Observed
activity is recorded; unknown prices and subscription quotas are never
fabricated.

## Host-safety boundary

Automation run count is unlimited, but work is serialized with ingestion,
capture, review, backup, and restore via the global PostgreSQL advisory lease.
A run starts only when one-minute host load is below 6 and `MemAvailable` is at
least 1.5 GiB. The controller is capped at 1.5 GiB/one CPU and has a PID limit.
Pressure, lease contention, OOM, interruption, and verification failure are
recorded and retried without taking down the API/review UI.

Interrupted synthesis is requeued; exported candidates retain their bundle and
fixtures for independent checks. Direct deployments retain completed work by
commit. A stale parent is rejected and regeneration becomes eligible after a
cooldown. Promotion also requires a completed backup within 36 hours and a
successful restore qualification within 30 days.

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

Before enabling the local promotion timer, exercise isolated fixtures:

- eligible low-, medium-, and high-risk parser-only candidates pass the same
  independent checks and produce hash-bound local promotion/deployment receipts;
- forbidden paths, missing evidence, failing checks, cancellation, or stale
  parents prevent promotion and record the refusal;
- an unhealthy deployment restores the prior runtime without reversing an
  applied migration or overwriting a newer canonical commit.

Also verify that the child environment/image/bundle/logs contain neither the
canonical provider credentials nor GitHub PAT, that workers cannot reach host
or undeclared private destinations, that technical queues remain sequential under retries and
rate limits, and that a forced deployment rollback never reverses an applied
migration.
