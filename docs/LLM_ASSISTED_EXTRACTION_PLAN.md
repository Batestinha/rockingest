# LLM-Assisted Extraction Implementation Plan

## Goal

Make the LLM a targeted assistant inside the ingestion pipeline, especially where deterministic parsing is weak: ambiguous route rows, prose-heavy access/approach notes, topo labels, hierarchy inference, and low-confidence OCR output.

The LLM should not replace deterministic extraction or reviewer approval. It should add reviewable candidate suggestions with provenance, confidence, warnings, and clear source citations.

## Current Baseline

- The worker claims queued ingestion runs, parses documents into page artifacts, and writes heuristic candidates.
- The API owns the structured LLM extractor abstraction and currently supports disabled mode plus OpenAI Responses API extraction.
- LLM extraction can be called through API endpoints for preview, stored page extraction, and candidate repair.
- The automatic worker path does not call LLM extraction.
- Gemini and Anthropic adapters are placeholders.

## Principles

- Keep raw source files immutable.
- Treat all LLM output as candidates, never truth.
- Preserve deterministic candidates and LLM candidates separately enough to audit their origin.
- Send only targeted page/candidate contexts to the LLM, not every document blindly.
- Require citations for candidate fields, falling back to page-level citations only when no field citation is available.
- Prefer cheap deterministic extraction for obvious route tables.
- Escalate to LLM for ambiguity, prose, and classification tasks where language understanding is useful.
- Do not promote access or hazard notes without explicit review.

## Target Flow

1. Upload creates a queued ingestion run as it does today.
2. Worker parses pages into artifacts using PDF text and OCR paths.
3. Worker runs deterministic candidate extraction.
4. Worker scores each page and deterministic candidate for LLM assistance needs.
5. For selected tasks, worker requests structured extraction.
6. LLM suggestions are validated against shared schemas.
7. LLM suggestions are written as pending candidates or extraction artifacts with provenance metadata.
8. Review UI shows deterministic and LLM-assisted candidates with source, confidence, and warnings.

## Phase 1: Shared Extraction Contract

Move LLM extractor access into a service boundary both API and worker can use.

Tasks:

- Add an internal API endpoint for page-level structured extraction that accepts the existing `StructuredExtractionRequest` shape and returns `StructuredExtractionResult`.
- Keep provider SDK calls in the API service for now to avoid duplicating TypeScript provider logic in Python.
- Add an API token or local-network guard for worker-to-API extraction requests if this leaves local development.
- Add worker config:
  - `API_BASE_URL`
  - `LLM_ASSIST_MODE=disabled|selective|all_pages`
  - `LLM_MAX_PAGES_PER_RUN`
  - `LLM_MIN_DETERMINISTIC_CONFIDENCE`
- Ensure disabled mode keeps current behavior exactly.

Acceptance criteria:

- Worker can call the API extractor in local Compose.
- With `LLM_ASSIST_MODE=disabled`, ingestion output remains unchanged.
- Provider errors are stored as extraction artifact warnings and do not fail the whole ingestion run unless configured to do so.

## Phase 2: Page Triage

Add deterministic triage so the LLM is used only where it is likely to improve results.

Signals:

- OCR/page confidence below threshold.
- Page has text but no deterministic candidates.
- Page has many grade-like tokens but few valid route candidates.
- Page contains access, parking, trail, closure, hazard, or restriction keywords.
- Page contains topo-like labels, numbered lists, image regions, or sparse text.
- Candidate extraction produced low-confidence or malformed candidates.

Tasks:

- Add `triage_page_for_llm(page_artifact, deterministic_candidates)` in the worker.
- Return one or more structured tasks:
  - `extract_route_candidates`
  - `extract_access_and_hazards`
  - `extract_approach_and_parking`
  - `match_topo_labels`
  - `classify_page_regions`
- Record triage decisions in `extraction_artifacts` as `llm_triage`.
- Add tests for representative page examples.

Acceptance criteria:

- Obvious route-table pages are usually skipped when deterministic extraction succeeds.
- Prose-heavy access/approach pages are selected.
- Topo-label-like pages are selected.
- Triage reasons are visible in stored artifacts.

## Phase 3: Worker LLM Assistance Pass

Wire the selected LLM tasks into the worker after deterministic extraction.

Tasks:

- Add a Python client for the API extraction endpoint.
- Build request text from page artifact text blocks, deterministic candidates, and triage reasons.
- Include `imageStoragePath` for rendered pages or source images when available.
- Validate response shape before writing anything.
- Write each LLM candidate as a pending `candidate_entities` row.
- Store provider, model, prompt version, triage task, warnings, and raw result in `extraction_artifacts`.
- Mark LLM-origin metadata in `normalized_payload`, for example:
  - `extractionSource: "llm_assisted"`
  - `provider`
  - `model`
  - `promptVersion`
  - `task`
- Keep deterministic-origin candidates marked separately, for example:
  - `extractionSource: "deterministic"`
  - `extractor: "worker-heuristic-v1"`

Acceptance criteria:

- A queued document can produce both deterministic and LLM-assisted candidates.
- Candidate rows remain schema-valid.
- Failed LLM calls do not erase deterministic candidates.
- Extraction artifacts include enough metadata to audit why a page was sent to the LLM.

## Phase 4: Dedupe And Merge Safety

Avoid flooding the review queue with duplicate deterministic and LLM candidates.

Tasks:

