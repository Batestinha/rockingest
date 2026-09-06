# Rockingest architecture

## Authority and trust

Rockingest owns immutable source capture, extraction artifacts, candidates,
reviews, parser improvement, sealed proposal evidence, and submission receipts.
RockDB alone owns canonical Catalog entities and proposal disposition. Platform
alone owns users, sessions, applications, roles, and grants.

```text
human browser at https://rockingest.topomare.de
       | exact __Host-* cookies, Host, Origin, and CSRF
       v
gateway (loopback publication :3350)
       |
       v
Rockingest API ----- exact cookie -----> Platform V2 session/grants
       |
       +---------- exact cookie -------> RockDB search/tree + V1 proposal
       |
       +-- encrypted key/control ------> model-budget-proxy --> api.openai.com
       |
       `-- immutable workflow state ---> Rockingest PostgreSQL
```

The API never accepts a mutable display name or request-body identity as the
actor. It preserves the exact browser credential, obtains Platform's opaque
`topomareUserId`, and binds that UUID to the Final Stamp and
`submittedByUserId`. RockDB independently authorizes the same human request.
V1 defines no service delegation.

Parser and model output is evidence, never truth. Only a human Final Stamp can
seal a proposal. Access, closure, approach, parking, and hazard facts remain
explicit review items.

## Browser boundary V2 and proposal V1

The required Platform contract has:

- `schemaVersion: 2`;
- canonical origin `https://rockingest.topomare.de` only;
- stable application/wire identifiers `climbing-ingest`, `CLIMBING_INGEST`,
  and `climbing_ingest.submit`;
- configuration permission `climbing_ingest.configure` and an administrator
  role initially held only by the Platform owner;
- strict submission and configuration projections with `schemaVersion: 1`,
  `authorized: true`, `applicationKey: "climbing-ingest"`, the exact permission
  key, opaque UUID `topomareUserId`, and `accountStatus: "ACTIVE"`;
- explicit ownership for every Platform and RockDB route.

The public gateway exposes exactly these provider mappings:

| Method and external path | Owner | Internal path |
| --- | --- | --- |
| `GET /api/v1/auth/login` | Platform | `/v1/auth/login` |
| `GET /api/v1/auth/callback` | Platform | `/v1/auth/callback` |
| `GET /api/v1/auth/session` | Platform | `/v1/auth/session` |
| `POST /api/v1/auth/logout` | Platform | `/v1/auth/logout` |
| `GET /api/v1/integrations/climbing-ingest/submission-authorization` | Platform | same path without `/api` |
| `GET /api/v1/integrations/climbing-ingest/configuration-authorization` | Platform | same path without `/api` |
| `GET /api/v1/catalog/search` | RockDB | `/v1/catalog/search` |
| `GET /api/v1/catalog/tree` | RockDB | `/v1/catalog/tree` |
| `POST /api/v1/catalog/proposals` | RockDB | `/v1/catalog/proposals` |

Browser `Authorization` headers are removed and rejected. Mutations require the
canonical Host, exact Origin, one `__Host-topomare-session` cookie, and a
matching `__Host-topomare-csrf` cookie/`x-topomare-csrf` header. Provider
failure is an error; there is no local IAM, direct SQL, dual-write, or
publication fallback.

RockDB intake remains strict `CatalogProposalEnvelopeV1` through
`POST /v1/catalog/proposals`, with producer source `CLIMBING_INGEST`, exact
human `submittedByUserId`, idempotency key, and payload-hash receipt.
Rockingest's producer schema is a strict subset of the provider contract.

Deployment is blocked until an executable check passes against locked,
deployed Platform V2 and RockDB V1 commits. This repository does not mutate
either provider repository.

## Immutable data lifecycle

1. Upload or bounded website capture writes original bytes and snapshots once.
2. Renderers and deterministic parsers write versioned, cited extraction
   artifacts.
3. Deterministic and Codex-assisted results become candidates with provenance,
   confidence, warnings, and citations.
