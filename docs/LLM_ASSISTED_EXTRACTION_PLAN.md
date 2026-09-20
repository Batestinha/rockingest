# Codex-Assisted Extraction Implementation Plan

## Goal

Make Codex-local automation a required assistant around the ingestion pipeline, especially where deterministic parsing is weak: ambiguous route rows, prose-heavy access/approach notes, topo labels, hierarchy inference, and low-confidence OCR output.

Codex should not replace deterministic extraction or reviewer approval. It adds reviewable proposals with provenance, confidence, warnings, and clear source citations.

## Production control-plane status

The assistance flow is implemented by three release-owned, sequential Codex
controllers. Codex CLI `0.153.4` uses fixed assignments:
`gpt-5.6-luna` for runtime review, `gpt-5.6-luna` for candidate review, and
`gpt-5.6-sol` for parser-patch synthesis. Context, output, runtime, processes,
memory, and CPU are bounded in code and the signed image.

The root controller validates one root-owned ChatGPT subscription cache, stages
a private copy into an empty tmpfs home, runs an unprivileged child, and may
synchronize a refresh only for the same account. Children receive neither an
OpenAI API key nor the canonical host cache. Restricted egress allows the
reviewed ChatGPT authentication/product endpoints while denying direct
`api.openai.com`, telemetry, updates, and arbitrary Internet access. Auth and
rate-limit failures back off and degrade Codex work only; deterministic
extraction and human review stay available. There is no provider proxy, key
rotation API, price catalog, spending budget, token ledger, usage meter, or
fallback model.
Configure-authorized account replacement uses a separate fresh device-login
session and exposes only the fixed verification URL, one-time code, status,
and account fingerprint to the browser.

All imported output remains candidate evidence and still requires a human
Final Stamp before a sealed RockDB V1 proposal. Production activation requires
the matching Platform browser-boundary V3 session and four authorization
projections described in [`architecture.md`](architecture.md).

## Current Baseline

- The worker claims queued ingestion runs, parses documents into page artifacts, and writes heuristic candidates.
- The synchronous structured-extraction endpoint and its usage/cost contracts are retired; extraction now flows through deterministic parsing and bounded Codex review queues.
- Stored page extraction and candidate repair should be expressed through Codex review/candidate contexts rather than direct provider calls.
- The ingestion worker does not make direct model calls.
- Codex runtime review, Codex candidate automation, and auto-patch run as required local services.

## Principles

- Keep raw source files immutable.
- Treat all Codex output as candidates, never truth.
- Preserve deterministic candidates and Codex proposals separately enough to audit their origin.
- Send targeted page/candidate contexts to Codex with enough source evidence for review.
- Require citations for candidate fields, falling back to page-level citations only when no field citation is available.
- Prefer cheap deterministic extraction for obvious route tables.
- Use Codex for ambiguity, prose, and classification tasks where language understanding is useful.
- Do not promote access or hazard notes without explicit review.

## Target Flow

1. Upload creates a queued ingestion run as it does today.
2. Worker parses pages into artifacts using PDF text and OCR paths.
3. Worker runs deterministic candidate extraction.
4. Worker records review triage artifacts for low-confidence or safety-sensitive output.
5. Codex runtime review exports page contexts and imports structured review artifacts.
6. Codex candidate automation exports candidate contexts and imports proposal decisions.
7. Codex proposals are validated against shared schemas before becoming reviewable candidates.
8. Review UI shows deterministic and Codex-assisted candidates with source, confidence, and warnings.

## Phase 1: Codex Context Contracts

Keep direct provider extraction retired and make the Codex import/export contracts the model-assisted service boundary.

Tasks:

- Export page and candidate contexts with stable IDs, source text, citations, parser version, and warnings.
- Import Codex runtime review artifacts and candidate decisions through schema-validated endpoints.
- Keep provider SDK calls out of the worker and API runtime path.
- Keep existing structured extraction endpoint compatibility as a Codex-local no-op boundary.
- Keep Codex-local automation as the only model-assisted path.

Acceptance criteria:

- Codex services can export contexts and import validated review/proposal artifacts in local Compose.
- With Codex-local automation active, deterministic ingestion output remains reviewable and unpromoted until Codex and human review gates complete.
- Codex errors are stored as extraction artifact warnings and do not erase deterministic candidates.

## Phase 2: Page Triage

Add deterministic triage so Codex review focuses on pages where it is likely to improve results.

Signals:

- OCR/page confidence below threshold.
- Page has text but no deterministic candidates.
- Page has many grade-like tokens but few valid route candidates.
- Page contains access, parking, trail, closure, hazard, or restriction keywords.
- Page contains topo-like labels, numbered lists, image regions, or sparse text.
- Candidate extraction produced low-confidence or malformed candidates.

Tasks:

- Add or maintain triage functions for page artifacts and deterministic candidates.
- Return one or more structured tasks:
  - `extract_route_candidates`
  - `extract_access_and_hazards`
  - `extract_approach_and_parking`
  - `match_topo_labels`
  - `classify_page_regions`
- Record triage decisions in `extraction_artifacts` as Codex review triage.
- Add tests for representative page examples.

Acceptance criteria:

- Obvious route-table pages are usually skipped when deterministic extraction succeeds.
- Prose-heavy access/approach pages are selected.
- Topo-label-like pages are selected.
- Triage reasons are visible in stored artifacts.

## Phase 3: Codex Assistance Pass

Wire selected Codex tasks into the review/candidate automation services after deterministic extraction.

Tasks:

