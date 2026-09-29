# Source record pipeline (qualification flag)

`TOPO_RECORD_PIPELINE_ENABLED=true` is the default after both sealed QA gold
sources passed the source, image, model, independent census and human review
gates. Each production revision still requires its own qualification and
immutable approval before download. This
workflow is separate from parser candidates, document Final Stamps, and RockDB
submission.

For conflicts between source editions, the separate reconciliation workspace
shows each field's source alternatives, cited text and original page link.
Reviewers choose supporting evidence, use form controls for the selected value,
and record a reason. The decision retains its citations and exact reviewed
revision; a stale save must be rechecked against current evidence. Open it from
“Compare source editions” on a completed source or “Compare sources” in reviewer
navigation. “Works and editions” records cited edition assertions. Catalog
submission controls require Platform's separate submission grant.
Preparing candidates uses only the selected source documents. The action stays
disabled until a source is selected; it never defaults to the whole workspace.

## Workflow

The source screen displays native completed-page checkpoints during preparation,
then extracted facts, source review and the final result. Page, processing-cycle,
snapshot and history-tab selection remain in the URL. The topo workspace shows
preparation, extraction and independent verification, evidence review, approval
and download as distinct stages with a next action. Incomplete sources and
active jobs cannot start another extraction through the UI. Rebuilding an
existing revision requires confirmation and retains its approved downloads.

- Source detail opens a dedicated topo workspace for its selected source
  version. It loads one source image at a time and exposes page checks,
  corrections, approvals, and versioned downloads through the existing
  workspace endpoints.
- `GET /api/workspace/v1/documents/:id/topo-records` returns the source inventory,
  typed records, field citations, queued job progress, structured issues, and
  approved revisions.
- `POST .../topo-records/rebuild` preflights a complete capture, original source
  bytes, and every readable page image, then queues a leased job. The host
  pending-work probe advertises `rockingest-topo-records` to the background heavy
  lane; the fixed Compose service is `codex-topo-records`.
- The Platform host dispatcher must be released before the Rockingest API
  pending-work probe. It accepts both the prior five-job response and the new
  six-job response during that transition.
- Each page gets separate `gpt-5.6-sol` extraction and source-only census passes
  at Codex reasoning effort `high`. One pass runs per host work quantum. The
  worker checks the staged image and original HTML or PDF layout before asking
  the model. A pass records source, run, inventory, page image, raw HTML, prompt,
  and output hashes. A single discrepancy-directed retry cycle can rerun each
  affected pass kind once per page. When both passes differ, extraction runs
  first, followed by the source-only census; any remaining independent
  discrepancy still blocks export.
- The verifier compares every printed row, column, heading, note, route type,
  parent, warning, and image region with the records. It also compares both
  independent image assessments; a disagreement blocks until a source-bound
  human decision. A diagram number alone cannot create a route. Malformed,
  stale, missing, or unresolved evidence stays a blocker. Model completion and
  parser patch outcomes cannot clear it.
- `POST .../topo-records/issues/resolve`, `POST .../topo-records/images/resolve`,
  and `POST .../topo-records/pages/:pageId/visual-check` append source-bound
  review revisions. A human image assessment can also fill a census region that
  was left unassessed. For a PDF, a human may link a diagram label directly to
  a cited printed route row only after verifying that exact page image and record set.
  Adjacent PDF rows sharing one printed number can form a cited group; separate
  repeated numbers remain ambiguous. A matching number in a web table cannot
  authenticate a reused gallery image. For a web capture, a human who has
  verified the exact page may record visible but unlinked labels against the
  original captured asset SHA-256. That decision keeps the labels in v2 without
  creating or citing a route. It requires an existing captured asset evidence
  row, a reason, and an append-only correction. Structural census differences remain blocked until the
  source is rechecked and corrected; the field editor cannot waive a missing
  route or heading.
- `POST .../topo-records/approve` appends an immutable human-approved artifact
  only after all blockers clear. `GET .../topo-export` returns `409` until that
  approval exists. `GET .../topo-export/:revisionId` retains prior approved
  downloads. New artifacts use v2 with the independent receipt and image
  assessments; historical v1 artifacts remain valid and unchanged.

