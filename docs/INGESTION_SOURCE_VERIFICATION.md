# Source byte verification on resumed ingestion

Ingestion verifies the original source SHA-256 before parsing. For sources of
at least 64 MiB, it saves an append-only machine receipt in the existing
`processing_checkpoints` ledger. Resumed slices can reuse that receipt only
when the ingestion run, source document, expected digest, storage path and
file identity all match.

File identity includes device, inode, size, nanosecond modification and change
times, mode, and owner. A changed file, replacement, permission change or
missing receipt requires a fresh full checksum check. Large sources must be
regular files. The worker also checks file identity before storing a page,
before checkpointing and before completing ingestion, so a change during
page work fails the job.

The receipt records machine verification, never human review or approval. It
uses the existing runtime SELECT/INSERT grants and immutable ledger trigger;
no migration, resource-policy change or new public endpoint is required.
Source assets keep their independent blob digest checks. Final qualification
still hashes the original archive and compares every page and referenced blob
against the sealed source inventory.

Verification covers reuse across resumed slices, same-size edits with restored
mtime, atomic replacement, changed binding, changed permissions, mutation
during hashing or page work, small inputs and symlinks. An isolated PostgreSQL
test runs the actual worker database methods under runtime grants, verifies
receipt persistence after reconnect, and rejects an incorrect source binding,
suspended work and updates to immutable receipts.