- Build request text from page artifact text blocks, deterministic candidates, and triage reasons.
- Include `imageStoragePath` for rendered pages or source images when available.
- Validate response shape before writing anything.
- Write each Codex proposal as a pending `candidate_entities` row only after import validation.
- Store provider, model, prompt version, triage task, warnings, and raw result in `extraction_artifacts`.
- Mark Codex-origin metadata in `normalized_payload`, for example:
  - `extractionSource: "codex_assisted"`
  - `provider`
  - `model`
  - `promptVersion`
  - `task`
- Keep deterministic-origin candidates marked separately, for example:
  - `extractionSource: "deterministic"`
  - `extractor: "worker-heuristic-v1"`

Acceptance criteria:

- A queued document can produce both deterministic and Codex-assisted candidates.
- Candidate rows remain schema-valid.
- Failed Codex calls do not erase deterministic candidates.
- Extraction artifacts include enough metadata to audit why a page was sent to Codex.

## Phase 4: Dedupe And Merge Safety

Avoid flooding the review queue with duplicate deterministic and Codex candidates.

Tasks:

- Add candidate fingerprinting for entity type, page, normalized name, grade, and nearby citation text.
- Store dedupe metadata in `normalized_payload` initially; add a DB column later only if needed.
- Before inserting Codex candidates, compare against existing pending candidates for the same page/document.
- If a Codex candidate matches a deterministic candidate:
  - keep the deterministic candidate as the primary row,
  - append the Codex suggestion as an extraction artifact,
  - optionally add a `candidate_suggestions` table in a later phase.
- If a Codex candidate adds materially different fields, create a candidate with a clear display label and provenance.

Acceptance criteria:

- Review queue does not show duplicate rows for the same obvious route.
- Codex additions that fill missing access/protection/approach details are preserved.
- Tests cover exact duplicate, near duplicate, and materially different candidate cases.

## Phase 5: Review UI Support

Expose Codex assistance without making the UI noisy.

Tasks:

- Show extraction source tags: deterministic, Codex-assisted, repair suggestion.
- Show provider/model/prompt version where available.
- Surface Codex warnings near candidate payloads.
- Add filters for extraction source and confidence.
- Show Codex runtime review and candidate automation status for stored pages.
- Keep candidate repair but label it as suggestion generation, not automatic correction.

Acceptance criteria:

- Reviewers can distinguish deterministic and Codex-assisted candidates.
- Reviewers can inspect citations and warnings before approving.
- Access and hazard candidates remain visibly safety-sensitive.

## Phase 6: Codex Prompt Quality

Improve Codex prompt quality once the pipeline integration is working.

Tasks:

- Version prompts by task instead of one generic prompt.
- Add task-specific system/developer instructions:
  - route table extraction
  - boulder extraction
  - access and hazards
  - approach and parking
  - topo label matching
- Add golden fixtures with expected candidate shapes.

Acceptance criteria:

- Codex prompt/task versions return schema-valid candidates or structured warnings.
- Prompt changes are versioned and testable.

## Phase 7: Evaluation Loop

Measure whether Codex assistance is improving the workflow.

Tasks:

- Build a small fixture corpus from representative personal-use guide pages.
- Track metrics:
  - candidate precision after review
  - candidate recall against hand-labeled fixtures
  - duplicate rate
  - review edit rate
  - cost per document
  - extraction latency
- Add an eval command that compares deterministic-only output with Codex-assisted proposals.
- Store eval output as JSON for comparison over time.

Acceptance criteria:

- Codex assistance demonstrates better recall on prose, topo-label, and ambiguous pages.
- Cost and latency are visible before broadening Codex context volume.
- Regression tests catch prompt/schema changes that degrade fixture output.

## Phase 8: Reviewed Feedback Loop

Use accumulated reviewed examples to improve deterministic extraction over time without allowing unreviewed runtime code mutation.

Target model:

- Every reviewed candidate becomes training/evaluation evidence:
  - original page artifact,
  - deterministic candidates,
  - Codex candidates,
  - final reviewer decision,
  - edited payload when applicable,
  - rejection reason or review notes when available.
- Periodic jobs mine this evidence for deterministic failures:
  - repeated missed route-table formats,
  - repeated false positives,
  - grade/protection parsing misses,
  - approach/access/hazard keyword gaps,
  - recurring OCR cleanup patterns.
- Codex proposes deterministic rule changes as patches or structured rule specs.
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

1. Keep deterministic extraction as the first candidate pass.
2. Add page triage with tests.
3. Store Codex review artifacts and candidate provenance.
4. Add dedupe/fingerprint logic.
5. Improve review UI source/warning display.
6. Add Codex task-specific prompts and import/export schemas.
7. Add fixture-based evals.
8. Add reviewed feedback mining and rule proposal artifacts.

## Initial Test Plan

- `npm test`
- `npm run typecheck`
- `.venv/bin/python -m unittest discover -s workers/ingestion/tests`
- Worker unit tests for triage decisions.
- API tests for Codex-required runtime settings and candidate proposal import behavior.
- Integration test with a fake Codex proposal import returning schema-valid candidates.
- Manual Compose smoke test:
  - upload sample PDF/image,
  - wait for worker completion,
  - verify deterministic candidates,
  - verify Codex runtime review and candidate automation services remain running,
  - import/review Codex candidate proposals before promotion.

## Open Decisions

- Whether additional Codex proposal shapes should become separate rows in `candidate_entities` or stay as child suggestions attached to deterministic candidates.
- Whether candidate fingerprinting should live only in JSON metadata initially or become a first-class DB column.
- How much source image context to send by default for cost and privacy control.
- Whether Codex review failures should ever fail an ingestion run or always keep deterministic-only output pending review.
