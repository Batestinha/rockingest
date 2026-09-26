# Source record pipeline (qualification flag)

`TOPO_RECORD_PIPELINE_ENABLED=false` is the default. The new workflow is separate
from parser candidates, parser patches, document Final Stamps, and RockDB
submission. Enabling it exposes:

- `GET /api/workspace/v1/documents/:id/topo-records` — inventory, typed records,
  field citations, coverage counts, verification receipt, and approved revisions.
- `POST .../topo-records/rebuild` — append a source-derived record revision.
- `POST .../topo-records/pages/:pageId/visual-check` — bind a human page-image
  check to the exact source and page-record hashes, then append a rechecked
  revision.
- `POST .../topo-records/approve` — append an immutable human-approved artifact
  only when the latest revision has no blockers.
- `GET .../topo-export` — download a versioned draft or approved JSON artifact;
  returns `409` with blockers while verification is incomplete.
- `GET .../topo-export/:revisionId` — download a previously approved immutable
  revision by its exact ID.

The inventory preserves table row indices, DOM paths, PDF layout line indices
and table bounds, text blocks, image regions, and raw wording. Web rows retain
every printed column. Route records include printed labels, grades, types,
first ascents, sectors, and field citations. PDF records also retain sit starts,
stars, descriptions, and `EXPO!` warnings. A completed parser job, model pass,
or patch campaign never removes a source-record discrepancy.
The JSON contract includes hashes for the original source, exact run evidence,
inventory, records, and approved artifact. Schema and count checks run before
an artifact can be produced.

## Qualification status

The isolated source-to-record census yields 76 Baía PDF route rows and 862 Cabo
site route rows. Baía route fields were compared with the supplied inventory;
its page images show the shared number, blank projects, and warnings. The Cabo
inventory was checked against all 121 immutable HTML blobs and every printed
table cell using `scripts/verify_topo_gold.py`.

The current QA export is not byte-identical to that frozen Cabo inventory:
`/en/norte-zonas/biscaia` and `/en/norte-zonas/espinha%C3%A7o` have different
raw HTML hashes. Reprocess the exact frozen snapshot or qualify a new manifest
before using it as the site acceptance source. The original Baía PDF bytes are
also needed to verify its stated SHA-256; the available layout and page images
do not establish the original file hash.

The current artifacts do not contain verified route-to-image labels. Verification
therefore reports `image_labels_unexamined` on all five Baía pages and 119 Cabo
pages with imagery, and requires a separate visual check for Baía route rows. Readiness also
requires an independent source census; no current worker can supply that check,
so export remains blocked even for text-only sources. Page-image review hashes
the actual image bytes, and a recorded `needs_correction` decision stays a
blocker. The release flag must stay off. The planned Codex extraction and independent image-label
verification passes need to use `gpt-5.6-sol` at high reasoning effort with
readable staged page images; Luna reviews and parser patch outcomes cannot
decide export readiness. Qualification also needs image, DOCX, ZIP, failure,
interruption, and stale-review cases before the stopped QA E2E resumes.
