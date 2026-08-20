# Climbing Guide Ingest

Climbing Guide Ingest is a local climbing-focused parser, review, and parser-improvement system.

Its job is to ingest guidebook PDFs, images, and immutable captures of monitored websites; extract climbing entities as candidate claims; have an LLM review those claims against the source material; repeatedly campaign documents until the parser output is considered trustworthy; and then submit supported human-approved candidates to the central Topomare Catalog review queue.

The central rule is simple: parser output is never truth. Parser output is evidence-backed candidate data. LLM review can make the parser better and can prepare candidate decisions, but this service only submits immutable proposals after an explicit human decision. The central Catalog alone creates published canonical records.

## What It Builds Toward

The app is designed around this loop:

1. Files are uploaded or websites are captured into immutable source snapshots.
2. The ingestion worker parses pages, OCR text, layout, tables, routes, grades, access notes, hazards, parking, approaches, and related climbing entities.
3. Parser output is stored as `candidate_entities`, extraction artifacts, rendered-page evidence, citations, warnings, and confidence metadata.
4. Local Codex/LLM review checks parser claims against source text, rendered page images, citations, and table evidence.
5. Documents are run through training campaigns repeatedly until the current parser version meets source-trust acceptance criteria.
6. Failed or suspicious runs produce parser-gap evidence.
7. The auto-patch worker uses parser-gap evidence to generate focused parser fixes and tests in an isolated patch flow.
8. Once candidates are trusted and a human gives final approval, supported reviewed candidates can be sealed and submitted as versioned `CLIMBING_INGEST` proposals to the central Topomare Catalog.

This is not an LLM training system. It is a deterministic parser improvement loop where LLM review supplies source-grounded critique, candidate decisions, and patch proposals.

## Review Boundary

The review boundary is intentional and should be preserved in future changes:

- Source files remain immutable.
- Parser output stays reviewable as candidate data.
- Parser confidence is not proof of correctness.
- LLM decisions must be grounded in source evidence.
- Access, hazard, closure, and other safety-sensitive information must remain visibly marked and explicitly reviewed.
- Autonomous parser patching must not promote data into canonical records.
- Canonical records are created only after human approval.

Direct parser-claim approval is disabled. The Codex candidate decision/final-stamp flow records a reviewed local decision; a separate explicit publication action seals immutable evidence and submits the exact proposal through the central Catalog API. The ingest database does not own published Catalog entities.

## Repository Layout

- `apps/api`: Fastify API for documents, candidates, runtime review data, training campaigns, parser gaps, auto-patch runs, runtime settings, and Catalog proposal submission.
- `apps/web`: React/Ant Design human-review workbench for source evidence, Final Stamp, canonical Catalog hierarchy selection, and proposal submission.
- `packages/core`: shared Zod schemas, candidate payload types, and grade/aspect normalization helpers.
- `workers/ingestion`: Python ingestion worker, deterministic parsers, OCR/layout handling, runtime review helpers, parser-gap automation, and parser evals.
- `workers/web_capture`: network-isolated website discovery, SSR HTML capture, semantic change detection, immutable snapshot packaging, and monitoring scheduler.
- `workers/auto_patch`: container packaging for the parser patch worker.
- `db/migrations`: Postgres/PostGIS schema for source documents, candidates, reviews, campaigns, parser gaps, auto-patch runs, and immutable Catalog proposal evidence/receipts. Historical local climbing tables are not a publication authority.
- `ops`: Caddy, deployer, and systemd operational support.
- `storage`: local development object storage for originals, page renders, review exports, and artifacts.

## Current Runtime Shape

The default Compose stack runs:

- Postgres/PostGIS database.
- API service on loopback port `4100`.
- Ingestion worker.
- Website capture and monitoring worker.
- Codex runtime review worker.
- Codex candidate review worker.
- Auto-patch worker.
- Static `web` service containing the review workbench.
- Caddy `console` service that exposes only the exact browser-session/Catalog mappings and schema-aware review routes, then serves the web app.

The public console deliberately does not proxy legacy document, worker, runtime, or automation API routes. Those remain internal/loopback operator surfaces. Unknown `/api/*` paths fail with 404 at Caddy.

