# Rockingest

Rockingest is Topomare's source-ingestion and proposal-production vertical. It
captures guidebooks and reviewed websites as immutable evidence, extracts
candidate climbing claims, supports human and model-assisted review, improves
deterministic parsers through an isolated auto-patch loop, and submits only
human-final-stamped sealed proposals to RockDB.

Rockingest does **not** own canonical Catalog entities. It does not publish a
Catalog entity, write a RockDB table, copy Platform IAM, or turn parser/model
output into truth.

## Ownership boundary

Rockingest owns uploaded guidebook originals, immutable rendered pages,
extraction artifacts, content-addressed website snapshots, candidates,
citations, reviews, campaigns, parser gaps, auto-patch records, proposal
snapshots, and RockDB receipts.

RockDB alone owns canonical Catalog state. The only write boundary is
`POST /v1/catalog/proposals` with a strict `CatalogProposalEnvelopeV1`. The
producer is deliberately narrower than RockDB's contract: Rockingest currently
emits one reviewed `PLACE` or `PROBLEM` change and source-document provenance.
The stable wire value remains `sourceSystem: "CLIMBING_INGEST"`.

Platform alone owns identity, browser sessions, application registration, and
grants. Rockingest consumes only these browser contracts:

- `GET /v1/auth/login`
- `GET /v1/auth/callback`
- `GET /v1/auth/session`
- `POST /v1/auth/logout`
- `GET /v1/integrations/climbing-ingest/submission-authorization`

The last path's `applicationKey: "climbing-ingest"` and
`permissionKey: "climbing_ingest.submit"` are stable Platform wire keys, not
repository ownership names. Platform and RockDB have separate configured
origins and route allowlists. The browser's host-bound session cookie, exact
Origin, and CSRF proof cross Rockingest to both providers so RockDB can bind its
authorization actor to `envelope.submittedByUserId`. There is no service
principal substitution, local IAM fallback, bearer-token input, or database
fallback.

## Trust workflow

1. An upload or bounded web crawl creates immutable source evidence.
2. Deterministic OCR/layout parsers produce cited candidate claims.
3. Runtime and candidate review compare claims with source text/images.
4. Training campaigns retain failures and parser-gap evidence.
5. Auto-patch operates on an isolated release snapshot and may propose parser
   and test changes; it never promotes Catalog data.
6. A human applies the Final Stamp through the Platform session boundary.
7. Rockingest seals canonical JSON plus evidence hashes locally.
8. The same human credential submits the exact envelope to RockDB, and
   Rockingest stores an append-only receipt.

Source deletion and website-change review do not bypass this sequence. Access,
hazard, closure, and other safety-sensitive facts remain explicit review items.

## Repository layout

- `apps/api` — source, candidate, review, campaign, and proposal API.
- `apps/web` — schema-aware Ant Design review/Final Stamp workbench.
- `packages/core` — Rockingest candidate and extraction schemas.
- `workers/ingestion` — OCR, layout, parser, review, campaign, and auto-patch
  code. The Python module `climbing_ingest_worker` remains a compatibility
  identifier; installed commands are branded `rockingest-*`.
- `workers/web_capture` — bounded SSR capture, change detection, immutable
  snapshot packaging, and scheduler.
- `db/migrations` — Rockingest evidence/workflow schema. Migration 024 refuses
  populated legacy Catalog tables and then retires them.
- `ops/production` — the only production Compose contract and fail-closed
  validator.
- `compose.development.yaml` — local-image/source-mount development stack; it
  is never a production input.
- `docs/provenance` — lineage and preserved dirty-worktree evidence.

## Production execution

Production is image-only. Every service and one-shot uses an exact
`registry/repository@sha256:<digest>` reference. App source, host Node/Python,
host application scripts, checkout mounts, Docker sockets, host networking,
and published app ports are forbidden. Secrets are individual read-only files;
mutable evidence and database state use exact external volumes.

Platform remains the sole public gateway. It reaches
`127.0.0.1:$ROCKINGEST_GATEWAY_LOOPBACK_PORT`; Rockingest API reaches
Platform and RockDB only as `platform-api:3200` and `rockdb-api:3200` over the
separate `topomare-providers-v1` network. No provider call loops through public
DNS or a host gateway.

Before release, create a private environment file from
`ops/production/.env.example`. Build from the exact current tracked-and-untracked
source-tree identity on a release workstation, publish each archive without
overwriting an existing tree tag, and copy the emitted digest references into
that environment:

```bash
npm run build:production-release -- --output /absolute/new-release-directory
npm run publish:production-release -- \
  --inventory /absolute/new-release-directory/inventory.json \
  --receipts /absolute/new-receipt-directory
```

Then run the validator in release CI or a reviewed operator image:

```bash
npm run audit:production
npm run production:validate -- release --env /protected/rockingest-release.env
npm run production:validate:test
```

The audit intentionally follows the two image-producing workspaces; the
development-only Expo/mobile matrix is tested separately and is not installed
in either production image. These commands are static release checks, not
production host runtime. A
production host may only invoke Docker with the validated Compose and immutable
image references:

```bash
docker compose --env-file /protected/rockingest-release.env \
  -f ops/production/compose.yaml --profile migration run --rm migration
docker compose --env-file /protected/rockingest-release.env \
  -f ops/production/compose.yaml --profile runtime-access run --rm runtime-access
docker compose --env-file /protected/rockingest-release.env \
  -f ops/production/compose.yaml up -d --no-build --pull never
```

The validator rejects development Compose, builds, source/bind mounts, host
aliases/namespaces, mutable images, inline database URLs, merged providers,
missing resource limits, and documentation placeholders. The evidence volume
must be pre-provisioned for UID/GID 10001. Optional model-assisted review and
auto-patch services are isolated behind profiles in the same sole production
Compose input; their credentials, volumes, image, and model-egress network are
not mounted into core services.

## Local development

Host Node/Python, local images, source mounts, and loopback ports are permitted
only in the explicitly named development workflow:

```bash
cp .env.example .env
npm install
docker compose -f compose.development.yaml up --build
```

Historical database/role names beginning `climbing_` and the
`CLIMBING_INGEST`/`climbing-ingest` wire identifiers remain for migration and
cross-repository compatibility. New package ownership and installed worker
commands use Rockingest names.

Targeted development checks include:

```bash
npm --workspace @topomare/rockingest-api run typecheck
npm --workspace @topomare/rockingest-web run typecheck
PYTHONPATH=workers/ingestion/src python -m unittest workers.ingestion.tests.test_parsers
```

Do not run these host commands as production application processes.

## Cutover safety

Migration `024_retire_local_catalog_ownership.sql` takes exact exclusive locks,
scans every legacy local canonical table, and aborts if any row exists. Cutover
owners must export, reconcile, and independently verify any such data in RockDB
before rerunning. It also refuses sealed snapshots whose submitter differs from
the Final Stamp reviewer. The migration does not use `CASCADE`; unexpected
dependencies stop the cutover. Historical migration 001 is retained only for
ledger continuity and is neutralized by 024 in the final schema. Its
bootstrap-owned PostGIS extension is retained for append-only migration-ledger
continuity; this is the final production boundary, not a prerequisite for a
replacement bootstrap. The non-superuser migrator is never elevated to remove it.

See [architecture](docs/architecture.md), [ownership and host inventory](docs/ownership-inventory.md),
and [lineage provenance](docs/provenance/LINEAGE.md) for the complete boundary.
