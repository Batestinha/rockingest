# Source record pipeline (qualification flag)

`TOPO_RECORD_PIPELINE_ENABLED=false` remains the default until both gold sources
pass the source, image, model, independent census, and human review gates. This
workflow is separate from parser candidates, document Final Stamps, and RockDB
submission.

## Workflow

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
  and output hashes. A single discrepancy-directed extraction retry is allowed.
- The verifier compares every printed row, column, heading, note, route type,
  parent, warning, and image region with the records. A diagram number alone
  cannot create a route. Malformed, stale, missing, or unresolved evidence
  stays a blocker. Model completion and parser patch outcomes cannot clear it.
- `POST .../topo-records/issues/resolve`, `POST .../topo-records/images/resolve`,
  and `POST .../topo-records/pages/:pageId/visual-check` append source-bound
  review revisions. A human image assessment can also fill a census region that
  was left unassessed. Structural census differences remain blocked until the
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
Its original archive contains HTML blobs only. Therefore the Cabo model run,
image assessment, full export qualification, default flag enablement, and
production rollout are blocked. Recovery requires contemporaneous page pixels
with verifiable capture provenance for all 121 frozen pages, including the two
blank HTML pages. Current Wix image URLs and new renders do not satisfy this
gate. Keep the flag off and preserve the frozen manifest while searching
immutable capture storage or backups. If no matching historical image evidence
exists, record the blocker and do not publish the v2 Cabo export.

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

As checked on 2026-09-26, the root-owned auth importer executable is installed
at `/usr/local/libexec/topomare-rockingest-codex-auth-import`, but its systemd
unit is not loaded on this QA host, and the canonical commissioned subscription
cache at `/etc/topomare/rockingest/secrets/codex-subscription/auth.json` is
absent. The importer is a credential commissioning helper, not the topo model
runner. The required `gpt-5.6-sol` passes therefore have not run against either
gold source. The new Cabo source is ready for model and human qualification,
but no v2 export, default flag change, or release is qualified yet.

After image recovery, run an isolated current-branch QA stack, apply the
append-only migrations, and check the Baía and full Cabo passes in the browser
and downloaded JSON. Confirm exact 76 and 862 route counts, repeated rows,
shared numbers, blank projects, translations, hierarchy, first ascents, and
`EXPO!`; exercise partial capture, unreadable image, malformed output, rate
limit, interrupted lease, stale review, and historical v1 downloads. Only a
zero-discrepancy, human-approved run can justify switching the default flag on
and releasing from a clean `main` commit with the direct release procedure.
