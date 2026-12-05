# Capture and document review

## Unattended processing contract

Rockingest's product promise is fully unattended processing from addition of a
supported source until its extracted facts are ready for human review and
approval. Human input in that interval consists of adding the source and
reviewing, correcting, approving, or refusing its facts. Review includes cited
text, images, safety-sensitive information, and conflicting source evidence.
Approval of extracted facts is the human decision. Independent topo extraction,
census and verification run automatically; they are not separate mandatory
human stages in the current workspace.

The application owns capture, validation, conversion and OCR, ingestion,
extraction, automated checks, source evidence needed by those checks, queue
progression, retries, restart recovery, and technical remediation. Technical
repair must use the existing isolated verification and release boundaries.
An exhausted job budget transfers work to automatic remediation; it must not
require a source reviewer to operate a retry button, repair a parser, or deploy
code. Upstream outages, authentication interruptions, rate limits, and host
pressure retain durable work and resume automatically when their prerequisites
are available. Unresolved technical blockers remain visible and block approval.
They cannot be turned into a factual review decision or silently waived.

Fresh interpretation budgets count semantic review targets, with an initial
allowance of 16–40 native calls. Recent independent verification progress can
earn at most two eight-call extensions. Four additional calls are reserved for
independent verification; repairs cannot spend that reserve. Retries, process
restarts and deployments retain spent calls. Account waits and replayed outputs
do not count as new calls. Retained budget blocks can enter one automatic
verification recovery per feedback epoch when allowance remains. Exhausting the
full bound remains an explicit technical blocker, never completed extraction.

The “Working now” panel above Sources and on each source review screen lists
native calls holding a live execution lease. It shows the actual model, source,
task and elapsed call time. Enabled accounts and queued work are not running
calls. A failed or stale activity refresh clears the live display.

Monitored URLs run this workflow for every new source version. A factual
correction or refusal that requires reprocessing queues the technical work
automatically and returns current evidence for another human review. Intentional
pause, cancellation, source removal, and optional diagnostic controls remain
available. Closing the browser does not suspend accepted processing.

Acceptance requires:

- File and URL sources reach reviewable facts after a single accepted source
  addition, without a later processing action or an open browser.
- Every required capture, preparation, extraction, automated review, and
  verification stage queues and advances automatically.
- Interrupted work, transient failures, and exhausted per-job retries recover
  or enter automatic remediation without human technical intervention; required
  evidence and immutable history survive every transition.
- New monitored snapshots and reprocessing caused by review feedback follow the
  same unattended path.
- Human attention requests identify actual factual decisions. Technical work
  reports its own status and never requests a factual approval to bypass failure.
- Approval remains unavailable until the current source's required evidence and
  automated checks are complete; only the authenticated human can approve.

This contract is a requirement, not a claim that the live release has passed
these checks. Migration 054 and the unattended workspace implement progressive
fact review, provider-neutral controllers, durable capture checkpoints, automatic
cooldown recovery and exact approved-fact delivery. Live qualification still
requires a fresh backup and isolated restore, the two retained real sources and
the parser-promotion acceptance drills. Historical exports and V1 proposals
retain their original human approvals and authorization contracts.

## Current workflow

Migrations 076–088 introduce the durable source workflow. PostgreSQL owns each
source run's tasks, dependencies, attempts, retries and completion barrier. The
native admission probe and source progress response read the same workflow
views. Capture, extraction, page evidence, model review, correction verification,
source verification and configured source-copy transfer execute as bounded tasks.
The API coordinator only registers due intake and advances bounded completion
and transfer steps; it does not run model passes or PDF conversion.

An executor holds a session guard and an expiring token tied to the run's epoch.
Outputs, durable checkpoints, successor tasks and completion commit together.
Lost executors release their session guards; reconciliation makes their existing
tasks eligible again. A pause or cancellation fences previous owners. Retries
retain the same task and append attempts, without an operational attempt cap.
A heartbeat renews ownership but never advances the progress counter.