4. Human decisions are appended; source evidence is never rewritten.
5. A human Final Stamp freezes canonical proposal JSON and evidence hashes.
6. The database trigger requires the sealing reviewer and submitter to be the
   same opaque Platform user.
7. RockDB receives the strict V1 envelope; Rockingest appends its exact response
   and audit receipt.

Migration 024 exclusively locks and retires historical local Catalog-shaped
tables and canonical pointer columns, aborting if data remains. Migration 025
adds the production model-control, recovery, workload, and deployment receipts.
The append-only migration ledger is preserved. The historical PostGIS extension
remains bootstrap-owned only for migration-chain continuity; runtime roles do
not receive mutation authority over extension objects.

## Database privilege separation

All six passwords are pairwise distinct. None of the five application roles is
superuser, database creator, role creator, replication user, or RLS bypasser.
`PUBLIC` has no database or public-schema privilege.

| Role | Boundary |
| --- | --- |
| `climbing` | PostgreSQL/database bootstrap owner; held only by the database container and host deploy receipt insertion path |
| `climbing_migrator` | owns application relations, applies the append-only ledger, and reconciles exact ACLs |
| `climbing_runtime` | ordinary ingestion/review/automation workflow mutation; cannot alter credential versions, cost ledgers, sealed proposal receipts, migrations, or deployment receipts |
| `climbing_api` | ordinary API workflow plus credential rotation/audit and sealed proposal/receipt insertion; reads but cannot mutate cost ledgers or forge deployment receipts |
| `climbing_model_proxy` | only provider state, encrypted credential reads, fixed assignments, column-scoped budget reservations, and one-way model usage settlement; no ordinary workflow or deployment-receipt access |
| `climbing_backup` | read-only application snapshot plus tightly scoped recovery-set and restore/heavy-attempt receipt writes |

Initialization and every deployment reassert role attributes and passwords, so
an older Rockingest database can gain newly introduced API/proxy roles without
granting the runtime role their authority. Fresh production nevertheless uses
a new database volume.

## Model credential and budget control plane

The administration API exposes only configured state, fingerprint, validation
timestamps, fixed assignments, budget summary, recent metered usage, and
recovery readiness. The OpenAI key is write-only and responses are `no-store`.
Every administration request rechecks Platform's configuration grant; rotation
and revocation also require the exact browser CSRF proof.

A separate rotation route listens only on `127.0.0.1:4103` inside the API
container and accepts only Rockingest's internal mutation token; it is absent
from the main API listener and every gateway. The reviewed root launcher
resolves a root-only key file from the release environment and streams it on
stdin to the API container. This path records
`rockingest-production-commissioner-v1` rather than a human UUID and has no
review, Final Stamp, or submission authority.

The API encrypts each candidate key to a versioned X25519 envelope using the
host-owned public key. Only `model-budget-proxy` mounts the matching private
key and only that proxy joins restricted model egress. Rotation becomes active
only after proxy-side upstream validation; failure leaves the prior active
version unchanged. Audits store either the browser actor UUID or the fixed
machine principal, plus action, fingerprint, and timestamps, never plaintext.

Every Codex child starts with an empty temporary home and receives a proxy URL
and scoped client token, not an OpenAI credential. Codex CLI is pinned to
`0.152.1`. Runtime and candidate review are fixed to `gpt-5.6-luna` with an
8,000-token output cap; parser patch synthesis is fixed to `gpt-5.6-sol` with a
16,000-token cap. There is no model fallback.

An effective-dated, release-hashed price catalog contains official token rates,
a conservative EUR conversion, a 10% FX margin, long-context multipliers, and
cache accounting. Before an upstream call, the proxy transactionally locks
Europe/Lisbon day/month ledgers and reserves worst-case uncached input plus
maximum output. It rejects stale pricing or a reservation beyond €20/day or
€200/month. Terminal usage settles the reservation; missing/invalid terminal
usage charges the entire reservation. Workload/run IDs, model, upstream response
ID, token classes, price version, reserved/settled micro-euros, and a raw-usage
hash are retained. The independent Codex event-stream cross-check fails
readiness on disagreement.

