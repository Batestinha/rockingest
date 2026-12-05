# Daily native provider client updates

This is an external release-owned control operation. It does not start retired
import scheduling, automation, upload submission or owner writes. The four
clients use official resolver and installed runtime pins. Subsequent unattended
source diffs are restricted to ops/native-clients/pins.json. Initial installation
of this operator, monitor, engine settings command and installer is a normal
reviewed multi-role application release.

## Initial installation

Deploy the integrated code via normal signed direct release. Provision a
dedicated root-owned clean main checkout of the public Rockingest repository
(not the archived direct-current source, which is not a Git checkout):

    origin https://github.com/Batestinha/rockingest.git

The external publisher uses only the repository-specific key and pinned
known_hosts under /etc/topomare/rockingest/secrets/native-client-publisher/
with public Git read and fixed authenticated SSH destination. The key is
never mounted into a role, benchmark actor or canary.

Install the real Fedora board relay and confirm acknowledged acquire/release.
Configure root-owned mode 0600 /etc/topomare/rockingest/native-clients.json:

    {
      "contract": "rockingest.native-client-updater.v1",
      "sourceCheckout": "/var/lib/topomare/rockingest/native-clients/main",
      "controlDir": "/var/lib/topomare/rockingest/automation-work",
      "benchmarkManifest": "/etc/topomare/rockingest/native-client-benchmark.json"
    }

Use the actual existing control directory, not an empty replacement. After
independent source/package/route verification, initial explicit installation:

    cd /opt/topomare/rockingest/direct-current
    python3 ops/native-clients/install-timer.py --config-sha256 "$(sha256sum /etc/topomare/rockingest/native-clients.json | cut -d' ' -f1)" --enable
    systemctl status topomare-rockingest-native-client-update.timer

The timer runs daily 04:00 UTC with 30m jitter, persistent across reboot.
Subsequent ordinary reviewed direct releases refresh the unit but cannot
enable an uncommissioned timer. The operator is single-flight and observes
real PostgreSQL freeze and ordinary controls. A current deployment mismatch,
absent account, missing board, unfamiliar client output, pressure, auth
failure, changed main, or unmatched native dispatch is a visible refusal.
No choosing a different account to circumvent quota, or redeeming resets.
Pin-only source publication is genuine fast-forward compare-and-swap after
independent evidence; no blind force push.

Inspect authorized workspace GET /api/workspace/v1/native-clients,
rockingest_native_client_* monitoring metrics, and durable root status:

