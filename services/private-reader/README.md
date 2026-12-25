# Private review service

This service reads an isolated reader staging snapshot. The application cannot import raw evidence over HTTP. The only transport in this image is a local Unix socket. It requires a random service credential from a protected file and accepts the authenticated Platform user ID on every call. Platform checks the catalog, Development and independent Rockingest grants before forwarding the operation. Only the reader can open the database.

Run the service under UID 62005 and GID 10001, without an IP network, capabilities or a writable image. Mount the private state directory at /state and the credential and socket directory at /channel. Platform receives only the channel directory, read-only. Keep the two directories private. Never include a snapshot or credentials in image build inputs. Preserve the state and reviewer history across upgrades. Stop the service and retain state on rollback. The original source experiment remains independent.

Use python3 -B -m unittest test_unified_review for isolated protocol, authorization, edit, comparison and receipt tests. Manual publication is off until the dedicated owner channel is mounted and enabled. No checked draft is delivered automatically.

## Supplemental intakes

The operator may install a separate `/state/intake.sqlite` and set `READER_INTAKE_SHA256` to its logical seal. The offline producer uses the staging schema for new rows and an `annotations(key TEXT PRIMARY KEY, binding TEXT, summary TEXT, facts TEXT)` table for review findings. Each binding covers the exact summary and original evidence in the owning database. The review summary and array of label/value pairs are JSON. Keys for new evidence must be disjoint from the original snapshot. The seal is the digest of the new key-to-binding map and the annotation map (binding, summary, facts per key), using the canonical serialization in intake.py. Keep these files private and outside the build context.

Startup verifies the full set before serving. Search, history, comparison and paging cover both databases. Corrections and their actors stay in the database owning the original entry. Corrections do not change the evidence seal. Only the manual owner adapter is accepted with these supplemental records. Preserve both databases for rollback and never replace a commissioned file with a fresh export. Removing the setting and reverting the reader image restores the original inventory without discarding the new history. Run both test modules in an isolated reader container.

## Completed guides

With the sealed predecessor mounted, READER_BOOKS=1 imports completed private
projections from the operator-only /books directory mounted read-only. Each
JSON file is named after its SHA-256. A distinct PDF fingerprint owns one
immutable projection and source references include both the part and PDF page.
The /state/books.sqlite history is independent of the two commissioned files.
The worker sends no credentials, provider replies or PDFs through this interface.
READER_OPERATOR_URL can point authorized users to their private network for
uploads and verified page images. The separate operator login still applies.

The attention filter keeps unresolved findings visible until a reviewer checks
that exact draft. Other entries remain provisional. RockExplorer name searches
run inside the authenticated RockDB browser and cannot establish identity or
authorize a delivery. Disabling the extension preserves the history on disk.

With READER_REVIEWS=1, mount the private intake's derived directory at /reviews
read-only. A new review version must name the exact original feed digest and
existing row keys. The reader keeps the latest sector decisions in book_views.
Original evidence and per-row reviewer edits stay separate. Search for
"Guide references" to inspect overview mentions excluded from Whole guides.
No section decision approves an entry or enables publication.

## Private guide map

An operator can commission a version 1 snapshot at
`/reviews/guide-map-v1.json` and set `READER_GUIDE_MAP_SHA256` to the
SHA-256 of those exact bytes. Keep the file in the reader's read-only
review mount. Changes to the library need a new validated snapshot and
digest. With no digest the service returns an empty layer.

The file contains `version` and `pins`. Each pin carries a stable `id`,
`title`, `source`, `cite`, decimal `lat` and `lon`, `kind` (rock, crag,
sector, parking or overview) and an array of existing inventory `keys`.
Validate coverage and references against the intended inventory before
commissioning. Use overview for approximate or regional context.
The private items operation accepts the reserved search `@guide-map-v1`
in the sources stage and returns reference metadata with row counts.
Search for `@pin/<id>` to page through those rows. This read-only index
confers no publication authority and does not change catalog geometry.

When splitting one existing marker into sublocations, use child identifiers
of the form `<old-id>--<suffix>` and remove the parent from the snapshot.
A query for the parent will return all descendant rows. The sources stage
also includes the recorded grades for previews of matching entries.

## Reviewed guide index

The publication tab can request one append-only import into the native
Explorer catalog. This is separate from unattended publishing. Only a
reviewer with an active Platform session can approve and queue the index.
The reader has no owner credentials. Without an owner receipt the queue
represents a request, never evidence of a published import.

Commission an immutable manifest at /reviews/native-guide-index.json and
pin its SHA-256 in READER_INDEX_SHA256. Pin the matching location inventory
in READER_GUIDE_MAP_SHA256. The review shows named climbs, parent references,
grades, positions, provenance and a hash of the exact expanded records.
The assembler in guide_records.py runs offline before review. Evidence,
edition-specific selection and duplicate decisions remain in private storage.
Preserve the UTF-8 bytes throughout the Platform approval exchange. A revision
needs a new manifest digest and request UUID. The outbox at
/state/guide-outbox.sqlite holds only the grant and queue state per digest.
Keep that database with the review history.

Use the RockExplorer climbing operator for delivery. It checks Platform
authorization again before accepting the exact manifest and before commit.
No unreviewed batch, correction, replacement, independent verification,
physical line or verified omission is inferred by this operation.

## Manual entry publication

Set READER_MANUAL_PUBLISH=1 with the published index receipt and the matching
source manifest. Mount the dedicated RockExplorer socket directory read-only
at /delivery. The reader needs permission to connect to publish.sock. The
database and Platform verifier credentials stay in the owner service.

A reviewer checks the cited page, saves the draft as Checked and approves
the proposed name, grade and source. Publish publicly is a separate action.
The reader compares the digest and same-actor approval again. Only a
confirmed owner receipt closes the entry. If the connection drops, reopen
the entry to check the receipt. Retrying the identical request reuses the
owner mutation. A changed draft needs a fresh review.

Search by guide title, @published or @unpublished. Published includes the
original index and subsequent single-entry receipts. A catalog entry can
still lack a position, media or a digitized line. The original source page
is available separately where the guide is linked.
