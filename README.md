# Climbing Guide Ingest

Standalone app for ingesting personal-use local climbing guides from PDFs and images, extracting reviewable candidate climbing data, and promoting approved data into a normalized crag/topo database.

The importer treats extracted data as candidates, not truth. Every field should retain source provenance, confidence, and review history.

## Scope

V1 covers:

- areas, crags, sectors, and walls
- sport routes with French numeric grades
- boulders with French Font grades
- multipitch routes and pitches
- approaches, parking, access notes, and hazard notes
- source documents, pages, extraction artifacts, citations, and review decisions
- topo image storage and route/topo association

Topo line drawing is intentionally out of v1.

## Architecture

- `apps/api`: TypeScript Fastify API for uploads, review queues, canonical records, and migrations.
- `apps/web`: React/Vite review UI.
- `packages/core`: shared Zod schemas, entity types, and deterministic normalizers.
- `workers/ingestion`: Python ingestion worker with pluggable OCR/layout/document parsers.
- `db/migrations`: Postgres/PostGIS schema.
- `storage`: local object storage during development.
- `console`: Compose Caddy proxy that serves the web UI and API from one origin.
- `tailscale`: optional Compose profile for private remote access to the console.

## LLM Strategy

LLM providers are database-backed runtime settings. The API and worker only read bootstrap environment needed to start, such as database and storage locations; provider keys, models, and worker triage behavior live in `runtime_settings`.

Provider adapters implement shared structured contracts and emit schema-validated data with source citations.

Current adapters:

- disabled/local-only mode
- OpenAI Responses API structured extraction when `llm.provider=openai` and `llm.openai.apiKey` are configured in `runtime_settings`
- OpenAI runtime review of deterministic extraction when `worker.llmReviewMode` is `selective` or `all_pages`

Planned adapters:

- Gemini structured output extraction
- Anthropic tool-schema extraction

To import values from an existing legacy `.env` into runtime settings:

```bash
npm run config:import-env
```

After import, edit runtime settings from the Settings tab or directly in `runtime_settings`. When an API key is configured and an old provider or assist-mode value is missing or `disabled`, the effective provider defaults to that key provider and the worker defaults to selective LLM assistance. Runtime review defaults to selective only when `worker.llmReviewMode` is missing; an explicit `disabled` value is honored.

The review UI can ask the configured extractor for candidate repair suggestions. Stored page extraction is also available through `POST /api/source-pages/:id/extract`; by default this previews results and only writes candidates when `writeCandidates` is true.

## Runtime Review Flow

The deterministic path runs first and writes normal pending candidates. The optional LLM runtime reviewer then reviews selected pages, stores page-level review summaries, findings, and deterministic parser feedback, and leaves canonical data untouched.

Findings are reviewed from the LLM Review tab. Accepting a finding can create a new pending candidate from a suggested candidate payload; rejecting a finding records the decision. Deterministic feedback items can be marked useful, ignored, or implemented.

Runtime review settings are DB-backed:

- `worker.llmReviewMode`: `disabled`, `selective`, or `all_pages`
- `worker.llmReviewMaxPagesPerRun`
- `worker.llmReviewIncludeImages`
- `worker.llmReviewMinCandidateConfidence`
- `worker.llmReviewMinFindingSeverity`

For a temporary local Codex/manual review pass without runtime LLM review API calls, disable only the worker review mode:

```bash
PYTHONPATH=workers/ingestion/src .venv/bin/python -m climbing_ingest_worker.codex_review disable-runtime-review
```

Then export page contexts, review them locally, and import the authored findings back into the same runtime review tables used by the campaign evaluator and review UI:

```bash
PYTHONPATH=workers/ingestion/src .venv/bin/python -m climbing_ingest_worker.codex_review export --campaign-id <campaign-id> --limit 5 --output /tmp/codex-review-contexts.json
PYTHONPATH=workers/ingestion/src .venv/bin/python -m climbing_ingest_worker.codex_review import --file /tmp/codex-review-results.json
```

Imported rows use provider `codex-local` and replace prior `codex-local` reviews for the same page by default. Existing API-backed review rows are left intact.

## Document Convergence Campaigns

Document convergence campaigns make parser improvement explicit. A campaign selects one or more source documents, queues fresh ingestion runs, evaluates the latest runs against structured acceptance criteria, and records blockers until the documents pass or the campaign reaches its iteration limit.

Campaigns can be run manually or left autonomous:

- `POST /api/documents/:id/reingest` queues a fresh run for an existing source document.
- `POST /api/training-campaigns` creates a campaign over selected document IDs.
- `POST /api/training-campaigns/:id/run-iteration` queues a fresh run for each campaign document.
- `POST /api/training-campaigns/:id/evaluate` scores the current iteration and refreshes parser-gap clusters when it fails.
- `POST /api/training-campaigns/:id/autonomy` toggles autonomous execution for a campaign with `autoRunEnabled`, `autoAcceptFindings`, and `pollIntervalSeconds`.
- `POST /api/training-campaigns/advance-autonomous` advances due autonomous campaigns once for operations and smoke tests.

The API process also advances due autonomous campaigns on a background interval. It is enabled by default, can be disabled with `TRAINING_CAMPAIGN_AUTONOMY_DISABLED=1`, and uses `TRAINING_CAMPAIGN_AUTONOMY_INTERVAL_SECONDS` for the process-level scheduler interval. Each campaign still controls its own `pollIntervalSeconds` and `maxIterations` quota.

