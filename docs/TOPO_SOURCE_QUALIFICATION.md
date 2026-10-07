# Topo source qualification (2026-09-26)

## Production extraction layout and source verification (2026-09-29)

At 15:40 UTC, clean local main commit
`49e66e9ad854ac41e339792b23b3270ba352c772` was directly released with only the
web and ingestion image roles. The original preview and AI review have separate
scroll areas side by side; extracted tables and text occupy a separate full-width
scroll area below. Queued AI review status remains inside the review pane.
Preliminary parser findings are not presented as reviewer feedback.
Actual-application Chromium checks cover independent wheel scrolling, focus,
mobile stacking and the absence of preliminary boxes. The public HTTPS HTML,
JavaScript and CSS match the native web container byte for byte.

The source preview and AI review now each use 88% of the desktop viewport
height, with a larger cap for reduced browser zoom. The full-width extracted
table uses up to 72% of the viewport height. Narrow layouts give each stacked
source and review pane 75% of the viewport height. All three retain independent
scrolling. An actual-application Chromium fixture checked desktop, narrow and
40% zoom-equivalent viewport geometry, scrolling and zero unexpected requests.

The worker now stores an append-only machine verification receipt for large
source files. Its exact binding includes the run, document, expected digest,
path and file identity. Unchanged files reuse this receipt between slices;
replacement, metadata changes or changed bytes require fresh verification.
File identity is also checked before page artifacts, checkpoints and completion.
Small inputs, per-blob checks and final original-byte/source-gold verification
retain their checks. Sixteen behavior/worker tests, eight streaming/IO checks
and one actual PostgreSQL runtime test pass. See
`INGESTION_SOURCE_VERIFICATION.md` for the binding and limits.

No migration or security/resource policy changes were made in this release.
The API, database and gateway image and container identities were retained;
service reload restarted the same healthy API container. The selected native
ingestion image is
`sha256:acf5ab2ee324b8fe8ac0b1d568212dd2016846d3e6748ad84742ba12726a3513`.
The release receipt is `source-scroll-verification-release-20260929.json` in
the qualification workspace. These commits are clean local main checkpoints;
canonical repository publication remains pending.

At 15:45 UTC, Cabo's native run was processing with 99 of 121 pages complete
and an unexpired lease. Its first new slice still needed the full archive check;
receipt reuse was not yet observed. The model, retained-pass proof and RockDB
source-copy watchers were confirmed running. Full production passes, source
comparison, genuine browser review/approval, v2 download and the subsequent
2020 conflict exercise remain required. This release does not establish Cabo
acceptance.

The first native archive verification receipt was stored at 15:50:02 UTC. A
subsequent read verified its schema, run/document/digest/path bindings and file
identity. Reuse across a later native slice is still to be observed. The tested
code was published to isolated branch
`codex/cabo-qualification-maintenance-20260929`; draft PR #1 targets `main` and
explicitly records the remaining production gates. Canonical main remains
`eb6933315317e64b7db25d8431fbd0736ad880b3`.

## API memory recovery and native receipt reuse (2026-09-29)

The retained API image exited twice with JavaScript heap exhaustion while Cabo
was at page 100; it had not reached a native topo job. An isolated read of one
source workspace succeeded, but four concurrent reads of the same sealed
workspace reproduced the failure under the API's 512 MiB limit. The API fix
coalesces identical authorized reads, serializes different large reads, and
calculates the existing JSON-normalized review fingerprint without cloning the
entire evidence set. It does not change the review fingerprint or permit a
read to bypass Platform authorization. Twenty-two focused source/auth tests
and eight digest-equivalence tests passed.

A read-only probe against the same production Cabo document and 100 completed
pages ran four identical reads through one native load, then four distinct
reads in sequence. Both completed within 512 MiB and the prior source revision
remained unchanged. This bounded probe does not establish memory use for the
final 121-page workspace; that remains part of production qualification.

Clean local main commit `b2b151cff6deef882f9cc0998626094ebe791b55` was
released with only the API image role, no migration or resource/security
policy change. Its image is
`sha256:deb49315048d8f953dd869b81af15ea40e4faf5046f1a95c3d69de7551d751f9`.
The web, ingestion, database and gateway identities remained in place. Eight
native topo/Core/source-copy modules match the preceding API image byte for
byte. The failed temporary proof, source-copy and model-scheduling watchers
were reinstalled against the verified new API image; their prior scripts remain
sealed in the root-owned artifact directory. All three were running at
16:50 UTC. The model job is still gated on all 121 source pages.

At 16:46 UTC, Cabo had completed 101 of 121 pages. The source verification
ledger still contained exactly one verified receipt, created at 15:50:02 UTC,
with valid source bindings. That confirms native reuse across a later slice.
The native topo job and both production model passes remain pending; no Cabo
approval or Catalog proposal was made. The API fix is in draft PR #1 with the
qualified source tree `ed11813c61c5b5aefeeda7281a42687f0d6a5eba`.

## Machine continuation (2026-09-29)

At 10:59 UTC, production Cabo's exact run
`ee74c735-c87c-41bc-ae29-36f095750f0f` had 94 complete pages and an unexpired
lease processing page 95. The source digest remains `c6bfbf52a390c77c7a02fa37b37d62421e5eef33041d920e72c043afad1f53c3`.
No native Cabo topo job exists yet. Native ingestion continues with its existing
2,048 MiB reservation, host admission, I/O pacing, quantum and lease policies.

The internal command in `ops/topo-qualification/` schedules one source-specific
machine job only after all 121 pages finish. It calls the released native
`enqueueTopoRecords`, verifies the fixed document/run/digest and 862-row inventory,
and preserves existing jobs. Nine focused tests pass. A real read-only check
against the completed QA source rehashed the original and verified the stored
page, row and image bindings, reusing its successful job without review writes.

Three bounded root-owned temporary services are active on the production host:
the source-completion/model watcher, the retained-pass proof watcher, and the
RockDB source-copy receipt watcher. The model worker remains the existing
background heavy-lane worker. The proof watcher runs the full original-byte and
independent-inventory verifier only after both native passes succeed. These
machine actions grant no human review, Final Stamp or approval authority.
The activation receipt is `cabo-machine-qualification-continuation-20260929.json`
in the qualification workspace's `production-browser-output` directory.

Normal file-based Docker checks now work without a socket permission change.
Direct session checks in the retained real Firefox profile returned
`401 authentication_required` for both Rockingest and the canonical Hub. Normal
browser autofill found no saved login. No credential was extracted or entered,
and no IAM identity was manufactured. An existing approved unattended sign-in
consumer or protected credential path is still needed for final browser review.
Production Cabo's native proof, corrections, approval, downloaded v2 gold check,
and the following 2020 conflict exercise remain unfinished.

The selected scope remains exports and integration. RockDB source copies and
their receipts are independent of Catalog publication; an empty canonical
Catalog is expected until separately authorized reviewed proposals are submitted.
The qualified selected-source UI remains staged for its web-only release after
Cabo acceptance. The exact 2020 PDF remains unimported.

## Current gate (2026-09-28)

The latest production Baía job `764f9a7b-4c77-48f4-907a-97a6a620ad3f`
has five extraction passes, five independent source censuses and its one
directed retry. The deployed verifier rehashed the original PDF and all five
page images in a read-only transaction. Its independent source check and the
comparison with the approved QA artifact both report zero discrepancies for
all 76 routes, 86 records and 125 source units. The five digest-bound visual
reviews and four image assessments are recorded. Their reviewed
plan is sealed at SHA-256
`c514c16e6498f24da1050baf528e8bbffee0e070e7a71d5f097a165fac9ba648`.
The same real browser clicked immutable approval for revision
`49cf5a8d-b027-4119-b8a7-4a0aa5c3583c`, then downloaded its v2 JSON. Four route
page checks and all four image assessments were entered through the native UI.
The native pre-approval export returned 409; the approved export returns 200.
Raw download SHA-256 is
`c18b32a71270ebfd852f8c8bfacdeedda0699be180e70e377d6c2ec573941787`;
canonical artifact SHA-256 is
`0de9d3dae6af249f48f5ee36f48faee279d756531e8e54a7ecfc76dbd245e4b9`.
The independent downloaded-artifact check passes all 76 routes and five image
assessments with zero issues. The corrected production canary remains enabled.

Acceptance now covers all exposed UI flows as well as the original API gates.
A real production Firefox journey reproduced empty proposed facts despite
the retained topo records. The source queue/detail projection now exposes
the native topo progress, per-page facts and citations, current visual checks
and immutable approval state. It retains the separate Catalog proposal path
and never turns topo record hashes into Catalog candidate UUIDs. Page selection
survives opening and reopening topo review. Focused projection checks and
the native isolated QA browser journey cover all five source images and all
76 route facts, history, settings, empty/error intake, selected-page reopen,
the approved v2 download and an unresolved 409. The API/web fix is released
from clean main commit `931e1e509f669fab923dd69e5812fb7fbb165bc4`. Real Firefox
verifies every page's facts/citations and native page/image review controls.
The queue transitions to completed after immutable approval; source detail
retains all five images and 86 facts and shows five reviewed images and export
approval. Remaining UI flows and Cabo production qualification are still gates.

Cabo's exact sealed archive is registered in production. A paced read-only
audit rehashed all 1,632,758,627 bytes without changing the registered file.
The bounded ingestion worker is released from clean main `4935667`. Native
ingestion has checkpointed 15 pages and resumes at page 16. Its lease and
source bytes are retained when the host pressure guard interrupts a run. The bounded
worker streams verified pages, resumes from the native contiguous checkpoint,
counts original hashing inside its work quantum and paces large-source reads
and lossless image writes at 3 MiB/s. It keeps whole-original SHA checks on each
claim and all per-page referenced-byte checks. Malformed reference metadata and
unreferenced entries fail before the first page; corrupt later bytes prevent
completion. Interrupted work retains its earlier checkpoints. The focused
container suite passes 38 parser, checkpoint, corruption, source-asset and I/O
checks, including identical PNG bytes with paced writes. Native host resource
gates and topo approval/export verification are unchanged.
The exact sealed-source probe also passes pages 1, 70 and 121: original HTML,
every table column/cell and heading locator, captured image regions and rendered
image SHA-256 agree with the independent inventory. The complete first page
artifact equals the prior parser on the same original archive bytes. These
selected-page checks supplement the full prior archive audit; they do not
replace the remaining 121-page production model, review and download gates.

Further native browser checks pass all nine queue filters, queue/settings
transport-error recovery, global and non-gold file suspend/reopen/continue,
blank-project display and search, and native QA sign-in/logout/reopen. The QA
Platform fixture now returns the current workspace logout contract and retains
the invalid opaque cookie to distinguish deliberate sign-out from expiry.
The controls check demonstrated a real 500: global automation actions wrote
command names instead of the database's immutable event names. The API now
records `suspended`, `continued` and `ended_all`; native QA suspend/continue
both succeed and restore the original active state. A native file intake also
demonstrated a strict client-schema failure after all upload requests succeeded:
the current capture receipt includes a processing generation. The client
explicitly accepts that versioned generation while retaining strict decoding.
A ready root-commissioned subscription without a device-login database receipt
now shows its ready state instead of claiming no account is installed.

