# Rockingest

Rockingest is Topomare's immutable source-ingestion and proposal-production
vertical. It captures uploaded guidebooks and monitored websites, extracts
cited candidate climbing facts, supports deterministic and Codex-assisted
review, improves parsers through a bounded pull-request workflow, and submits
only sealed, human-final-stamped proposals to RockDB.

RockDB alone owns canonical Catalog state. Rockingest never creates canonical
tables or writes Catalog SQL; its only publication boundary is strict V1
`POST /v1/catalog/proposals`. Platform alone owns users, sessions, roles, and
grants.

## Complete operator workflow

The responsive Ant Design workspace at `https://rockingest.topomare.de` has
four areas:

- **Dashboard** shows every source across capture, parse, Codex, human Final
  Stamp, and submission, with an explicit next action. Active work polls every
  five seconds and idle work every thirty seconds.
- **Sources** accepts PDF, PNG, JPEG, WebP, TIFF, and BMP uploads up to 10 GB
  through a sequential, resumable browser queue with pause and retry. It also creates daily monitored URLs
  with an immediate first check and sitemap discovery capped at 100 pages.
- **Review** opens a source journey: capture and extraction → Codex review →
  evidence checks → human Final Stamp → Catalog submission and receipt. Source,
  stage, and selected proposal stay in the URL for refresh and back/forward
  navigation. Evidence, reconciliation, and edition tools keep the source
  selected. Codex proposals are required before candidate Final Stamp.
  Photos support inspection of extracted features and reviewed target links;
  operators do not draw route lines on rock photos. Access-map interpretation
  is available when the source contains geographic evidence.
- **Operations** exposes Codex subscription readiness and backlog, runtime
  findings, deterministic feedback, parser gaps, training campaigns, patch
  runs, allowlisted safety settings, and opaque-UUID audit history.

Source originals, rendered evidence, web manifests, captured assets, snapshots,
and page versions are append-only. There is no browser delete operation.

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

[`ops/production/compose.yaml`](ops/production/compose.yaml) is the sole
state-host production Compose input. It uses seven digest-qualified images:
database, API, web, gateway, ingestion, web capture, and automation. Production
has no builds, source mounts, Docker socket, mutable tags, host application
runtime, or dependency aliases.

Inventory V3 signs a cutover phase and matching migration ceiling:

- `subscription_additive` applies through migration 027, deploys the V3 workspace
  and subscription controllers, and retains retired database objects only for
  rollback. Current API/runtime roles already lose access to those objects.
- `api_control_retirement` applies through migration 029 only after a root-owned
  acceptance receipt proves one complete file flow and one complete URL flow,
  each including candidate review, human Final Stamp, and RockDB receipt. It
  removes the historical role, tables, secrets, container, and exact empty
  legacy networks.

The migration runner validates the entire signed ledger but applies only the
release ceiling, so an older additive release can restart against a database
whose ledger already contains later migrations. Rollback never reverses an
applied migration.

GitHub delivery uses only the dedicated sshd on `127.0.0.1:2222` through the
Cloudflare Tunnel route at `deploy.topomare.de`. Cloudflare Access Service Auth,
the pinned host key, and the SSH forced command are all required. The workflow
pins and verifies cloudflared 2026.8.3 and records a real GitHub-to-target probe.

Recovery execution is selected by the signed host profile: local execution or
pinned-host-key SSH under the dedicated `topomare-recovery-executor` identity.
The append-only backup endpoint retains the separate `topomare-recovery`
identity and never receives Docker access. Both executor modes use signed
digest images, fixed allowlists and resource limits, tmpfs for
ephemeral input, credentials, and scratch, with no state-host fallback.

See [the operations runbook](docs/OPERATIONS.md),
[architecture](docs/architecture.md), and
[ownership inventory](docs/ownership-inventory.md) before provisioning or
delivery.

## Repository layout

- `apps/api` — capture, review, workspace façade, proposal, operations, and
  monitoring API.
- `apps/web` — Ant Design/Lucide Dashboard, Sources, Review, and Operations UI.
- `packages/core` — candidate and extraction schemas.
- `workers/ingestion` — parsing, review, campaigns, and queue controllers.
- `workers/web_capture` — bounded SSR capture and immutable snapshots.
- `workers/auto_patch` — isolated parser-improvement image.
- `db/migrations` — append-only Rockingest workflow schema.
- `ops/production` — sole production Compose, launchers, units, and validator.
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

Database, Docker, restore, browser-runtime, and image-boundary tests run only in
isolated CI infrastructure. Cleanup is confined to explicitly allowlisted
Rockingest release, cache, container, and image artifacts; retained data is
never deleted.
