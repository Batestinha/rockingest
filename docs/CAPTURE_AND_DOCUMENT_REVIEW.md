# Capture and document review

The workspace defaults to Inbox. Runs contains capture batches, monitored URLs
and runtime controls; Parsers contains repair work; Submissions contains sealed
RockDB proposals and their receipts. `?legacy=1` retains the previous workspace
for rollback. Existing `view=source&source=…` links open the document workspace.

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
An interrupted job loses its lease; the next worker can resume it. Operators can
retry failed preparation or cancel it while retaining its received bytes.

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

## Review, repair and publication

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
rejected. Deterministic failed or no-op repairs become blocked; an operator can
explicitly retry. Source-pixel findings without an eligible pixel fixture report
that blocker. Exhausted OCR retries still schedule follow-up review and become
ordinary actionable issues. Current-document correction does not wait for repair.

## API and rollout

Strict routes under `/api/workspace/v1` expose Inbox, ingest batches, captures and
cleanup retries, document review workspaces/timelines, issue resolutions, parser
feedback, mapping revisions, document Final Stamps and submission batches/retries.
Source downloads resolve the immutable current source. Stable workspace document
IDs survive source successors; historical documents remain addressable.

Migrations 040–043 append capture preparation, document review and revision fences
after the existing ledger. Reconcile application role grants after migrating.
Platform's host-tool contract must accept 043 while retaining historical ceilings.
Use the [direct release](DIRECT_RELEASES.md) command with `--migrate` and only
the changed image roles. Its verified database dump is the migration checkpoint.
Maintenance journals retain interrupted attempts and keep the intended
scheduler enabled behind the shared heavy-work lock.

The database-role release check also runs document stamping/submission tests as
the restricted API role and capture promotion/deletion tests as the runtime role.
Native worker checks include real offline layout/OCR cleanup and exact render
comparison. Browser journeys in `scripts/tests/exception-workspace-browser.py`
use synthetic identities, documents and RockDB receipts; the retained legacy
journeys explicitly select `legacy=1`. Production Final Stamp remains a human
action.
