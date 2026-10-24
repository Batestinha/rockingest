# V4c: v3c behavior with parser improvement restored

The owner confirmed on 2026-10-23: retain the reliability fixes implemented after
v3c and restore the parser-improvement pipeline. The starting engine is commit
`2fe0b5a8b446104a3167d94958a5f9d35f94f497`; qualification harness fixes through
`04573f8` also carry forward. V4c is not qualified or deployed.

OpenAI is temporarily disabled by the owner to reserve its allowance for this
supervising thread. Do not re-enable it without a later owner instruction.
OpenAI and Claude remain equal routing preferences; Claude's authentication
quarantine remains intact and Grok is the fallback. All native work, including
parser repair, shares the existing two-worker limit.

## Observed disconnect

V3 prepares source text, images, tables, coordinates and citation anchors, then
asks native agents to produce and review semantic graphs. It can reuse earlier
candidates and source-specific recovery instructions. Those instructions do not
change deterministic parser code. Its engine database has no parser-promotion
queue, and the older parser-patch worker consumes a different schema.

The older pipeline already contains useful candidate extraction, source-bound
fixture evaluation, allowlisted code changes, isolated verification, parser
version bumps, immutable promotion bundles and a separate promotion consumer.
V4c must reconnect these mechanisms to current interpretations rather than
silently treating a corrected graph or a saved prompt recipe as parser learning.

## Implemented bridge

Schema 17 adds immutable extraction/assessment records, regression fixtures,
bounded parser jobs and adopted releases. Schema 18 freezes held-out sources
before their first extraction. Existing runs remain disabled until a paused,
exact-image commissioning step records the baseline parser.

The text bridge supports the existing text/table candidate parser. It scores
literal route/problem names, grades and source citations. Its metrics do not
claim that every field of an unchanged candidate was accepted.

Schema 19 connects all 16 existing image components through a separate durable
offline executor: region classification/segmentation, text admission/recipes/OCR,
topo labels, table reconstruction, PDF word assembly, topo detection/matching,
maps/coordinates, attributes, legends, ratings and charts. The original capture
stays immutable. Each derived snapshot binds the original image/crop hashes,
source page, pixel transform, component input, code identity and installed runtime
manifest. Admitted OCR/table text also replays through the candidate extractor.
Only bounded unverified hints reach understanding; independent review does not
receive those hints.

Components needing source context use durable native observation and independent
verification before execution. Missing subjects, scales, legends and hierarchy
remain explicit; context collection never manufactures a fact approval. Expected
outputs are observed and verified separately from the failed input. Ordinary
verified source interpretation schedules bounded improvement observations, and
retrospective replays can feed the same path without republishing source facts.

Native repair shares the two-worker inference queue and configured
`parser_repair` routing. Text repairs propose minimal exact replacements in
`candidates.py` and `parser_version.py`; visual repairs use the component registry's
family allowlist plus the version file. Drivers, imports, resource ceilings,
contracts, evaluators and tests cannot be changed by learned patches. Requests contain the trigger and frozen
source code; protected regressions and qualification holdouts are excluded.
Code must remain within the pure parser's capabilities and advance the numeric
parser version. Fixture/test edits, stale bases, ambiguous replacements and
unchanged code are refused. Three unsuccessful repair attempts exhaust the job;
account/host waits do not consume those attempts.

A protected case failing on the installed baseline does not prevent a bounded
native repair attempt. Later verified observations can reveal an existing
regression; requiring a clean baseline would strand every repair behind it.
The controller retains that baseline and gives the agent only the aggregate
protected-failure count, alongside its original trigger. Protected fixtures stay
hidden, the three-attempt limit is retained, and every protected case must pass
candidate verification and installed-image verification before promotion.

New image fixtures use `extraction-component-fixture.v2`. Candidate containers
receive only the failed input and exact staged pixels, with no database, network,
credentials or expectations. A separate oracle checks source bindings, literal
text, one-to-one cell/feature identity, explicit negatives and complete topology.
Geometry tolerance is two original pixels; independently verified stroke width
may justify up to eight. A promotion needs protected positive and negative cases
from another work for every affected component, plus existing regressions and
downstream replay. Another edition or PDF file of the same work is insufficient.
Unverified work/edition identity leaves jobs in `waiting_evidence`.