The real production Firefox additionally verifies the opaque human UUID and
all displayed permissions, nine filters, six retained Baía cycles, sealed Cabo
snapshot history, source retention and settings refresh. Destructive controls
were cancelled. Its account fingerprint matches a reviewed root read-only
check of the commissioned cache. The earlier full QA/production comparison
hashed the newline-terminated identifier; settings uses the first 16 hex digits
of the raw-identifier hash. Both representations are verified, with no second
sign-in or account change. Production sign-out is reserved until the source
qualification has finished.

Interrupted captured-image promotion now reuses only an exact native immutable
binding for the same ingestion run, source document, page, original asset and
source locator. The original captured bytes are still hashed and decoded for
dimensions; retained crops are rehashed, paced and checked for exact UUID,
geometry, orientation, read-only content-addressed path and byte size. Missing,
changed, writable, ambiguous or symlinked evidence fails closed. Reuse avoids
re-encoding and fsyncing completed crops; it creates no review or approval.
The focused container suite passes 29 source-asset, retry, original-integrity,
streaming and checkpoint checks. Native page 12 retained five promoted blobs
before interruption and later completed all eight. Host pressure gates and
whole-original hashing on each claim remain unchanged.

The current Catalog grouping UI also passes a clearly synthetic regression for
source-parent split/merge rules, external parent and update inputs, stale save
rejection, reviewer feedback, page approvals, failed/successful submission
receipts and reopen. Simulated device-login waiting/cancel controls create no
real sign-in. These controlled responses supplement native service checks;
they do not represent a production Catalog publication or source gold gate.
The native QA intake check now passes actual file selection and verified chunk
transfer, successful URL intake, URL suspend/reopen/continue, and the current
settings projection. The query-bearing source fixture preserves its original
HTML bytes while giving each isolated intake its own monitored URL. Duplicate
URL intake was also observed to return the native 409 with an explicit message.
Credential-free receipts in the qualification output directory are
`qa-current-ui-controls-20260928.json`, `qa-native-ui-logout-20260928.json`,
`qa-native-ui-intake-20260928.json`, `current-source-workspace-ui-20260928.json`
and `production-ui-navigation-20260928.json`. The remaining production gate is
Cabo's full model, image, human review and approved browser download
qualification. Direct-release activation and final production checks are
recorded separately as they complete.

## Retained qualification and release checkpoints

### Conflict field review forms (2026-09-29)

The current source screen now opens comparison for a completed source, and the
reviewer navigation offers comparison across sources. Matches, field decisions
and edition assertions use the existing workspace endpoints. Source document,
page, cycle, history tab and selected cluster survive URL navigation. Platform's
submission grant is checked independently from its review grant.

The reconciliation field workflow now presents source filenames, cited wording
and links to each candidate's immutable source page. Choosing an observation
fills ordinary text, number, yes/no, list and structured form controls. Reviewers
can correct the chosen value or mark it unknown, then record their reason;
editing JSON is no longer required. The existing override request still carries
the displayed cluster revision and the selected observation's citation IDs.

The container web type check passes. A separate browser fixture verifies value
types, source names, citations, page links, the required reason and exact cited
override request. A simulated stale save displays the rejection without a
success message. The actual app entry also passes source-detail navigation,
cluster Back/Forward navigation, edition-review access and denial of submission
controls without the submission grant. Its credential-free receipt is
`/home/sidecar/rockingest-qualification-20260926/conflict-ui-check-20260929/browser-wiring-check-receipt.json`.
This fixture creates no production review, model pass or approval; native UI
activation and the requested exact 2020 Baía conflict exercise remain pending
Cabo production completion. The initial standalone form bundle did not include
the unused reconciliation component in the current app; it is superseded by
the wired app build and must not be activated.

The wired `39f242b` web bundle is now active in isolated QA. Its actual app and
native QA API pass source/page/cycle/history navigation, refresh, edition access,
return-to-source and global comparison checks. The retained Baía approved export
is unchanged. Only QA web was restarted; API, database, worker and pass-runner
container identities and start times are retained. Receipts are
`qa-source-comparison-ui-activation-20260929.json` and
`production-browser-output/qa-source-comparison-native-navigation-20260929.json`.

A further actual QA browser check demonstrated that “Prepare historical
candidates” omitted the displayed source selection from its backfill request.
The request was intercepted before any backend write; the approved original
export stayed unchanged. The receipt is
`production-browser-output/qa-source-preparation-unscoped-20260929.json`
(SHA-256 `7da8a474ea6362ac8a6e88a66f5277caf6f4d08e72c3b522b1319292ed7f7efd`).
The action now includes the selected source UUIDs and is disabled for an empty
selection. This uses the existing source-filtered API; native UI activation
still waits for production Cabo approval.

The exact 2020 conflict source remains unimported. Its prepared intake guard
requires production Cabo's real UI approval, actual browser download, matching
gold receipt and still-approved live revision before opening that PDF. A
container check with no network, browser or PDF mount stopped at the missing
acceptance files as expected. Preparation receipt:
`baia-2020-guarded-intake-preparation-20260929.json`. This guard check creates no
capture, review, approval, proposal or canonical record and is not the conflict
exercise. The original Baía QA source currently has zero Catalog candidates;
its approved topo export remains separate from candidate reconciliation.

### Source page runtime retry workflow (2026-09-28)

The 2026-09-30 timeout recovery update appends a new page review job when the
latest attempt ended with `codex_timeout`. The background work probe wakes the
runtime worker even if no other jobs are queued. The worker retries after 60,
120 and 240 seconds, with a longer per-attempt deadline, up to 30 minutes.
It checks the current active cycle and the automation authority before every
retry. The failed attempts remain in history; a concurrent operator retry or
newer successful attempt wins. A fourth timeout stays visible for diagnosis
and blocks Final Stamp. Authentication and rate-limit recovery keep their
existing separate behavior. This change is qualified locally but awaits a
production release and a live Cabo retry receipt.
The source workspace shows an automatic retry as pending before the worker
queues it, then scheduled while it waits; it does not ask an operator to
retry either state. The source activity summary counts these pages as retry
pending background work and keeps human approval blocked. API source blockers
and the workspace use the same wording; mixed failures still identify the
other jobs that require inspection. The isolated 2026-09-30 checks passed
API and web type checking and all 12 targeted runtime retry tests. A live
Cabo recovery receipt and production release remain pending.

The production read-only audit then found a different current failure: the
complete 121-page Cabo capture had 120 successful latest Catalog page reviews
and one failed page, page 99. Both retained page-99 attempts failed with
`UnboundReviewFactError` after the model supplied an expected fact with the
wrong source binding, despite its built-in correction attempt. The new worker
corrects only provenance IDs whose exact source text occurs on the selected
page; otherwise the finding stays rejected. It gives a latest
`codex_run_failed` source-page job one automatic retry after five minutes,
preserving the old job and respecting the same page checkpoint and cycle
controls as timeout recovery. A second generic failure is terminal. This
change awaits a native production retry receipt and human review; the
approved QA topo artifact is independent of these Catalog reviews.
The isolated 2026-09-30 checks passed 37 review tests, five job-policy tests,
13 API retry tests, two pending-work probe tests, and web type checking.

Native Cabo Catalog page reviews failed before the controller temporary mount
fix, and the source workspace displayed a retry instruction without a retry
action. The source detail now projects the latest page runtime job and offers
an operator a retry for the current failed or cancelled attempt. It waits for
the native ingestion checkpoint, respects cycle and automation controls, and
rejects historical, retired, purged or sealed sources.

`POST /api/workspace/v1/sources/:id/pages/:pageId/runtime-review-retry` uses
the existing Platform operator grant, same-origin CSRF, immutable operation
receipt and source revision checks. It appends a native `runtime_review` job
bound to the actual document, run, page and previous attempt. A concurrent
live job returns 409. It creates no human approval, proposal or publication.
The source page projection also applies recorded page decisions before
copying them into the public response.

Container API compilation, web type checking and the web production bundle
pass. All 20 focused retry, workspace boundary and topo projection checks pass.
The native isolated QA browser verifies the button, queued state, CSRF and
identity rejection, stale revisions, receipt replay and retained approved
Baía workflow. A read-only PostgreSQL check confirms one new attempt, intact
failed history, canonical source bindings, the Platform fixture actor, and
the existing API SELECT/INSERT authority without UPDATE/DELETE grants.
The test uses a synthetic cycle of the separate one-page PDF fixture; its
prior cycle, evidence and jobs remain retained. Both current gold approvals
and the Baía v1 compatibility approval remain present.

Receipts are `qa-source-runtime-retry-20260928.json`,
`qa-source-runtime-retry-store-20260928.json` and
`qa-source-runtime-retry-followup-20260928.json`. The follow-up explicitly
corrects the first driver's mutable request-capture identifier using the
authoritative persisted operation and verifies an altered replay returns
`409 idempotency_conflict`. Its failed-state next-action check is an explicit
read-only transport fixture; the successful retry uses native QA state.
Production runtime recovery and Cabo's full qualification remain pending.

The API and web workflow is released from clean main
`abaad5b966ffb50180c4d9ef06827670a6b4786b`, without migration. The real
human Firefox appends one native Cabo page-1 runtime retry, confirms Baía's
approved artifact remains identical, and confirms Cabo export remains 409.
The receipt is `production-source-runtime-retry-ui-20260928.json`
(SHA-256 `0be1258f7c5d9a8896ce7363d824a1fe46c5cca5e4f0e437e3b710873fca0085`).
That retry subsequently fails at `codex_exec`; it does not prove runtime
recovery or justify retrying all failed pages. No approval or Catalog
submission is created.

Read-only native configuration inspection confirms runtime and candidate
controllers have private `/tmp` mode 1777 and the existing named
`topomare-rockingest-codex` AppArmor profile, which permits sandbox mounts and
user namespaces. Their host overlay omits the topo controller's
`systempaths=unconfined` setting. No policy is changed on this inference.
The first diagnostic is released from clean main
`3c637513b83c71f2b3056b354f747e8ae10fb2f6`, changing only automation
(image `sha256:23640547ffc3b5543efc4c5d0344384a6901f77e49fc70c244a47d2cab1a8e2e`).
Its native runtime result at 19:57:53 UTC identifies a sandbox permission
failure, with authentication, model availability and argument-error flags
clear. A read-only filtered kernel check reports no matching AppArmor denial;
this does not establish which filesystem operation failed.
The diagnostic now also classifies the sandbox failure operation and path
category, using only boolean flags from its permission-error lines. It emits
no CLI output, error text, paths, credentials or model answers. All 34 focused
runtime checks pass, including private-material exclusion, distinguishing
model entitlement from sandbox permission failures, and excluding configured
deny paths from failure classification. The diagnostic-only release leaves
execution policy unchanged.

The refined diagnostic is released from clean main
`34cf0908fd3e6595a67eebbef8651adab1576971`, changing only automation
(image `sha256:e7309b1011af64be7b3ca17aadb65cd7b348c23052766822dc80ba845b1a97a1`).
Its native permission failure identifies bubblewrap's sandbox mount operation.
After explicit user authorization, a credential-free native container check
reproduces that failure under the current policy. The candidate adds only
`systempaths=unconfined` and passes all seven checks: public input reads,
source write denial, denied-file reads, root-controller environment isolation,
kernel and system write denial, and network syscall denial. No account cache
or source data is mounted and no model is invoked. The first candidate's PID-1
environment check was invalid for a new PID namespace; its failed receipt is
retained. The revised check identifies the actual controller by PID, process
name and start time and proves that it is absent from the sandbox namespace.