## Core Workflows

### Upload And Ingest

Documents are uploaded through the API. Ingestion creates source pages, extraction artifacts, rendered tables, and candidate entities. Candidates are kept separate from canonical records until review.

Useful API areas:

- `GET /api/documents`
- `POST /api/documents`
- `POST /api/documents/:id/reingest`
- `GET /api/documents/:id/pages`
- `GET /api/candidates`
- `GET /api/candidates/:id`

### Monitor And Ingest Websites

A monitored web source is a stable URL plus a bounded crawl policy. The capture worker observes `robots.txt`, discovers same-origin pages from sitemaps and `rel=next`, extracts semantic SSR HTML and tables, and optionally freezes explicitly allowed images or linked guide assets. It never lets the ingestion parser fetch a live URL.

Each check compares semantic page content and captured-asset hashes with the latest complete snapshot. Volatile scripts and presentation markup do not by themselves queue another ingestion. A meaningful addition, modification, or removal creates a new content-addressed ZIP source document and a new ingestion run; an unchanged check retains a manifest-backed observation without duplicating the ZIP or queuing ingestion. Existing snapshots and their run-scoped pages remain immutable.

Register a daily monitored source:

```bash
curl -fsS -X POST http://localhost:4100/api/web-sources \
  -H 'content-type: application/json' \
  -d '{
    "displayName":"Cabo da Roca",
    "startUrl":"https://www.cabodaroca.pt/",
    "checkIntervalMinutes":1440,
    "sourceRights":"unknown",
    "crawlConfig":{
      "discoveryMode":"sitemap",
      "followNext":true,
      "maxPages":200,
      "captureAssets":true,
      "allowedAssetHosts":["static.wixstatic.com"]
    }
  }'
```

Useful API areas:

- `GET|POST /api/web-sources`
- `GET|PATCH|DELETE /api/web-sources/:id`
- `GET|POST /api/web-sources/:id/checks`
- `GET /api/web-sources/:id/snapshots`
- `GET /api/web-sources/:id/changes`
- `POST /api/web-sources/:id/changes/:changeId/review`

Change records are review proposals, including explicit safety-sensitive flags. Reviewing a website change does not mutate canonical climbing records. Candidates created from a snapshot still cross the normal candidate-review and final-promotion boundary.

The current capture mode consumes server-rendered HTML (`http_ssr`). It does not execute browser JavaScript. Sites whose useful content exists only after client-side rendering need a future browser-capture adapter; the frozen snapshot/parser contract is designed to accept that adapter without giving the ingestion worker network access.

### LLM Runtime Review

Runtime review checks page-level parser output and records findings, deterministic feedback, warnings, and campaign evidence.

Manual export/import:

```bash
PYTHONPATH=workers/ingestion/src .venv/bin/python -m climbing_ingest_worker.codex_review export --campaign-id <campaign-id> --limit 5 --output /tmp/codex-review-contexts.json
PYTHONPATH=workers/ingestion/src .venv/bin/python -m climbing_ingest_worker.codex_review import --file /tmp/codex-review-results.json
```

Runtime review settings are stored in the database and surfaced through the API:

- `worker.llmReviewMaxPagesPerRun`
- `worker.llmReviewIncludeImages`
- `worker.llmReviewMinCandidateConfidence`
- `worker.llmReviewMinFindingSeverity`

### Candidate Review And Approval

Candidate review asks Codex to verify each candidate against the source and return structured decisions. A human final stamp is required before a Catalog proposal can be sealed and submitted.

Export/import candidate decision files:

```bash
npm --workspace @climbing-guide/api run codex:candidates:export -- --output /tmp/codex-candidate-contexts.json
npm --workspace @climbing-guide/api run codex:candidates:import -- --file /tmp/codex-candidate-decisions.json
```

The normal browser workflow is available only at `https://rockingest.topomare.de`. It shows provenance, citations, source-page text, extraction/model context, risk and safety warnings before the human action. Catalog search results are schema-aware hierarchy selectors; raw JSON is not an editing or submission path.

Internal diagnostic API areas (not exposed by the public console):

