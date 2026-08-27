# Rockingest architecture

## Authority

Rockingest owns immutable source capture, extraction, candidates, local review,
parser improvement, and sealed proposal evidence. RockDB owns canonical
Catalog entities and proposal disposition/publication. Platform owns IAM,
sessions, grants, and OIDC. These are hard runtime boundaries.

```text
browser
  | host-bound cookies + exact Origin/CSRF
  v
Rockingest review API
  |-- Platform allowlist: login/callback/session/logout/submission grant
  `-- RockDB allowlist: Catalog search/tree + POST /v1/catalog/proposals
                                    |
                                    `-- canonical Catalog database
```

The RockDB request carries the original human session evidence. Platform's
submission projection supplies the opaque human `topomareUserId`; Rockingest
sets that exact UUID as `submittedByUserId`; RockDB independently authorizes
the request and rejects an actor/envelope mismatch. V1 has no human delegation
to a Rockingest service principal.

## Versioned contracts

Platform projection (originally reviewed at Platform commit `7faa293`; current
compatibility is enforced by the executable provider-contract check):

- path: `/v1/integrations/climbing-ingest/submission-authorization`
- `schemaVersion: 1`, `authorized: true`
- `applicationKey: "climbing-ingest"`
- `permissionKey: "climbing_ingest.submit"`
- opaque UUID `topomareUserId`, `accountStatus: "ACTIVE"`

RockDB intake (originally reviewed at RockDB commit
`373d06bc8606bf78a14d73565f13ba1c7a91fd57`; current compatibility is enforced
by the executable provider-contract check):

- `POST /v1/catalog/proposals`
- strict `CatalogProposalEnvelopeV1`
- producer source `CLIMBING_INGEST`
- exact human `submittedByUserId`
- idempotency and payload SHA receipt

Rockingest's Zod producer schema is a strict subset of that RockDB contract and
copies its relevant bounds. Adding an output shape requires a coordinated
RockDB contract update and compatibility fixture before deployment.

## Data lifecycle

Immutable source bytes and snapshots are never edited in place. Parsed facts
remain candidates. Model review supplies critique and proposed decisions, not
authority. Only an authenticated human Final Stamp can seal a submission.
Proposal snapshots and receipts are append-only runtime tables with reduced
privileges.

Historical migration 001 created local Catalog-shaped tables. Migration 024
first holds every affected relation with an exact exclusive lock, checks all
legacy tables for rows, aborts if any data exists, then drops them without
`CASCADE` and removes obsolete canonical pointer columns. It also installs the
database-level same-human Final Stamp/submitter guard. This keeps
migration-ledger continuity while making application state Rockingest-only.
The historical-chain PostGIS extension remains bootstrap-owned for append-only
migration-ledger continuity. This is the final production boundary and does not
require a replacement bootstrap; the application runtime receives
no mutation authority over its objects.

## Runtime separation

Production has distinct app, database, provider, edge-publication, capture-egress, and
model-egress networks. Platform Caddy reaches only `rockingest-gateway` on the
exact loopback publication boundary. Only Rockingest API joins the
separate `topomare-providers-v1` network, where it calls the exact internal
origins `http://platform-api:3200` and `http://rockdb-api:3200`. The parser
worker cannot reach capture egress; the capture worker cannot reach providers.
No RockDB database or storage volume is mounted. Production images and resource
names are exact release inputs.

Development is explicitly separate in `compose.development.yaml`; its builds,
host ports, and source/evidence mounts are rejected by the production validator.