The reviewed, root-only consumer applies that option only to
`codex-runtime-review` and `codex-candidate-review`, compares every service's
projected Compose policy, and retains the prior root-owned policy for rollback.
AppArmor bytes, read-only filesystems, capabilities, limits, secrets, other
services and application images remain identical. Platform retains the scoped
consumer, checks and receipts in
`ops/host-portability/qualified-rockingest-systempaths-20260928/`;
the broad host policy renderer was not installed over this qualified policy.
The policy receipt is `production-runtime-systempaths-policy-20260928.json`
(SHA-256 `ca383f5f8933b8a4ba8d0d8cde00a332ee7ea5e6c49069a40e9ff1634e77c8df`).

The retained human Firefox then appends one native Cabo page-1 retry through
the source workspace button. Job `1ef46151-98fc-46fe-b078-fdfedb1ed8dc`
succeeds at 20:31:02 UTC with one imported native review, no job error and no
OCR region set on the HTML page. This proves runtime execution and import,
not human approval or Catalog publication. Its result receipt is
`production-runtime-systempaths-canary-result-20260928.json`
(SHA-256 `08d62144e19391d13deaf4be9a0ac66c110c394ff499af5a2a17d34de520dfe4`).
Cabo's full source, topo, human review and download gates remain pending.

The same retained Firefox appends 27 further native retries for pages 2–28.
The first driver stops before the page-17 request; a bounded continuation
submits pages 17–28, with all twelve native responses returning 200. Each
previous attempt remains retained. The credential-free summary is
`production-cabo-prefix-runtime-retries-summary-20260928.json` (SHA-256
`1c4a10efeba3fa700fc73e5cb8e60dc30e2f7e1cae486ee377bcdf11095f618d`).
These are Catalog runtime reviews, not the two independent topo passes or
human approvals. No proposal is submitted by these drivers.

A separate, credential-free QA raster benchmark verifies the full 1.63 GB
sealed archive, checks 1,135 raster headers and promotes the largest decoded
and compressed rasters through the qualified source functions. With a
1,536 MiB container cap, peak process memory is 352,836 KiB and peak cgroup
memory is 758,239,232 bytes. Its receipt is
`cabo-ingestion-raster-memory-check-20260928.json` (SHA-256
`c6830d1d78cf96c5df7bafa312318cfd52a48f5f1ebcf455a62c4876393ef74d`).
It excludes the complete worker, database, OCR and other formats; it does not
qualify a lower production worker budget. The signed 2,048 MiB ingestion
reservation and matching container limit remain unchanged. Any native memory
canary or resource-policy change requires the separately requested user
authorization and its own checks.

The user authorizes a bounded native 1,536 MiB test and a matching resource
change only after native and format checks pass, then asks for more margin if
useful. The completed offline format comparison keeps the normal worker import
graph resident and exercises the exact five-page PDF, scanned-image OCR,
native DOCX conversion and ordinary ZIP. At 1,536 MiB it reaches the cgroup cap
and records 2,041 memory-limit events without OOM. At 2,048 MiB it completes
with zero memory-limit or OOM events: peak process RSS is 1,550,892 KiB and
peak cgroup memory is 2,051,694,592 bytes. The 2,048 MiB receipt is
`ingestion-format-memory-check-2048-20260928.json` (SHA-256
`ce51aecdf73fbde1a4f1095d814355b09499e359f0cb93812607c4a74705c576`).
Both runs use zero swap, mount no account material, make no model calls and
write no native evidence. They do not execute the database worker. The native
1,536 MiB launcher exits before its canary-start phase; no native slice is
qualified at that budget. The existing 2,048 MiB cap and signed reservation
are retained. No memory resource-policy change is applied.

The retained human browser confirms eight Catalog search kinds return 200
with zero entries visible to that identity. Baía has a verified source copy,
an approved topo export and no Catalog candidate identities; Cabo has 371
candidates at 36 prepared pages, with no submitted batches. This is a visible
Catalog projection, not a global database census. The user explicitly chooses
to finish exports and integration without populating the live Catalog. A
follow-up conflict qualification using the exact `Baia do Mexilhoeiro 2020.pdf`
is requested after Cabo completes; its source SHA-256 is
`e9d63ad3d4a69c7093a9d8768f4318c3627e9b556ac7e2fb7efaccb84e42dd6c`.
That source has not yet been imported, and this pending test is not acceptance
evidence.

### Source review lookup latency (2026-09-28)

Native Cabo source-detail reads returned 200 after 9,261 and 16,902 ms while
the source remained at 36 prepared pages. Other watcher reads received 502.
The finding-to-candidate lookup repeatedly hashed both payloads for every
candidate considered. It now builds a request-local canonical-hash lookup,
preserves the first candidate in the existing query order and leaves unmatched
findings unbound. An empty finding list does not build the lookup. No review
fingerprint, source binding, authorization or approval rule changes.

Two focused tests cover canonical object ordering, duplicate first matches,
array ordering, null values, unmatched facts and rebuilding for a later read.
The bounded API type check passes. A synthetic comparison at 371 candidates
and 272 findings returns identical candidate identities and takes 29 ms rather
than 3,727 ms for matching alone; this is not a native HTTP latency result.
A read-only repeatable-read comparison of the approved 121-page QA source
with 1,506 candidates returns an identical complete workspace and the same
review-set SHA-256. That QA source has no runtime findings. The receipts are
`production-cabo-source-detail-timing-before-20260928.json`,
`review-payload-index-benchmark-20260928.json` and
`review-payload-index-qa-readonly-20260928.json`.

The API-only direct release from clean `main` commit
`44251f4192187d9a418fd3f58258fb3c67bac45e` activates image
`sha256:fb9f7efe96f01951a264f721de871e2383286234e5b6575e5ec7a89e8f8f3756`.
Native source-detail reads then return 200 after 974 and 1,114 ms. The real
Firefox page-23 UI shows its retained timeout, enabled retry control and no
source-load failure. Its single physical retry returns 200 and appends job
`93b4e6e1-b32d-44dd-b92e-e3f2c351e746`; no human approval or Catalog proposal
is created. Other images and both verified security-policy hashes are retained.
The release receipt is `production-review-payload-index-release-20260928.json`.
Cabo's production source, model, review and download gates remain pending.

The production verifier is rehearsed in a read-only transaction against the
completed QA source. It rehashes the 1,632,758,627-byte archive, all 1,514
referenced manifest blobs (1,618,860,230 bytes), all 121 raw HTML pages and page
images, then compares the 273 retained Sol/high passes and the original job
revision. All 862 printed rows match, no non-image source issue remains, and
the records and stored source check are unchanged. The 7,403 image findings
belong to that pre-review model revision; the later approved QA artifact still
has zero issues after its append-only image decisions. This rehearsal creates
no pass, correction or approval and does not accept production. Its receipt
is `cabo-qa-retained-pass-verifier-rehearsal-20260929.json`.

The native QA source stability query reports 121 HTML pages, zero OCR region
sets and zero OCR-adjudicated artifacts for the sealed Cabo source, with no
writes. Its receipt is `qa-cabo-html-evidence-stability-20260928.json`
(SHA-256 `9f5280a8adedd3c90c57432da4cda09f6217863e119fb2b71035169c9a895aae`).
The retained-human-Firefox watcher independently requires 121 current HTML
pages and zero OCR region sets in production before queueing the source-bound
topo passes. This avoids assuming that mutable OCR evidence has settled.

### Runtime and candidate controller temporary mounts (2026-09-28)

The native Catalog workflow check found 120 Cabo candidate identities through
page 17, but 17 failed page runtime reviews. Baía's five runtime reviews also
failed, leaving its candidate controller queued behind page adjudication.
Filtered native executor receipts identify `RuntimeError` at `codex_exec`;
they do not establish an account or model entitlement failure.

An isolated QA controller reproduced the sandbox permission failure with the
production runtime controller's private `/tmp` mode `0711`. The same commissioned
cache, image, child identity and bounded Luna text canary succeeded with mode
`1777`, which the qualified topo controller already uses. The receipt is
`runtime-controller-temporary-mount-check-20260928.json`; the canary script
SHA-256 is `a9d1d2a8c347d5ef84bc5fe040219404db7204a6b4fd3deda018787a985098ea`.
It creates no source revision, review, approval or sign-in.

The runtime and candidate controllers now use that private temporary mount.
Its size, `noexec`, `nosuid`, `nodev`, read-only container filesystem, capabilities,
resource limits, child identities, network boundary and credential deny profile
are retained. The change requires no new image or migration. Three focused
container checks verify the strict review arguments, recursive credential-tool
read denial, and child denial of controller files and the parent environment.
Production recovery and Cabo's complete source/model/review/download gates
remain pending.

### Native Hub capacity status (2026-09-28)

A native pending ingestion probe was deferred before it received a host request,
while the Hub reported an idle queue as busy. Published Platform main
`8998fe5c9d689545f6aa81ee8a900468b92867ab` now includes provider admission
deferrals in the existing `waiting_for_capacity` state. Resource gates, queued
counts and the public schema are unchanged; private reasons remain excluded.
All 15 focused scheduler checks pass. The narrow installer waited for active
work to end, replaced only the scheduler and verified all 32 source bindings.
Its prior files and provenance remain available for rollback.

The retained human Firefox verifies the native workload endpoint and rendered
waiting state without writes. Its receipt is
`production-hub-capacity-status-ui-20260928.json` (SHA-256
`8530fb4a43d9ea2fe90dd9aeb44facb4aa5d54073909cec932af77782ab01436`).
Cabo's first native claim with ingestion image `f9ecaa3` was interrupted by
the host I/O pressure guard at 17:12 UTC. It retained 13 complete pages and
12 promoted originals on page 14; it reported no timeout, OOM or source integrity
failure. The Hub status fix does not establish completed Cabo qualification.

Native executor receipts also demonstrate eight empty ingestion starts between
17:14 and 17:17 UTC, while Cabo's prior lease remained valid until 17:18 UTC.
The probe now advertises processing runs only after that lease expires or is
missing, matching the worker's native recovery predicate. Queued work retains
its service class. Six existing probe checks and eight actual PostgreSQL
fixture checks pass, including current, expired and missing leases, exact
expiry, foreground/background separation and terminal or empty work. The
native fixture run uses a read-only transaction with CTEs; it creates no table,
changes no persistent data and claims no run. The receipt is
`qa-pending-ingestion-lease-check-20260928.json`. This internal probe change
is released from clean main `42eeb7c683a292e691c3121d4b204f3eec566b46` with
only the API role changed and no migration. The API image is
`sha256:e55f8f88be1085cf67908191702b833cbe859fea95ba458d7a1fd1ac587a1863`.
The compiled application layers were reused by Docker; only the probe layer
changed. The earlier API image remains available for rollback. Native Firefox
passes four checks in `production-pending-lease-release-ui-20260928.json`
(SHA-256 `b94bc3ba9dfcdad562e0a5d64bcba967a6c0c8c052a29629f6c27f6a21c879fe`):
real identity, native source progress, Cabo export 409 and Baía's unchanged
approved artifact. The live probe advertises the queued Cabo run for dispatch;
the native 17:42 UTC observation verifies its next valid lease through
17:56 UTC and zero queued ingestion work. The exact deployed API image and
probe file hash were checked before the read-only observation. Its receipt
is `production-native-pending-ingestion-lease-check-20260928.json`.

