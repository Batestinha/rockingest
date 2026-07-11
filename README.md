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

## LLM Strategy

LLM providers are configurable. The API and worker should not call provider SDKs directly from domain logic. Provider adapters should implement a shared structured extraction contract and emit schema-validated candidates with source citations.

Current adapters:

- disabled/local-only mode
- OpenAI Responses API structured extraction when `LLM_PROVIDER=openai` and `OPENAI_API_KEY` are set

Planned adapters:

- Gemini structured output extraction
- Anthropic tool-schema extraction

Useful local settings:

```bash
LLM_PROVIDER=disabled
OPENAI_MODEL=gpt-5.6
OPENAI_API_KEY=
```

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

## Quality Bar

- Raw source files are immutable.
- Extractors write candidates and artifacts only.
- Review decisions promote data into canonical tables.
- Raw source values are preserved next to normalized values.
- Access, hazard, and safety-sensitive notes require explicit review.
- Personal-use source storage is private by default.
