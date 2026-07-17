# Climbing Guide Ingest

Standalone app for ingesting personal-use local climbing guides from PDFs and images, extracting parser claims for Codex verification, and promoting human-stamped Codex candidates into a normalized crag/topo database.

The importer treats parser output as claims, not truth. Parser confidence values are non-authoritative heuristic scores. Codex verifies parser claims against source evidence and creates candidate proposals; a human final stamp is the only path into canonical records.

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
- `tailscale`: Compose sidecar for private remote access to the console.

## Codex Strategy

Direct model-provider API calls are disabled in the app runtime. Codex is used through local import/export artifacts:

- candidate review context exports
- Codex-authored candidate decision imports
- human final-stamp approval/refusal of Codex candidate proposals
- acceptance-criteria proposal exports/imports
- parser patch context exports for local Codex patching

Legacy provider keys and `LLM_PROVIDER=openai` values are ignored by effective runtime settings. `AUTO_PATCH_PROVIDER=openai` is normalized to `codex_local`, which records a patch context instead of calling a provider endpoint.

To import non-secret values from an existing legacy `.env` into runtime settings:

```bash
npm run config:import-env
```

Provider secrets are intentionally not imported. The Settings tab exposes local automation, rendered-table extraction, auto-patch context generation, Tailscale status, and legacy spend accounting only.

## Web Workflows

The web UI is organized around:

- document upload and the ingestion queue
- campaign creation, start, pause, abort, and read-only progress
- Codex automation exports/imports
- final-stamp approval/refusal for Codex candidate proposals
- parser-claim inspection and runtime review inspection
- parser-gap and patch-context inspection

## Runtime Review Flow

The deterministic path runs first and writes pending parser claims. Local Codex runtime reviews can be imported into the same runtime review tables used by campaigns and parser-gap evidence. Runtime review provider calls remain disabled.

Findings are inspected from the Runtime Reviews tab. Accepting a finding can create a new pending parser claim from a suggested payload; rejecting a finding records the decision. Deterministic feedback items can be marked useful, ignored, or implemented.

Runtime review settings are DB-backed:

- `worker.llmReviewMode`: `disabled`, `selective`, or `all_pages`
- `worker.llmReviewMaxPagesPerRun`
- `worker.llmReviewIncludeImages`
- `worker.llmReviewMinCandidateConfidence`
- `worker.llmReviewMinFindingSeverity`

For a local Codex/manual review pass:

```bash
PYTHONPATH=workers/ingestion/src .venv/bin/python -m climbing_ingest_worker.codex_review disable-runtime-review
```

Then export page contexts, review them locally, and import the authored findings back into the same runtime review tables used by the campaign evaluator and review UI:

```bash
PYTHONPATH=workers/ingestion/src .venv/bin/python -m climbing_ingest_worker.codex_review export --campaign-id <campaign-id> --limit 5 --output /tmp/codex-review-contexts.json
PYTHONPATH=workers/ingestion/src .venv/bin/python -m climbing_ingest_worker.codex_review import --file /tmp/codex-review-results.json
```

Imported rows use provider `codex-local` and replace prior `codex-local` reviews for the same page by default.

## Codex Candidate Decisions

For a Codex-operated candidate loop, export pending parser-claim contexts, have Codex verify every promoted field against the source and author a `codex-candidate-decisions-v1` JSON decision file, then import it as proposals:

```bash
npm --workspace @climbing-guide/api run codex:candidates:export -- --output /tmp/codex-candidate-contexts.json
npm --workspace @climbing-guide/api run codex:candidates:import -- --file /tmp/codex-candidate-decisions.json
```

The import path records reviewer `Codex autonomous reviewer` by default and stages proposals for the Codex Automation tab. A human final stamp approves insertion or refuses it. Approval calls the candidate promotion code from the Codex proposal finalization path; direct parser-claim approval is disabled. Refusal can either abort the candidate or send it back to campaigning with an operator prompt for the next Codex pass.

Codex approvals are blocked or downgraded when the proposed candidate is safety-sensitive, lacks citation evidence, has source warnings, changes entity type, has insufficient Codex decision confidence, or is not low risk. Parser confidence is not used as proof of correctness. Access notes, hazard notes, and topo images are not auto-promoted.

Acceptance criteria can also be exported and imported as gated Codex proposals:

```bash
npm --workspace @climbing-guide/api run codex:criteria:export -- --output /tmp/codex-criteria-contexts.json
npm --workspace @climbing-guide/api run codex:criteria:import -- --file /tmp/codex-criteria-proposals.json
```

The criteria gate permits tightening or equivalent criteria only. Codex cannot disable all-page review, raise tolerated findings/failures, increase duplicate/suspect candidate tolerances, or disable route-table route requirements.

## Document Convergence Campaigns

Document convergence campaigns make parser improvement explicit. A campaign selects one or more source documents, queues fresh ingestion runs, evaluates the latest runs against structured acceptance criteria, and records blockers until the documents pass or the campaign reaches its iteration limit.

Campaigns can be run manually or left autonomous:

- `POST /api/documents/:id/reingest` queues a fresh run for an existing source document.
- `POST /api/training-campaigns` creates a campaign over selected document IDs.
- `POST /api/training-campaigns/:id/run-iteration` queues a fresh run for each campaign document.
- `POST /api/training-campaigns/:id/evaluate` scores the current iteration and refreshes parser-gap clusters when it fails.
- `POST /api/training-campaigns/:id/autonomy` toggles autonomous execution for a campaign with `autoRunEnabled`, `autoAcceptFindings`, and `pollIntervalSeconds`.
- `POST /api/training-campaigns/:id/start` starts or resumes autonomous campaign advancement.
- `POST /api/training-campaigns/:id/pause` pauses autonomous advancement without deleting progress.
- `POST /api/training-campaigns/:id/abort` cancels the campaign.
- `POST /api/training-campaigns/advance-autonomous` advances due autonomous campaigns once for operations and smoke tests.

