# V3 completion engineering

Implementation of the approved 2026-10-21 plan. Production remains held.
The owner's later instruction makes OpenAI and Claude equal primary options;
Grok remains fallback; inference capacity remains two. The candidate uses
`gpt-6.1-sol` at high effort and `claude-opus-5-5` with its existing native controls.
Claude's recorded authentication quarantine is preserved; the owner also reports
that its usage allowance is exhausted. Provider health does not change routing priority.

## Evidence and resource ownership

- Base: `17a9117`, with the pending image-variant fix (21 persistence tests passed).
- Implementation commit: `2fe0b5a8b446104a3167d94958a5f9d35f94f497`.
  Candidate schema version: 16. The retained v3c database remains at version 15.
- v3c is diagnostic history, not an unattended qualification result. Admission
  paused under audit receipt `100626`; all calls drained and application
  containers stopped under retirement receipt `100629`.
- Retention owner: `codex-rockingest-v3-engineering-20261021`.
- Remote retained archive:
  `/srv/topomare-data/rockingest-redesign-20261019/runs/v3c/retirement-20261021T224731Z`.
  Keep until successor qualification is accepted and the owner authorizes removal.
  `engine.dump` passed checksum verification and a full isolated restore; attempts,
  facts, roots, audit watermark, settlements, and human-decision counts matched.
  Preserve the original v3c PostgreSQL, evidence overlay, human history, budget
  settlements, and deployment hold. No credential bytes are copied into reports.
- Original control container:
  `6a86ad8f9fdf81b3c487ea2d3de31c1f25f6b4cf42001b6101742803892bddc1`.
- Original inference containers:
  `cd55e23718db46abe892b26d1e76e74f436bc4f65836914610173c35813d5a8a`,
  `b203775860164471ce4c0d0b11af11ba57489108ad9de3417c3ffe2b6d82a529`.
  These three application containers have been removed after restore verification.
- Removed implementation scratch after exporting the validation receipts:
  `/home/strongsidecar/rockingest-redesign/codex-v3-engineering-20261021T224731Z`.
  All 33 recorded task containers are removed, including both isolated tmpfs
  PostgreSQL containers. The private network, temporary Node image, and failed
  packaging image and its unshared parent layers are removed. No task builder or
  BuildKit cache was created. `cleanup-receipt.json` records exact identifiers.
  The original `rockingest-qual-v3c-postgres` container remains running:
  `0a9dea1c7c99a4e3af05379e84f9e07009777d9ed2d364345733cc02a43c57b6`.
- Persistent subscription synchronization files remain owned by the commissioned
  Grok connection, rather than the engineering scratch lifecycle:
  `/etc/topomare/rockingest/secrets/agent-connections/297f9333-4d9b-4c17-930f-9b07a77b9b6c/.subscription.lock`
  and the adjacent `.credential-write.lock`. These empty files remain until that
  connection is retired and no consumer or active lease remains. Their metadata
  and removal condition are recorded in `retention.json`; no credential bytes
  were exported.

## Work and validation

1. Durable generation-fenced authentication quarantine and native recovery check.
2. Focused, independently reviewed reconciliation with stable evidence identity.
3. Bounded retained-response recovery and explicit technical blockers.
4. Versioned progress, authoritative completion, and full cost accounting.
5. Isolated persistence tests, native benchmarks, then fresh three-source qualification.

Authentication, retained responses, quota health, connection queues, identity and
deduplication: 55 targeted tests passed. An initial module-level invocation also
discovered imported historical fixture tests, duplicating known unrelated
geometry/identity failures; the explicit target classes passed without changes.

The commissioned OpenAI connection is available for candidate checks. Its fresh
vision/JSON canary passed, reading a random six-digit image code with
`gpt-6.1-sol` at high effort. The owner accepted both gold sets on 2026-10-23;
`scripts/qualification/gold/acceptance-20261023.json` pins their hashes. Fresh
qualification still needs the held-out third source and comparable baselines. Baseline gaps are unproven
gates, never implicit passes. All failed,
formatting, diagnostic, and reconciliation calls remain in cost accounting.

Acceptance: input tokens/page <=25% of comparable v2; Baía calls/page <=10;
review/repair <=50% of model time; first independent review acceptance >=60%;
gold no worse than comparable v2 field classes; safety recall 100%; all three
sources review-ready with zero unresolved technical blockers and no manual
processing intervention. The third source is held out from tuning.

## Candidate evidence (2026-10-21–22)

- Final combined backend validation on 2026-10-22: **124 tests passed**,
  including native strict schemas, aliases with competing parent contexts,
  image-variant admission, credential recovery, budgets, receipts and cost gates.
- Earlier runs passed 72 recovery/backward-compatibility checks, 69 focused
  backend checks, 28 connection checks, and 10 cost/benchmark/gate checks. These
  groups overlap and must not be added into a unique-test total.
- Eight core contract tests, three frontend progress tests, frontend type checking
  and the Vite build passed. The SSR progress test stubs decorative icons because
  the hoisted CJS icon package resolves a separate React runtime in that runner;
  the browser build retains its existing React deduplication.
- Immutable engine candidate: `rockingest-qual/engine:2fe0b5a`, image ID
  `sha256:c2614e2ea62140eff5208f385a7fc2b25b76fa8478ad1a082d52aa9ad170ec37`.
  A guarded code-only build pinned the existing runtime image; dependency inputs
  were unchanged. The image passed 22 authentication/reconciliation checks and
  compiled its 238 Python files with no source mounts. The initial packaging
  check caught restrictive staging permissions; preserving Git archive modes
  corrected the image. That failed image was removed after retaining its receipt.
  `candidate-image.json` pins the successful image, commit, base, parent chain,
  and retention condition. The image and its required parent layers have the same
  retention owner and removal condition as the evidence archive.
