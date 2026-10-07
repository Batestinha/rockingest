# Rockingest operator UI E2E

`scripts/qualification/run-ui-e2e.sh` builds the current checkout into a fresh QA Compose project. It creates a separate PostgreSQL volume, evidence directory, browser network, capture fixture network, and test Platform and RockDB services. It never connects to production services. Each run keeps its data and receipts under a new private `/home/sidecar/rockingest-qa-ui-runs/run-*` directory; it stops the containers on exit without deleting that data. Set `QA_UI_KEEP_RUNNING=1` only when the isolated stack needs inspection after the test.

The first browser journey uploads the small deterministic guide PDF through the actual UI and captures the fixture URL with the 30-day default. The native ingestion and AI Extraction Review workers run. The test model deliberately exits once, verifies that the page shows an automatic retry pending, waits for the worker's bounded automatic recovery, and confirms that review succeeds without an operator click. The model fixture uses a root-owned, syntactically valid **fake** ChatGPT cache and makes no model call. It cannot qualify subscription access or extraction quality. Missing Platform sessions must return `401`, and an unapproved topo export must return `409`.

On this Fedora QA host, the two isolated AI reviewer services use
`label=disable` after explicit authorization and an offline dummy check proved
SELinux denied their `/proc` mount. This setting is confined to this E2E Compose
override. The container filesystem remains read-only, privileges remain dropped,
and the child process retains its distinct UID, environment allowlist, and
credential-denying Codex permission profile. The offline check first proves
the sandbox can read evidence, then verifies recursive credential reads,
evidence writes, controller files and the controller's process environment are
denied. No host policy or production container setting is changed.

Before stopping the test reviewers, the runner uploads a two-route synthetic
guide and records one proposal's Final Stamp through the actual page UI. It
verifies the other proposal stays pending and no document stamp is created.
The stamp belongs only to the synthetic QA Platform actor.

The runner then stops the test AI reviewers and uploads three byte-for-byte copies of local topos through the UI: the exact five-page Baía 2007 PDF, the 20-page Baía 2020 PDF, and the one-page Mito Alentejano OCR PDF. It verifies the input and output SHA-256 against the capture and cleanup receipts, cleanup validation, all 26 rendered page images, the editions UI entry point, and `409` for each unapproved export. Baía's original and prepared hashes are equal. Mito's validated OCR PDF has a new hash; the existing replaced-PDF policy deletes only its received intake copy and records that deletion receipt. The original local files and fixture copies are unchanged. Their copied hashes are in `real-fixtures/checksums.sha256`.

Small synthetic PNG, DOCX and ZIP inputs also exercise ordinary format intake.
The DOCX receipt binds the retained original to its converted PDF. ZIP expansion
retains the transport and binds each child capture to the archive hash and entry
path, including deduplication to a previously ingested source. This is separate
from the sealed-snapshot importer; never upload the sealed Cabo archive as ZIP
transport. The tests do not assert an edition relationship or RockDB conflict:
those need source-bound human assertions and the deferred RockDB work.

Run from a clean checkout at the exact commit under test. Topic branches are allowed for QA; direct releases still require clean `main`:

The runner builds the web bundle inside its own container and serves that exact
bundle from the QA run directory. It does not depend on an old host `dist`
directory or execute application builds on the host.
When the exact web source has already been built and verified, set
`QA_UI_WEB_BUILD_IMAGE` to that retained build-stage image to reuse its bundle.
The runner checks the image exists and copies its compiled bytes; verify the
web source matches the retained build before selecting this option.
`--prepare-only` creates the private run inputs and environment file without
calling Docker. A container orchestrator can then use the same Compose inputs
and that `qa.env` file through its permitted Docker calls. Keep the synthetic
cache private and stop only this run's containers when the checks finish.

```sh
scripts/qualification/run-ui-e2e.sh
```

This is a container test. The runner requires access to the Docker daemon and exits before creating a QA run if it cannot reach it. It builds the browser image with Chromium and Playwright, then runs the browser inside the QA network so `rockingest.topomare.de` resolves only to the QA gateway. A failure leaves the database and source evidence for diagnosis. Do not reuse a run for the next mutable test; it asserts an initially empty source queue.

`tests/e2e/ui_operator_journey.mjs` is a second, **read-only** browser audit for an isolated QA stack that already contains the approved, sealed Cabo and Baía artifacts plus a historical v1 approval. Supply that stack's exact document IDs; the script discovers their source IDs, visits all 121 Cabo and five Baía pages, checks the original images and extracted tables, independent scroll areas and full-width table, topo workspace links, approved v2 browser downloads, a retained v1 browser download, and a narrow layout. It refuses browser writes. The approved-source audit is separate because the deterministic fresh-stack fixture cannot recreate the sealed model and human approvals.

To run it in a retained isolated QA Compose project, set `QA_UI_CABO_DOCUMENT_ID` and `QA_UI_BAIA_DOCUMENT_ID` to that project's IDs, give `QA_UI_OUTPUT_DIR` a new writable receipt directory, and run the `ui-browser` service with `node tests/e2e/ui_operator_journey.mjs`. The service uses `QA_DIRECT_BROWSER=1` and the QA-only Platform cookie. Never point this test cookie at the production gateway. An approved source must return the exact v2 JSON the browser downloads; a historical approval must return v1. The separate database-backed `topoExportBlockers.integration.test.ts` covers every unresolved source, model, citation, image, review, rate-limit, and interrupted-lease `409` state.

Production browser acceptance remains a separate read-only smoke under a **real** signed-in Platform identity. A synthetic QA cookie or machine service client cannot supply a production human Final Stamp. This suite records only the synthetic proposal fixture stamp, does not publish to RockDB, rerun the paid model passes, or claim a production rollout.

Chromium pins the disposable QA gateway's public certificate SPKI and resolves
its hostname to the QA TLS container. Node's separate initial `401` check uses
its own local-certificate option. Neither setting applies to production browsers.
Foreground/background capture queues and fresh evidence ownership are explicit
in the harness. Read-only resumption of an already completed format audit may
set `QA_EXISTING_SOURCES=1`; the original intake/recovery journey requires an
empty database.