## Runtime isolation and host pressure

[`ops/production/compose.yaml`](../ops/production/compose.yaml) is the only
production Compose input. It references seven immutable images: database, API,
web, gateway, ingestion, web capture, and automation. The API image also runs
one-shot migration/ACL reconciliation and the model proxy; the database image
also runs backup/rehearsal. Production permits no build, source bind mount,
Docker socket, mutable tag, host alias, or host application runtime.

`strongsidecar` is an approved production compute and durable-storage target.
The state host may send bounded jobs or use explicitly provisioned persistent
classes through pinned-host-key SSH identities and operation-specific forced
commands. The current compute launcher accepts only signed, digest-pinned
images and fixed resource/network/mount policy; its job input, ephemeral
credentials, and scratch live in tmpfs and are destroyed at exit. A persistent
class instead requires one dedicated encrypted path, fixed ownership and mode,
capacity monitoring, explicit retention and recovery semantics, and a separate
allowlisted operation. Plaintext provider credentials and undeclared storage
paths remain forbidden. Restore verification is the first enabled compute job
class; every additional compute or storage class must add positive and negative
boundary tests before it can absorb production load or data.

Networks are capability boundaries:

- internal `app`: API, web, gateway, and ingestion;
- internal `database`: database and only database clients;
- internal `model-client`: API/proxy and model clients;
- external `topomare-providers-v1`: API to Platform/RockDB only;
- edge: gateway loopback publication only;
- separately Platform-filtered capture, model, and GitHub egress
  networks, each joined only by its designated service class.

The parser has no live-source egress; capture has no provider access; workers
cannot bypass the model proxy; backup joins only the internal database network
and writes an encrypted local Restic volume. No RockDB or Platform database,
source tree, secret, or storage volume is mounted.

Ingestion, capture, every Codex controller, backup, and restore rehearsal share
one PostgreSQL advisory lease. A heavy job starts only with one-minute load
below 6 and at least 1.5 GiB `MemAvailable`. Pressure, OOM, lease contention,
and failure are recorded/retried without taking down the review UI. Per-service
CPU, memory, PID, capability, read-only-root, tmpfs, secret, and volume limits
are enforced and validated.

## Release, recovery, and observation

GitHub-hosted CI builds/scans all seven images, publishes immutable GHCR
digests, verifies SPDX/SLSA attestations and publication receipts, and signs
Inventory V2 plus a minimal bundle with GitHub OIDC. Inventory binds the source
commit/tree, image digests, Compose/catalog hashes, Codex version, and locked
provider commits.

A forced-command SSH launcher accepts only that bounded signed envelope, pulls
exact digests, and reads all application secrets from root-owned host paths.
First delivery stops after core startup at the owner commissioning gate. A
dedicated workflow redelivers the identical retained artifact after credential,
backup, and restore readiness. Automation starts only then, followed by a
ten-minute no-restart health gate and append-only digest-bound deployment
receipt.

Retained releases are not trusted merely because their directory already
exists. Each delivery re-verifies the signed bundle, then requires the retained
commit tree and its deterministically derived environment to have safe root
ownership, the exact expected shape, and byte-for-byte equality with those
verified inputs before either can be activated.

Subsequent deployments capture a recovery set before forward migrations and
run the previous API against the post-migration schema. Failure restores the
previous code/environment pointers but never reverses a migration. Recovery
sets combine a repeatable-read database dump with the exact referenced evidence
hash manifest; Restic encrypts and retains them for 30 days. Monthly rehearsals
restore into isolated HDD scratch and verify ACLs, ledger, immutable evidence,
sealed proposals, and receipts.

Gateway publication is loopback `3350`; liveness/readiness/Prometheus are
loopback `3351`. Readiness combines database, credential/proxy, monetary budget,
usage cross-check, backup/restore freshness, failure, and storage gates. Platform
owns external routing, scraping, and alert delivery.