- `GET /api/codex/candidate-review-contexts`
- `POST /api/codex/candidate-decisions/import`
- `GET /api/codex/candidate-decision-proposals`
- `POST /api/codex/candidate-decision-proposals/:id/finalize`

The public schema-aware workbench uses only `GET /api/review/catalog-proposals`, `GET /api/review/source-pages/:id/image`, `POST /api/review/catalog-proposals/:id/finalize`, and `POST /api/review/catalog-proposals/:id/submit` in addition to the versioned Central browser-session routes.

Catalog publication currently maps reviewed areas, crags, sectors, and boulder problems into Catalog proposal schema version 1. Hierarchy and boulder parents are explicit Catalog entity selections. Other candidate types fail closed until the central versioned contract represents them. Before any local evidence is sealed, Central resolves the host-bound confidential browser session and affirms an ACTIVE account with effective `climbing_ingest.submit`; the Topomare actor UUID is derived only from that strict projection, never from the request body. Central owns OIDC code exchange and tokens. The ingest browser and API never receive, store, log, or forward an OIDC token or client secret, and there is no bearer fallback.

### Document Campaigns

Training campaigns repeatedly run documents through ingestion, runtime review, candidate review, and acceptance evaluation. A campaign does not consume another parser iteration just because time passed; it waits for the next meaningful state, such as Codex review completion or a deployed parser patch.

Useful API areas:

- `POST /api/training-campaigns`
- `POST /api/training-campaigns/:id/start`
- `POST /api/training-campaigns/:id/pause`
- `POST /api/training-campaigns/:id/abort`
- `POST /api/training-campaigns/:id/run-iteration`
- `POST /api/training-campaigns/:id/evaluate`
- `POST /api/training-campaigns/:id/autonomy`
- `POST /api/training-campaigns/advance-autonomous`

The default acceptance posture fails closed. A document is not considered trustworthy while it has unreviewed pages, unresolved high or critical findings, missing candidate decisions, unsafe candidate gaps, route-table pages without route candidates, excessive duplicates, or parser-suspect output.

### Parser Patching

Parser-gap evidence can feed the auto-patch worker. The patch worker generates focused fixtures, asks local Codex to modify the deterministic parser, runs tests, and records patch runs. Merge/deploy behavior is gated by runtime settings and operational policy.

Auto-patch work must stay isolated from ingestion. The ingestion worker must never edit parser code while processing documents.

Useful API areas:

- `GET /api/parser-gaps`
- `GET /api/parser-gaps/:id`
- `POST /api/parser-gaps/refresh`
- `POST /api/parser-gaps/:id/status`
- `POST /api/parser-gaps/:id/patch-runs`
- `GET /api/auto-patch-runs`
- `GET /api/auto-patch-runs/:id`
- `POST /api/auto-patch-runs/:id/cancel`
- `POST /api/auto-patch-runs/:id/rollback`
- `POST /api/auto-patch-runs/:id/approve-auto-merge`

## Local Development

Install dependencies:

```bash
npm install
```

Create local configuration:

```bash
cp .env.example .env
# Replace the bootstrap, migrator, and runtime database passwords with three
# distinct URL-safe random secrets of at least 32 characters.
mkdir -p storage
chmod 0750 storage
sudo setfacl -m u:0:rx,u:10001:rwx,d:u:0:rx,d:u:10001:rwx storage
```

Run the one-shot non-root migrator. The long-lived API never receives its
credential and starts only after this service exits successfully:

```bash
docker compose run --rm migrate
```

The migration runner hashes each numbered SQL file's raw bytes and verifies
the complete applied ledger before it runs pending SQL. A nonempty legacy
`schema_migrations` table without SHA-256 receipts is intentionally refused;
ordinary startup never guesses or backfills historical receipts. Follow the
offline, approval-bound adoption runbook in `docs/OPERATIONS.md` before
deploying this runner to such a database.

`climbing` remains a bootstrap-only Postgres superuser so the official image
can initialize extensions and support controlled recovery. Application schema
objects are owned by non-superuser `climbing_migrator`; every long-lived
service uses only `climbing_runtime`. The required `npm run
test:database-roles` gate proves the runtime role can execute the real Catalog
publication path but cannot run DDL, create temporary tables, or inspect the
migration ledger. Existing single-role volumes require the offline role
adoption procedure in `docs/OPERATIONS.md`; changing `.env` alone is not a
conversion.