The resumed paced worker completed page 14 at 17:30 UTC, retaining all 24
captured originals in its native asset set, then checkpointed page 15 at
17:33 UTC. It yielded the queued run with no lease and page 16 next. This
proves durable progress under the unchanged quantum and pressure gates. Cabo's
complete ingestion, both model passes, image review and approved download
remain unfinished.

### RockDB source binding and Catalog review wiring (2026-09-28)

The retained production Firefox reads RockDB capabilities and Catalog search
through the existing Rockingest facade under the real Platform UUID. Both
return 200. This identity currently sees zero matching published places; this
does not establish that RockDB has no canonical data. Source transfer uses its
existing machine credential only for the source-copy boundary. An idempotent
manifest replay returns the exact retained Baía receipt, bound to document
`b8ba3eab-efec-4e11-a456-6f143d03355e`, original PDF SHA-256 and 807,838 bytes.
The eligible completed-source backfill is 1 of 1. Cabo is still processing and
is not yet eligible. No Catalog proposal or canonical publication was written.
Credential-free receipts are `production-rockdb-wiring-read-current-20260928.json`
(SHA-256 `75839886a1a29739f7548432bf09e36a8bd51d92b9ff0658f641db8cc43b2015`),
`production-rockdb-source-copy-binding-20260928.json`
(SHA-256 `5a6ca3eb9ed08f7a5050d4f3d1c71ddf6209f0cecdb2b623a44bf9cc55f5ba3c`)
and `production-rockdb-catalog-search-20260928.json`
(SHA-256 `47ea0fc22736b8d7ad10cd4c86cfaa90aac3cd429b66ed0bcb37ae0535965ef4`).

The source UI now prepares a review path through the existing Final Stamp and
strict V1 submission endpoints. It displays the native decision, citations,
safety report and original page. Final Stamp requires an explicit source
comparison. The native source document, candidate UUID, page UUID, page number,
entity kind and current cycle must agree. Each mutation rereads the source;
processing, suspended, historical, purged, unverified and already batched
cycles cannot create another submission through this path. Platform supplies
the reviewer and submitting UUID; the browser does not author actor fields.
The existing V1 contract supports area, crag, sector and boulder problem
mapping. Other kinds retain their evidence and cannot be converted into a
different supported kind for submission.

Published-parent and update-target searches retain RockDB's exact IDs and
versions and filter incompatible hierarchy kinds. Failed searches and
submissions can be retried. Sealed submission is explicit and its native
receipt remains visible after reopening; Catalog publication follows RockDB
review. Topo approval alone does not create a Catalog candidate identity or
claim publication. The UI displays a source-copy receipt only when its
document and hash agree with the selected original.

Before the added Final Stamp controls, 11 focused contract checks, six
controlled grouping/search/retry checks, ten controlled source-workflow checks
and 14 native isolated QA browser checks passed. The latter receipt is
`qa-ui-rockdb-workflow-journey-20260928.json` (SHA-256
`1e5180ce4590c56375a743b06b44a5259c3b7d6862fd51389aa63ea569ff097a`).
Those QA checks preserve all five original images, 86 cited Baía records,
76 routes, approved download and unresolved export 409. The new Final Stamp
controls pass 13 focused contract checks and nine controlled browser checks:
source comparison, stale Final Stamp retry, safety blocking, unsupported route
kinds, source feedback, exact published parent/update identity, submission
failure/retry and retained receipt after reopening. Their receipt is
`current-catalog-final-stamp-ui-20260928.json` (SHA-256
`9b07cb631863dc392d3aa6ef2a9e352cd3028448dbd499883adf427acf96cfa2`).
Ten source/topo workflow checks also pass in
`current-source-workflow-rockdb-final-ui-20260928.json` (SHA-256
`e18ec4bb2c2ba420c5047518a83f532a958d67598a5f25c079e668b8b7646483`).
These controlled checks make no native service writes and do not establish
production Catalog publication.
The final native isolated QA journey passes all 14 checks on the completed
frontend build: `qa-ui-rockdb-final-workflow-journey-20260928.json` (SHA-256
`b2f716b7f85cc1b6cd0c141d0bec5cc14fd2257090b15a34444a48e49c3e0227`).
Web type checking and the production frontend build also pass in containers.
Clean main `2e63501a96a48df4d192f31bc2378ee02e94280c` is now released with
only web and ingestion roles changed and no migration. Native retained-human
Firefox passes five production checks in
`production-rockdb-workflow-ui-20260928.json` (SHA-256
`5d50bf62d69c00ec9e43f48d6af0eff3d812bd4c365ecc41aad4e9ea57cd5947`).
The deployed frontend shows the exact Baía source-copy receipt, preserves its
approved v2 artifact and distinguishes topo approval from Catalog proposal
submission. The source has zero native Catalog candidate UUIDs, so the Catalog
review button is disabled. Cabo remains blocked by incomplete preparation;
the native export returns 409 under the same real identity. No production
Catalog proposal or publication was written during these checks.

### Remaining evidence I/O pacing (2026-09-28)

Native pressure interruptions retain Cabo's 13 complete pages and nine
promoted originals on page 14. They report neither timeout, OOM nor source
integrity failure. Code inspection found rendered-picture and OCR crop writes
and several immutable evidence rehashes outside the existing I/O budget.
The worker change carries that budget through these operations while
retaining every original and crop hash, fsync, content address and exact retry
binding. Thirty focused container checks pass, including identical picture
bytes and identities, paced reads/writes on retries, corrupted evidence,
captured-asset reuse and checkpoints. This does not yet prove that
page 14 will complete in production. Host pressure thresholds and whole-original
hashing on each claim remain unchanged.
The new ingestion image is
`sha256:f9ecaa3109ff1b6c306e1d35e2aa88e9c81466e5b264f8cd848f2e1fffcc7d4d`.
The web image is
`sha256:b3973235c56a6c46c1f3a197fd64f24b88b297a8c9d868334298d191945e8b61`;
the API remains
`sha256:16e6e87ce84f302e368b8a4150380bbc8c0bbac9c4b1407f81e17d7707455b1d`.
Both builds completed once and remain tagged by the exact clean release commit.
The earlier ingestion attempt started at 16:27 UTC and was stopped by the
native I/O pressure guard at 16:30 UTC during whole-archive hashing, before
page 14 advanced. The new image still requires a successful native resumed
claim; no throughput or full Cabo acceptance is inferred from its release.

### Retained deployed workflow actions (2026-09-28)

Clean main `7f5afd93f70ca752de0a08f5589eebb34c69e80d` released the API and web
source workflow. Clean main `1f338d34b9b243b4eab73efbcb3c6585b5d5783c` then
released only the web action layout. Its native retained-human-Firefox receipt
`production-workflow-actions-ui-20260928.json` (SHA-256
`ca0c7c04be2541604cfbb6344af7dcc80fc5712c4e49ff87c5a34ba91572bd7f`)
passes four checks: Cabo's durable preparation and blocked export, page/history
URL restoration, and Baía's retained approved revision and exact v2 artifact.
All older source bytes, approvals and compatible role images are retained.

### Current source-workflow UI follow-up (2026-09-28)

A further native preparation-state check showed that source detail presented
page approval and empty proposed facts while Cabo was still preparing pages.
The current UI now displays the durable ingestion checkpoint and total page
count, preparation and extraction separately, and an explicit next action.
Catalog page approval and fact grouping wait for completed ingestion. Intake
receipts open the newly created native source; successful items cannot be
selected for another upload. The selected page, snapshot, processing cycle and
history tab are retained in the URL. A topo job cannot be duplicated through
the extraction button while active or while original source preparation is
incomplete. Rebuilding an existing revision requires confirmation and retains
prior immutable downloads. Issue actions select their exact source page and
clear notes from the previously selected page.

The full API build, web type check and production web build pass in containers.
Native isolated QA verifies all five Baía images and 86 cited records, the
checkpoint projection, source-page refresh, selected topo-page refresh,
approved browser download, history and an unresolved 409. Its receipt is
`qa-ui-workflow-journey-20260928.json` (SHA-256
`1850d298e5abce07540b0bf87d7efc24465197fe0ea81644badc7a497223b03e`).
The native intake handoff, successful-item selection guard, URL controls and
source reopen pass in `qa-native-ui-workflow-intake-20260928.json` (SHA-256
`6db401181f47c972c90b7c742a10f6b597338d8e5a85e549d1e5c84e2c9daeaf`).
The controlled Catalog grouping, review, retry and retained-receipt regression
also passes after these workflow changes. Nine controlled current-workflow
checks additionally cover preparation, active extraction, issue-to-page
navigation, source review, approval, retained downloads and changed-source
blocking (`current-source-workflow-ui-final-20260928.json`). These controlled and native QA checks
do not replace Cabo's remaining production model, review and download gate.


Baía's approved QA download passes the 76-route gold check. Cabo job
`78d9a673-c55d-4fcf-8dd5-3736e3e3c7d9` has completed both passes on all 121
pages and the complete one-cycle retry of 31 pass assignments. The final source
comparison has zero discrepancies across all 862 printed rows. The final
page/image binding audit passes all 121 original page digests, ordered rows and
2,049 captured image regions. The digest-bound visual review plan is
`cabo-final-review-plan-reviewed-20260928.json` (SHA-256
`6d3bde3f6d944dfb61cb2cace0abb5a7731a810481deb8e898364be38e789c8f`).
Its 121 page checks and 1,230 image decisions are appended through the normal
QA API. Revision `26c6adc8-cd69-4c20-a022-59193b2ab47f` has zero remaining
source, citation, image or review issues. Native approval
`f83d694e-1480-4c1a-b337-a7bd2dec7f87` seals canonical artifact SHA-256
`e3c48249d5d2bcfae4c1d93e595c92f04f55a3d3a1628ec5111e050506c1727e`.
The real QA browser downloaded its v2 JSON with HTTP 200. The independent
downloaded-artifact gold check passes all 862 route rows and 2,051 image
assessments with zero issues; raw download SHA-256 is
`7ffdf56e2139eb7a662d7195e36d062713205e1008d8a86ea6e1b0671177b234`.
The raw and canonical hashes differ only through JSON serialization.

Both gold sources now pass QA. The API and production Compose defaults enable
the pipeline, retaining the explicit false override for rollback. Production
sources are imported through the sealed importer and exact PDF upload, and
Rockingest commit `8f1734ba20d4b96b9eec587da35400ef8e2c8c32` is released.
Production must finish source-bound jobs, review and download checks
under the verified real browser identity before its acceptance is complete.
Credential-free final QA receipts are `cabo-v2-gold-check-20260928.json` and
`qa-topo-final-acceptance-20260928.json` in the qualification directory.

The first production Baía job retains five extraction passes, five independent
censuses and its complete two-assignment directed cycle. Its last apparent
source discrepancy is the visible line break in Hipertensão's description:
the retry keeps `em\ntravessia`, whereas the native PDF layout joins the lines
with a space. All words, accents, punctuation and `EXPO!` match the original
pixels. The new PDF comparison folds only ordinary layout whitespace in
descriptions and first ascents; names, grades, labels, punctuation, accents,
dates and omitted text remain blocking. Model outputs, records and citations
are retained unchanged. All 21 focused verifier checks and the complete API
type check pass. A read-only comparison of the 12 exact retained production
passes clears every source discrepancy across 76 rows without registering a
pass, correction or approval. The production flag is explicitly disabled
while the corrected API and native production qualification proceed. No
production revision is approved. Earlier failed receipts remain retained.

