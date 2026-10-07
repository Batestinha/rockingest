# AI Extraction Review recovery

AI Extraction Review checks extracted evidence. It does not approve publication
to RockDB. Operators open **Review this page**, compare the original image and
cited records, resolve actual AI findings, then record a **Final Stamp** for each
selected proposal. The optional topo archive has its own approval. Technical
recovery requires no operator click.

The controller attaches the staged image and supplies a closed output schema.
It owns page, run, document and parser identifiers. All mandatory audit/checklist
fields must be present, and typed facts must match selected source text and table
row identities. Missing, malformed, foreign, duplicate, discarded or synthetic
review data cannot become a completion receipt.

Each job permits one focused output correction. Technical output failures get
two fresh jobs after 60 and 300 seconds. Timeouts retain their three retries at
60, 120 and 240 seconds with bounded deadline increases. A recovery series has
at most six model calls. Auth, subscription limits and runtime availability
defer durable work without spending that output budget. Exhausted series remain
blocked and emit a maintainer-visible failure event with `recoveryExhausted`.
Releasing a new recovery policy resumes affected failures automatically.
An interrupted in-flight call refunds only its unfinished attempt. Completed
responses retain their charge. Restart recovery takes the heavy-work lease
before requeuing a running review, so another live controller is not displaced.

Migration 053 adds append-only native completion receipts. Each binds the job,
review, page, run, parser version, input snapshot, actual staged image/context
digest and imported result digest. Receipt issuance and job success are atomic.
OCR application can change the input; a subsequent review must then cover that
new input before the current source is ready. A valid negative verdict completes
the technical review while its findings remain human correction work.

The controller, pending-work probe and API share the database recovery policy.
Every expected source page needs a current receipt. Source completion, document
Final Stamp, topo approval, current downloads and historical download URLs use
that requirement. A blocked download returns `409 topo_export_blocked`. Old
approval/artifact bytes remain immutable. New approvals include the current AI
review set in their review hash.

## Qualification status

This backend change is **not release qualified**. Container checks passed for
49 worker tests, 34 targeted API tests, 11 database role checks, native completion
and recovery behavior, and 21 export blocker states. The separate UI release
passed its web tests, native individual proposal stamp test and retained-source
browser audit. Fresh-stack browser recovery now passes: an injected failure
automatically recovers with native receipts, including subsequent OCR review.
The individual proposal UI stamp and PDF/image/DOCX/ZIP intake checks also pass
in that isolated stack. The model fixture does not qualify extraction quality.
Real subscription and all 5/121 native page receipts remain required. Ordinary
URL capture currently lacks the visual input required by the strict reviewer;
it does not receive a completion receipt. This capture-input gap also needs a
source-bound fix before default enablement. No production migration, review rerun, approval or flag change
has been performed by this backend change.

Regression coverage is prepared in `test_review_response.py`,
`test_codex_review.py`, `test_codex_jobs.py`, `aiExtractionReview.test.ts`,
`aiExtractionReview.integration.test.ts`, `topoExportBlockers.integration.test.ts`
and the dispatcher/status/role checks. The database test requires
`AI_EXTRACTION_REVIEW_TEST_DATABASE_URL` naming only
`rockingest_ai_review_test`, and `TOPO_QA_DISPOSABLE=1`.

The isolated model fixture supports `--fault invalid_json`, `missing_review`,
`wrong_schema`, `missing_audit`, `foreign_candidate`, `invalid_ocr_binding`,
`timeout`, `rate_limit` and `runtime_unavailable`. It uses no subscription.
`scripts/qualification/run-ui-e2e.sh` accepts a clean topic commit and retains
the isolated QA database/evidence on failure. See `UI_E2E.md` for that runner.

Before release: run those checks in containers, audit retained Baía/Cabo native
evidence, rerun pages that lack strict proof, verify all 5/121 current page
receipts, resolve findings against original bytes, and verify browser downloads
and human approvals. Do not backfill receipts from job success or default audits.
Then land clean main and use the direct-release migration procedure for the API,
web and automation images; review whether shared worker changes also require the
ingestion role. Quiesce controllers while applying the migration/access policy.
Preserve the prior release and approvals for rollback.
