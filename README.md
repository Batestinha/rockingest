# Rockingest

Rockingest is Topomare's immutable source-ingestion and proposal-production
vertical. It captures uploaded guidebooks and monitored websites, extracts
cited candidate climbing facts, supports deterministic and Codex-assisted
review, improves parsers through a bounded pull-request workflow, and submits
only sealed, human-final-stamped proposals to RockDB.

## Product promise

Add supported files or monitored URLs. Rockingest processes each accepted source
fully unattended until its extracted facts are ready for human review and
approval. Humans add sources, review and correct the extracted facts, and
approve or refuse them. Rockingest owns every technical step between those
actions: capture, preparation and OCR, parsing, extraction, automated review and
verification, scheduling, retries, recovery, and any required technical repair.
Users do not need to keep the browser open or manually start, advance, retry,
repair, or resume processing. Monitored URLs repeat that workflow for each new
source version. Review feedback that requires reprocessing also resumes it
automatically.

Technical failures remain the application's responsibility. They must stay
visible and retain durable work while automatic recovery or remediation
continues. Missing evidence or unfinished processing never counts as completed
review. Human Final Stamp remains required; the application never supplies human
approval. Existing evidence, safety, authorization, export, and RockDB submission
rules continue to apply.

This is the required product contract. Current implementation gaps and the
acceptance criteria are recorded in
[Capture and document review](docs/CAPTURE_AND_DOCUMENT_REVIEW.md#unattended-processing-contract).

RockDB alone owns canonical Catalog state. Rockingest never creates canonical
tables or writes Catalog SQL; its only publication boundary is strict V1
`POST /v1/catalog/proposals`. Platform alone owns users, sessions, roles, and
grants.

## Complete operator workflow

The responsive Ant Design workspace at `https://rockingest.topomare.de` follows
the source through preparation, extraction, review and its final result.

- **Source queue** stages PDF, DOCX, ZIP and supported image files, or monitored
  URLs, then starts ingestion. It shows current processing, review and completion
  states, search and filters, with reversible automation controls.
- **Source detail** keeps the selected source's pages, printed tables, extracted
  text, cited facts, processing cycles and snapshot history together. Its workflow
  shows durable preparation progress and the next action. Preparation does not
  count as completed extraction or human review.
- **Topo workspace** runs separate extraction and source census passes, exposes
  source-bound corrections and image checks, then accepts immutable approval
  only after every blocker clears. Approved versioned JSON and prior approved
  downloads remain available. Source and page selection survive refresh and
  browser back/forward navigation.
- **Catalog review** uses the page facts and their groups in source detail.
  Every page must be approved and parent dependencies resolved before submitting
  strict V1 proposals to RockDB. Failed attempts, retries and receipts remain
  visible. A topo export approval does not submit a Catalog proposal.
- **Settings** shows the commissioned Codex subscription's readiness and the
  explicit device-login controls. Platform grants control the displayed actions.

Source originals, rendered evidence, web manifests, captured assets, snapshots,
page versions and approvals are immutable. Ending or removing a source requires
confirmation; its recorded history and submitted receipts remain available.

## Trust flow

1. File upload or bounded web capture stores immutable source evidence.
2. Deterministic parsers create cited candidates, never truth.
3. One of three sequential Codex controllers may add candidate evidence.
4. A human applies the Final Stamp using an exact Platform browser session.
5. Rockingest seals canonical JSON, source bindings, and evidence hashes.
6. `submittedByUserId` is the same opaque Platform UUID as the Final Stamp.
7. RockDB accepts or rejects the strict V1 proposal; Rockingest appends the
   exact receipt.

There is no service delegation, browser bearer identity, direct Catalog SQL,
dual write, provider fallback, API-key control plane, price catalog, spending
budget, or usage-metering subsystem. Access, closure, approach, parking,
hazard, and other safety-sensitive facts always remain explicit review items.

## Browser boundary V3

The public gateway exposes only static application assets, Platform auth plus
the four strict `review`, `operate`, `submit`, and `configure` projections, and
the `/api/workspace/v1` façade. Raw internal, historical review, Catalog, and
model-administration routes return 404 at the gateway.

Every workspace request freshly verifies the exact Platform session and
permission projection. The UUIDs must match. Mutations require canonical Host
and Origin, the exact session cookie, a matching CSRF cookie/header, and no
browser `Authorization` header. Mutation bodies cannot supply identity fields;
audit attribution comes only from Platform.

## Codex subscription runtime

Codex CLI is release-pinned to `0.153.4`. The only enabled controllers are:

- runtime review: `gpt-5.6-luna`;
- candidate review: `gpt-5.6-luna`;
- parser patch: `gpt-5.6-sol`.

Each controller receives one private staged copy of a root-owned ChatGPT auth
cache, runs under a distinct unprivileged child identity, and synchronizes a
valid same-account refresh back atomically. It receives no OpenAI API key,
proxy token, price data, or user identity. Restricted egress permits the
reviewed ChatGPT authentication/product hosts and denies `api.openai.com`,
telemetry, updates, and arbitrary Internet access. A failed auth or rate-limit
check degrades only Codex work; deterministic ingestion and the browser review
workspace remain available.

All three queues are sequential. Heavy work shares a PostgreSQL advisory lease
and starts only below the configured one-minute load threshold with sufficient
`MemAvailable`. Compose also bounds CPU, memory, PIDs, capabilities, filesystems,
tmpfs, secrets, and networks.

## Production and rollout

[`ops/production/compose.yaml`](ops/production/compose.yaml) is the state-host
production Compose input. The direct release command stages a clean `main`
commit and builds only the image roles named for that change. It retains
completed images, source bundles, and migration checkpoints, so a failed
activation can resume without repeating completed builds. See
[Direct releases](docs/DIRECT_RELEASES.md) for the exact commands.

The database and evidence remain in persistent storage. A schema or database
access change uses `--migrate`, which saves a verified database dump before
running append-only migrations. A failed activation restores the prior Compose
environment and images; applied migrations are never reversed.

The former release authority, signed seven-image inventory, registry
publication, and restricted GitHub deploy path are retired. Recovery execution
remains a separate bounded operation selected by the host profile. The local
Restic repository and off-host recovery coverage protect persistent data.

See [the operations runbook](docs/OPERATIONS.md),
[architecture](docs/architecture.md), and
[ownership inventory](docs/ownership-inventory.md) for runtime details.

## Repository layout

- `apps/api` — capture, review, workspace façade, proposal, operations, and
  monitoring API.
- `apps/web` — Ant Design/Lucide Dashboard, Sources, Review, and Operations UI.
- `packages/core` — candidate and extraction schemas.
- `workers/ingestion` — parsing, review, campaigns, and queue controllers.
- `workers/web_capture` — bounded SSR capture and immutable snapshots.
- `workers/auto_patch` — isolated parser-improvement image.
- `db/migrations` — append-only Rockingest workflow schema.
- `ops/production` — production Compose, launchers, and units.
- `ops/direct-release` — resumable targeted build and deployment.
- `ops/integration` — Platform-owned route, egress, and alert declarations.

## Development and checks

Copy [`.env.example`](.env.example), provide five pairwise-distinct URL-safe
database passwords, point the development controllers at a disposable ChatGPT
auth directory, and use only the development Compose file:

```bash
cp .env.example .env
npm install
docker compose -f compose.development.yaml up --build
```

Useful host-safe checks are:

```bash
npm --workspace @topomare/rockingest-api run typecheck
npm --workspace @topomare/rockingest-web run typecheck
node --test scripts/tests/*.test.mjs
python3 -m py_compile workers/ingestion/src/climbing_ingest_worker/*.py
```

Database, Docker, restore, browser-runtime, and image-boundary tests require
appropriate isolated infrastructure. Direct release snapshots and completed
images are retained for reuse; production evidence is never cleanup material.