Platform's scheduler selection fix is published and installed from clean
`main` commit `1b6978abd2b36fcad58184592cb9853d71336976`. It admits the next
fitting request in class and FIFO order while retaining every signed resource
gate; all 14 focused checks and 32 installed tool bindings pass. The older
idle `rockingestqual20260926` containers are parked with all state retained;
the final isolated QA stack remains available. Cabo's interrupted native
ingestion lease is retained for normal expiry and recovery.

Platform qualification exposed a missing Viewer projection in the deployed
provider. The retained implementation is ported as append-only migration 073,
preserving deployed owner-admission 070, review-authority convergence 071 and
the production Rockdev API changes. The pending offline-device schema uses
072. The earlier isolated QA 071 receipts retain their original numbering and
SQL hashes.
Its typed boundary, read-only permissions and API denial checks are release
gates alongside the compatible dispatcher and signed topo profile transition.
The reconciled 073 sequence passes migration-list checks, full native migration
application/verification, the 056/057/070/073 SQL checks, and 29 real-database
Viewer/session/logout API checks. Production's applied 070/071 digests match
the preserved source files exactly.

The independently qualified Platform prerequisite is published on clean `main`
at `47f5268785cedcb3cf2c106457b09c24d6f9bbff` and released with only its API
image changed, digest `sha256:777ffa84d7e6d7c9049d493a0c069f7d26ec98ee7d0cc5ec37cf60e2ede26673`.
A verified private production database backup precedes native migrations
072/073; full native migration verification passes. Guarded activation passed
all nine workspace probes, and service/container checks pass. The three changed
host tools are installed; native provenance verifies all 32 Git-bound files
against that same commit. The signed topo profile transition passed with profile
SHA-256 `87943db80308c4116c720270aa6b2a3291800143f3d9f0c24ce5e65d55cdf6f3`
and signed inventory `b28fc7bbcb21c574e2c47c6e80608e1551d09ebe44560353d3b60845fd2d70cb`.
All six enabled services verified and the scheduler timer resumed. These
prerequisites do not enable Rockingest's qualification flag.

The production browser path is verified under the human's existing Firefox
profile, without another manual sign-in. A bounded container runs the exact
installed Firefox 155 program with that profile mounted directly; the separate
driver receives no profile or credentials. Its browser-control listener is
loopback only. The native SSO flow from the already authenticated Hub at
`https://topomare.de` established Rockingest's app session. Both native session
checks returned HTTP 200 with the same opaque Platform user UUID. Native operate
and review grants also returned HTTP 200 and authorized true for that identity.
The old deployed Rockingest release returns 404 for the Viewer proxy endpoint;
the new release must pass the complete three-permission check before production
review. No production topo upload, correction, approval or export has occurred.
The credential-free browser receipts and reviewed launcher are retained under
`/home/sidecar/rockingest-qualification-20260926/production-browser-output` and
`production-profile-browser-path-20260928.md` in that qualification directory.
Firefox's native file-input and download controls also passed a transport probe:
the selected exact Baía PDF retained its pinned SHA-256, and a marked text probe
was saved and read back through the native completed-download event. Source
upload and approved topo export downloads remain separate production gates.

## Retained qualification history

The current container checks pass all 52 schema, migration-ledger, source,
image and export verifier tests, including the exact 76/862-row fixture.
The four native PDF/image/DOCX/ZIP fixture ingestions completed and their
unqualified exports return 409. Real browser requests reject a stale approval
and stale page check without changing Baía's approved revision or download.
An isolated native API/database check returns 409 for all 19 unresolved export
gates, including partial capture, missing pages, unreadable imagery, source
changes, missing/failed model work, citations and human review. Four PostgreSQL
worker checks cover interrupted leases, immutable pass reuse, malformed output,
bounded rate-limit backoff and the attempt ceiling; 26 worker unit checks pass.

Concurrent native review exposed PostgreSQL lock timeout `55P03` returning
500. It now uses the existing retryable 409 review-conflict response. Three
transaction/HTTP checks prove rollback, released connections and no review
write on those conflicts. The rebuilt QA API passed the stale browser checks,
and Cabo resumed from its append-only checkpoint. These synthetic fault checks
do not supply a model pass or human approval for either gold source.

A later host load spike interrupted the QA browser driver with
`Invalid InterceptionId`. The database retained all 121 page checks and 289
image corrections; one completed correction was not yet in the client journal.
The QA TLS fixture now has the exact canonical DNS alias, and both browser
helpers support `QA_TOPO_DIRECT_BROWSER=1` on the isolated QA network. The
direct authenticated browser check passes with HTTP 200 and no request
interception. Review resumes by checking existing native corrections against
the digest-bound plan. Final download waits allow the full 1.63 GB archive
verification to complete. Archive hashing, native review permissions, revision
checks and approval gates are unchanged.

The exact Baía original is `/home/sidecar/rockingest-qualification-20260926/baia-original-exact.pdf` (SHA-256 `b67f0e641e5d3a60d16ab06dd7e23bf3b320cfe7b1f3fe1262e450fd1012eac7`). It has five PDF pages and 76 printed routes, with identical fresh layout extraction and five pixel-identical rendered page images. The other local PDF with SHA-256 beginning `41e` is a different source and must not be used for this gold qualification.

Visual review of page 3 found two errors in that initial inventory: Endomorfismo routes 8 and 10 have blank printed name cells, while the inventory substituted `?`. The original inventory is retained. The append-only `baia_inventory_source_corrected.json` (SHA-256 `76fbfd023b9c6f6d191f0cda302e09cc5eed53e7c90b9e3b2ea47f1bcbe52617`) records those two changes and is the current field-level gold comparison. The source parser now preserves an empty name on those rows and still preserves the printed `?` names elsewhere. The 76-route count and PDF hash are unchanged.
The page 2 project marked `?` at route 17 also has a blank grade cell. Its source state is `printed_blank`, not `illegible`.
Page 3 also prints one number 7 in a merged cell spanning Americanóide and Portuguesóide. A model census initially assigned 6 to the first row and changed the second name to “Portuguêsóide.” The source-only retry on the same sealed PDF pixels and layout recovered the shared 7 and the original spelling; a fresh native job is being run to obtain a final receipt without changing the earlier append-only checks.

The fresh native Baía job `79f4361c-3bcf-4f71-ae66-31d27e5187ec` has now completed all five pages. Its one allowed census retry corrected the verbatim `ACESSO:` note. Human checks of the original five page images resolved the diagram labels, including the shared 7, in append-only revision `798de8dc-a85c-433a-8fab-42319316c8f8`. It has 76 verified routes and zero issues. QA approval `3c4bee49-57d8-436f-847a-7f35c92efde8` produced v2 artifact SHA-256 `d63883c3a69e8e2bf687b26c486f4d3f3ef449e7922c73c2a507a8251a16bbf9`. The QA browser downloaded and parsed that artifact; export was `409` before approval and `200` afterward. This qualifies Baía in QA only.

The downloaded Baía v2 JSON was independently checked against the append-only corrected gold inventory with `scripts/qualification/compare_topo_export_gold.py`. All 76 route names, labels, grades, descriptions, first ascents, sit starts, printed stars, `EXPO!` warnings, page identities and nonblank field citations matched; every image assessment is resolved and both receipts are issue-free. The credential-free result is `/home/sidecar/rockingest-qualification-20260926/baia-v2-gold-check-20260927.json`. Its raw download-byte SHA-256 differs from the stored canonical artifact hash because HTTP JSON formatting differs.

The Cabo source is the frozen manifest with SHA-256 `1c55413ed284b82f964b168443129d44a50abc14bf2995a2da6ca4e5cd0b20d4`, replayed separately at `/home/sidecar/rockingest-qualification-20260926/qa-frozen-replay`. The replay verifies 121 original HTML pages and 862 route rows, including duplicate page content. Its `replay-receipt.json` and the original manifest and blobs are read only. The historical `baseline-export.json` was left untouched.

The frozen Cabo capture contains **no page screenshots**. Two English pages, Biscaia and Espinhaço, have blank captured HTML and differ from the historical QA export's page hashes. The frozen original bytes remain historical evidence; the historical QA export cannot fill these gaps. The separately sealed new capture below supplies its own source images. The historical source alone cannot satisfy the model, image-assessment or human review gates. The new source has passed those QA gates as recorded above; the frozen historical bytes and differing old export remain untouched.

The read-only source report is `/home/sidecar/rockingest-qualification-20260926/exact-source-qualification.json`. The direct-from-source test fixture is `/home/sidecar/rockingest-qualification-20260926/exact-gold-fixture-v3.json`. It treats the site's `h1`–`h3` elements as headings and lower heading levels as section text, matching the gold heading inventory. The cell and heading comparison collapses only display whitespace (including nonbreaking spaces); other wording must match. Both are local QA artifacts, not export approvals.

## New Cabo source version (2026-09-27 QA)

The separately sealed visual archive has manifest SHA-256 `3e2e143669545fdb7ca42dd538f03a9415dd1764812ac4fae4d3704771f4fe8d` and archive SHA-256 `c6bfbf52a390c77c7a02fa37b37d62421e5eef33041d920e72c043afad1f53c3`. It is derived from the new linked-asset capture, not the frozen historical capture. The container-run importer verified the original and derived archive hashes, manifest parent relationship, 121 page identities, and every referenced blob before native `web_snapshot` registration in isolated QA. Its current receipt recorded snapshot `ef9c5eb3-085f-454b-b405-f7db22119862`, source document `64825894-477e-4ebf-b84f-9f7a596b8446`, and ingestion run `8c2aa967-71ab-4072-a15d-7f56a4aa7df9`. The source verifier independently passed 121 pages, 862 printed rows, and the exact Baía PDF bytes. The new capture retains 2,049 source image regions; those still need the model and human image gates before export.

The QA ingestion artifacts were compared page by page with the independent frozen source fixture after collapsing display whitespace in printed table cells. All 862 new-capture route rows and their ordered printed cells match, with zero differing pages. HTML h1–h3 headings match on 119 pages. The only heading differences are English Biscaia and Espinhaço (pages 3 and 6): their frozen HTML was blank, while the explicitly new capture contains content. The credential-free receipt is `/home/sidecar/rockingest-qualification-20260926/cabo-new-source-ingestion-check-20260927.json`. This source comparison does not substitute for model, image, or human review.

A separate read-only deterministic parser check over all 121 new-capture pages produced 862 route units and 862 route records, with no printed-field, parent, citation or route-kind verifier issue. It deliberately excluded the independent model census, image assessments and human gate; its scoped receipt is `/home/sidecar/rockingest-qualification-20260926/cabo-parser-source-only-20260927.json`.

A second independent inventory captured from the exact new HTML page bytes matched all 121 QA raw HTML SHA-256 values, all 121 ordered heading sets, and all 862 ordered printed table rows and cells in the queued model inventory. Its credential-free receipt is `/home/sidecar/rockingest-qualification-20260926/cabo-independent-inventory-crosscheck-20260927.json`. The downloaded v2 gold comparator now requires that independent inventory, the frozen fixture and the hash-pinned sealed visual manifest for Cabo. It checks headings, source URLs, exact row cells, citations, hierarchy, all 2,049 image-region assessments, each page-image digest, and the source asset for every human unlinked-label decision. Model output, human review, and the downloaded Cabo v2 artifact remain unqualified.