`ops/engine/parser-consumer.py` is a separate host Git/Docker consumer. It leases
work durably, reproduces the failure on the exact baseline, runs candidate code
without a network or credentials, and evaluates its returned candidates in a
separate trusted container. The installed candidate test suite and all frozen
regressions must pass. It exports the existing parser-promotion bundle format,
independently rechecks it, builds an immutable image under host storage admission,
checks that image, and asks the qualification runtime adapter to pause/drain,
verify a backup restore, replace workers and activate the exact parser receipt.
Old workers fail a code-identity fence. Interrupted activation resumes from its
receipt; a newer user pause/settings revision is preserved.

Ordinary qualification remains isolated. An explicit owner instruction can move
the current run into production through `production-qualification` mode. That
mode requires a root-owned 0600 authorization receipt binding the repository,
state directory, runtime command, exact initial engine commit and image. The
production adapter shares the direct-release lock, source store and environment;
the ordinary clean-main direct-release CLI remains unchanged. Its selected-ref
exception admits only that authorized baseline and independently verified narrow
parser descendants. Database credentials remain in their existing mounted file.
Fresh backup/restore verification, preserved pause ownership, stopped isolated
workers, and exactly two production inference workers are activation requirements.
The service/timer files are installation templates; adding them to the repository
does not install or enable a production service.

The source progress API and qualification report include per-version unchanged,
corrected, rejected, missed and unresolved counts, assessment coverage, job
states and the active release. Parser repair calls/tokens/time are included in
the cost totals and review/repair share.

Visual metrics are separate by parser code identity, component and forward versus
retrospective use. They include deterministic seconds, assessment coverage and
native observation calls. A retained visual region or geometric proposal is not
counted as an accepted fact merely because extraction succeeded.

## Isolated consumer configuration

Install the exact committed source in a private qualification repository. The
consumer configuration must be a root-owned `0600` file with these keys:

```json
{
  "mode": "qualification",
  "repository": "/absolute/path/to/retained/repository",
  "stateDir": "/absolute/path/to/run/parser-controller",
  "controllerImage": "sha256:EXACT_VERIFIED_IMAGE_ID",
  "databaseNetwork": "EXACT_ISOLATED_NETWORK",
  "databaseUrl": "postgresql://postgres@ISOLATED_POSTGRES/rockingest_engine_v1",
  "evidenceDir": "/absolute/path/to/run/merged",
  "expectedGrowthGiB": 8,
  "runtimeCommand": ["/usr/bin/python3", "/absolute/path/to/parser_runtime.py", "--run", "RUN_ID"]
}
```

Run the consumer repeatedly through a timer. Its resource ledger records exact
containers, builders, scratch directories, retained release images and activation
receipts. Candidate output never executes as host Python. Controller RPC runs
inside the exact installed image and has the isolated database/evidence mounts;
candidate verification has neither. Commission the baseline only while paused.
Freeze the third source with the `exclude_source` controller operation before
its first extraction. A fresh qualification reset clears parser run/release
state, disables improvement until recommissioned, and preserves holdout policy.

Build the visual dependency runtime with `ops/engine/Dockerfile.visual`, using
exact retained engine/ingestion images as OCI contexts. It reuses the installed
CPU models and records binary, language-data, model and package identities.
Candidate execution has two CPUs, 1536 MiB memory, 512 MiB scratch, a process/time
bound, and single-thread numerical libraries. No model download is permitted.
Build the final exact-commit image with `Dockerfile.code` on that runtime.

For an already commissioned text baseline, the qualification consumer accepts
`--visual-upgrade sha256:EXACT_IMAGE_ID`. It checks the clean Git source against
the installed image, pauses/drains, verifies a fresh backup restore, migrates,
stages the two-worker runtime and records `visual_integration_baseline` before
resuming an owned pause. An interrupted upgrade resumes from its activation
receipt on the next ordinary consumer tick. The production hold stays in force.
`bind_source_context` requires an immutable receipt binding the exact source
version/hash, work ID, edition assertion and evidence blob; it wakes waiting jobs.
`component_observe` and `visual_replay` are qualification inspection operations;
routine source processing does not require them.