Source turns are tracked separately for each executor and service class.
Preparation, review and presentation cannot reset a source's extraction turn;
completed page tasks still count when rotating between sources.
If an allocation ends before a newly claimed source saves any output, an orderly
yield restores its previous turn. Replayed receipts do not count as new output.
Lost executors still rotate behind peers while retaining their retry identity.

“Automated work complete” requires closed discovery, all accepted child sources
completed, validated page coverage and evidence, source verification, and zero
remaining automatic tasks. Human fact decisions remain separate. Child sources
are displayed under their parent, and their checkpoints cannot refresh the
parent source's stalled extraction or verification stage.

Progress includes captured/extracted/checked/presented pages, ready facts,
remaining and runnable tasks, immutable work checkpoints, explicit blockers and
classified interruptions. Timing preserves original acceptance and separately
reports the current run's real and active elapsed time. Active time excludes
the union of recorded pauses and actual downtime; provider cooldowns, resource
waits and recovery attempts count as active time. Historical active time is not
invented for periods without observations.

These are implementation invariants, not a release qualification receipt. The
six independent native cases, their failure controls and retained-source live
verification remain required before starting another soak.

The current workspace has Sources and Settings. Source intake accepts mixed
files and URLs with Add and process. Sources are grouped by:

- **Ready for review:** extracted facts need a human decision.
- **Processing:** capture, extraction, verification or recovery is underway.
- **Approved:** no new facts await review. For a URL, monitoring continues and
  the row shows its next scheduled check.

Ready verified facts take precedence over unfinished technical work elsewhere
in the source. Delivery status is separate from factual review status. Opening a
source presents subject rows, fact columns and original quoted/image evidence.
Coherent sections become reviewable progressively. Older versions are read only.

## Source identity

Upload completion acknowledges received bytes and returns a capture receipt.
It does not create an ingestion run. A bounded preparation job validates the
file, promotes a durable immutable source, records its cleanup receipt and source
version, then queues parsing. A native PDF that passes validation keeps its bytes.

PDF cleanup uses OCRmyPDF 17.12.1 redo processing, PDF output, optimization zero,
PDFium 5.13.0 and pikepdf 10.13.0.post1. Rendered text regions require independent
OCR agreement; matching lines can survive disagreement in another line. The
received invisible layer cannot corroborate itself. Excluded spans retain their
locations as review issues. Page renders, geometry, rotation, annotations and
visible text must match before promotion. A mismatch fails preparation.

The converter/OCR child has no Internet sockets or inherited database connection.
CPU, address space, output, scratch, process lifetime and logs are bounded. Page
checkpoints retain classified regions for retries with the same input and recipe.
An interrupted job loses its lease; the next worker resumes it. Failed technical
bursts become eligible after a bounded cooldown without a reviewer retry.
Intentional cancellation retains received bytes and immutable provenance.

Native page reviews share one host work quantum across context preparation,
the first model call and any schema correction. They reserve 90 seconds for
recording results and cleaning up the provider process. Timeout retries cannot
extend that quantum, and a correction receives only the remaining time. A
timeout records failure; it cannot supply a completed page-review receipt.
The required `review-execution-budget` qualification covers slow preparation,
retry limits, schema correction and a hung subprocess.

Only replaced PDF input copies become eligible for deletion, after source
promotion commits and the stored source hash is verified. Deletion is resumable
and records its receipt on the capture. It never sets the source document's
historical `originalDeletedAt` field. DOCX originals and ZIP transports remain
retained. Historical source documents, rendered evidence, stamps and receipts
remain immutable; “Prepare cleaned successor” creates a new source version.

DOCX conversion uses offline LibreOffice 25.2.3.2 with macros disabled. Package
validation rejects active and externally retrieved content. ZIP is transport:
500 entries, 10,000,000,000 streamed bytes and 100:1 per-entry compression limits
apply before publishing child memberships. Paths are normalized and checked for
duplicates and traversal; encrypted entries, links, devices, nested transports
and spoofed DOCX packages are rejected. Unsupported entries are recorded as
skipped. Hash deduplication preserves every capture and archive membership.