The isolated QA API returns `409 topo_export_blocked` for Cabo before ingestion, model passes, and human approval. The root-only QA credential import succeeded after a second user-authorized device sign-in. The SHA-256 fingerprint of the account identifier was `4f4170c7068b80ba8f578cd3057a5068c6c7ee3090172779480fd28a5bcd9a52` in both the isolated QA cache and the existing production cache. Temporary credential material was removed. No default flag or production release has been made. See `docs/TOPO_RECORD_PIPELINE.md` for the remaining gates.

Visual inspection of the exact Cabo page 10 asset with SHA-256 `a86f98a227960d090b2056dfece9e09277f4e343ae342fd87d2950cf739ba6c8` found numbered boulder lines and grade annotations in a gallery image reused on the Cinzentos trad table page. Matching numbers in that table do not prove the photo labels refer to its rows. The human cited-label fallback therefore accepts PDF rows only. Migration `050_unlinked_captured_image_labels.sql` adds an append-only, human-reviewed `unlinked_labels` decision for captured assets. The review must verify the page, original asset SHA-256 and promoted evidence row; it preserves visible labels without attributing them to printed routes. Cabo's actual model assessment and human decision remain pending.

The other six flagged page 10 originals were also hash-verified and visually inspected. Regions 1 and 3 include numbers 11–14 even though the printed Cinzentos table stops at 10; regions 2, 4 and 6 show number/grade pairings inconsistent with that table, and region 10 marks a numbered rappel line. All seven carry visible annotations, so `no_route_labels` would be false. The intended source-bound human review is `unlinked_labels` for those regions after the final model revision exists; no route record is inferred from the gallery numbers.

The first Cabo model job `56601510-ad68-4c5f-8bc1-c3906d481bfa` retained both passes for pages 1–9 and the page 10 extraction pass, then exhausted its four operational attempts on page 10 source census. A QA-only parser diagnostic identified a census row without `routeKind`. The worker now retains that bounded observation for the independent verifier, which emits a blocking `source_census_route_kind` issue and can request the one directed census retry. The failed job is preserved. Fresh native job `05940b20-4abc-4b94-976d-e15c5abbd5ee` started from the unchanged sealed source; no Cabo model or image gate has passed yet.

That second job completed both passes on pages 1–10; page 10's 10 census rows all contained `routeKind`. A read-only early comparison found a systematic classification error on earlier pages: Sol called printed `Restrictions` sections `access_note`, while the deterministic source rule maps them to `safety_note`. Its census also inserted HTML paragraph line breaks and reported generic introductory blurbs as access/safety notes. Source review found four home-page sections requiring typed notes, including the printed warning and emergency contacts. The source-bound deterministic mapping and prompt were corrected; web census comparison now collapses display whitespace in headings and note text while retaining exact wording, order, and punctuation. The second job was stopped in isolated QA at 10 pages and marked `qa_prompt_superseded`; all recorded passes remain immutable. Fresh job `7d118aa5-a392-4ee8-8632-51cb672a3f25` uses the revised automation image on the same sealed source. It has not passed the Cabo gold gate.

An early read-only check of the next job's first route page found that Sol returned every ordered printed cell, but in its own `header/value` extraction format and with header-named census fields. The verifier now derives absent normalized fields only after each ordered column matches the immutable source; explicit conflicting field values still block. Focused positive and negative tests passed. The page 10 check then cleared all 10 route rows without a text or citation discrepancy. Source-only census notes were blocked on page 1 (omitted `mais info`) and page 10 (omitted `HOW TO GET THERE`). Seven page 10 captured image regions remain for human visual assessment, including the visibly unrelated labeled boulder photo. No page 10 model decision has been treated as human approval.

Page 11's early check found a different model omission: both extraction and the independent census skipped the printed `HOW TO GET THERE` access note. Its 10 printed route rows still matched every ordered source cell. Review found that the prompt named `Access` and `Approach` but omitted the exact `How to Get There` heading recognized by the source inventory. The same omission affected page 12, and the census dropped a visible `mais info` link label inside page 1's emergency note. Job `7d118aa5-a392-4ee8-8632-51cb672a3f25` was stopped after 12 complete pages and retained as an immutable QA diagnostic. The prompt now names the source's access and safety heading categories and requires visible link labels. The next job `28102f32-093c-4fbe-a5f3-d9362f99922e` cleared the missing link label, but its census normalized an unusual source space before a period in the page 1 warning. It was stopped after two complete pages while the exact punctuation and combined access/restrictions heading instructions were added. Current job `78d9a673-c55d-4fcf-8dd5-3736e3e3c7d9` runs both passes on the unchanged sealed source. Its single directed retry, visual review, and gold comparison remain pending. No verifier waiver or second login was added.

At 20 complete pages, the current job had 110 printed route rows and provisional discrepancies on pages 1, 7, 10, 13 and 19. Page 1's census normalized a source space before a period; page 7's extraction omitted the printed `Location` token at the end of the `Farol Norte` heading's captured body text; page 13's census added trailing spaces to two printed cells; pages 10 and 19 had heading-census differences. The page 7 captured body is about Praia da Ursa even though its h1 is `Farol Norte`; both are present in the sealed source, so the verifier preserves that source inconsistency. Model image assessments also left 33 regions unresolved and 643 individual label citations invalid across the first 20 pages. These are provisional source-bound checks, not approved corrections. The original global retry selector would have retried extraction on every affected page and left the separate census differences untouched. It now plans the single allowed retry pass separately per affected page, keeping one retry cycle and immutable first passes. The isolated QA API and automation image were rebuilt, and the same job resumed after an interrupted lease at 21 pages. Remaining discrepancies still block export.

At 22 complete pages, one more census copied a table cell with an added trailing space. The verifier now reports that exact source-cell discrepancy without also reporting absent normalized fields as separate differences; an explicitly conflicting normalized field still blocks. Its focused regression test and the API rebuild passed. Across these 22 pages, the model left 37 image regions unresolved and marked 124 regions with labels that have no unique printed-route citation. Each of those 124 regions has a distinct captured asset identity, so visual review cannot be reduced to a single decision on a reused image.

The restarted isolated QA API still returned `409 topo_export_blocked` for Cabo with the job at 22/121 pages. The full workspace typecheck, focused topo verifier/export tests, migration-ledger tests, and Platform dispatcher tests passed; the migration ledger in QA records the pinned hashes of migrations 049 and 050. These checks establish implementation integrity while the Cabo source and human review gates remain open.

Pages 19 and 23 each had a census that omitted the web `Legends` h1–h3 heading, while page 10 omitted several web headings. The source-only prompt now explicitly includes `HOW TO GET THERE`, `APPROACH`, `COMMENTS`, and `Legends` when they are h1–h3, and limits the map-legend exclusion to PDF pages. The seven focused worker tests passed. After page 24 was fully checkpointed, the QA runner was switched to the rebuilt automation image without deleting or changing its 24 retained extraction and 24 retained census passes. The single directed retry remains unused.

The first complete page after that switch, page 25, has no new source-text or heading discrepancy in the early verifier. Page 24, which used the older instruction, retained three exact-cell differences, two explicit normalized-name differences, and a heading difference; all remain blocking and are candidates for its one census retry. At 25/121 pages, the QA job still has no directed retry and no human-approved Cabo revision.

The 121 immutable Cabo composite page sheets were copied from QA and individually hash-compared with their container originals; all hashes matched. The combined copy hash-list digest is `9fe7c9b394d8fe8aa477336dc4ed0c782085d78fd7bf8ae363ce1491ec0306eb`. Every sheet was visually inspected, including the separately paginated English and Portuguese sector tables through Espinhaço page 6/6. Working source observations and seven reopened original page 10 asset identities are recorded in `/home/sidecar/rockingest-qualification-20260926/cabo-visual-review-working-20260927.md`. This is review preparation, not a page verification stamp or export approval; native decisions wait for the final Cabo revision.

At 62 complete pages, the independent extraction and census image assessments disagreed on 368 region decisions or label sets. A concrete missed blocker was page 50 region 3: its census claimed `no_route_labels`, while extraction listed route numbers and the SHA-256-matched original visibly marks lines 1–14. The verifier now emits `image_pass_disagreement` for every differing region and checks extraction coverage. The QA API was rebuilt with that rule; the read-only partial receipt is `/home/sidecar/rockingest-qualification-20260926/cabo-partial-verifier-new-image-check-20260927.json`. Human source-bound image decisions remain pending.

The isolated QA browser API also accepted separate PDF, PNG, DOCX and ZIP upload fixtures. PDF, PNG and DOCX each completed a one-page native ingestion run; the ZIP expanded into ordinary PDF and PNG captures, and those child documents each completed a one-page run. None registered as a web snapshot. Each unresolved fixture document returned `409 topo_export_blocked` from `GET /topo-export`. These format checks do not count toward either gold approval.

The Baía QA approval endpoint also rejected a deliberately stale revision identifier with `409 stale_topo_review` after the approved revision existed. The model-pass parser rejected malformed or duplicated JSON keys in six focused worker tests, and the subscription retry tests covered bounded `429` backoff. The earlier interrupted Cabo ingestion lease resumed from its source checkpoint. The full Cabo model/image gate remains pending.

A separate synthetic legacy-v1 compatibility fixture was appended to the isolated QA database using the already approved exact Baía records, with a revision time before the current v2 revision and no independent receipt. It is labelled as a fixture, not historical source evidence. The QA browser clicked its retained revision link, downloaded v1 JSON, compared it with the immutable revision endpoint, then downloaded the current Baía v2 JSON again. Both succeeded; current v2 stayed selected. The credential-free receipt is `/home/sidecar/rockingest-qualification-20260926/baia-v1-compatibility-20260927.json`. A real retained production v1 download still needs a production browser check if such an approval exists.

An independent join of all 2,049 captured image regions to promoted source-asset evidence found two missing rows: the same 408,916-byte, single-frame GIF with SHA-256 `1300f04665b6f035a3cafe0cde19da3793a88711a5924e8c9ae1fc12a090dfea` on pages 31 and 71. The original blob remains in the sealed archive and was verified there. Native promotion now admits one-frame GIFs as lossless PNG evidence and still rejects animated GIFs; the exact existing QA pages require append-only promotion before the image gate can pass. The targeted pipeline test passed for both cases. This does not modify the original source, page artifact, or active model job input.

Both exact QA pages were promoted through the rebuilt ingestion image after Cabo page 25 checkpointed and the model runner paused. The native one-shot command verified the sealed archive and original GIF, appended two source-asset evidence rows and immutable promotion artifacts, and created no human stamp. Their shared PNG evidence SHA-256 `e9a4fc2b296b7b342b9d1f7ddfbcdf7b655f1adfcf2fc5bba4705bc1e8c8bc85` was rehashed from storage. An independent database join now finds evidence for all **2,049/2,049** captured image regions. The credential-free receipt is `/home/sidecar/rockingest-qualification-20260926/cabo-gif-promotion-20260927.json`. Model image assessments and human decisions remain separate gates.

The same Cabo QA runner resumed at 25/121 pages with 25 extraction and 25 independent census passes retained, and `GET /topo-export` still returned `409 topo_export_blocked`. No production release or default flag change was made.

Two `/logistics` pages have identical HTML and asset fingerprints in the frozen and new captures while only the new version has a sealed visual sheet. Migration `049_web_page_image_evidence_identity.sql` adds the image digest to the native page-version identity, preserving both immutable rows. It was applied to isolated QA; a transaction test inserted both identities and rolled back without changing retained data. The production migration remains pending release.