- Reauthentication now requires reading an unpredictable six-digit image code.
  A fixed affirmative JSON answer cannot clear authentication quarantine.
- Bench preparation froze 750 inputs, including all 226 original comparisons
  (completed and unfinished), 32 recorded legacy comparison requests, extraction,
  independent reviews, seeded corrections and latency controls. Structural
  acceptance alone is never a semantic benchmark pass.
- OpenAI canary receipt: job `b9c8e3ae-92ea-4a65-abae-654d455ad284`, attempt
  `783caa84-127c-55f9-ae33-4fc7baffe177`. Input tokens 14,776; output tokens 36.
  It ran against an isolated restored database, without executing source work.
- Grok canary receipt: job `d34d86d6-6120-45ff-a459-bf51e5082022`, attempt
  `ebc1bdbe-40e0-5c8e-8d5e-6ee7cd4e3c1a`; native image/JSON check passed.
- The isolated copy now has OpenAI and Claude as equal primaries for all seven
  task roles, with Grok last. `equal-primaries.json` records the settings revision.
- Native smoke comparison found an OpenAI strict-schema gap: two nullable claim
  properties were optional in the retained-data schema. Native proposals now use
  the strict output schema; retained evidence keeps its compatible validation.
  Fixed schema rejections have a dedicated, non-retryable error code.
- The same native case exposed repeated aliases for an already registered subject.
  Field projection now combines those references and their citations while keeping
  each original reading immutable. Competing ancestor contexts use the existing
  read-only display binding; the field publisher cannot write identity or parent
  facts. Independent benchmark reviews pin the exact resulting graph as well as
  the proposal and source inputs.
- Bench execution now persists each child receipt before returning it, recovers
  completed receipts after parent interruption, respects host admission, and
  stops an unavailable account arm. Deferred admission is not a native call.
  Replayed responses incur no additional token/model-time cost; failed paid
  attempts remain included, and incomplete usage accounting is an unproven gate.
- One frozen native comparison exercised OpenAI and Grok on the focused and old
  protocols. Both focused proposals became structurally valid after the schema
  and identity-reference fixes, without replacing their retained responses.
  Four independent reviews pin the final graph: Grok accepted both (20/20 checks);
  OpenAI rejected some dependencies (14/20 and 17/20 accepted). These unresolved
  findings are not a semantic pass or qualification result. Grok's old-protocol
  response was also unscorable JSON. No human approval was created.
- Retained diagnostic accounting covers 18 attempts, including five failures;
  reported usage is 1,586,341 input tokens and 66,142 output tokens. Five early
  failures have incomplete usage accounting. This is engineering diagnostic cost,
  not a fresh-source performance result. `engineering-validation.json`,
  `native-bench-report.json` and `bench-corrected/review-metadata.json` record it.
- At the engineering handoff, fresh qualification had not started, gold acceptance
  was pending, the
  held-out third source is not captured, and Cabo's archived v2 baseline is
  incomplete. Those gates remain unproven; production cutover is not authorized.
- Retained candidate evidence:
  `/srv/topomare-data/rockingest-redesign-20261019/runs/v3d-engineering-20261021`.
  Same retention owner and removal condition as the retirement archive; includes
  `retention.json`, `openai-canary.json`, `canary-evidence/` and `bench/`.
- Accepted gold is available locally at
  `/home/sidecar/rockingest-ingestion-supervision-20261014/scripts/qualification/gold/baia.jsonl`
  (797 rows) and the adjacent `cabo.jsonl` (406 rows); checksums match strongsidecar.
  The owner confirmed review and acceptance on 2026-10-23.
- The credential adapter previously saved rotations only after successful
  inference and did not serialize disposable subscription homes sharing one
  cache. It now retains a validated same-account rotation after failed inference,
  uses a per-cache lease, and refuses to overwrite a newer sign-in. These are
  demonstrated engineering hazards, not a proven explanation of the revocation.
- `primaryCount` is an optional addition to routing v3: the first N configured
  models are equal primaries, selected in a deterministic per-work rotation;
  all other models remain ordered fallbacks. Existing policies default to one.
  The UI preserves and edits this grouping, and fresh pools require exact access
  checks. Native settings follow the [official reasoning documentation](https://developers.openai.com/api/docs/guides/reasoning)
  and the connection's verified configuration.

## Repeatable qualification

Use a new isolated run, migrate/reset its AI-derived state, pin the candidate
image ID and settings revision, and freeze a manifest containing the three
source IDs, held-out source ID, two-worker limit, accepted gold hashes, native
canary receipt and an initially empty intervention log. Keep authentication and
quota health through reset. Never repurpose the retained v3c run.

`model_bench.py prepare` freezes inputs once. Run matching model arms at the
same limits, including `reconcile:` cases; `prepare-reconciliation-reviews`
creates independent checks for the resulting typed proposals. Run those review
items before scoring semantic acceptance. Retain failures and every call's time
and usage; `bench_report.py` includes failed attempts in totals.

`engine_fresh_run.py status` reports separate original/reconciliation stages.
`watch --state PATH` survives observer restarts and terminates only on complete
receipts for every source. An empty queue or a recent provider success cannot
count as completion. `qualification_report.py` compares retained metrics and
gold reports against their v2 baselines; missing or incomplete baselines remain
unproven. No report authorizes production cutover.
