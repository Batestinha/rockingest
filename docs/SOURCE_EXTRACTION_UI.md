# Source extraction and fact review

The [product promise](../README.md#product-promise) is fully unattended processing
from source addition until extracted facts are ready for human review and
approval. Rockingest owns capture, preparation, extraction, automated
verification and technical recovery. Its required human steps are adding a
source and deciding on the extracted facts. Processing and approved delivery
continue without an open browser.

## Sources

Sources is the application home. **Add and process** accepts files and URLs in
one queue. A source name, edition, scope and URL schedule are optional. New URLs
use the configured monitoring defaults; the initial defaults are the site scope
and a 30-day interval. Adding a source immediately queues its processing.

Each source has one of three review states:

- **Ready for review:** extracted facts need a human decision.
- **Processing:** capture, extraction, verification or recovery is underway.
- **Approved:** no new facts await review. For a URL, monitoring continues and
  the row shows its next scheduled check.

Ready facts take precedence over remaining technical work, so a reviewer can
decide on verified sections while other sections finish. A source with no ready
facts and unfinished work remains Processing. Delivery has its own receipt and
retry state; it does not change the meaning of Approved.

The compact table shows source identity, type, review state, progress and the
next URL check. On narrow screens it becomes source cards. Settings is a
separate destination. Technical job controls are not required steps in intake
or review.

## Fact workspace

Opening a source shows coherent verified sections with subjects in rows and
facts in columns. A section becomes reviewable only after its automated checks
complete. Search and **Needs review** help locate undecided facts. Reviewers can
approve or reject selected facts and inspect the original quote, page or
captured image beside each fact. Preliminary parser output is not presented as
verified evidence.

Structured corrections record the proposed factual value against the exact
current fact. Rockingest automatically queues its verification. The affected
section returns to Processing until that verification finishes; a separate
human retry or approval of a technical job is not required.

Every approval or rejection records the actual Platform user UUID, source
version, fact value and evidence hash. The browser cannot choose the approving
identity. Retained Topo approvals keep their original human attribution.

## Monitored versions

Recapture appends immutable source versions. A confidently verified unchanged
fact carries its original approval into the current review. New, changed and
uncertain facts need a new decision. A removed fact needs a decision only when
a complete verified capture establishes its absence; partial captures never
establish removal. The old value and original citation remain available when
reviewing a removal.

Approval lookup uses the current and earlier source versions. A decision on a
later capture cannot approve an earlier version. Original approval and citation
documents remain retained for delivery and evidence inspection.

## Approved delivery

**Approve and submit** seals the exact approved facts and their human decisions
for RockDB. The Platform authorization binds that payload, destination and
idempotency key. Automatic delivery can continue after the approving user logs
out, while revoked authority prevents further delivery.

RockDB receives an immutable approved-source intake. Canonical linking,
curation and publication belong to RockDB. Network failures leave delivery
waiting for automatic recovery; a successful native RockDB receipt establishes
delivery. Legacy proposal and source-page routes remain compatibility paths.

## Recovery and settings

Bounded immediate retries are followed by scheduled recovery. Exhausting an
attempt budget does not turn a technical problem into a mandatory reviewer
action. Capture checkpoints preserve already stored evidence for recovery.

Settings exposes monitoring defaults, commissioned agent connections, exact
provider/model/reasoning assignments, optional ordered account preferences,
observed activity, and processing health. With no preference, any connected
account verified for that configuration is eligible. Existing subscription and
model assignments remain the initial values.
Connection commissioning is an administrative setup task. See
[Direct releases](DIRECT_RELEASES.md#unattended-workspace-release) for deployment
boundaries and qualification gates.

## Verification

Isolated PostgreSQL checks cover actual human decisions, correction queues,
unchanged approval carry, changed/new/uncertain/removed facts, partial captures
and retained citation documents. The actual application entry passed Chromium
checks for mixed intake, the three source states, selected fact review, original
evidence, settings and desktop/mobile layout. The browser fixture uses explicit
test responses and does not create production approval.

These checks establish repository behavior. Fresh live recovery, the two real
source regressions and full parser promotion/rollback qualification remain
release gates. They do not establish production deployment or completion of
Cabo's commissioned passes.