The first Cabo ingestion attempt stopped at page 18 because two sealed JPEGs are 28.9 and 26.3 million pixels, above the 25 million pixel crop bound. The original archive was unchanged. Captured rasters up to 40 million pixels now promote as deterministic lossless tiles, each with an exact source pixel box and the original blob digest. The ingestion image's evidence-pipeline tests passed (10/10). The failed QA run resumed at page 18; the database then recorded four tiles for each oversized JPEG, all below the crop cap. A separate interrupted-lease check stopped the worker at checkpoint 56, expired only that QA lease, and proved the final rebuilt worker natively requeued the run from page 56. One unreferenced partial scratch crop was removed after a database reference check. Baía ingestion remains separate. The isolated browser stack is running, the Baía v2 endpoint returned `409` with incomplete capture, missing records, and missing human approval, and its rebuild endpoint rejected partial ingestion with `409`.

The bounded Sol image canary **passed** in the actual QA automation image and Codex child boundary. The source was Baía page 1 PNG SHA-256 `4a601d1285740e5965289666d2d29c731bed69f90dad1c984ada49faa6c016bd`; `gpt-5.6-sol` at high effort inspected it and correctly returned four white numbered circles. The reproducible gate is `tests/e2e/sol_image_canary.py`, run with that exact image mounted at `/source.png` in the isolated QA `codex_topo_records` service. The pinned CLI was 0.153.4 and used only the commissioned subscription cache. This required the Codex child's private temporary directory and a writable temporary mount root for bubblewrap; the isolated SELinux QA host also needed `label=disable` for that service, matching the production host's AppArmor boundary. The production topo Compose service now uses a mode `1777` private `/tmp` while retaining its read-only root filesystem and model-tool credential deny profile. Earlier ad hoc canaries failed when those runtime settings were absent; they do not represent a Sol entitlement failure. Full independent passes, gold comparison, human review, and exports remain unqualified.

The current source queue did not link to its existing topo workspace. A direct link initially exposed another failure: the older combined document view returned a 34 MB payload for Cabo and timed out in the browser. Source detail now opens a dedicated topo view with a single selected source image; the topo projection adds only page IDs and numbers. Progress reads avoid rehashing the 1.63 GB source archive while no revision exists or a job is active; enqueue, finalization, review, approval and export still verify the complete source bytes. The isolated QA browser smoke `tests/e2e/topo_browser_smoke.mjs` passed for both Baía and Cabo: the source detail link reached the structured topo view, the selected image decoded, `GET /topo-export` returned `409`, and the versioned download remained hidden. Web and API typechecks and builds passed. This is a UI access receipt, not a model or approval receipt.

The QA automation image was rebuilt with the reviewed Sport/Boulder/SECTORS index-heading instruction. The runner restarted on that image after 64 extraction and 63 census passes had been retained; an interrupted lease for only this QA job was requeued, and it resumed from the checkpoint. The revised QA web form requires a deliberate image decision. A containerized Chromium smoke using `tests/e2e/Dockerfile.browser` and the current build passed for Cabo with `409` and no download link. The same smoke used the source-document identity for Baía and clicked and compared both the current approved v2 download and the explicitly synthetic retained v1 fixture. These UI checks do not clear Cabo's source, image, or human review gate.

The 2,049 Cabo image regions on 119 nonempty pages form 39 exact ordered asset sequences; every sequence recurs on at least two pages. Pages 30 and 70 use a page-image fallback without captured regions. The credential-free sequence map is `/home/sidecar/rockingest-qualification-20260926/cabo-image-sequence-groups-20260927.json` (SHA-256 `d8ff693ecc11430a99a10daaaf25b910c650217f0960bf5a7c8d9646405326cf`). Exact asset reuse supports one full-size visual observation across repeated appearances, but each model assessment and human decision must still bind to its own page and printed rows. At 70 complete model pages, a read-only comparison found 501 blocking image regions and 440 regions provisionally assessed as having no route labels; none of those model outcomes counts as human approval.

At 76 complete pages, Sol's second attempt saved page 76 extraction after the first operational timeout, and its separate census also completed. All 45 printed Portuguese boulder rows and seven headings are present; five census name cells have extra spaces and remain blocking for the one directed retry. The read-only image review worksheet now has 555 issue regions through page 76, all still pending page-specific native decisions. An isolated QA database backup at this checkpoint is `/home/sidecar/rockingest-qualification-20260926/qa-db-page76-20260927.dump` (SHA-256 `929422cee631b1b92d03fd298528bcb408dd4e003d3bd1001398f801db37b9ff`).

At 80 pages, the Portuguese anchor safety page exposed an h4 image caption being treated as a separate safety note by the deterministic record builder, although the independent web-note rule admits h1–h3 sections. The captured h4 text stays in the source-unit inventory; record construction now excludes it from safety notes without changing the active job's inventory hash or saved passes. The focused record tests and API typecheck/build passed, the isolated QA API was rebuilt, and the page's unsupported-record issue disappeared in a read-only verifier rerun. Sol's census still truncates the two long safety notes, so `source_census_notes` remains blocking for its directed retry.

At 90 completed pages, both independent passes cover 615 of the 862 printed Cabo rows. English Náufragos page 2 and Praia da Ursa page 2 added no non-image source discrepancies. The separately new English Espinhaço page 2 includes ten printed rows and long access notes, all reproduced, but its census added whitespace to three exact table cells. English Aroeira page 2 preserves the printed unknown name `?` and `Proj.` entries across ten rows; its census added trailing spaces to six `No bolts` cells. These nine exact-cell differences remain blocking for the one directed retry. The read-only image worksheet covers 683 issue regions through page 90, each still pending page-specific review; no Cabo correction, approval, or default flag change has been made.

An all-region image comparison at this checkpoint found one additional reviewable assessment outside the issue list: page 82 region 10 contains a numbered access line and two visible rappel labels, while both model passes called it `no_route_labels`. The SHA-256-matched original was reopened; a provisional source-bound `unlinked_labels` challenge now preserves those annotations without attributing them to the single printed Cinzentos row. This makes 684 pending worksheet entries. The isolated QA database was backed up at the page-90 checkpoint to `/home/sidecar/rockingest-qualification-20260926/qa-db-page90-20260927.dump` (SHA-256 `c7a85a9a2d23142e20299480b924088bb9e215bdb0087e6ebf0f86aa8bcd4775`).

At 95 completed pages, 656 of 862 route rows have both passes. Pages 91, 93, 94 and 95 add no non-image source discrepancy. Page 92's one Portuguese Cinzentos row is present, but its census adds a trailing space to `Boulder` in the printed Type cell. This raises the read-only directed retry plan to 26 pass assignments. The provisional image worksheet has 747 entries, including the page-82 challenge, all pending native review. An all-region assessment check for pages 91–95 found no further `no_route_labels` decision on an asset whose inspected original has provisional unlinked labels.

At 101 completed pages, the two independent passes cover 710 of 862 printed Cabo rows. Pages 99–101 preserve every route row, heading and access/safety note, with no new exact-cell difference; the directed retry plan remains 26 pass assignments from earlier pages. The provisional worksheet covers 843 distinct page-region entries through page 101, including source-bound challenges of model `no_route_labels` decisions on visibly marked originals. No Cabo review or approval has been submitted. A QA database backup at page 100 is `/home/sidecar/rockingest-qualification-20260926/qa-db-page100-20260927.dump` (SHA-256 `e9e4767d76391f61164595f33c74c693e2efd7a17c4bedd0f8141e744a06827c`).

The 214 distinct assets outside the flagged-asset worksheet were screened in eight indexed contact sheets at `/home/sidecar/rockingest-qualification-20260926/cabo-unflagged-contact-sheets/`; six suspect originals were reopened full size. The marked examples identify sectors, approach paths or climber positions rather than printed route-row labels. This screening remains provisional until each page and final image assessment is bound to the completed revision.

The generated Cabo overview sheets display image regions in captured DOM order, while ingestion assigns region keys after sorting the same original assets by size. For example, page 100 overview region 4 shows SHA prefix `33044169`, but ingested region 4 is `581dc7dc`. Both exact originals are retained. Model staging and human review bind each region to the full original asset SHA-256 in the ingested artifact; overview sheet region numbers are not used as citations. The index mismatch is a qualification finding that must be resolved or explicitly accommodated before production rollout.

The offline sheet builder now orders future sheets by the same descending captured asset size as ingestion and identifies that derivation as v2. This does not regenerate the sealed Cabo v1 sheets or change their archive hash. The topo review UI directs reviewers to open the original captured asset and match its SHA-256, which is the binding used for current QA and production imports. A focused builder ordering check, a comparison of all 22 page-100 asset SHA-256 values with the ingested order, and the web typecheck passed.

At 105 completed Cabo pages, both independent passes cover 748 of 862 printed rows. Pages 102 and 103 have no new source discrepancy. Page 104's census added a trailing space to `Trópico de Cancer`; page 105's census inserted extra spaces into two `Rebolted` cells. The exact source cells remain unchanged, and the single directed retry plan has grown to 28 pass assignments. Page 105's 23 image issues reuse previously inspected Espinhaço originals; the provisional worksheet covers 918 unique page-region entries, with no native Cabo review or approval yet.

At 108 completed pages, both passes cover 771 printed rows. Pages 106–108 preserve their ordered rows, headings and notes. Page 107's census added trailing spaces to six `Rebolted: No` cells and one route name; page 108's census added spaces to eight printed cells across the first-ascent, style and name columns. These exact-cell differences remain on the directed retry plan, now 30 pass assignments. The image worksheet has 963 distinct page-region entries through page 108, including the page-82 challenge, all pending page-bound human review.

At 110 completed pages, both passes cover 791 printed rows. Pages 109 and 110 match their source rows, headings and notes exactly, so the directed retry plan remains 30 pass assignments. Their 37 image issue regions bind to previously inspected original asset hashes. The provisional worksheet has 1,000 distinct page-region entries, including the page-82 challenge; an all-region crosscheck on pages 106–110 found no additional no-route decision on an original provisionally classified as containing unlinked labels. No native Cabo review has been applied. A QA database checkpoint is `/home/sidecar/rockingest-qualification-20260926/qa-db-page110-20260927.dump` (SHA-256 `830e8e2efe1a4a726a282426f8d91efa27c809cfab17ae7d3aa28a0ab4caa927`).

At 113 completed pages, both passes cover 816 printed rows. Pages 111–113 each match their independent source rows, headings and notes, leaving 30 directed pass assignments from earlier discrepancies. The provisional image worksheet contains 1,053 unique page-region bindings through page 113, all pending native review. The next pass was queued under the worker's host-load limit; no retained pass or sealed source changed.

At 115 completed pages, both passes cover 828 printed rows. Pages 114 and 115 match their ordered printed cells, headings and notes; the directed retry plan remains 30 pass assignments. The provisional worksheet has 1,096 distinct image issue bindings through page 115, including the page-82 challenge. An all-region crosscheck for pages 111–115 found no additional model no-route decision on an inspected original with provisional unlinked labels. Native Cabo review is still pending. The QA database checkpoint is `/home/sidecar/rockingest-qualification-20260926/qa-db-page115-20260927.dump` (SHA-256 `50a19e7b3de8d6e7e1f74592d8031e6ff05aee30da7690c4701f51c8e7bb6a1a`).