The API process also advances due autonomous campaigns on a background interval. It is enabled by default, can be disabled with `TRAINING_CAMPAIGN_AUTONOMY_DISABLED=1`, and uses `TRAINING_CAMPAIGN_AUTONOMY_INTERVAL_SECONDS` for the process-level scheduler interval. Each campaign still controls its own `pollIntervalSeconds` and `maxIterations` quota.

Default acceptance fails closed: every page must have a successful imported/runtime review, every parser claim must have a Codex candidate decision that is trusted as `approved` or `edited`, high-severity findings must be zero, medium critical findings such as missing candidates or wrong grades must be zero, duplicate rate must stay below the threshold, and detected route-table pages must have route candidates. Parser confidence scores are not acceptance criteria.

When pages or parser claims still need Codex review, the current iteration is marked `awaiting_codex` and the autonomous scheduler keeps polling it instead of consuming another iteration. Codex edits, rejections, context requests, blocks, and refusals are recorded as useful deterministic parser feedback, refresh parser-gap clusters, and become immediately eligible for parser patching. When Codex reviews a claim but does not mark it trustworthy, the current iteration is marked `awaiting_parser_patch`; the campaign will not queue another ingestion run until auto-patch/deployer records a deployed parser patch with a new parser version.

This loop does not train the LLM. It turns repeated document failures into parser-gap evidence, fixtures, and deterministic parser patches. When `autoAcceptFindings` is enabled, autonomous evidence acceptance is limited to route-parser and normalizer evidence from current campaign runs. Access notes, hazards, closures, and other safety-sensitive notes remain manual review surfaces.

## Autonomous Flight

The parser self-improvement loop can run without per-run operator clicks while preserving the review boundary for canonical data. Enable the `auto-patch` Compose profile, configure `autoPatch.provider=codex_local`, provide GitHub auth to the auto-patch environment when PRs or merges are enabled, then turn on:

- `autoPatch.enabled`
- `autoPatch.autoQueueEligible`
- `autoPatch.openPr`
- `autoPatch.autoMergeEnabled`
- `autoPatch.localMergeEnabled`
- `autoPatch.autoApproveLowRisk`

In this mode the auto-patch worker queues eligible parser gaps, generates fixtures, invokes local `codex exec` when the current parser fails those fixtures, applies the returned parser diff in an isolated worktree, and verifies the result before it can merge or deploy. The worker/deployer verification, PR, merge, rollback, risk, and daily-run gates remain the boundary for applying patch code.

The Compose auto-patch service installs the Codex CLI and mounts `${CODEX_HOST_HOME:-/home/sidecar/.codex}/auth.json` plus `config.toml` into the container. Override `CODEX_HOST_HOME`, `AUTO_PATCH_CODEX_COMMAND`, or `AUTO_PATCH_CODEX_TIMEOUT_SECONDS` if your local Codex installation lives elsewhere.

Automation has a separate safety gate shared by the campaign scheduler, ingestion worker, and auto-patch worker:

- `automation.safeModeEnabled`: pauses background autonomous work before it claims new work.
- `automation.safeModeReason`: optional operator-visible reason for the pause.
- `automation.maxHostLoad1m`: pauses autonomous work when one-minute host load is at or above this value. Set to `0` to disable the load gate.
- `automation.minAvailableMemoryMb`: pauses autonomous work when available host memory is below this value. Set to `0` to disable the memory gate.

The default pressure limits are `automation.maxHostLoad1m=6` and `automation.minAvailableMemoryMb=1024`. Manual review, inspection, settings changes, and explicit operator actions remain available while safe mode or host pressure gates are active.

For end-to-end autonomous parser improvement, enable a convergence campaign with `autoRunEnabled=true` and `autoAcceptFindings=true`, keep the API, ingestion worker, auto-patch worker, and deployer running, mount Codex auth/config into the auto-patch container, and set the runtime quotas to the intended ceiling. The campaign scheduler keeps evaluating the active iteration until required Codex reviews are imported. If Codex does not trust the parser output, the scheduler waits for a deployed parser patch before queuing the next ingestion iteration; it will not rerun identical parser code just to consume an iteration. Imported Codex reviews, Codex candidate proposals, and deterministic metrics decide whether an iteration meets the configured acceptance criteria; the auto-patch worker remains bounded by the configured patch provider, risk level, and daily run quota.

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

Tailscale starts with the default Compose stack. It serves `http://console:8080`, where Caddy routes `/api/*` to the API container and all other paths to the current web UI build. Set `TAILSCALE_AUTHKEY` for unattended login, or open the login URL from the Settings tab. `TAILSCALE_HOSTNAME` controls the machine name advertised to the tailnet.

## Operations

Use `docs/OPERATIONS.md` for deploy, health-check, safe-mode, parser-gap closure, backup/restore, and v1 release checklist procedures.

## Quality Bar

- Raw source files are immutable.
- Extractors write candidates and artifacts only.
- Review decisions promote data into canonical tables.
- Raw source values are preserved next to normalized values.
- Access, hazard, and safety-sensitive notes require explicit review.
- Personal-use source storage is private by default.
