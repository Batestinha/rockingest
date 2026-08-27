# Implementation Record

All six repository phases are implemented and covered by the build, strict
typecheck, test, migration, restore, and production-policy gates. The items
below describe the delivered boundaries; optional model tuning or a future
choice of similarity engine does not hold the core release open.

## Phase 1: Foundation — delivered

- Source document upload and immutable file storage.
- Postgres/PostGIS schema for source documents, pages, extraction runs,
  candidates, citations, and review decisions. The historical local
  canonical-shaped tables are retired by migration 024 and are not application
  state.
- Python ingestion worker with parser adapters.
- Review UI for documents, candidates, evidence, and review status.

## Phase 2: OCR And Layout Artifacts — delivered

- Parser routing:
  - born-digital PDFs: `pdfplumber`
  - scanned PDFs: `OCRmyPDF` + `Tesseract`
  - general document conversion: `Docling`
  - hard OCR/layout cases: `PaddleOCR`
- Page-level artifacts use a common strict JSON shape.
- Parser versions and confidence are retained with the evidence.

## Phase 3: Structured Candidate Extraction — delivered

- Schema-bound extraction contracts cover route lists, boulders, multipitch
  pitches, approaches, parking, access, hazards, and topo images.
- Optional model-assisted review and patch synthesis use isolated Codex-local
  automation services and are not core startup dependencies.
- Every extracted field cites source text or a source bounding box.

## Phase 4: Review And Proposal Submission — delivered

- Multi-reviewer decisions are append-only.
- Approve, edit, reject, split, and merge candidate workflows are supported.
- Approved data is sealed as an immutable proposal and submitted through RockDB's
  Catalog API; never promote it into local canonical crag/topo tables.
- Access and hazard notes require explicit review.

## Phase 5: Dedupe And Merge — delivered

- Deterministic name, grade, and location matching drives reviewed candidates.
- Aliases and source-specific values are retained without overwriting raw evidence.
- Embeddings or another semantic-similarity engine remain an optional extension;
  no runtime contract or release gate depends on one.

## Phase 6: Real-World Tuning — delivered and repeatable

- The checked eval corpus covers representative guide samples and parser gaps.
- Campaign metrics retain hierarchy, route, grade-normalization, and access-note outcomes.
- Parser and optional Codex review loops can be tuned through reviewed campaign
  changes without changing the production ownership boundary.