An authored placemark image acquired after a website edition was frozen can
enter as a `rockingest.linked-map-topo-supplement.v1` companion to that edition.
Its ZIP contains `manifest.json` and one `sha256/<digest>` member for each
declared original. The manifest binds `sourceArchiveSha256`, `sectorPage` and
`mapSha256` and lists `images` with the exact KML `marker` and `requestedUrl`,
the captured `finalUrl` and `capturedAt`, and the image `sha256`, `bytes`,
`pixels` and `media`. The original marker descriptor records `ordinal`, `name`,
`point` and `descriptionSha256`. Ordinary discovery checks the parent’s KML and
captured page placements before waking the same section. Its inventory retains
both source originals and their URLs when the placemark roster and canonical
gallery rendition agree. The check covers image association and leaves the
guide-map, climb location and drawing evidence requirements to their own readers.

## Fact decisions, repair and delivery

Source review follows the source page sequence, including pages without extracted
facts. Rows follow retained source positions. A row spanning pages keeps the
whole span together; overlapping spans merge without duplicating the row.
Selecting a row highlights its retained source region directly on the page.
The source viewer starts at readable text size and supports zoom, pan and fit
width. Missing exact geometry is reported rather than replaced with a guessed
highlight. Original captures and approval evidence hashes remain unchanged.

Rockingest numbers rows across the complete review snapshot. Column a is the
subject; subsequent columns use b through z, aa and onward. Filters and page
navigation preserve these references. Rejecting selected facts opens an optional
instruction box with row/cell mentions such as @1 and @2b. An empty prompt is
valid. Mentions provide context and never expand the rejection selection. The
server stores the exact referenced subjects, fields, values and evidence with
one immutable feedback batch. An open draft freezes its reference mapping;
refreshing a stale draft explicitly remaps aliases and deselects changed values.

A durable repair job uses the configured native agents, followed by independent
source verification. Verified replacement facts return pending human review with
the previous value retained. Unsupported results remain explicit. Agents can
recommend a parser patch through the existing patch and deployment gates. Old
page refusals retain their human history and pending work is adopted into this
workflow; new rejections use fact feedback. Migration 064 separates human
feedback authority from agent candidate revisions and requires controller
receipts for both correction and verification.

Each fact decision binds its current run, subject, field, value hash and evidence
hash to the actual opaque Platform reviewer UUID. Decisions are append only;
stale browser selections cannot approve changed values. A correction enqueues a
native provider verification job automatically. Its coherent section remains
Processing until the controller receipt exists, then returns for human review.
Unsupported corrections remain explicit and never become silent approval.

Monitored versions carry only verified, confident unchanged values with their
original human approval. New, changed and uncertain values require a decision.
Absence is reviewable only when the complete selected capture scope and every
page's automated review are verified. A partial snapshot cannot erase a fact.

Approve and submit obtains an exact Platform authorization during the human
decision and seals the immutable approved payload in a durable outbox. Delivery
continues after logout, preserves that approver, checks current grants on every
attempt and verifies source-copy receipts. Platform unavailability or revoked
authority prevents delivery; transport never creates human approval. RockDB
records approved source evidence and owns subsequent canonical curation. This
intake is separate from the unchanged historical V1 publication protocol.

Parser repair proposes structured changes against an exact parser/test allowlist.
The controller applies them in an isolated worktree; an independent root consumer
verifies pinned bundles, protected fixtures and an exact parent before using the
direct deployer. Exhausted bursts automatically retry after a cooldown. Fresh
backup and restore receipts gate promotion. Source review cannot waive missing
evidence or failed checks.

## Historical document and V1 proposal compatibility

The review set hash binds the current cleaned source and cleanup receipt, parser
run, review epoch, candidate and subject revisions, issues, resolutions, mappings
and dependencies. Corrections append revision-bound resolutions. Reporting a
parser pattern is independent and does not resolve the document's issue.