- Add candidate fingerprinting for entity type, page, normalized name, grade, and nearby citation text.
- Store dedupe metadata in `normalized_payload` initially; add a DB column later only if needed.
- Before inserting LLM candidates, compare against existing pending candidates for the same page/document.
- If an LLM candidate matches a deterministic candidate:
  - keep the deterministic candidate as the primary row,
  - append the LLM suggestion as an extraction artifact,
  - optionally add a `candidate_suggestions` table in a later phase.
- If an LLM candidate adds materially different fields, create a candidate with a clear display label and provenance.

Acceptance criteria:

- Review queue does not show duplicate rows for the same obvious route.
- LLM additions that fill missing access/protection/approach details are preserved.
- Tests cover exact duplicate, near duplicate, and materially different candidate cases.

## Phase 5: Review UI Support

Expose LLM assistance without making the UI noisy.

Tasks:

- Show extraction source tags: deterministic, LLM-assisted, repair suggestion.
- Show provider/model/prompt version where available.
- Surface LLM warnings near candidate payloads.
- Add filters for extraction source and confidence.
- Add a page-level action to run LLM extraction on demand for a selected stored page.
- Keep candidate repair but label it as suggestion generation, not automatic correction.

Acceptance criteria:

- Reviewers can distinguish deterministic and LLM-assisted candidates.
- Reviewers can inspect citations and warnings before approving.
- Access and hazard candidates remain visibly safety-sensitive.

## Phase 6: Provider Coverage And Prompt Quality

Improve the provider abstraction once the pipeline integration is working.

Tasks:

- Add Gemini adapter for structured output.
- Add Anthropic adapter using tool-schema extraction.
- Version prompts by task instead of one generic prompt.
- Add task-specific system/developer instructions:
  - route table extraction
  - boulder extraction
  - access and hazards
  - approach and parking
  - topo label matching
- Add golden fixtures with expected candidate shapes.

Acceptance criteria:

- Provider selection is config-only.
- Each provider returns schema-valid candidates or structured warnings.
- Prompt changes are versioned and testable.

## Phase 7: Evaluation Loop

Measure whether the LLM is improving the workflow.

Tasks:

- Build a small fixture corpus from representative personal-use guide pages.
- Track metrics:
  - candidate precision after review
  - candidate recall against hand-labeled fixtures
  - duplicate rate
  - review edit rate
  - cost per document
  - extraction latency
- Add an eval command that runs deterministic only vs selective LLM-assisted extraction.
- Store eval output as JSON for comparison over time.

Acceptance criteria:

- Selective LLM mode demonstrates better recall on prose, topo-label, and ambiguous pages.
- Cost and latency are visible before enabling broader LLM use.
- Regression tests catch prompt/provider changes that degrade fixture output.

## Phase 8: Reviewed Feedback Loop

Use accumulated reviewed examples to improve deterministic extraction over time without allowing unreviewed runtime code mutation.

Target model:

- Every reviewed candidate becomes training/evaluation evidence:
  - original page artifact,
  - deterministic candidates,
  - LLM candidates,
  - final reviewer decision,
  - edited payload when applicable,
  - rejection reason or review notes when available.
- Periodic jobs mine this evidence for deterministic failures:
  - repeated missed route-table formats,
  - repeated false positives,
  - grade/protection parsing misses,
  - approach/access/hazard keyword gaps,
  - recurring OCR cleanup patterns.
- The LLM proposes deterministic rule changes as patches or structured rule specs.
- Proposed changes run against the fixture/eval corpus before promotion.
- Only passing proposals are accepted automatically; risky proposals stay as reviewable engineering tasks.

Runtime boundaries:

- Allowed at runtime:
  - update confidence thresholds stored in config,
  - add reviewed guide-specific aliases or extraction hints,
  - record rule suggestions as artifacts,
  - select different triage tasks based on observed reviewer outcomes.
- Not allowed at runtime:
  - self-modifying parser code,
  - unreviewed schema changes,
  - automatic promotion of access or hazard behavior,
  - replacing deterministic rules without an eval pass.

Acceptance criteria:

- The system can explain why a deterministic rule proposal exists.
- Every promoted change links back to reviewed examples and eval results.
- Deterministic extraction improves on measured fixtures without increasing duplicate or false-positive rates.

## Suggested Implementation Order

1. Add worker-to-API extraction client and config with disabled default.
2. Add page triage with tests.
3. Wire selective LLM pass after deterministic extraction.
4. Store LLM artifacts and candidate provenance.
5. Add dedupe/fingerprint logic.
6. Improve review UI source/warning display.
7. Add provider adapters and task-specific prompts.
8. Add fixture-based evals.
9. Add reviewed feedback mining and rule proposal artifacts.

## Initial Test Plan

- `npm test`
- `npm run typecheck`
- `.venv/bin/python -m unittest discover -s workers/ingestion/tests`
- Worker unit tests for triage decisions.
- API tests for extraction endpoint behavior in disabled and not-configured modes.
- Integration test with a fake extractor returning schema-valid candidates.
- Manual Compose smoke test:
  - upload sample PDF/image,
  - wait for worker completion,
  - verify deterministic candidates,
  - enable selective LLM mode with disabled provider and verify warnings,
  - enable OpenAI provider locally and verify LLM-assisted candidates.

## Open Decisions

- Whether worker should call API for LLM extraction or provider logic should move into a separate shared service.
- Whether LLM suggestions should be separate rows in `candidate_entities` or stored as child suggestions attached to deterministic candidates.
- Whether candidate fingerprinting should live only in JSON metadata initially or become a first-class DB column.
- How much source image context to send by default for cost and privacy control.
- Whether LLM failures should ever fail an ingestion run or always degrade to deterministic-only output.