- /var/lib/topomare/rockingest/native-clients/status.json, drift-state.json,
  catalog-status.json, observations/* (actual per-day readings).
- /srv/topomare-hot/staging/rockingest-native-release-<identity> or
  rockingest-native-model-<identity>: exact observed and executed attempt.
- An intent without result is unsettled. active-attempt.json is deliberately
  retained across reboot if reservation, source publication, promotion or
  settings mutation remains ambiguous. Reconcile actual native, role or Git
  evidence through the normal authority before another attempt; do not remove
  merely because time passed.

The updater closes its own daily PostgreSQL fence after settled independent
qualification/refusal, before normal release. A manually opened 48-hour window
cannot be closed early; direct role activation checks it under the same host
lock. Unavailable PostgreSQL is not a clear freeze. freeze.py status reads
the actual indexed audit records.

Fresh catalogs are read for enabled and disabled registered credentialed
accounts without model turns. Official OpenAI subscription lists and API
metadata are distinguished from Claude Code authenticated zero-user-message
initialize aliases. Aliases are not exact selectable model entitlements.
Disabled accounts never enter native route selection, irrespective of
metadata. Unavailable account catalogues never become static model suggestions.
Workstation caches and actual pipeline observations from exact accounts are
separate; a different account is not proof of a hidden same-account model.

## Registered stronger-model study

Client-only releases retain previous commissioned routing if the stronger
runner is absent or comparison regresses. This is a visible pending
assignment, not successful stronger-model credit. The same daily updater
discovers candidates on unchanged client images; it does not repeat an
unchanged rejected model comparison every morning.

The separately installed root-owned rockingest.native-client-benchmark-runner.v1
manifest pins the following:

- runner and checker: separate trusted Python entrypoints, each absolute path
  and SHA-256. Only the checker receives protected reference material.
- corpus and cases: exact corpus and six frozen case-file SHA-256s
  (catalog-photo, source-number, grade-systems, approach-proof, legend-cliff,
  historical-sheet).
- budget: exact maxProviderCalls, maxCallsPerCase,
  maxConcurrentProviderCalls=1, paidApiCalls=0, minQuotaRemainingPercent>=30.
  Runner independently owns its actual durable native meter and quota reads.
- maxCaseSeconds: equal bounded per-arm opportunity. The package release
  requires fresh canary proof; a paired native allowance exceeding 18h is
  deferred instead of misrepresenting an older route as fresh.

The benchmark-qualify.py adapter invokes the real registered executable
methods select-discovery, select, run and separate check, with exact
manifest, case, selection, intent and evidence digests. It compares the
same inputs and complete individual check roster from distinct actual runs:
prior passed checks must remain passed, no new failed/held checks, no
regressing score. An aggregate equal score cannot exchange one protected
success for another. Fresh role canaries for the proposed model precede
actual model evaluation.

After an accepted independent comparison, the trusted engine-only settings
command reopens the exact account generation, current settings revision and
model-route receipts, uses ordinary change_routing and records dedicated
machine actor 69d3ee30-6377-5c08-8a60-c9e7c17e29a6 in the audit ledger.
No generic HTTP retirement bypass, owner or upload authority. All unrelated
routes, provider choices, fallback order, budgets and controls are retained.

## Locally tested

    PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="engine:workers/ingestion/src:workers/web_capture/src" python3 -m unittest discover -s ops/native-clients -p test_update.py -v

Deterministic tests cover ordinary settings-owner behavior, frozen role
identity, durable attempt markers, actual model-not-offered account partitions,
Claude alias-only metadata and independent comparison regressions. A separate
disposable local PostgreSQL smoke test executed the real freeze SQL against
the indexed production audit schema. Neither test grants native, release,
benchmark or real-host qualification. No model calls or production changes
were made by the implementer.

## Independent runtime isolation and metadata

Before any new candidate receives registered accounts, isolate.py runs the
actual engine and automation images in networkless disposable peers with
synthetic credentials only. It exercises stock environment regressions,
root/child read permissions, real child UID reaping, same-account atomic
refresh and foreign-account refusal for each carried subscription client,
and exact 4/3 client executable hashes. Its immutable receipt is bound to
the exact release plan, packaging qualification, source and role IDs;
the release validator reopens it. A failing or unproven isolation receipt
never becomes permission to mount actual credentials.

The metadata-only peer uses the stock restricted agent HTTPS network and
exact registered-account directories. Paid API credentials are mounted
read-only and used only on official GET model listings, including bounded
pagination and a complete filtered eligible-text roster for OpenAI. Disabled
subscriptions can receive metadata inspection only. Inferencing peers mount
only assigned enabled subscription account directories, never API keys or
disabled credentials. Stock child UID, namespace and seccomp requirements
are maintained in a peer without source, owner, database or host controls.
The actual structured-vision canary uses the exact stock client and selected
commissioned subscription; it cannot fall back to paid API. Stock Codex exec
does not provide an independent provider-side selected-model echo; the
receipt distinguishes exact requested native route from that absent echo.
Each call records quota before and after. Future API assignments without
a genuinely authorized metered qualification remain explicit blocked
profiles, not skipped successes.

Two successive thin engine image prefixes are normal. The active receipt
is selected from immutable image label plus actual executable realpaths
and hashes, not number of retained previous build directories. Fedora
native Claude and Grok metadata is preserved independently from actual
pipeline account observations; unproven account equivalence is explicit.

The registered benchmark checker may report independent replay pending
after a real settled native case. Such a result keeps current model routing
and permits the separately verified client-only refresh. The six-case
recheck-only command reopens exact settled run artifacts using the registered
checker, never calls the actor, and requires a fresh separately commissioned
route before applying any newly eligible assignment.

## Ordinary unattended qualification

A genuine qualified_run report requires a verified native-client release
witness, not a caller-supplied release label. For actual deployed roles
the trusted host operator may produce it from exact active image and client
receipts:

    python3 ops/native-clients/seal-unattended.py --manifest /path/source-qualified.json --manifest-sha256 EXACT --output /path/frozen-qualified.json

The independent private qualification launch must likewise produce its
actual independently verified private role witness, not substitute live
production images or reuse old result identifiers. The ordinary engine
entry remains:

    python3 -m rockingest_engine.unattended_report --manifest /path/frozen-qualified.json --output /path/actual-run

The engine independently validates its immutable installed pin manifest,
runtime revision and executable build receipt, then acquires the same
PostgreSQL 48-hour freeze before its first baseline. The exact DB start and
window identity appear in the report. A missing baseline after durable start
fails closed; restart after baseline continues the same clock and audit
cursor. A natural elapsed window records its closure receipt; an explicit
abort on the exact existing window records durable interruption:

    python3 -m rockingest_engine.unattended_report --manifest /path/frozen-qualified.json --output /path/actual-run --abort baseline_lost

Ordinary direct client image activation and engine freeze acquisition use
the same DB advisory fence. A durable client activation intent without a
confirmed closure cannot silently admit another freeze. Stock readback may
reconcile an actual already-active candidate by its exact active receipt;
an unknown prior-active activation is not automatically redeployed.

For initial operational commissioning, install the reviewed platform egress
policy (including native-client-qualification), existing Prometheus target
and updated platform alert rules through the normal Platform integration
authority, and deploy the corresponding actual API image. Direct-current
source changes alone are not evidence that deployed API metrics or alert
rules were updated. Actual timer, API scrape, alert routing and read-only
host relay must be independently witnessed before credit; no importer
admission is enabled by these operations.

For a guarded build whose engine role qualified before automation, an exact
per-role isolation receipt can be created without another model call:

    python3 ops/native-clients/isolate.py role --root STAGE --plan-sha PLAN_SHA --role engine \
      --role-receipt STAGE/engine-qualified.json --role-receipt-sha EXACT_ROLE_SHA --source EXACT_SOURCE

Then an independently selected current registered subscription can be
queried using the zero-model metadata command:

    python3 ops/native-clients/route-qualify.py early-metadata --root STAGE --role engine \
      --plan-sha PLAN_SHA --role-receipt STAGE/engine-qualified.json --role-receipt-sha EXACT_ROLE_SHA \
      --isolation STAGE/engine-isolation.json --isolation-sha EXACT_ISOLATION_SHA \
      --source EXACT_SOURCE --account-ref EXACT_REGISTERED_OPAQUE_ACCOUNT

The full two-role isolation stage reopens each existing per-role receipt
against the exact final packaging role receipt, source and image. It cannot
reinterpret an early metadata observation as a native vision/schema canary.
Executable hashing uses bounded streaming chunks and pacing; all 17 stock
environment tests (including the two actual privileged native controls)
must run without skips.

Native qualification uses only the effective agent network declared by
`/etc/topomare/rockingest/direct-releases/current.env`. Before opening any
credential-bearing candidate operation it verifies installed restricted-egress
controller bytes against the reviewed direct-current source, invokes the stock
read-only `validate` operation, and checks the exact agent network's owner,
network-policy and egress-class labels. It never modifies Docker networks or
firewall rules or substitutes a different class.

The existing authorized RockDev import-provider settings GET also projects the
bounded updater status. Its separately released Imports administration panel
shows Portuguese blocked, stale, catalogue discrepancy and affected-model
notices. The route requires the normal configure permission; no account
credentials or raw diagnostics are returned. The retired Rockingest web is not
reactivated. This operator-facing path does not require deployment of a new
Prometheus service.

### Complete API account model roster, distinct from agent eligibility

An official authenticated GET model list may include non-agent models
(embedding, moderation, speech, transcription, image, audio, and others).
The metadata-only account receipt retains **all unique approved-pattern
raw provider model IDs** from the actual bounded response in
`metadataEvidence.rawModelIds`. OpenAI's ordinary eligible text projection
remains separate in the normal `models` list; no non-agent ID can enter
route assignment, recommendation, commissioning or native dispatch through
the raw visibility list.

Metadata records `rawItemCount` (retained observed items),
`observedItemCount` (actual parsed items including a bounded excess, if
known), `rawUniqueModelCount`, `rawInvalidItemCount`,
`rawDuplicateItemCount` and `rawDuplicateModelIds` (safe duplicate IDs
only). Invalid strings are never emitted. `eligibleModelIds` is the
complete known valid eligible ID subset of retained observations;
`eligibleReturnedModelIds` and `eligibleItemCount` are the actual existing
bounded agent projection (maximum 500). The eligible roster may legitimately
be empty while the provider account has raw models.

`pagesComplete` records actual bounded pagination closure; `complete` also
requires a valid unique ID roster and no truncation of the agent projection.
Repeated cursor, bound, transport or invalid-page stop after actual earlier
pages retains those observed IDs with a typed issue, never as a complete
catalogue. Invalid/duplicate IDs and eligible truncation are explicit
issues even when pages themselves closed. If there is no usable observed
page, the catalogue remains unavailable with bounded diagnostic. Neither
partial metadata nor the raw non-agent list is a model entitlement for an
engineer or an authorization to replace a commissioned route.

A real unattended 48-hour (or manual fixed 48-hour) DB freeze is checked
before daily recovery, active-release inspection, official/client observation
or account metadata processes. A frozen tick publishes the authoritative
window identity and preserves previous visible catalogue/drift signals; it
does not open a new observation directory, renew account tokens, or run
metadata/canaries. The existing formal freeze admission and bounded
observation share the ordinary freeze host lock and PostgreSQL advisory
lease (the engine's unattended report uses the DB lease) so a new formal interval
cannot start midway through a client observation. This lock is separate
from the heavy-work and agent-board lanes. The updater's own daily
qualification window remains distinct; exact interrupted activation
readback/recovery uses the existing custody and stock verification rules.
The DB deadline/authoritative closure automatically resumes normal ticks.

### Actual heavy-work admission and no-start continuation

The updater cannot infer a free host from a Fedora board acknowledgement or
from the guarded builder's Docker storage lease. Host observations of each
actual image/catalogue peer, offline isolation/packaging and both role builds
take the same real nonblocking `/run/topomare/heavy-work.lock` used by other
heavy operators. Each updater build/isolation board claim is stage-specific;
a busy board or real lock defers **before** the immutable stage intent.
Activation retains the stock inner heavy lock (the updater does not nest it).
The build subprocess receives only the open inherited heavy-work descriptor;
the matching release adapter must validate and propagate this descriptor to
the actual guarded child so an unfinished cancellation does not release the
host lane prematurely. Closing the last descriptor releases the lock; no
explicit unlock. Do not deploy the updater half without that release adapter.

A paid subscription/native stage checks the real host lane at admission but
does not hold the heavy lock or a board slot through its light provider wait.
Its benchmark runner/independent physical checker owns its own precise
heavy-phase admission and custody. Native ambiguity is never converted into
a no-start deferral. A stock release's explicit pre-dispatch pressure
deferral can retire an updater stage intent only if none of the corresponding
stock effect markers exists. The exact old intent, if any, and typed deferral
remain under `deferrals/`; no prior receipt is deleted.

The next ordinary timer tick reopens the exact root-owned frozen
`resume-context.json` and current no-start `lane-deferral.json` against
`active-attempt.json`, checks the live prior source, signed-reader identity,
daily window, config and all preceding stage results. It can resume only
settled stages and the genuinely unstarted stage in that same daily lease;
an expired unapproved window, any unmatched intent, changed input or
unconfirmed/failed rollback remains a visible blocked condition. An already
approved source publication may proceed under its original exact closure
only; it does not commission new native work. Formal unattended/manual
qualification takes precedence over either observation or recovery.

Portable regression: actual competing file descriptions reject a second
flock, stage no-start creates no started marker, exact retry executes once,
nested stock activation and paid light work remain lock-free, inherited
build FD is restricted to the matching role command, exact pre-start stock
deferral differs from an actual build marker, unavailable Fedora acknowledgement
is not a proven no-start collision, and modified intent/expired window cannot
be resumed. Run `python3 -m unittest discover -s ops/native-clients -p
test_update.py -v` with the normal engine PYTHONPATH. No host action is
claimed by this local test.

Initial independent benchmark checks run in explicit observation mode. A
settled model comparison can be re-opened without any model invocation:

    python3 ops/native-clients/benchmark-qualify.py --recheck-only STUDY \
      --manifest EXACT_REGISTERED_RUNNER_MANIFEST

An independent checker continuation may be commissioned on the exact same
settled run identity with the optional aggregate `--deadline-seconds`
(60–86400). It passes only the remaining deadline to the registered checker,
allows its bounded settlement margin, and never launches another actor or
returns acceptance for an incomplete recheck. No new physical side may be
started unless the registered checker admits it within that budget. Use
the actual protected board lease and retain custody of any active or
uncertain physical side; never retry the native request. Automatic use of
this continuation must await the checker’s typed physical-custody result.

### Fresh workstation Codex catalogue

The Fedora relay first uses the **installed** Codex CLI with the actual
existing local login and the ordinary stdio app-server metadata protocol:
initialize, initialized, account/read with refreshToken=false, followed by
model/list with includeHidden=false and every bounded nextCursor page.
No user message, thread, turn, tool, quota redemption, account enrollment,
API key, profile copy or standalone inference endpoint is used. The
process has a disposable empty working directory, minimal environment,
12-second response deadline, bounded bytes/pages and its own process
group; it is reaped before removing scratch. The relay only reports
validated model IDs, offered effort levels, local login confidence,
client version and timestamp; account fields, provider response text and
stderr never leave the probe.

A native list is accepted as complete only on a positively reported
local ChatGPT login, matched request/response IDs, valid unique visible
model IDs and complete explicit pagination. If the native probe fails,
the original local cache is an **explicit** fallback with its own version
and fetch time. A stale, incompatible or unavailable cache cannot stand
in for a fresh list. A valid workstation native observation has
modelsSource=runtime_native (fallback local_cache), accountRef=null;
neither proves identity equality with either commissioned pipeline
account. Continued discrepancy alerts distinguish visibility from
same-account availability and do not change routing by themselves.

### Registered daily comparison and current image receipts

Use a separately reviewed, versioned root-private registered corpus at
`/var/lib/topomare/rockingest/native-clients/registered-daily-vN` (N is the
actual admitted bundle version, not a mutable "latest" directory).
Configure benchmarkManifest to its canonical
`registered/manifest.json`; the stock bootstrap reopens the exact sibling
`corpus-registration.json`. Do not copy just the manifest into /etc or use
the one-off controlled-study operator/meter as the daily comparison.

The shared immutable role receipt index lives separately at
`/var/lib/topomare/rockingest/native-clients/qualified-images` (root 0700).
The registered corpus must name this exact directory. After normal initial
release verification, index the actual retained activated qualification:

    python3 ops/native-clients/register-role-receipt.py \
      --stage ACTUAL_RELEASE_STAGE --manifest ACTUAL_REGISTERED_MANIFEST \
      --qualification-sha ACTUAL_QUALIFICATION_SHA \
      --activation-sha ACTUAL_ACTIVE_RECEIPT_SHA

This does not qualify/build an image or fabricate an activation. It reopens
both original role receipts from the exact activation-bound qualification,
current source and stock active receipt, current environment and actual
immutable Docker image records and running engine. It preserves original
role receipt bytes under their immutable image ID. The ordinary updater
automatically does the same after each independently verified client-only
or combined client release. Model-only work can therefore use its exact
current engine receipt without a manual mapping; a missing or mismatched
receipt remains a hold. Future independently reviewed corpus versions use
the same index. A corpus without a full independently measured three-source
physical replay registration cannot give candidates credit for unmeasured
checks, and cannot authorize stronger assignment on missing/held evidence.

The initial daily-runtime code follow-on has a distinct actual engine+API
activation receipt, with the already-qualified BBA automation role
retained (dormant). Its engine inherits the original BBA native package
layers. Index it using the same command with:

    --prior-stage /srv/topomare-hot/staging/rockingest-native-release-bba46bfd-v10

The helper reopens the follow-on plan, materialization, qualification,
role receipts and actual active stock engine+API receipt; it also reopens
the exact predecessor V10 activation and both original native package
qualifications pinned by that plan. It checks the actual immutable image
IDs and engine inherited layer/config/label lineage, current source and
pins, both independent engine runtime probes and unchanged old native
package hash, actual API proof and live engine/API, and retained old
automation. The indexed new engine is explicitly an inherited role proof
with original buildReceipt, source/image identities and all provenance
hashes, not a newly invented native package build/canary. BBA automation's
original bytes remain exact. The stock registered engine admission can
then reopen that proof and independently check actual image and Git
toolchain as usual. Missing prior/candidate receipts, mismatched lineage
or activation remain held.

### Pending provider comparison is not "no stronger model"

Registered corpus selectors may return `candidate_pending` when a concrete
observed candidate or assigned route cannot yet be compared using genuine
account-bound entitlement, vision/effort evidence and a supported subscription
quota/canary comparator. The selection/qualification receipt retains a typed
opportunity list and per-enabled-account catalogue coverage. An enabled but
unassigned account is informational catalogue coverage, not an invented
incumbent or permanent blocked route. Neither pending nor a lower capability
tier licenses a model change. The currently implemented controlled comparison
uses the genuine OpenAI subscription route only. Other provider opportunities
remain visible; no silent provider/API fallback or API spend occurs.

A model-only pending discovery refreshes ordinary catalogues but returns a
visible blocked state without commissioning or invoking the native benchmark.
Client-only release remains eligible after its independent isolation/assigned
route checks with the existing model assignments retained. If a genuinely
measured model change qualifies while other observed opportunities remain
pending, the accepted assignment is preserved and the visible status still
reports pending comparisons. The exact independent six-case gate is unchanged.

### Guarded daily engine cache-only / native stream publication

New daily client generations no longer ask BuildKit to compress/push a
complete Node payload image. A new exact candidate plan records its uniquely
plan-bound, three-file stock installer context (Dockerfile, official pins,
installer). The installed normal guarded builder first executes the stock
installer using `type=cacheonly`, with the ordinary heavy-work lease,
stock storage admission, pressure and bounded build watchdog. An existing
unattributed cache hit does not constitute a completed stock install.
Only an exact completed RUN and its ordered two completed input roles
(pinned immutable Node FROM, solve-local no-input context) and one actual
rawjson stdout installer receipt, independently linked to the settled guard
log/exit and exact candidate pins, can create `engine-cache-seed.json`. No registry image or
native qualification is inferred at this point.

Under a separate stock guarded operation, the shared streamed exporter
requires an independently completed, explicitly cached RUN before reading
any rootfs tar. The native RUN's complete command must equal the verified
Dockerfile (including the daily plan-bound scope ARG/test); its exact FROM
and ordered context parent must each be independently completed. BuildKit
uses a local-context session identity in its solve graph, so the RUN and
context vertex digests can legitimately differ between the original cold
seed and later export. They are **not** compared for equality. The actual
base operation/immutable reference, complete RUN command, and all three
root-owned context leaves must match; context roster and input bytes are
reopened before and after export. No additional RUN or ambiguous parent,
incomplete dependency, changed command, uncached terminal or installer log
on the cached RUN is admitted. The prior and current vertex/graph
identities are retained independently in `nativeRunIdentity`,
`priorNativeRunIdentity` and `cachedNativeRunIdentity`; the raw stock
logs remain pinned, and the current `cacheVertex` is not relabeled as the
prior RUN.

It uses the same signed context and pinned Node base, bounded paced
filesystem stream and deterministic native-only compression. No rootfs
unpack, complete Node-image export or second cold installer is authorized.
The durable `native-layer-checkpoint.json`, exact stream receipt/progress/
exit and filtered gzip remain private, with compressed and plain digest,
actual stock native receipt and member verification. Any cache miss, stale
context, foreign path, wrong receipt/link/bytes or incomplete stream holds;
do not blind re-run after an interrupted export or a missing/uncertain
guard closure. The stock guard and 4 MiB/s aggregate pacing are retained.

A third guarded operation independently reopens the same exact gzip on a
protected file description, verifies all actual native input hashes, paths,
receipt and digest (including the exact pretty stock receipt file hash
independently bound to the compact cold stdout object and all its actual
executable hashes), then uses the shared mTLS registry publisher to append
one verified OCI layer to the exact currently retained engine base. It uses
the actual base config/diff-ID lineage and all retained descriptor HEADs,
never fetches inherited base layer bodies. It publishes only exact immutable
config/manifest/layer; a conflicting target tag or ambiguous temporary
upload abort is not resumable. Equal retained bytes can be reconciled
without re-installation or a second image exporter. Its real
`engine-stream-publication.json` provenance is
`verified_streamed_oci_package`, **not** a BuildKit image result.
Older completed cache-seed/stream checkpoints can be reopened without
rewriting their bytes only if the original raw logs independently re-prove
these graph and stock-install bindings (older stream receipts also retain
their original same-vertex requirement). An authentic legacy
`engine-payload-buildkit.json` may still be reopened
with the exact prior registry proof; it never starts the old exporter for
a new generation and cannot coexist with the new cache seed.

A typed known pressure defer at a verified seed, stream checkpoint or
settled publication retains its exact receipt and already-started intent
as a distinct checkpointed v2 deferral, not a never-started claim. The
next same-window updater tick can continue the exact unchanged plan; it
reopens every preceding proof before any next guarded phase. Unknown
dispatch, partial stream or unknown upload remains held; no custody,
deadline or native budget reset. Ordinary non-root no-network runtime
qualification, separate role isolation, actual route canaries, independent
model decision and normal retired-worker/freeze/activation guards are
unchanged. Do not launch the inner stream helper directly; the stock
`release.py build` owns its actual storage/host-lease admission.

The ops-only follow-on must carry the precise source-pinned files
`daily-engine-stream.py`, `stream-export.py`, `stream-publish-core.py`,
`native-layer.py`, `registry-base.py`, both Node base metadata files,
`release.py`, `release_runtime.py` and `update.py` in the ordinary
reviewed direct-current source. The generic stream publisher's byte-identical
core is shared with the one-time V10 operator. All helpers are reopened
against the exact candidate tree before use. This code changes no role
runtime/installer source or schema, and supplies no production credentials.

Focused portable regression:
`python3 -m unittest -q test_daily_engine_stream test_release test_update
test_native_layer` from ops/native-clients with the ordinary engine and
worker PYTHONPATH. The controls exercise actual stock rawjson seed parsing,
legacy/new stream scope, actual V9/V10 parent graph projections with two
different RUN/context digests, changed command/parent/terminal/log negatives,
cold source-context construction and three guarded
phases, exact checkpoint reuse without replay, independent tar verification
and checkpointed pressure deferrals. These are local tests; actual future
cold-cache host qualification is distinct from V10's real retained cache.

The first package role is admitted from exactly one actual V10 publication:
the independently verified cached streamed OCI publication, or the explicitly
attributed hosted stock-package artifact if the local cache export stopped.
The hosted alternative binds the exact reviewed Actions source/workflow/run,
artifact digest, independent host tar and stock receipt verification,
publication manifest/config/final diff ID, and the real V10b failure bytes.
It never claims a completed BuildKit cache image. The cached alternative
keeps its unchanged three receipt pins; the hosted alternative keeps four
distinct manifest/admission/verification/publication pins. Both require
ordinary immutable native role qualification and successful activation; V9
never authorizes a role or predecessor. Follow-on and inherited role indexing
reopen those original receipts without rereading the large package. Missing,
crossed or replaced evidence keeps the daily role unqualified.

The stock Docker role key is `automation`, while its unchanged native
package/runtime receipt uses `auto_patch` with UID 62010. Role indexing
checks that actual package role name and retains the previously admitted
`automation` alias only with the same immutable image, UID and three-client
roster (also on inherited verification). It never rewrites the original receipt or treats it as an engine receipt.

### Account-bound native comparison evidence

The daily qualification reader verifies each incumbent and proposed model against
the same enabled subscription, credential generation, authenticated native profile
and exact provider-specific settings. It records the concrete catalog separately
from aliases or workstation metadata. OpenAI uses complete native app-server
pagination and every explicit account quota bucket/window (including secondary
limits); no missing window or rollover is invented. An older role lacking the
strict-pagination helper uses an independently bounded stock app-server traversal
with the same credential scope, not a claim that the older role has been updated.
Before a source-free canary, a fresh scoped quota observation must establish
strictly more than 30% remaining for every presented account window; unknown
identity, conflicting/missing quota, expired observations or reset times defer.
The before observation, native response identity and post-observation remain
separate evidence. A settled optional candidate refusal does not invalidate an
otherwise qualified incumbent; an ambiguous admitted call cannot be retried.

Claude can be compared only with an actual same-account OAuth control catalog
(concrete model IDs, deduplicated aliases), matching native model echo, and a
complete stock Usage screen containing the current-session and all-model weekly
windows plus visible model-specific limits. A workstation alias or statusline
that appears only after a model turn cannot authorize a new turn. No such
production Claude route is presently commissioned; synthetic parser controls are
not entitlement or canary receipts. Gemini native model options are metadata,
not account-bound entitlements; its tier summary does not expose all underlying
windows and the registered engineering wire has not commissioned its native
thinking settings. Grok historical turn token usage is not a plan quota and an
unbound model roster is not an entitlement. Both remain observable but cannot
authorize stronger assignment until those independent proofs exist. See the
[Claude statusline](https://code.claude.com/docs/en/statusline),
[Gemini quota guide](https://geminicli.com/docs/resources/quota-and-pricing/) and
[Grok native sessions documentation](https://github.com/xai-org/grok-build/blob/main/crates/codegen/xai-grok-pager/docs/user-guide/17-sessions.md).
No new account is enabled, no API inference fallback or quota reset is permitted.

The add-only registered daily V4 successor is reproducible from the previously
sealed V3 archive by `build-registered-comparator-v4.py`. It keeps the six
same frozen inputs, independent checker, V5 source mapping contract and per-arm
25 attempt limit. It creates a distinct private authority/meter; no historical
usage ledger is reset or copied into a falsely empty predecessor. Every actual
reservation observes its own native account quota, including observations at
the same call count after a refusal. The whole pre-observation plus actual
stock dispatch is serialized within the shared campaign lock. Its runtime
manifest retains the historical base commit and names every changed or added
operator file by old/new digest and the verified qualification source commit;
it does not represent the overlays as the original historical commit.
Cross-provider opportunities are separately visible; a candidate that is not
independently commissioned for the same role/tasks cannot replace an incumbent
by changing its credential or provider label. The original V4 same-account enrollment was not authority to silently rewrite
cross-provider assignments. The explicit successor below adds a distinct
existing-route order proof; it does not alter the separate controlled human benchmark.

The explicitly tagged `cross_provider_existing_routes` comparison is a
different schedule opportunity. Both members must already be commissioned
subscription choices covering the identical task and image-role roster. It
cannot change an account, inherit the incumbent's effort, or rank two model
families by version number. It binds both per-arm native quota/canary profiles
and the exact separate account credentials; each actual broker sees only its
one credential. Measured nonregression yields
`crossProviderComparisonEligible` but preserves the existing assignment until
the normal settings owner and release validator recognize an independently
authorized order transition. Current live assigned roster is OpenAI only, so
the cross-provider pair is unattempted, not a failure or an entitlement.
### Durable official package units (new daily plans)

The normal timer, exact current source/role plan, frozen window and
publication/assignment gates remain the authorities. New plans no longer
need a BuildKit installer cache or a full-rootfs tar export: ordinary
release.py build --role engine invokes daily-package.py through the
stock storage/pressure guard with the actual shared heavy-work lease.
Pre-existing legacy cache/export stages retain their exact source-specific
helpers and receipts, never silently upgraded to a new attempt.

daily-package-spec.json binds the immutable plan, source commit/tree,
stock installer, pins, official Node manifest/config and the maintained
stock JS unit API. The same source includes an optional unitProvider
argument and separate unit CLI; normal install/verify and their prior
receipt contracts are unchanged. The first controller-only migration
may retain an already qualified older role image only under the exact
reviewed old/new installer SHA pair in installer-lineage.json, unchanged
native pins, true old image source ancestry and actual readback from the
unchanged live engine CID of both installed installer and pins hashes.
Other installer changes require ordinary role qualification, not an
ops-only assertion. No runtime JS string patching is used.
Every official main/glibc/dependency archive is acquired individually
from its exact registry URL, bounded by its pin, with SHA512, SHA1 and
SHA256; interrupted input is not accepted as a package. Completed archive
receipts and private file identities survive WABP yield. Each stock
install rechecks both official package hashes independently. No auth
files, provider traffic, production records or source imports involved.

Engine provider units run one at a time in the exact official Node
linux/amd64 runtime with no network and only read-only verified archive
and installer inputs plus its private output. Actual completed stock
stdout and closed container identities bind each selected provider.
A separate container per provider is deliberately bounded to a slow,
independent installer (not rapid start/stop polling); completed providers
never start again. The child records its exact PID/starttime before
dispatch and refuses to start if the parent has gone. A deterministic
gzip frame covers each provider's tar records, then
a final exact receipt/aliases frame closes the single logical tar.
Published gzip bytes are still independently re-opened via the
complete native-layer verifier; original rootfs and unrelated paths
are never exported. All archive/frame/assembled writes record a durable exact writer intent
and prepared hash/size/inode before rename. Killed incomplete writers
are only retired after actual writer closure; prepared bytes are
reopened and verified even if killed between rename and final receipt.
An interrupted install with no actual successful terminal receipt is
never counted; exact child/name/CID reads must prove it closed before
its partial directory is retired. A genuine terminal stock stdout
receipt can complete its local result marker without another run.
assembled.json retains the complete compressed artifact if the first
full verification is interrupted. Pressure retains
earlier unit/frames and postpones the exact stage, not a fake
never-dispatched claim. Unconfirmed receipt, source, identity, guard or
partial closure fails closed and is not automatically retried. Guard
pre-admission refusal must be the actual sole stock pressure admission
result, not a child error.

Automation can reuse an immutable, actually qualified older registry
base when the real ancestor source differs only by approved
native-ops/docs/pin paths and its complete stock runtime recipe is
identical. The bounded registry build updates its real source bundle
and Git checkout, installs only the approved three provider families
from the same verified tarball store, with network disabled, and
publishes by registry digest (--push, no full-base --load).
Every inherited rootfs layer and runtime configuration remain pinned;
actual nonroot smoke also verifies exact source checkout and stock
native receipt/executables. A genuinely incompatible or unproven
prior runtime uses the existing ordinary full stock build, never a
relabel. It cannot claim the thin proof. Retained BuildKit cache can
preserve intermediate compatible automation steps; a guard-closed
retry requires no published tag or build metadata. No unconfirmed
push retry.

The final engine publication has provenance
verified_official_package_units, not a BuildKit cache result.
Independent full layer verification is recorded against the exact
verified local inode/size/mtime/ctime and package receipt. Resuming that
unchanged file never rehashes a completed 560MB verification. The
registry journal records each exact UUID, opaque same-registry Location
(including query), confirmed offset, next byte range, and preceding
record hash. Pressure or lost PATCH/PUT acknowledgement reopens that
actual session, not another guessed upload. A definitive 404 on the
exact session plus authoritative digest HEAD absent is recorded as an
expired session and permits a different fresh UUID under the same
candidate. A lost initial POST ACK or crossed/ambiguous range is held;
no broad enumeration, silent retry or Location logged publicly. The
old stock registry core and complete content-addressed final
readback remain, nonroot
role smoke, source/role qualification, isolation/canary, benchmark
when applicable, retirement and rollback checks remain. Compatible
automation publication carries its own exact provenance. No new
provider entitlement, model or auto-import activation is granted.

Resume uses the ordinary timer stage/resume_lane_deferral with the
exact package checkpoint (plan/spec hashes), releases the lane after
normal closed pressure stop. A killed outer timer may reopen exactly one
official packaging stage against its original immutable intent and
candidate/current baseline, only after reacquiring the actual lane.
Conflicting native, other or legacy stage intents never authorize it;
a known unresolved packaging failure is a durable visible hold.
An already completed role smoke is reopened by exact immutable
role/publication receipt without rebuilding. The private package staging root is
retention/recovery evidence until the normal signed release and
role index are confirmed or an independently closed refusal retired.
At that boundary exact task-owned native payload cache, per-provider
installed files/frames and transient Git bundle may be removed, retaining
immutable plan, unit/assembly/publication/role receipts and installed
image/rollback references. Never delete an active lease or another
stage. First full compressed verification is still a whole-layer operation;
subsequent publication retains the verified bytes and confirmed
server offsets. A compatible automation RUN may need to read a cold
retained base, and unknown interrupted stock build/bundle custody
holds instead of inferring success. If actual pressure always closes these later
phases, report the hold; do not claim host-qualified progress from
portable fixtures.

Portable controls: python3 -B -m unittest test_daily_package
test_daily_engine_stream test_release test_native_layer test_checkpoint_files
test_resume_upload from this
directory, plus normal updater tests in its existing Python environment.
They do not install native packages or exercise production host/inference.

The independent release verifier and ordinary settings owner require a
within-account changed-model comparison to preserve the exact incumbent
provider, opaque account and reasoning settings. A new provider/account/effort is not measured as a same-scope
stronger model merely by giving it a different route key. This does not
alter the ordinary client-only update or commission an unassigned route.

An eventual approved cross-provider settings transition is an order change,
not a replacement of an incumbent credential. The normal owner will accept
only an explicitly selected already-existing pair, with the independently
qualified six-case result, fresh two-role receipts on both routes, the still
current exact account generations, and both concrete singleton account choices
already present in every affected task. It swaps only the incumbent primary
and selected existing backup, retaining the entire prior choice set and other
preferences. An already-primary peer is a no-op; ambiguous/generic account
choices, changed task scopes, reverse direction, missing proof, and duplicate
choices hold. The current release comparator reports score-only evidence;
this early score-only enrollment remains off until the release validator
independently admits this new tagged transition against the active policy.

### Explicit cross-provider ordering authority (successor)

The registered selector now obtains direction from each actual commissioned
task's current primary/backups, not route-key sorting. The ordinary authenticated
registry observation includes the full task policy hash, primary count, and
ordered choice hashes, with a route key only for a unique exact singleton
commissioned subscription. These values participate in the assignment digest.
Both arms must cover the identical tasks and roles, and the existing incumbent
must be primary while the other exact choice is a backup in every such task.
Absent/ambiguous preference, changed policy, both already-primary peers, and
mixed directions remain pending; no extra account or new route is commissioned.

The explicit selected targetOrder records each prior and resulting ordered
choice-hash roster, indices and policy digest. The registered runner rechecks
the independently bound current order, both original canaries and candidate's
new exact-role, same-account native canaries and quotas before spending. The
release validator independently repeats those checks and requires all six
frozen case pairs nonregressed, with at least one strictly improved independent
score (equal cross-family scores do not establish a stronger peer). The
ordinary settings owner recomputes the selected order from its current locked
configuration and compares it to the target, then swaps just those existing
choices under normal CAS. It does not drop a prior choice, change an account,
change model/effort, or rewrite other task settings. No automatic transition is
possible on legacy assignment evidence without the scoped order proof. This
new contract is inactive until the corresponding owner runtime and registered
runner/release validator are actually qualified and installed.

The maintained strict old-stock native catalogue reader rejects incomplete,
cyclic and duplicate paginated results; an older runtime's convenience list
is never declared exhaustive. Distinct explicitly named native quota
buckets remain distinct even when their current windows have equal values.
Only a duplicate observation of the same actual bucket is coalesced.
The ordinary daily Gemini observation uses its own enforced OAuth-personal
and never-overage settings and still provides metadata only, not native
comparison authority. The optional stock worker pagination and Gemini
subscription-dispatch hardening are separate runtime changes, not required
to infer entitlement or authorize the current daily comparison.

The first owner/installer-code follow-on carries an explicit changed
engine module and installed JS overlay with its own actual networkless
stock verifier compatibility proof against the retained native package.
The dormant BBA automation image still uses its own exact old installer
and package receipt; daily observations reopen both roles' actual
installed verifier and native pin bytes and retain that role-specific
lineage. The source transition does not claim new worker modules on
automation; a future true worker change needs its own qualified runtime
code release.

The credential-free, networkless immutable role version probe runs in
topomare-work-light.slice with CPU shares 128, in addition to its
existing memory/PID/time caps and the caller's real heavy-work lock.
The role's installed verifier lineage and observed bytes remain unchanged.
Both daily observation and unattended baseline sealing enter that same
single slot inside the role probe and use the shared host start-pressure
guard (current kernel PSI, fresh protected pressure and WABP) before
even inspecting Docker metadata. A busy or failed start guard returns
the ordinary no-start lane-deferral receipt (exit 75) and does not
seal a partial unattended manifest.

Immutable role pulls retain the normal storage guard and actual heavy-work
FD. The supervisor checks the shared in-flight pressure guard every second,
including current kernel PSI, and cancels only the unique matching Docker
CLI descendant (exact executable, immutable pull arguments, process start
and pinned PID handle). It never signals the daemon. A closed pressure stop
defers; an unresolved child retains its guard/lease and blocks another pull.
A complete exact local immutable ref is reopened without a second transfer.

### Complete model opportunity walk and native defaults

The registered discovery response now lists all bounded distinct eligible
old/new pairs, not just its first suggestion. The daily model-only scheduler
persists the walk, skips exact durable terminal or independently waiting
pairs, and launches the next fresh pair. An uncertain native attempt blocks
new admissions; no refresh or retry fabricates settlement. At most one
zero-native checker recheck is performed when no fresh eligible pair remains.
The exact current pair identity binds the old route, selected account
generations, both immutable role images, configured settings/default basis
and pinned runner; unrelated account/route changes no longer reset new
measurements. Legacy exact prior identities are checked in addition. Older
runner responses lacking the complete roster retain an explicit incomplete
coverage status. The freshly commissioned selection must still contain the
chosen pair, even if it is no longer the first proposal.

A concrete authenticated provider ID with a strictly newer recognized
numeric generation is a comparison candidate even if its tier is not ranked.
Equal-generation unknown tiers remain pending. Actual earlier d50 metadata
has GPT-6.1 Terra (reported default low) and GPT-6 Astra (medium); these
historical catalogue rows are metadata only. Empty saved reasoning settings
remain empty in canary, benchmark and settings owner writes. OpenAI's pinned
native ephemeral thread/start response must report the same exact configured
model and default effort as the authenticated catalog, with no turns, no
user prompt and same account/profile/generation. This is configured-session
evidence, not per-turn inference telemetry. It is paired with the ordinary
actual vision/schema canary and quota receipt; null, failed, crossed or stale
configuration responses cannot authorize a default-mode comparison. An
incumbent's ordinary client-only canary can still qualify when optional
default-mode evidence is absent. A new default-mode comparison requires its
own valid response before native dispatch. The independent release gate and
normal settings owner separately bind both proofs; no effort is invented or
written into an empty configuration. See the pinned native protocol
https://github.com/openai/codex/blob/rust-v0.174.0/codex-rs/app-server-protocol/schema/typescript/v2/ThreadStartResponse.ts.
Cross-provider mere equal results do not reorder existing choices; a
nonregressed tie can qualify only when both actual authenticated catalogs
also provide exact observed chronological release dates establishing the
newer model, independently repeated in candidate evidence. Otherwise a
strict independent score improvement is required. No new accounts or
provider fallbacks are authorized.

Registry role lookup uses the installed private registry trust directory through
the existing authenticated Registry client, not the BuildKit global trust
store. Only an authenticated manifest HEAD 404 means an optionally absent tag.
On a present tag the actual manifest is read by exact digest and its bytes,
digest, content type and schema checked, then the tag is checked again. A
changed tag, authorization/transport failure or repository outside the
declared engine/automation role roster is a hold, not evidence of absence.
The immutable digest is subsequently used by the normal guarded image pull
and role verifier; registry readback alone is not qualification.

Final integrated registration retains the immutable V3 archive and its
original regression claims. The V4.4 successor adapts only its unmounted
selector test fixture to the intentionally stronger account-binding and
generation rules, not its independent checker or meter/custody controls.
An offered concrete model whose generation cannot be established remains
explicitly pending (a known alias or explicit nonvision offer is not a
candidate). The exact old and successor embedded test modules run against
their respective hash-pinned runtime trees; they are not model evidence.

### Explicit WABP requests before an Active claim

The Fedora board relay evaluates explicit WABP shared/heavy release-lane
requests in Messages while holding the same board flock used for Active
admission. A genuine pending release ask blocks the updater's next safe
acquire/renewal even before the requesting agent has an Active line. A
contemporaneous grant to the exact named requester may establish its task
anchor (such as PR #263), but another sender's grant cannot complete that
request. A conflicting Active claim by the same requester/task is counted
once. Matching affirmative same-sender release completion, actual lane
handback or withdrawal clears the request; a future promise, crossed task,
recipient mention, generic fixture/window discussion or stale timestamp is
not such evidence. A later distinct request requires distinct resolution.
Keep actual handback/withdrawal in Messages for durable historical
resolution even when the rolling Done list is shortened; do not expire
an explicitly unresolved release by age.

During route qualification, the updater holds the board lease and the host
heavy-work lock until the isolated role process settles. A WABP request
closes admission to the next dispatch. A provider response already in flight
may finish. A blocked renewal preserves the owned board line, and the relay
acknowledges its release even while WABP is queued.

The local regression retains the actual Dec 5 20:47Z request/grant and
20:50Z Active claim, the earlier 20:20Z PR262 handback and three genuine
historical request/handback sequences. The full locked board read and
read-only queue/handback projections are separately identified; the
20:47-to-20:50 gap blocks the queue-only projection, without making
completed older Messages permanent conflicts. No actual #263 completion
is inferred from that observation.

### Cold automation fallback when there is no authenticated compatible role

An absent retired automation image is not a usable runtime base. The ordinary
updater keeps the compatible immutable role path whenever available. A genuinely
new cold attempt instead seals `automation-cold-checkpoint.json` against the
actual release plan, source/tree, stock Dockerfile and native pins. It uses the
stock direct-release source archive and single-main bundle under the ordinary
storage guard. Nine checksum-pinned HTTP ADD vertices (one at a time) and the
ordinary dependency/build prefixes are cache-only guarded solves. A prior
successful solve does not assert future cache residency. Per-stage growth
bounds distinguish individual source inputs from Python, distro and OCI output.

The final full stock image is built on the shared guarded builder to an OCI
directory, not --load or an unproven BuildKit registry trust path. The mTLS
registry ingress checks the exact export's manifest/config/architecture,
descriptor sizes and single runtime roster, and transfers one missing layer
under the normal storage guard, with a digest/identity checkpoint and the
maintained confirmed-offset UUID journal. Existing exact registry blobs are
reused. A complete manifest/config is published only after all layer HEAD
proofs; the real immutable pull and stock nonroot offline role checks still
run before canaries or activation. A completed prior exporter without its
durable receipt, any actually dispatched canceled final exporter (even
when no metadata or OCI output paths exist), unknown upload session or
changed target is held for reconciliation. Only a proved never-dispatched
admission refusal can retry the final exporter; completed stages must
reopen their actual successful guard exits. Legacy unconfirmed full-build
intents are never implicitly converted into this new attempt.

If an isolated stock remote source solve is genuinely stopped with kernel I/O
full pressure >=8, the next continuation may choose a distinct verified
local-input recipe. The exact original failed solve is retained. The nine
reviewed stock Docling/npm HTTP inputs are fetched independently at bounded
pace under the stock guard, via the upstream TLS endpoint, and each complete
archive/file SHA256 and immutable identity is verified. Only the original
checksum ADD instructions are changed: same exact bytes, destination and
root:root 0600 initial file mode, with observed upstream mtime. The subsequent
stock model chmod, npm extraction/deletion, installation, source import,
and unprivileged offline runtime checks remain intact. The derived recipe,
input receipts and original source recipe are separately attributed; it is
not represented as a cache hit or an unchanged full image. An unfamiliar
remote source kind or digest mismatch is a hold. On either graph, an actual
pressure deferral or bounded active slice end retains the same immutable
checkpoint and normal scheduler reentry; the 48-hour freeze and retirement
rules are unchanged.