For local development and candidate-image preparation, run the Compose stack:

```bash
docker compose up --build
```

Release and cutover are intentionally different: they use an external,
detached-digest-verified image manifest and never build or pull. The manifest
binds the clean source commit to the exact local image IDs and to the five
Compose image references for API, web/console, ingestion worker, web capture,
and Codex automation. Production manifests accept only fully qualified
`registry/repository@sha256:...` references; local rehearsal manifests may use
exact `sha256:...` image IDs. See `docs/OPERATIONS.md` for the record, verify,
and manifest-gated launch commands.

When the retired stack is already stopped and launch images are not yet ready,
the same runbook provides a separate hash-bound plan/apply command that removes
only the exact legacy climbing-ingest Tailscale resources. That cleanup path
never invokes Compose or starts ingest.

The API is exposed only on `http://127.0.0.1:4100`. The review console is exposed only on loopback `WEB_PORT`, defaulting to `http://127.0.0.1:5174`; only the canonical HTTPS gateway publishes that console.

## Build And Test

```bash
npm run typecheck
npm test
npm run test:migration-ledger:postgres
npm run test:worker
npm run build
```

`test:migration-ledger:postgres` is a required release gate for migration-runner changes. Set `MIGRATION_LEDGER_TEST_DATABASE_URL` to the administrative database of a dedicated disposable PostGIS instance; unlike the generic unit suite, this command fails rather than skips when that URL is absent. It creates and drops uniquely named test databases and must never target a shared or persistent server.

Parser evals:

```bash
npm run eval:parser
```

Run the auto-patch worker locally:

```bash
npm run auto-patch:worker
```

Run the ingestion worker locally:

```bash
npm run worker:dev
```

Run the website capture worker locally:

```bash
PYTHONPATH=workers/web_capture/src python3 -m climbing_web_capture
```

## Operations

Use `docs/OPERATIONS.md` for deployment, health checks, safe mode, parser-gap closure, backup/restore, and release procedures.

Automation safety settings are database-backed:

- `automation.safeModeEnabled`
- `automation.safeModeReason`
- `automation.maxHostLoad1m`
- `automation.minAvailableMemoryMb`

Codex automation is isolated in the optional `auto-patch` Compose profile. It
does not execute checkout-mounted source or generated `apps/api/dist` files;
the verified automation image supplies all code and dependencies. Before
enabling the profile, use `ops/codex/prepare-runtime-auth.sh` to create the
single root-owned controller auth source documented in `docs/OPERATIONS.md`.
Each invocation creates and destroys its own disposable UID-10002 copy. Model
subprocesses receive neither the
runtime database/GitHub environment nor readable auth through their tool
sandbox. Override the reviewed Codex command, model, or timeout settings only
through the documented environment variables.

After low-risk parser patches are merged or queued for local merge, run the deployer from a trusted host environment:

```bash
export CLIMBING_INGEST_RELEASE_IMAGE_MANIFEST=/protected/release-evidence/climbing-ingest-images.json
export CLIMBING_INGEST_RELEASE_IMAGE_MANIFEST_SHA256=sha256:<detached-manifest-digest>
export CLIMBING_INGEST_RELEASE_MODE=production
ops/auto-patch/deployer.py --once
```

The deployer verifies that the clean checkout, queued deployment commit,
detached manifest digest, configured immutable references, and locally
available image IDs all agree. It then updates the services in
`AUTO_PATCH_DEPLOY_SERVICES` (default `worker auto_patch
codex_runtime_review`) with `--no-build --pull never`. It never rebuilds or
pulls at deployment time; a newly merged parser patch waits for a separately
built, tested, and recorded image set.

## Current Gaps

- Browser-rendered capture for JavaScript-only websites is not currently implemented; monitored capture supports semantic server-rendered HTML.
- Catalog proposal schema version 1 does not represent walls, sport or multipitch routes, pitches, approaches, parking, access/hazard notes, or ingest topo images. Those types fail closed.
- Canonical browsing, review, and publication belong to the central Topomare Catalog surface rather than this extraction service.
