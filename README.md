# Climbing Guide Ingest

Climbing Guide Ingest is a local climbing-focused parser, review, and parser-improvement system.

Its job is to ingest guidebook PDFs, images, and immutable captures of monitored websites; extract climbing entities as candidate claims; have an LLM review those claims against the source material; repeatedly campaign documents until the parser output is considered trustworthy; and then insert approved candidates into the canonical climbing database only after human approval.

The central rule is simple: parser output is never truth. Parser output is evidence-backed candidate data. LLM review can make the parser better and can prepare candidate decisions, but canonical records are created only through explicit review decisions.

## What It Builds Toward

The app is designed around this loop:

1. Files are uploaded or websites are captured into immutable source snapshots.
2. The ingestion worker parses pages, OCR text, layout, tables, routes, grades, access notes, hazards, parking, approaches, and related climbing entities.
3. Parser output is stored as `candidate_entities`, extraction artifacts, rendered-page evidence, citations, warnings, and confidence metadata.
4. Local Codex/LLM review checks parser claims against source text, rendered page images, citations, and table evidence.
5. Documents are run through training campaigns repeatedly until the current parser version meets source-trust acceptance criteria.
6. Failed or suspicious runs produce parser-gap evidence.
7. The auto-patch worker uses parser-gap evidence to generate focused parser fixes and tests in an isolated patch flow.
8. Once candidates are trusted and a human gives final approval, they are promoted into canonical database tables such as areas, crags, sectors, walls, routes, pitches, approaches, parking locations, access notes, hazard notes, and source citations.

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

Direct parser-claim approval is disabled. Candidate promotion is expected to happen through the Codex candidate decision/final-stamp flow, which calls the canonical promotion code after approval.

## Repository Layout

- `apps/api`: Fastify API for documents, candidates, runtime review data, training campaigns, parser gaps, auto-patch runs, runtime settings, and promotion workflows.
- `packages/core`: shared Zod schemas, candidate payload types, and grade/aspect normalization helpers.
- `workers/ingestion`: Python ingestion worker, deterministic parsers, OCR/layout handling, runtime review helpers, parser-gap automation, and parser evals.
- `workers/web_capture`: network-isolated website discovery, SSR HTML capture, semantic change detection, immutable snapshot packaging, and monitoring scheduler.
- `workers/auto_patch`: container packaging for the parser patch worker.
- `db/migrations`: Postgres/PostGIS schema for source documents, candidates, reviews, campaigns, parser gaps, auto-patch runs, and canonical climbing tables.
- `ops`: Caddy, Tailscale, deployer, and systemd operational support.
- `storage`: local development object storage for originals, page renders, review exports, and artifacts.

## Current Runtime Shape

The default Compose stack runs:

- Postgres/PostGIS database.
- API service on port `4100`.
- Ingestion worker.
- Website capture and monitoring worker.
- Codex runtime review worker.
- Codex candidate review worker.
- Auto-patch worker.
- Caddy `console` service that proxies `/api/*` to the API.
- Optional Tailscale sidecar serving `http://console:8080`.

There is currently no installed web UI. The `console` service returns a placeholder for `/` and keeps the private endpoint available while the review UI is rebuilt.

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

Candidate review asks Codex to verify each candidate against the source and return structured decisions. A human final stamp is the intended boundary before canonical insertion.

Export/import candidate decision files:

```bash
npm --workspace @climbing-guide/api run codex:candidates:export -- --output /tmp/codex-candidate-contexts.json
npm --workspace @climbing-guide/api run codex:candidates:import -- --file /tmp/codex-candidate-decisions.json
```

Related API areas:

- `GET /api/codex/candidate-review-contexts`
- `POST /api/codex/candidate-decisions/import`
- `GET /api/codex/candidate-decision-proposals`
- `POST /api/codex/candidate-decision-proposals/:id/finalize`

Promotion writes canonical rows and source citations. `topo_image` promotion is not implemented yet.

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
```

Run database migrations:

```bash
npm run db:migrate
```

Run the API locally:

```bash
npm run dev:api
```

Run the Compose stack:

```bash
docker compose up --build
```

The API is exposed on `http://localhost:4100`. The console placeholder is exposed on `WEB_PORT`, defaulting to `http://localhost:5174`.

## Build And Test

```bash
npm run typecheck
npm test
npm run test:worker
npm run build
```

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

The default Compose setup mounts local Codex auth/config into the Codex worker containers. Override `CODEX_HOST_HOME`, `CODEX_REVIEW_COMMAND`, `CODEX_CANDIDATE_AUTOMATION_COMMAND`, `AUTO_PATCH_CODEX_COMMAND`, and timeout settings when your local Codex installation differs.

After low-risk parser patches are merged or queued for local merge, run the deployer from a trusted host environment:

```bash
ops/auto-patch/deployer.py --once
```

The deployer rebuilds the services in `AUTO_PATCH_DEPLOY_SERVICES`, defaulting to `worker auto_patch`.

## Current Gaps

- The web review console is not currently implemented.
- Browser-rendered capture for JavaScript-only websites is not currently implemented; monitored capture supports semantic server-rendered HTML.
- Topo image promotion is not implemented.
- Canonical data browsing/editing APIs are not currently exposed as a separate product surface.
- The final-stamp candidate approval flow should be treated as the canonical promotion boundary for future UI work.
