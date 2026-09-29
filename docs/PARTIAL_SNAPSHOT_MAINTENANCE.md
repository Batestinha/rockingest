# Removing an unreviewed partial snapshot

The operator requested removal of the newer 100-page Cabo capture while keeping
the sealed 121-page capture. A machine cleanup must not invent a Platform actor
or manufacture a review, approval, stamp or Catalog submission.

Migration 052 adds an immutable maintenance authorization record. Application
roles can read it but cannot create one. Native human discard actions still
require their Platform actor. The separate `maintenance_discarded` purge reason
requires an existing machine record, ended cycles and no approved document.
The authorization also requires a matching partial archive hash, an unreviewed
document with no topo jobs, and a larger complete retained snapshot of the same
URL whose archive has not been purged.

The fixed root consumer validates the exact source identities and independently
hashes the retained archive and manifest. Its fixed SQL locks the partial
document and review epoch, refuses active ingestion or review jobs, cancels only
that document's queued page reviews, ends only its cycles, and queues native
purging. The native purger keeps files referenced by other live sources and
appends its ordinary immutable deletion receipt.

After the receipt, only the discarded snapshot's live document link may be
removed. Its snapshot metadata and page links stay immutable; the maintenance
record permanently preserves the original document binding and both archive
hashes. This lets the installed source workspace select the retained complete
capture without rewriting capture dates or evidence. Reattaching the discarded
document is forbidden. This operation does not remove the URL monitor or change
its monthly schedule.

Deploy additive SQL through the direct release `migrate` operation from a clean
main checkpoint; this preserves the active images and native model watchers.
Install the fixed consumer root owned, check its pinned file hashes, and use its
`check`, `enqueue` and `finalize` stages. A missing deletion receipt must never
be reported as completed deletion.
