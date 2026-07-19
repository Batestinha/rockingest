# Implementation Plan

## Phase 1: Foundation

- Create source document upload and immutable file storage.
- Add Postgres/PostGIS schema for source documents, pages, extraction runs, candidates, canonical climbing records, citations, and review decisions.
- Add a Python ingestion worker shell with parser adapters.
- Add a review UI that can list documents, candidates, and review status.

## Phase 2: OCR And Layout Artifacts

- Add parser routing:
  - born-digital PDFs: `pdfplumber`
  - scanned PDFs: `OCRmyPDF` + `Tesseract`
  - general document conversion: `Docling`
  - hard OCR/layout cases: `PaddleOCR`
- Store page-level artifacts in a common JSON shape.
- Track parser versions and confidence.

## Phase 3: Structured Candidate Extraction

- Add schema-bound extraction contracts for route lists, boulders, multipitch pitches, approaches, parking, access, hazards, and topo images.
- Route model-assisted review and patch synthesis through the required Codex-local automation services.
- Require every extracted field to cite source text or a source bounding box.

## Phase 4: Review And Promotion

- Add multi-reviewer decisions.
- Support approve, edit, reject, split, and merge candidate workflows.
- Promote approved data into canonical crag/topo tables.
- Require explicit review for access and hazard notes.

## Phase 5: Dedupe And Merge

- Add deterministic name/grade/location matching.
- Add embeddings/semantic similarity later through `pgvector` or a separate vector store.
- Keep aliases and source-specific values rather than overwriting raw source data.

## Phase 6: Real-World Tuning

- Build an eval corpus from representative personal guide samples.
- Track precision and recall for hierarchy detection, route extraction, grade normalization, and access-note classification.
- Tune parser and Codex review loops by cost, accuracy, latency, and reviewer outcomes.
