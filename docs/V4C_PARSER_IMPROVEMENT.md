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

The current bridge supports the existing text/table candidate parser. It scores
literal route/problem names, grades and source citations. Its metrics do not
claim that every field of an unchanged candidate was accepted. Pixel-dependent
OCR/topo component learning still needs component-specific fixtures; it is not
silently treated as a successful text-parser repair.

Native repair shares the two-worker inference queue and configured
`parser_repair` routing. It proposes minimal exact replacements in only
`candidates.py` and `parser_version.py`. Requests contain the trigger and frozen
source code; protected regressions and qualification holdouts are excluded.
Code must remain within the pure parser's capabilities and advance the numeric
parser version. Fixture/test edits, stale bases, ambiguous replacements and
unchanged code are refused. Three unsuccessful repair attempts exhaust the job;
account/host waits do not consume those attempts.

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

This consumer currently permits **qualification mode only**. Production remains
under the existing clean-main direct-release policy and explicit deployment hold.
The service/timer files are installation templates; adding them to the repository
does not install or enable a production service.

The source progress API and qualification report include per-version unchanged,
corrected, rejected, missed and unresolved counts, assessment coverage, job
states and the active release. Parser repair calls/tokens/time are included in
the cost totals and review/repair share.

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