For web sources, an immutable screenshot already linked to the captured
`web_page_version` can supply the page image when the ingestion page has none.
The screenshot digest must still match its captured hash. Later fetched media
or a new live capture cannot be attached to an older frozen HTML page as if it
were contemporaneous.

## Gold qualification

The exact Baía original is recovered at
`/home/sidecar/rockingest-qualification-20260926/baia-original-exact.pdf`.
Its SHA-256 is `b67f0e641e5d3a60d16ab06dd7e23bf3b320cfe7b1f3fe1262e450fd1012eac7`.
All five rendered pages match the inventory images pixel for pixel, and the
inventory contains 76 route rows.

The separately sealed Cabo replay is at
`/home/sidecar/rockingest-qualification-20260926/qa-frozen-replay/`.
The frozen manifest SHA-256 is
`1c55413ed284b82f964b168443129d44a50abc14bf2995a2da6ca4e5cd0b20d4`.
The replay has 121 HTML pages, 120 unique HTML blobs, and 862 printed route
rows. `scripts/verify_topo_gold.py` checks headings and each table cell against
the gold inventory. The old QA export differs at `/en/norte-zonas/biscaia` and
`/en/norte-zonas/espinha%C3%A7o`; it is retained as historical evidence and is
not the qualification source. The exact comparison receipt is
`/home/sidecar/rockingest-qualification-20260926/exact-source-qualification.json`.

The frozen Cabo manifest contains **zero screenshots and zero captured assets**.
Its original archive contains HTML blobs only, so that source version remains
ineligible for full image-based v2 qualification. Recovery would require
contemporaneous page pixels with verifiable capture provenance for all 121
frozen pages, including the two blank HTML pages. Current Wix image URLs and
new renders cannot supply its historical evidence. Preserve that manifest and
its historical exports. The separately sealed new version below qualifies
against its own captured bytes and images.

### New Cabo source version with media

An explicitly new Cabo crawl can qualify as a different source version. The
frozen manifest and its 862-row receipt remain historical evidence and are not
modified. `scripts/qualification/check_www_capture.py --full --capture-assets`
accepts explicit `--asset-host` values, up to 200 assets per page, a bounded
byte budget, up to 128 MiB for an individual linked PDF, and
`--rfc9309-unavailable-asset-robots`. Production checks require both the
source's `maxResponseBytes`/`maxAssetBytes` and the worker's
`WEB_CAPTURE_MAX_RESPONSE_BYTES` ceiling to admit a larger PDF. The latter
robots option applies only
to asset origins: an HTTP 4xx robots response is recorded and treated as an
unavailable robots file under RFC 9309. Page robots decisions retain the
stricter behavior. The web source API exposes the same option as
`allowUnavailableAssetRobots`, defaulting to false.

If a Wix rendition URL itself returns HTTP 400, an explicitly enabled
`wixOriginalFallback` may retrieve the original media object at the same Wix
media identifier. The asset keeps the source URL, actual retrieval URL, the
400 status, and `wix_original_media_fallback_v1` in immutable metadata. This is
an alternate rendering of the source's media object, not a claim that the
broken rendition bytes were recovered. A human visual check remains required.

The crawler parses commas inside Wix `srcset` URLs and reuses an already fetched
asset URL within one capture. Wix renditions of one media identifier count as
one image region, with the largest captured rendition staged for model review.
Missing referenced image media objects or documents on an
explicitly allowed asset host make subsequent captures partial; all skips and
per-page caps are reported as warnings. External reference documents outside
the allowed hosts remain visible in the audit. For the first
recrawl made before that completeness change, use
`scripts/qualification/audit_www_asset_capture.py` to inspect all archive
entries, referenced versus captured media, and every row/headings difference
from the frozen inventory; a `completed` label alone is insufficient.