Document stamping locks the document and revision fence, revalidates the set and
creates all compatible member stamps in one transaction. A stale set returns
409; a failed member rolls the transaction back. A successful reparse becomes
current and requires a new review. Earlier corrections are shown for comparison
and deliberate reapplication against current citations.

Review and submission grants remain separate. Submission binds the actual
submitting Platform identity, seals all envelopes before external calls and
records an immutable batch seal. After partial failure, only unfinished members
are retried with their original payload, identity and idempotency key. RockDB's
commissioned proposal contracts and per-entity receipts remain authoritative.
“Finish review — nothing to submit” records a document outcome without RockDB.

Parser repairs need structured source-bound expectations, a reproducing failing
baseline, passing patched production extraction and independent release checks.
Empty fixtures and positive route expectations derived from headings are
rejected. Deterministic failed or no-op repairs retain their failure and become
eligible automatically after a cooldown. Source-pixel findings without an eligible pixel fixture report
that blocker. Exhausted OCR retries still schedule follow-up review and become
ordinary actionable issues. Current-document correction does not wait for repair.

## API and rollout

Strict routes under `/api/workspace/v1` expose source intake, source overview,
versioned facts, structured decisions, processing settings and connection tests.
Compatibility routes preserve historical document stamps and V1 receipts.
Source downloads resolve the immutable current source. Stable workspace document
IDs survive source successors; historical documents remain addressable.

Migration 054 appends provider settings/receipts, capture checkpoints, fact
decisions/correction jobs and exact approved delivery. Reconcile restricted role
grants: runtime workers cannot write human decisions or delivery seals. Platform
migration 075 and RockDB migration 022 commission the paired approval/intake
contracts. Keep earlier migration profiles intact.
Use the [direct release](DIRECT_RELEASES.md) command with `--migrate` and only
the changed image roles. Its verified database dump is the migration checkpoint.
Maintenance journals retain interrupted attempts and keep the intended
scheduler enabled behind the shared heavy-work lock.

The database-role release check also runs document stamping/submission tests as
the restricted API role and capture promotion/deletion tests as the runtime role.
Native worker checks include real offline layout/OCR cleanup and exact render
comparison. Browser journeys in `scripts/tests/exception-workspace-browser.py`
use synthetic identities, documents and RockDB receipts; the retained legacy
journeys explicitly select `legacy=1`. Production fact approval remains a human
action. The current browser smoke is `scripts/qualification/unattended-ui-smoke.cjs`;
its explicit fixtures prove UI behavior and cannot qualify production extraction.


### Responsive source review

Review rows retain their source order and stable row/field references (`@1`,
`@1a`, `@1b`) across filtering and layout changes. Each source page, including an
empty page, remains in navigation; a fact spanning pages groups those pages.
Rows show meaningful values immediately, with longer passages and secondary
fields expandable. Review status and original approval history stay with the
facts they describe. Rejection instructions remain optional, and mentioned
facts only provide context: only selected facts are rejected.

At 960 CSS pixels of available review width, the desktop uses a resizable
40/60 fact/source split. Narrow layouts open evidence full screen, retaining
the selected row, field selection, list position and source view when returning.
The compact selected-fact panel expands for editing. Page and row navigation
remain separate. Controls support keyboard navigation, touch panning and pinch
zoom; portrait and landscape layouts keep decisions reachable.

`review-page-presentation-v1` is display-only metadata. A bounded background
queue derives confident reading direction and character size from native PDF
text, with bounded image orientation detection as a fallback. It processes up
to eight new pages per scheduling pass, one page per heavy-work lease, and at
most three attempts per page/source hash/recipe. Interrupted leases recover
automatically. The pending-work probe advertises existing unprocessed pages.
An unknown direction leaves manual rotation available; it never blocks review.
The viewer rotates the image and original-coordinate highlight together, focuses
on readable evidence, and offers fit-width and whole-page views. Per-page manual
rotation is a local viewing preference.

