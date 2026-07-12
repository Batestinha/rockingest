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

Provider adapters implement a shared structured extraction contract and emit schema-validated candidates with source citations.

Current adapters:

- disabled/local-only mode
- OpenAI Responses API structured extraction when `llm.provider=openai` and `llm.openai.apiKey` are configured in `runtime_settings`

Planned adapters:

- Gemini structured output extraction
- Anthropic tool-schema extraction

To import values from an existing legacy `.env` into runtime settings:

```bash
npm run config:import-env
```

After import, edit runtime settings from the Settings tab or directly in `runtime_settings`. When an API key is configured and an old provider or assist-mode value is missing or `disabled`, the effective provider defaults to that key provider and the worker defaults to selective LLM assistance.

The review UI can ask the configured extractor for candidate repair suggestions. Stored page extraction is also available through `POST /api/source-pages/:id/extract`; by default this previews results and only writes candidates when `writeCandidates` is true.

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

For private remote access through Tailscale:

```bash
docker compose --profile tailscale up -d tailscale
```

Set `TAILSCALE_AUTHKEY` for unattended login, or follow the login URL printed by the Tailscale container. `TAILSCALE_HOSTNAME` controls the machine name advertised to the tailnet.

## Quality Bar

- Raw source files are immutable.
- Extractors write candidates and artifacts only.
- Review decisions promote data into canonical tables.
- Raw source values are preserved next to normalized values.
- Access, hazard, and safety-sensitive notes require explicit review.
- Personal-use source storage is private by default.