The HTTP capture has no native browser screenshot. For a completed, fully
audited new capture, `scripts/qualification/build_www_visual_evidence.py`
creates a **separate** content-addressed archive with one offline source
evidence sheet per page. Each sheet is labelled `visualEvidence` and binds to
the raw HTML digest; the enriched archive records the original manifest and
archive hashes. It is a derived visualization of captured DOM text and media,
not a contemporaneous browser screenshot. Ingestion verifies these image
bytes, and the topo worker independently stages every captured image region at
its original resolution from the same immutable archive. Missing image regions
block enqueueing. Human visual checks and the independent source census are
still required before an export can be approved.

The first fully audited new source version is under
`/home/sidecar/rockingest-qualification-20260926/cabo-assets-complete-20260926/`.
Its sealed manifest SHA-256 is
`2068ace85502a4ba0bc5b0fcaf6e91a187cae518a01ee61b1662108684e993c4`
and its archive SHA-256 is
`2d116cedf3a6d2362d5be26292dffcb654b52f808759837024667ddbcb0592a2`.
The independent inventory and byte audit found 121 pages, 862 printed route
rows, 1,159 captured asset URLs, 1,394 verified archive blobs, zero missing
required assets, zero warnings, and zero heading or row differences from the
frozen inventory. This qualifies the **new** source bytes and linked media;
it does not add historical images to the frozen capture or clear the model,
visual review, human approval, and export gates.

The offline evidence-sheet derivation is a separate immutable archive under
`/home/sidecar/rockingest-qualification-20260926/cabo-assets-complete-visual-20260926/`.
Its manifest SHA-256 is
`3e2e143669545fdb7ca42dd538f03a9415dd1764812ac4fae4d3704771f4fe8d`
and its archive SHA-256 is
`c6bfbf52a390c77c7a02fa37b37d62421e5eef33041d920e72c043afad1f53c3`.
The derivation has 121 page sheets, including two text-only pages; 120 unique
sheet blobs reflect identical content on two captured pages. These sheets are
indexes over original HTML and media bytes, not browser screenshots. The
original 1,159 asset URLs remain in the archive for full-resolution review.
The strict byte and source audit receipt is at
`/home/sidecar/rockingest-qualification-20260926/cabo-assets-complete-strict-audit-20260926/audit.json`.
It exits successfully only with zero warnings, missing URLs, or historical
differences. A full ingestion parse of the enriched archive verified 121 page
images, 102 route tables, 862 printed data rows, and 2,049 source image
regions. Table header rows are excluded from the printed route count.

### Sealed snapshot import

Use the one-shot `sealed-snapshot-import` Compose service after migration 049.
Stage the four exact original and visual manifest/archive files beneath
`ROCKINGEST_SEALED_SOURCE_ROOT` with the relative paths expected by
`import_sealed_snapshot.py`. The source mount must be read-only in the
container; each file must be a direct regular file readable by UID 62005.
The command checks the four pinned hashes, canonical manifests, original
capture binding, 121 native page identities, exact archive membership, and
every referenced blob before recording anything in the database. It then
registers a native `web_snapshot`, page versions, source document, and
ingestion run against the immutable evidence volume. Repeating the same
archive is idempotent. Ordinary ZIP upload expands the archive and cannot
register this snapshot. The new image digest in a page version's identity
keeps two unchanged `/logistics` HTML pages distinct from the frozen capture
without editing historical rows.

On 2026-09-27, the isolated `rockingest-topo-qa` stack imported this exact
enriched Cabo archive through the native `web_snapshot` lifecycle. The QA
snapshot is `ef9c5eb3-085f-454b-b405-f7db22119862`, its source document is
`64825894-477e-4ebf-b84f-9f7a596b8446`, and its ingestion run is
`8c2aa967-71ab-4072-a15d-7f56a4aa7df9`. The exact Baía PDF was uploaded to
the same isolated stack. A root-only QA auth import succeeded from the second
user-authorized device sign-in; a SHA-256 fingerprint of its account identifier
matches the existing production cache. Temporary login and source credential
files were removed. The first device sign-in timed out, and no token or API
key was substituted. Both full QA gates subsequently passed on 2026-09-28;
production revisions still require their own source-bound passes and review.