Migration 065 stores immutable job inputs and completed results separately from
source pages and human decisions. Originals, rendered images, citation geometry,
native review hashes, decisions, provider assignments and Catalog
submission authority are unchanged by presentation processing. Confident source
orientation also corrects the reading order of sideways pages. If that changes
row aliases, the existing reference-revision guard requires an open rejection
draft to be refreshed; its prompt is remapped to the same facts. Manual viewing
rotation never changes numbering.

Validation uses the isolated `apps/web/test/fact-review.html` browser fixture
(`?fixture=long` adds text, secondary fields and orientation metadata). Run
`tests/e2e/ui_fact_review.mjs` in a browser-capable container with `QA_ORIGIN` and
optionally `QA_CDP`. Worker integration tests require the isolated
`rockingest_unattended_final` database, `PRESENTATION_TEST_DATABASE_URL` and
`TOPO_QA_DISPOSABLE=1`; they never run against the production database.

## Roped source interpretation

Source relationship recipe v5 distinguishes cliff, route and pitch identities and retains explicit protection style, original grade system/text, length units, pitch order/count, gear, obligatory/aid grades and seriousness. It never infers sport/trad from pitch count or a grade system from a country's location. Missing or conflicting information remains source evidence with uncertainty. Rappel directions remain descent evidence, separate from walking navigation.

The generated claim schemas are pinned to Rockexplorer 1.14.0. Structured roped/cliff/pitch-sequence claims validate against that owner registry; existing v3/v4 interpretation receipts remain compatible. Human source approval and exact evidence hashes remain the delivery authority. Readers and owner schema 15 must be ready before enabling the new producer kinds.

### Owner approach proof refusals in ordinary progress

After a normally sealed send, HTTP 409
`approach_valhalla_verification_required` can be retained as a structured
owner refusal. The producer verifies the canonical payload digest and exact
source, edition, idempotency, revision, non-reference PATH_SEGMENT and actual
comparison chunk before persisting the allowlisted reason and proof identities.
Only this exact typed witness is stored under the delivery audit action
`rocksuite.climb_delivery.owner_refused`; an identical latest result is inert,
and materially changed reasons retain history. The ordinary website/PDF
source inventory binds the witness to its current assembly. Scoped progress
and the observer show the same owner-delivery hold, with any prior receipt
separately intact. Receipt recovery, terminal foreground/worker behavior and
sealed envelope semantics are unchanged; a refusal is not approval, missing
source evidence, a proof refresh, or a permit to retry.

### Approach proof recipes when an explicitly newer delivery is needed

The ordinary unmarked Rules 6 envelope still compares guide TRACE sections using
`rocksuite-guide-trace-v4` and retains accepted old owner heads. When ordinary
assembly requires a **new** marked/pending Rules 8 envelope (or an exact prior
newer-rules attempt was refused for Valhalla verification), it must use
`rocksuite-guide-trace-v5`: the shared current comparison includes routed-gap
findings from the exact issued network evidence. The recipe and calculation
requirement each have a separate immutable identity. A valid old retained proof
is checked at its original issue time over its original request ID and can
produce the new receipt without re-fetching the route. If needed, native
evidence retrieval remains subject to the existing proof checks. Explicit gaps
are included only where the current comparator reports them. Old receipts are
not overwritten; unrelated accepted climbs need not receive a new envelope.

An older unacknowledged Rules 8 seal cannot use the legacy TRACE calculation.
Ordinary receipt lookup still precedes the producer's seal freshness checks:
an actual owner acknowledgement is reconciled, while a known missing receipt
allows the existing evidence-change supersession/reassembly path. No receipt
is manufactured and no owner, graph or source revision is assumed. The new
recipe is not enabled for ordinary Rules 6 payloads. An offline compiler-only
diagnostic `scripts/qualification/replay-current-approaches.mjs` can compare
independently retained sealed geometry and proof-ledger bytes; its projection
is not a delivery or acknowledgement.
