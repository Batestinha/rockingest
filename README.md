# Rockingest

Rockingest is Topomare's immutable source-ingestion and proposal-production
vertical. It captures guidebooks and reviewed websites, extracts cited
candidate climbing facts, supports human and model-assisted review, improves
deterministic parsers through an isolated PR workflow, and submits only sealed,
human-final-stamped proposals to RockDB.

Rockingest never owns canonical Catalog data. RockDB alone owns canonical
Catalog state, and the only publication boundary is a strict
`POST /v1/catalog/proposals` V1 request. Platform alone owns identities,
sessions, applications, roles, and grants.

## Deployment status

The fresh-production implementation is present, but deployment remains
intentionally blocked until Platform publishes and deploys the coordinated
browser-boundary V2 contract. That contract must use
`https://rockingest.topomare.de`, preserve `climbing-ingest`,
`CLIMBING_INGEST`, and `climbing_ingest.submit`, and add:

- `climbing_ingest.configure`;
- a Rockingest administrator role granted initially only to the Platform owner;
- `GET /v1/integrations/climbing-ingest/configuration-authorization` with the
  same strict opaque-user projection as submission authorization; and
- provider ownership on the complete Platform/RockDB browser route map.

The executable provider verifier fails closed until the pinned Platform commit
contains that contract. No external Platform or RockDB checkout was changed by
this repository work.

## Trust flow

1. Upload or bounded capture stores immutable source bytes and rendered evidence.
2. Deterministic parsers create cited candidates, never truth.
3. Codex reviews run through the metered model proxy and remain proposal evidence.
4. A human reviewer applies the Final Stamp through an exact Platform session.
5. Rockingest seals canonical JSON and evidence hashes.
6. The same opaque Platform user UUID is bound to `submittedByUserId`.
7. RockDB accepts or rejects the strict V1 proposal and Rockingest stores its receipt.

There is no service delegation, browser bearer identity, direct Catalog SQL,
dual write, or provider-failure fallback. Access, hazard, closure, and other
safety-sensitive facts always remain explicit human review items.

## Production shape

[`ops/production/compose.yaml`](ops/production/compose.yaml) is the only
production Compose input. It uses seven digest-qualified images: database, API,
web, gateway, ingestion, web capture, and automation. The API image is also used
for migration, ACL reconciliation, and the model proxy.

Production has no builds, source mounts, Docker socket, mutable image tags,
host application runtime, or provider host aliases. The gateway is loopback
port `3350`; private readiness and Prometheus metrics are loopback port `3351`.
Platform owns the external route.

All Codex traffic goes through `model-budget-proxy`. Only that service holds the
X25519 private key and joins model egress. Runtime and candidate review use
`gpt-5.6-luna` with 8,000 output tokens; patch synthesis uses
`gpt-5.6-sol` with 16,000. A signed, effective-dated price catalog and locked
Europe/Lisbon ledgers enforce €20/day and €200/month ceilings using conservative
worst-case reservations. Missing terminal usage consumes the full reservation.

Heavy ingestion, capture, Codex, backup, and restore work share one PostgreSQL
advisory lease. Work starts only below load 6 with at least 1.5 GiB
`MemAvailable`. Compose also fixes each service's CPU, memory, PID, capability,
filesystem, volume, secret, and network boundary. Each signed release receives
its own commit-labelled automation Git metadata volume.

## Browser and administration boundary

The public gateway exposes only explicit auth, grant, Catalog, Final Stamp, and
model-administration paths. Requests preserve the exact human browser cookie;
mutations require the canonical Host, exact Origin, matching CSRF cookie/header,
no browser `Authorization` header, and a freshly checked Platform grant.

The administrator can rotate or revoke the OpenAI key and inspect assignments,
budgets, usage, and recovery readiness. The key is write-only. The API encrypts
it to a versioned X25519 envelope, and only a validated replacement may become
active. Browser audit rows contain the opaque actor UUID; the root-only
commissioning path records its fixed machine principal. Neither stores
plaintext.

## Release and recovery

GitHub-hosted workflows test the repository, build and scan all seven images,
publish immutable GHCR digests, verify real SPDX/SLSA OCI attestations, and sign
Inventory V2 plus a minimal deployment bundle with GitHub OIDC. Delivery uses a
forced-command SSH key; the host accepts no arbitrary command and supplies all
application secrets locally.

The first delivery stops at a commissioning gate. A reviewed root-only launcher
streams the model key from its protected file into the internal API, then the
operator initializes the Rockingest-scoped Restic repository, takes the first
database/evidence recovery set, and completes an isolated restore rehearsal.
The dedicated **Complete production commissioning** workflow then
downloads the original run's retained artifact and re-delivers those identical
signed bytes; it does not rebuild. That second pass starts automation and runs
the ten-minute health gate. Later successful `main` releases deploy
automatically, after a recovery set and previous-image compatibility check.

Resource-heavy production work may execute on `strongsidecar` through a pinned
SSH forced command and a signed, operation-allowlisted container launcher. It is
also an approved durable-storage node for explicitly provisioned Rockingest
classes. The current restore-rehearsal compute class remains stateless: job
input and scratch stay in tmpfs and outputs return to the state host. Persistent
classes use dedicated encrypted paths, fixed forced-command operations,
capacity and retention checks, and fail closed instead of falling back to
undeclared state-host storage. Plaintext provider credentials are never stored
with those payloads.

See [the operations runbook](docs/OPERATIONS.md),
[architecture](docs/architecture.md), and
[ownership inventory](docs/ownership-inventory.md) before provisioning or
delivery.

## Repository layout

- `apps/api` — ingestion, review, proposal, administration, metering, and monitoring API.
- `apps/web` — Ant Design/Lucide review, Final Stamp, and administration UI.
- `packages/core` — candidate and extraction schemas.
- `workers/ingestion` — parsing, review, campaigns, and auto-patch controller.
- `workers/web_capture` — bounded SSR capture and immutable snapshots.
- `workers/auto_patch` — isolated automation image.
- `db/migrations` — append-only Rockingest workflow schema.
- `ops/production` — sole production Compose, host launchers, systemd units, and validator.
- `ops/integration` — changes Platform owners must review and install.
- `compose.development.yaml` — development only.

## Development and checks

Copy [`.env.example`](.env.example), provide six distinct URL-safe database
passwords, and use only the development Compose locally:

```bash
cp .env.example .env
npm install
docker compose -f compose.development.yaml up --build
```

Useful targeted checks are:

```bash
npm --workspace @topomare/rockingest-api run typecheck
npm --workspace @topomare/rockingest-web run typecheck
node --test scripts/tests/*.test.mjs
PYTHONPATH=workers/ingestion/src python -m unittest discover -s workers/ingestion/tests
```

Database, Docker, restore, and image-boundary tests are intentionally isolated
CI jobs. Do not run development commands as production host services, and never
alter or clean any `/home/sidecar/climbing-guide-ingest*` path.