## Engineering verification

The initial targeted run passed the 69 existing candidate/evaluator tests. The
new tests cover retained source citations, candidate attribution, protected
expectations, ambiguous values, account waits, shared-queue scheduling, the
three-attempt bound, stale leases, holdouts and release/code-identity fences.
Host orchestration tests exercise the immutable export, isolated invocation,
bounded command failures and activation recovery. Final build and native
qualification results are recorded separately; unit tests do not qualify v4c.

On 2026-10-23, 165 targeted application tests passed (164 in the clean combined
run and the remaining subscription-workspace test after adding its required
container ownership capabilities). Four host Git/Docker orchestration tests
passed. An earlier mixed run reused a test database while discarding its tmpfs
evidence and also collected imported fixture classes; its failures were retained
and the corrected run used a fresh test database and only each module's own
test classes. No native provider calls were made by these tests.

Subsequent integration checks covered ordinary native-review publication,
delayed account retries across a pause, and deterministic parser exceptions.
The expanded parser-loop suite passed 17 tests. Parser exceptions retain a
typed failure without stopping source interpretation; the independent evaluator
can reproduce them. Budget-settled legacy results cannot become training truth.

The visual integration was checked in the combined CPU runtime: 229 tests passed
and one legacy OCR retry test was skipped because it requires its separate
presentation database. The durable tests cover input/receipt idempotence, stale
leases, executor fallback, independent native receipt binding, context separation
and restart-safe baseline upgrades. Six host orchestration tests passed; all 239
Python modules compiled. A Baía page-3 offline probe completed in
23.98 seconds, processed 25 regions and replayed one route candidate. These are
engineering observations, not accepted geometry or an improvement claim. No
native provider call was used for these checks.

The installed-image probe with Baía's 141 actual native glyph blocks completed in
23.41 seconds and produced zero additional route candidates. Its OCR-only probe
above is not evidence of a general quality gain. Native admission now accepts
only the first glyph layer of an actual PDF page capture; earlier OCR on image
assets cannot serve as independent native-text corroboration.
A Cabo captured-asset smoke check completed in 11.85 seconds with one region
and no route candidates. The probes exercise real captured inputs; they do not
establish source-wide accuracy or replace the native repair/promotion gate.

A broader exploratory run exposed an existing identity-coverage assertion
failure and legacy recovery fixture errors before their source-sealing step.
Both were reproduced in the unchanged pre-integration engine image
`sha256:0f84a34f4b65599f995b83160dfbce3655e0e7c5a6412c010d6bea982a0b8b3b`.
They are outside the passing targeted result above and remain qualification
limitations; the visual integration does not silently count them as passing.

The isolated activation exposed a controller dispatch bug: the visual replay
branch imported `prepare` locally, shadowing the text repair handler even on an
idle queue check. The import now has a distinct name. Database regression tests
exercise both claim operations through the actual dispatcher while paused and
verify retrospective replay through that same entry point. The focused text and
visual suite passed 34 tests. Activation and recurring-consumer health receipts
are retained with the qualification run; successful unit tests alone are not a
runtime activation check.

Qualification preflight found that queued visual jobs consumed their executor
timeout during an administrative pause. Schema 20 gives that wait its own clock:
pausing or disabling parser improvement clears the clock, resumption starts a
fresh bounded wait, and a live executor lease remains protected. Creation times
and earlier failure receipts stay unchanged.

The first independently reviewed Baía pages exposed an execution-boundary bug:
the shared timing wrapper used `parser_improvement`, but the database's stage
constraint still admitted only the earlier stages. Four observation jobs failed
before reaching a provider. Schema 21 admits the parser stage and recovers only
old setup failures with complete failure receipts, no execution spans and no
provider attempts. Previous units and receipts remain unchanged; an audit records
the recovery, and new unit keys receive one fresh three-attempt allowance.
Already executed work and unrelated failures are not reset. Repair jobs must
reproduce their baseline again. The migration is idempotent, including later
replay of the append-only schema file.