The QA image canary reached Sol through the pinned automation runtime and
correctly inspected the exact first Baía page at high effort. The Codex
child needs a writable private `/tmp` mount root for bubblewrap; the topo
service now supplies one while keeping its read-only root filesystem and
model-tool credential deny profile. The QA Cabo ingestion also exposed two
oversized captured photographs; the worker now promotes exact lossless tiles
while retaining each sealed original. That QA run resumed from its page-18
checkpoint and completed all 121 pages. Default enablement followed the
completed gold comparisons and human reviews.

The final Baía QA job `79f4361c-3bcf-4f71-ae66-31d27e5187ec` completed both
passes on all five exact PDF pages. Its one source-only retry restored the
verbatim access note; the independent receipt then had no text discrepancies.
Visual checks and source-bound image decisions produced revision
`798de8dc-a85c-433a-8fab-42319316c8f8`: 76 verified route rows, zero
issues, and approved v2 artifact SHA-256
`d63883c3a69e8e2bf687b26c486f4d3f3ef449e7922c73c2a507a8251a16bbf9`.
The isolated browser downloaded that v2 JSON and compared it with the API
response. Export returned `409` before approval and `200` after it.

Cabo QA job `78d9a673-c55d-4fcf-8dd5-3736e3e3c7d9` completed 121 extraction
and 121 source-only census passes, followed by the one allowed cycle of 31
directed pass assignments. Source-bound image corrections and page checks
produced approved revision `26c6adc8-cd69-4c20-a022-59193b2ab47f`: 862 printed
route rows, 1,336 records, 2,051 image assessments and zero source, citation,
image or review issues. Its actual browser download has SHA-256
`7ffdf56e2139eb7a662d7195e36d062713205e1008d8a86ea6e1b0671177b234`.
The independent gold comparison covers repeated rows, shared numbers, blank
projects, translations, hierarchy, first ascents and `EXPO!`.

The isolated qualification also covers partial capture, unreadable images,
malformed model output, rate limits, interrupted leases, stale reviews,
diagram-only numbers, ordinary PDF/image/DOCX/ZIP uploads and retained v1
downloads. Receipts and source-specific decisions are recorded in
`TOPO_SOURCE_QUALIFICATION.md` and the retained qualification directory.

## Release gate and rollback

Keep the production flag off while either QA gold receipt has an unresolved
source, citation, image, model, or review issue. Check the commissioned QA
account fingerprint against the existing production cache before any model
work. If sign-in, account identity, model access, or either gold gate fails,
record the blocker and stop before default enablement. A model comparison uses
the same sealed source bytes and the same verifier and human review gate.

Platform's strict Viewer projection, append-only migration 073,
backward-compatible five/six-job dispatcher and signed topo profile transition
were released before Rockingest's new pending-work probe. Rockingest's direct
release applied migrations 047 through 050 and enabled the default after both
QA downloads passed. Later releases use clean `main` commits and
`ops/direct-release/deploy.py` with only changed image roles; migration is
required only for new schema or access changes. Preserve the deployed Platform
changes, prior direct-release images and all immutable approvals.

Both exact sources are imported in production. Baía has completed its native
passes and real-identity review; its approved revision
`49cf5a8d-b027-4119-b8a7-4a0aa5c3583c` downloaded with zero issues. Its
RockDB source-copy binding is verified. Cabo's production qualification
remains pending. Finish its native source ingestion and both model passes,
inspect and correct source/image issues, and approve under the real Platform
reviewer identity. Confirm `409` before approval, both downloaded v2 JSON
files after approval, and retained v1 downloads in the browser. If the
production canary fails, disable the flag or restore the prior direct release;
do not delete earlier revisions or images. The agreed scope finishes approved
exports and RockDB integration without publishing live Catalog records.
The exact user-supplied 2020 Baía PDF is a follow-up conflict qualification
after Cabo completes; preserve both source versions and prior approvals.