At 120 completed pages, both passes cover 861 of 862 printed rows. Pages 116–118 and 120 preserve their ordered rows, headings and notes. Page 119 preserves its ten rows but its census added a trailing space to the printed `Aresta Indigesta` name, raising the one-cycle directed retry plan to 31 pass assignments. The provisional image worksheet contains 1,208 unique page-region entries through page 120, all pending native review. An all-region crosscheck on pages 116–120 found no additional model no-route decision on an inspected original with provisional unlinked labels. A QA database checkpoint before the last page and retry is `/home/sidecar/rockingest-qualification-20260926/qa-db-page120-20260927.dump` (SHA-256 `58b09292a68fb0d9933b6f19f7e270c735f33fa61f048b810b39d057c8f4c6c2`).

The initial Cabo sweep has now retained both independent passes on all 121 pages and all 862 printed rows. Page 121's single repeated row, headings and notes match its own Portuguese source. The read-only verifier found 91 non-image source issues across 29 pages and planned 31 directed pass assignments for the one allowed retry cycle, which the native coordinator has started. It also found 1,230 distinct image issue regions and 315 unresolved image assessments. The provisional worksheet covers every image issue region plus the independently challenged page-82 region 10, for 1,231 unique page-region bindings. An all-region audit counted all 2,049 captured image regions and found only that one additional no-issue challenge among the inspected assets. None of these findings is a native human decision or approval. The complete initial database backup is `/home/sidecar/rockingest-qualification-20260926/qa-db-initial-passes-complete-20260927.dump` (SHA-256 `5624d34ad395840409476ccb2dd414ba68c906e8c47eafe50c3fd79b22bb3144`).

The first directed passes corrected page 1's missing note and page 10's heading census. Page 7's extraction retry still omitted the standalone `Location` map label that the retained source inventory includes at the end of its area description. The SHA-256-verified page image and original artifact identify `Location` as a separate normalized HTML block after the prose paragraph; the same source structure appears on the Portuguese area pages. A narrow verifier rule now accepts an area observation ending immediately before that exact final standalone map-label block, while the deterministic record and citation keep the complete source wording. It does not accept missing prose or a label that is not a separate source block. The API build and 18 focused verifier tests passed; the isolated QA API was rebuilt, and a read-only full comparison cleared the three affected description mismatches on pages 7, 42 and 44. The remaining source and image issues still block approval.

At ten saved directed passes, the then-current read-only comparison had 75 non-image source issues, down from 91 initially. Page 24's extraction retry and page 30's paired extraction and census retries corrected their discrepancies. Page 21's census retry inserted one trailing space in the printed `Adventure` Style cell, which the exact JSON comparison reported as a blocker at that checkpoint. The QA database checkpoint is `/home/sidecar/rockingest-qualification-20260926/qa-db-retry10-20260927.dump` (SHA-256 `3281a3e303aa80f89692c8ce4ea1fbcadb270786ce8772babf59462afe744273`).

The web-cell comparison now uses displayed whitespace, consistent with the source parser's trimmed cells and the independent source/gold inventory's display-text comparison. Ordered cells, headers, words and punctuation must still match; explicit conflicting named fields remain blockers. The verifier retains the exact deterministic source fields and source columns rather than replacing them with model whitespace. Model outputs, source bytes, citations and earlier receipts are unchanged, and PDF fields still require exact comparison. The API build and 19 focused verifier tests passed, including changed punctuation and explicit field conflicts; only the isolated QA API was rebuilt for the live comparison. No native Cabo review or approval has been applied.

The live comparison after that rebuild reported five non-image issues on pages 35, 37, 43 and 77. Page 35's completed directed census still joins the printed `error s` and removes the space before the period in `activity .`; these changes are not accepted by display-whitespace comparison. Its exact sealed sheet was rehashed (`9dc5bcfa7a926faf58c33640933e86f6c3a3e1c895d532a8d992fdda08c436d6`) and reopened to check the warning. The read-only page diagnostic now selects each effective directed pass independently and records the selected pass identity. A 2,049-region audit after 15 directed passes found no new issue asset SHA, but page 10 region 10 now needs an assessment challenge because its directed output calls the already inspected labeled original `no_route_labels`. Final native review must reconcile the completed outputs rather than apply the initial worksheet unchanged.

The current QA web build passed a fresh containerized Chromium check for Cabo: the topo workspace opened, its exact source image decoded, and the preapproval export still returned `409 topo_export_blocked` without a download link. The receipt is `/home/sidecar/rockingest-qualification-20260926/cabo-browser-preapproval-retry15-20260928.json`. Source discrepancies, image decisions and native approval still block rollout.

At 20 saved directed passes, three source-only note discrepancies remain on pages 35, 37 and 77; no route-row or column discrepancy remains. Page 43's directed census cleared its note difference. Page 37's completed census removes the printed space in `www.cragchemistry.com .`, which remains blocked. The QA checkpoint is `/home/sidecar/rockingest-qualification-20260926/qa-db-retry20-20260928.dump` (SHA-256 `9627226d656f3113f726bd9b13ded86670f86360ee372143942d9ef9073ac29d`). The prepared Astra comparison is read-only, uses the same staged sealed source and directed prompt, and cannot run until the complete Sol retry cycle has finished. Its candidate output cannot register a pass, clear a review issue or approve an artifact.

Inspection of the exact raw HTML changed the interpretation of two apparent wording errors above. Page 35 prints `error</span>s` and `activity</span>.`; page 37 closes the `www.cragchemistry.com` link immediately before the period. The capture and normalized HTML block parsers inserted spaces at those inline boundaries. Sol's joined wording therefore matches the original HTML, although it differs from the retained capture text and its derived overview sheet. The new internal comparison reconstructs a complete section only when every retained body block has an unambiguous match in SHA-256-verified original HTML. It accepts that original inline text without modifying the sealed bytes, inventory, fields, citations or model outputs. Actual source spaces, changed words, missing paragraphs, unmatched blocks, ambiguous matches and changed HTML remain blocked. The API build and all 24 focused HTML/verifier checks passed, including an integrated complete-note comparison and an omitted-paragraph negative case. The QA API rebuild and live source check follow before any review decision.

After that QA API rebuild, the full read-only comparison reports **zero non-image source discrepancies** across all 121 pages and 862 rows. Its receipt is `/home/sidecar/rockingest-qualification-20260926/cabo-partial-verifier-original-inline-html-20260928.json`. The native one-cycle retry plan is still completing all 31 immutable assignments; it is not shortened because the comparison changed. The live result still has image disagreements, unresolved assessments and labels without a printed-route citation. No page check, image correction or Cabo approval has been appended yet, and default enablement remains blocked until the completed-cycle review and downloaded gold artifact pass.

## 2026-09-29 isolated QA source activity and Catalog name gate

The later QA Cabo review reached an approved v2 browser download with 862 route rows, 2,051 image assessments and zero gold issues. The retained download SHA-256 is `7ffdf56e2139eb7a662d7195e36d062713205e1008d8a86ea6e1b0671177b234`; see `/home/sidecar/rockingest-qualification-20260926/qa-final-downloads/cabo-v2-browser-download-20260928.json` and `/home/sidecar/rockingest-qualification-20260926/cabo-v2-gold-check-20260928.json`. These receipts qualify the isolated QA artifact only.

The 2,051 assessments comprise 2,049 captured image regions and two whole-page visual checks. Pages 30 (`/en/logistics`) and 70 (`/logistics`) contain no captured image regions; their `regionKey: "page"` assessment hashes are exactly the sealed visual-sheet hashes `571594c8ad68a63f4d2e2f731eb8156edcb8080344535ea8008f15dba0390edb` and `7cd2c7da3f4167f1d354a9bb7db1245414a1eb0e9ba2f842bd002dadef92ab97`. The 2,049 source-region census and 2,051 exported assessment count therefore measure different, explicitly bound evidence sets.

The source workspace now shows page preparation, Catalog AI page review, topo model passes, human checks and RockDB source copy as independent activities. An already prepared page can show its actual Catalog AI state while another page is still being read. The original page, feedback and extracted table have separate scroll areas; the extracted table spans the full source width. The new queue response uses `/api/workspace/v1/source-queue/v2`; the existing v1 response retains its strict shape. The QA browser checked the real app on all 121 Cabo pages and page 69's original, review and table panes with no browser error or write. Its receipt and screenshots are in `/home/sidecar/rockingest-qualification-20260926/qa-browser-source-activity-final-20260929/`. The branch is not a production release.

Before activating the branch in isolated QA, the database was backed up and its archive and copy hashes verified: `/home/sidecar/rockingest-qualification-20260926/qa-db-before-source-queue-20260929.dump`, SHA-256 `62a6030b27a9f14a77f54d8027255008093e55bef11ef2427e296ca689c9740e`. Native migrations 051 and 052 then applied through the migration ledger. The queue query passed against that schema, API and web builds passed inside a container, and the running QA API remained healthy with zero restarts after the 121-page browser read. The status receipt is `/home/sidecar/rockingest-qualification-20260926/source-activity-ui-pending-verification-20260929.json`.

Unnamed and repeated source climbs now remain distinct in Rockingest's V2 proposal projection: an absent name remains empty, and identical printed attributes with different citations keep different source identities. The matching RockDB branch accepts empty Rockingest V2 problem and route names while preserving Rockdev's newer problem-contract gate. A new append-only Catalog migration permits empty canonical names and supplies neutral display labels in reads. RockDB's fresh migration runner and all 21 hashes, database SQL fixtures, V2/V3/V4 contract checks, and an actual isolated proposal, publication and search workflow passed. This is a tested integration change, not a live Catalog write; the RockDB branch is `unnamed-source-routes-20260929` at `fc7296b`. Its release checks now include migration 021 in the inventory and operator image smoke expectations.

The isolated QA API also transferred all six prepared QA sources through a native RockDB media gateway with separate QA evidence storage and machine tokens. The sealed Cabo archive copy has exact SHA-256 `c6bfbf52a390c77c7a02fa37b37d62421e5eef33041d920e72c043afad1f53c3` over 1,632,758,627 bytes; the exact Baía PDF copy has SHA-256 `b67f0e641e5d3a60d16ab06dd7e23bf3b320cfe7b1f3fe1262e450fd1012eac7` over 807,838 bytes. Both RockDB objects were independently rehashed after transfer, are mode 0400, and have source-bound receipts in the QA database. An unauthenticated receipt read returned 401; digest-bound receipt reads returned 200 for both objects after restarting the Compose-managed QA gateway. The actual QA browser now shows “Source hash and size verified” for Cabo, with no browser errors or writes; see `/home/sidecar/rockingest-qualification-20260926/qa-browser-source-copy-20260929/receipt.json`. This QA gateway used a local dependency smoke build. It does not qualify a production RockDB image or prove the production source-copy receipt.

RockDB's production validator, backup, release-contract, script and workspace unit suites passed, as did package typechecks, using available local dependencies. An exact lockfile `npm ci` could not complete offline because its pinned registry objects were absent from the local cache. The rebuilt digest-pinned image smoke and production release gates remain open. The retained Firefox automation endpoint was reachable, but a fresh read-only navigation did not remain at the Hub or Rockingest origin, so no current authenticated browser identity was established. No credential was read or production approval attempted.

Production Cabo completion, two commissioned passes, independent original-byte comparison, genuine Platform review and approval, production v2 download, the requested Baía 2020 conflict exercise, and direct releases remain required. The production state host was not reachable by its pinned hostname during this QA check; no production acceptance or default enablement is claimed.