Regression tests now call the actual workflow wrapper for observation,
independent observation review and parser repair. They also reproduce the old
SQL constraint failure, exercise migration and recovery, check receipt retention,
and verify that the recovered jobs still stop after three real failures. Native
qualification and engineering verification remain separate: this maintenance
intervention cannot make the earlier run pass its unattended-processing gate.
The focused source verification passed 42 tests without native provider calls;
installed-image verification and the resumed native run have separate receipts.

The resumed native path then exposed a second integration gap: engine-level
`provider_authentication_required` and `provider_account_unavailable` waits were
not covered by the adapter's waiting-code set. Both parser lanes now preserve
their attempt budget across those waits and every engine authentication error.
Schema 22 refunds only the recorded pre-invocation waits, retains genuine parser
failures and paid observations, and preserves independent review rejection.
Recovered work uses distinct unit keys; old receipts remain unchanged. Workflow
tests exercise the actual account-wait retry path as well as migration recovery.
The expanded focused source suite passed 45 tests without native provider calls.
The first live observation reached Grok and exhausted its existing four-minute
limit; that real attempt is retained and is not refunded as an account wait.

## Required execution path

1. Run the deterministic candidate extractor on immutable captured evidence.
   Pin its parser version, input digest, candidate output and source citations.
   Supply candidates to native interpretation as unverified reusable work.
2. Compare that output with independently verified, source-bound results.
   Record unchanged, corrected, rejected and missed candidates. Unsupported or
   ambiguous expectations cannot become training truth. Pixel-dependent failures
   need their actual image evidence and a suitable evaluator.
3. Turn reproducible misses into immutable regression fixtures. Preserve the
   source, interpretation revision, independent checks and fixture hashes.
   Keep held-out qualification material out of patch-generation context.
4. Queue bounded native parser repair through the configured `parser_repair`
   role. Provider holds and quota waits apply here too. Preserve paid responses
   and unsuccessful attempts; an agent cannot deploy its own patch.
5. Reuse the parser allowlist, exact-base checks, protected fixtures and isolated
   verification. A patch needs a failing baseline, improved trigger cases and no
   regression on protected cases. Test edits cannot redefine acceptance.
6. Export an immutable, versioned parser candidate for the independent promotion
   consumer. Adopt only a verified release receipt. Processing must use that
   parser version on subsequent work and record the version used for every run.
   Source correction and human fact review keep their existing authority.

## Qualification requirements

- Demonstrate the whole loop on a real reproducible parser miss, including a
  later extraction that uses the promoted parser version.
- For visual learning, demonstrate both an OCR/table repair and a topo/map repair
  against independent cross-work positive/negative evidence, followed by later
  previously unseen source extraction. Synthetic contract tests and retrospective
  replay do not satisfy that gate; this native qualification remains outstanding.
- Report deterministic candidates accepted unchanged, corrected, rejected and
  missed, alongside parser-version deltas and native calls/tokens/model time.
- Show reduced native rework on repeated comparable evidence without degrading
  field-class quality, safety recall, citation accuracy or review independence.
- Exercise restart recovery, stale base/fixture rejection, protected-fixture
  tampering, failed/no-op patches and temporary provider unavailability.
- Preserve the three-source quality and cost gates. The owner accepted the Baía
  and Cabo reference hashes in `gold/acceptance-20261023.json`. The held-out third
  source and a complete comparable Cabo v2 baseline are still outstanding.
- No production activation, hold removal, push or merge is authorized by this
  engineering scope. Qualification uses isolated resources and retained receipts.

## Paused qualification preparation

The `v3d-20261023` preparation is paused before source inference. It restored the
verified v3c archive into an isolated database, reset AI-derived state, and moved
historical AI audit receipts out of the active audit to prevent false reuse.
Both native canaries completed before source processing. OpenAI's canary finished
before the owner's later usage hold; every OpenAI connection is now disabled.

The six frozen linked-PDF candidates did not yield an eligible independent third
source. No candidate model was tuned on them and no third source was ingested.
The frozen selection and rejection metadata remain in that run's receipts.

Run path on strongsidecar:
`/srv/topomare-data/rockingest-redesign-20261019/runs/v3d-20261023`.
Owner: `codex-rockingest-qualification-20261023`. Preserve while used for isolated
engineering/qualification; export and verify recovery evidence before removing
runtime resources. Retained results require owner-authorized removal after
successor qualification is accepted.