Default acceptance fails closed: every page must have a successful LLM runtime review, high-severity findings must be zero, medium critical findings such as missing candidates or wrong grades must be zero, duplicate rate must stay below the threshold, and detected route-table pages must have route candidates.

This loop does not train the LLM. It turns repeated document failures into parser-gap evidence, fixtures, and deterministic parser patches. When `autoAcceptFindings` is enabled, autonomous evidence acceptance is limited to route-parser and normalizer evidence from current campaign runs. Access notes, hazards, closures, and other safety-sensitive notes remain manual review surfaces.

## Autonomous Flight

The parser self-improvement loop can run without per-run operator clicks while preserving the review boundary for canonical data. Enable the `auto-patch` Compose profile, configure a patch provider, provide GitHub auth to the auto-patch environment when PRs or merges are enabled, then turn on:

- `autoPatch.enabled`
- `autoPatch.autoQueueEligible`
- `autoPatch.openPr`
- `autoPatch.autoMergeEnabled`
- `autoPatch.localMergeEnabled`
- `autoPatch.autoApproveLowRisk`

In this mode the auto-patch worker queues eligible parser gaps, generates fixtures, synthesizes a narrowly scoped parser patch, and runs verification. With `autoPatch.openPr=true`, it opens a PR and auto-merges only low-risk verified patches when all gates pass. With `autoPatch.openPr=false` and `autoPatch.localMergeEnabled=true`, verified low-risk patches are handed to the trusted local deployer, which fast-forwards the configured local base branch and rebuilds the allowlisted services. `autoPatch.maxRunsPerDay` and `autoPatch.allowedRiskLevel` remain the throttle and risk ceiling. Human intervention stays available through cancellation, rollback, and manual auto-merge approval actions.

Automation has a separate safety gate shared by the campaign scheduler, ingestion worker, and auto-patch worker:

- `automation.safeModeEnabled`: pauses background autonomous work before it claims new work.
- `automation.safeModeReason`: optional operator-visible reason for the pause.
- `automation.maxHostLoad1m`: pauses autonomous work when one-minute host load is at or above this value. Set to `0` to disable the load gate.
- `automation.minAvailableMemoryMb`: pauses autonomous work when available host memory is below this value. Set to `0` to disable the memory gate.

The default pressure limits are `automation.maxHostLoad1m=6` and `automation.minAvailableMemoryMb=1024`. Manual review, inspection, settings changes, and explicit operator actions remain available while safe mode or host pressure gates are active.

For end-to-end autonomous parser improvement, enable a convergence campaign with `autoRunEnabled=true` and `autoAcceptFindings=true`, keep the API, ingestion worker, auto-patch worker, and deployer running, and set the runtime quotas to the intended ceiling. The campaign scheduler keeps queuing and evaluating fresh ingestion iterations until acceptance passes or `maxIterations` is exhausted. The LLM runtime reviewer decides whether an iteration meets the configured acceptance criteria; the auto-patch worker remains bounded by the configured patch provider, risk level, and daily run quota.

After a low-risk patch merges remotely, or after a low-risk local merge is queued, run `ops/auto-patch/deployer.py --once` from a trusted host environment, or install the timer units in `ops/auto-patch/systemd`, to fast-forward the base branch and rebuild the allowlisted Compose services. The deployer rebuilds `worker auto_patch` by default; override the rollout target with `AUTO_PATCH_DEPLOY_SERVICES`.

```bash
sudo cp ops/auto-patch/systemd/climbing-auto-patch-deployer.* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now climbing-auto-patch-deployer.timer
```

The provided unit uses `.venv/bin/python`; adjust `ExecStart` if the host deployer uses a different Python environment.

Autonomous flight does not auto-promote candidates into canonical records and does not auto-promote access or hazard notes. Those remain explicit review decisions.

## Local Development

```bash
cp .env.example .env
npm install
npm run db:migrate
npm run dev:api
npm run dev:web
```

Or run everything through Compose:

```bash
docker compose up --build
```

Compose starts Postgres, API, web, worker, and the `console` proxy. The UI is available on `WEB_PORT` from `.env`, defaulting to <http://localhost:5174>. The API is still exposed directly on port 4100 for local tooling.

The autonomous worker containers have conservative Compose caps by default: `WORKER_CPUS=1.0`, `WORKER_MEM_LIMIT=1536m`, `WORKER_MEMSWAP_LIMIT=2048m`, `AUTO_PATCH_CPUS=1.0`, `AUTO_PATCH_MEM_LIMIT=1536m`, and `AUTO_PATCH_MEMSWAP_LIMIT=2048m`. Override those environment variables only when the host has enough spare capacity.

For private remote access through Tailscale:

```bash
docker compose --profile tailscale up -d tailscale
```

Set `TAILSCALE_AUTHKEY` for unattended login, or follow the login URL printed by the Tailscale container. `TAILSCALE_HOSTNAME` controls the machine name advertised to the tailnet.

## Operations

Use `docs/OPERATIONS.md` for deploy, health-check, safe-mode, parser-gap closure, backup/restore, and v1 release checklist procedures.

## Quality Bar

- Raw source files are immutable.
- Extractors write candidates and artifacts only.
- Review decisions promote data into canonical tables.
- Raw source values are preserved next to normalized values.
- Access, hazard, and safety-sensitive notes require explicit review.
- Personal-use source storage is private by default.
