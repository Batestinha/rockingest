# Source extraction and reviewer feedback

The source page shows **Source extraction** while pages are being read or the
page's automated review has not succeeded. It displays the original source,
extracted tables and text, and the current review queue state. It does not
present preliminary parser coverage checks or unreviewed candidates as review
feedback.

After successful automated page review, **Reviewer results** shows findings
from that review and the decisions and rationale attached to reviewed facts.
Human approval remains a separate action. Topo records use their own review
flow; Catalog reviewer findings are not mixed into that view.

Capture completeness, pages read and stored, review completion, and export
approval have separate labels. Snapshot selection binds these labels and page
results to the selected source document, including retained captures.

This presentation change does not modify API responses, deterministic
verification, source evidence, approval rules, or export blockers.

## Verification

The actual application entry was exercised in an isolated Chromium fixture
with no credentials, backend writes, or external requests. It covered a partial
capture, a retained complete capture whose ingestion is still running, a
successful AI review, and a topo view containing legacy Catalog review data.
The checks confirmed that preliminary boxes and approval actions are absent
before review, actual reviewer findings and decisions appear after review, and
Catalog reviewer feedback is absent from the topo view.

These are local qualification checks. They do not establish production
deployment, production approval, or completion of Cabo's commissioned passes.

## Page layout and scrolling

The original source preview and AI review occupy the left and right panes of
the upper section. Each has its own bounded scroll area. Extracted tables and
text use the full width below them, with a separate scroll area and horizontal
table scrolling. All three regions support keyboard focus. Selecting another
page resets their scroll positions. On narrow screens the preview and review
stack above the extracted source.

An actual-application Chromium fixture verified the pane geometry, independent
mouse-wheel scrolling, keyboard focus, full-width table and mobile layout. It
also verified that queued AI review status stays in the right pane and that
preliminary parser boxes remain hidden.

## Discarded captures

An authorized maintenance discard removes a partial capture's files through
the native purge worker while retaining immutable provenance. The discarded
capture is excluded from current-source selection, available snapshot counts,
and the web-source snapshots endpoint. Its source-workspace history entry is
labelled **Discarded · audit record** and has no **Open snapshot** action.
Cleanup pending and storage purged are shown separately.

The history still reports the number of capture audit entries. That total can
exceed the available snapshot count. Shared files referenced by a retained
capture are preserved; a deleted capture's audit references do not prevent
later authorized cleanup once no live source uses those files.

An isolated PostgreSQL check exercised the native purge worker, actual API
routes, legacy document resolution and source workspace with a newer partial
capture and an older complete capture. It verified the retained source, counts,
immutable audit row, application grants and shared-file preservation. A
separate future-removal fixture verified cleanup of the shared file only after
both sources were purged. The actual application browser fixture verified the
audit label and absence of an open action, alongside the monthly schedule,
configurable capture limits and manual capture controls.
