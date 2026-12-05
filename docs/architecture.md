# Rockingest architecture

## Authority and trust

Rockingest owns immutable capture, extraction artifacts, candidates, fact reviews,
parser improvement, sealed approved-fact delivery and legacy proposal evidence,
and receipts. RockDB alone owns canonical Catalog entities and curation. Platform
alone owns users, sessions, application roles, and grants.

The [product promise](../README.md#product-promise) requires fully unattended
technical processing from source addition until the facts are ready for human
review and approval. Capture, preparation, extraction, automated checks, queue
progression, recovery, and technical remediation belong to the application.
Human factual corrections can trigger automatic reprocessing; monitored source
versions repeat the same workflow. Human Final Stamp remains the approval
boundary. The [acceptance contract](CAPTURE_AND_DOCUMENT_REVIEW.md#unattended-processing-contract)
records the required behavior and current implementation gaps separately.

```text
human browser at https://rockingest.topomare.de
       | exact __Host-* cookies, Host, Origin, CSRF; never bearer auth
       v
gateway --> static web + Platform auth/projections + /api/workspace/v1 only
       |                                      |
       v                                      +--> Platform V3 session/grants
Rockingest API -- sealed approved-fact intake ----> RockDB curation
       |       -- retained strict V1 proposal ---> RockDB
       |
       +--> immutable Rockingest PostgreSQL/evidence
       |
       `--> private provider broker + bounded task controllers
              | versioned exact-model assignments + ordered account preferences
              | native APIs or official subscription clients
              `--> parser candidate --> installed independent host verifier
```

No request-body display name, email, or UUID is accepted as actor identity.
Every browser operation derives the actor from Platform's opaque UUID. Parser
and Codex output is evidence, never truth. A human Final Stamp is mandatory
before sealing and submission.

## Browser boundary V3

The provider contract has canonical origin
`https://rockingest.topomare.de`, application key `climbing-ingest`, producer
source `CLIMBING_INGEST`, and four strict V1 projections:

| Permission | Projection path |
| --- | --- |
| `climbing_ingest.review` | `/api/v1/integrations/climbing-ingest/review-authorization` |
| `climbing_ingest.operate` | `/api/v1/integrations/climbing-ingest/operation-authorization` |
| `climbing_ingest.submit` | `/api/v1/integrations/climbing-ingest/submission-authorization` |
| `climbing_ingest.configure` | `/api/v1/integrations/climbing-ingest/configuration-authorization` |

Each projection is strict: schema version 1, `authorized: true`, exact
application and permission keys, opaque `topomareUserId`, and active account.
The session UUID and projection UUID must match for every request. Grant state
is not trusted from the UI or a prior request.

The gateway exposes Platform login, callback, session, logout, those four
projections, static application assets, and `/api/workspace/v1/*`. The façade
maps an exact method/path allowlist to internal handlers for dashboard status,
sources, evidence, candidates, review, Catalog search/submission, and operations.
It rejects browser-authored identity fields, obtains a fresh permission, and
appends the actor UUID/action/resource audit event after every successful
mutation. Raw `/api/documents`, `/api/web-sources`, `/api/review`,
`/api/v1/catalog`, `/api/admin`, and other internal routes are not public.

Browser mutations require the canonical Host and Origin, exactly one session
cookie, a matching CSRF cookie/header, and no `Authorization` header. The exact
browser credential is forwarded to Platform and RockDB. V1 has no service
delegation.

## Capture and immutable evidence

File upload is a streaming pipeline:

1. Multipart bytes are streamed into a same-filesystem private staging file.
2. The stream is bounded at 250 MiB and hashed with SHA-256.
3. Magic bytes must identify PDF, PNG, JPEG, WebP, TIFF, or BMP and must agree
   with the accepted media type.
4. Publication uses no-overwrite atomic filesystem semantics.
5. A partial unique index deduplicates file-upload identities by SHA-256. A
   global advisory lease permits only one browser upload at a time.
6. Every exit removes abandoned staging material.

Monitored URLs normalize HTTP(S) identities without discarding meaningful
query parameters. A new active source queues its first check immediately and
defaults to a 30-day interval and website scope, with optional section/page scope.
Capture retains manifest and archive hashes, page versions, assets, snapshots,
change records, and the exact settings snapshot used by each check.

Migration 029 installs database guards that reject source identity changes and
deletion of source documents, source pages, extraction artifacts, rendered
tables, web sources, snapshots, snapshot pages, page versions, and captured
assets. Operational status/timing fields may transition where explicitly
allowlisted; evidence payload and identity fields cannot. The one nullable
snapshot-to-document link may be filled once and then becomes immutable.

## Source workspace

The Sources UI uses three states for files and monitored URLs:

1. **Ready for review:** extracted facts need a human decision.
2. **Processing:** capture, extraction, verification or recovery is underway.
3. **Approved:** no new facts await review. URL monitoring continues and the row
   shows its next scheduled check.

Ready facts take precedence while other work continues. Source addition queues
capture and extraction; technical retry, recovery and advancement require no
reviewer action. Corrections queue reverification. Monitored versions preserve
only verified unchanged approvals; changed, uncertain, new and verified removed
facts require review. Partial capture never proves removal. Delivery status is
separate from source state. Retained phase/event projections support operations
and audit without becoming required reviewer steps.

## Fact approval, delivery and retained proposal V1

Deterministic extraction, runtime findings, repaired candidates, and agent
recommendations remain separate auditable evidence. Review shows rendered
pages, text, extraction artifacts, candidate payloads, warnings, confidence,
citations, and explicit access/hazard signals. Final Stamp records the
Platform-bound reviewer and freezes the reviewed outcome. New fact decisions
bind exact values, original citations and evidence hashes to the same opaque
Platform identity. Worker grants cannot create human decisions or sealed delivery.

For approved facts, Rockingest seals `rockingest.approved-facts.v1`, obtains a
payload-bound Platform authorization and automatically delivers it to
`POST /v1/catalog/approved-deliveries`. The dedicated transport credential has
no approval authority. RockDB verifies the authorization and retains the exact
immutable intake for curation. Delivery continues after browser logout; revoked
authorization fails closed. This intake never publishes canonical entities.

The retained proposal path constructs a strict `CatalogProposalEnvelopeV1`, preserving
stable source `CLIMBING_INGEST`, source/document/snapshot/page bindings,
canonical JSON, evidence JSON, hashes, idempotency key, and the same opaque
human UUID as `submittedByUserId`. Legacy V1 submission uses only
`POST /v1/catalog/proposals`. Rockingest appends RockDB's proposal ID, state,
payload digest, and replay result. A public replay is accepted only when it is
byte-for-byte equal to an already sealed and receipted local envelope.

There are no canonical Catalog tables, direct Catalog SQL, dual writes, or
publication fallback in Rockingest.

## Provider and subscription boundaries

Versioned processing settings select a default provider/model/reasoning
configuration and optional extraction, verification and recovery overrides.
Each assignment may prefer connected accounts in order; after those, or when
the preference is empty, any suitable verified account for that provider may
run it. Native
OpenAI, Anthropic, Google and HTTPS-compatible API adapters share bounded
vision/structured-output contracts with official subscription clients. New
assignments require a native canary; each attempt pins its connection, model,
input/output hashes and usage receipt. Compatibility defaults preserve existing
assignments until a qualified replacement is selected.

The engine and automation images share the Codex CLI pin in `ops/native-clients/pins.json`. Model catalogs describe available
choices; actual account execution remains a separate qualification. On
2026-10-01 the commissioned account passed a GPT-6 Luna vision/schema canary and
rejected GPT-6.1 Sol as unsupported. This is account evidence, not a universal
model restriction. Historical model receipts remain unchanged.

The root-only, argument-free `codex-auth-import` launcher receives its source
through systemd `LoadCredential`, then validates ownership/mode and ChatGPT mode,
and stable account identity. It atomically installs one root-owned directory
(`0700`) and file (`0400`). Each job validates the canonical file again, stages
one private copy into an empty tmpfs home, launches under a distinct
unprivileged UID/GID, and reaps every child process. A refreshed cache may
synchronize back only if it remains valid and belongs to the same account.
An administrator may explicitly replace the account from Settings.
That path runs a fresh device login in the same isolated child boundary and
publishes only the fixed verification URL, one-time code, state, and account
fingerprint to the browser and database.

The private Unix-socket broker commissions credentials into root-only files;
the gateway exposes no broker route. Native clients stage only their own account
credential in disposable scratch. Model tools cannot read the staged credential
tree or mutate original evidence. Provider egress permits public HTTPS with
private-address rejection and DNS guards. API keys, subscription caches and
database secrets never enter model context or receipts.

Settings expose account authentication, fingerprint suffixes, preference use,
bounded/stale catalog metadata, per-account configuration readiness, exact
model and reasoning pins, monitor defaults, observed attempts, and provider
reported token counts. There is no generic cross-provider price or quota model.
Provider limits are retained only when provider data supports them. Bounded
account retries handle rate limits and temporary failures without substituting
a different model. Browser cancellation and
disconnect are CSRF-protected POST commands because the public gateway does not
admit DELETE. An assigned account cannot be disconnected.
Auth failure never disables capture or human review.

Queues are database-backed and bounded. Ingestion, capture, agents, parser automation, backup,
and restore also honor host pressure and the global heavy-work advisory lease.

## Parser improvement

Accepted runtime findings and deterministic feedback form evidence clusters.
Only eligible clusters can queue a parser patch. The patch controller exports
bounded fixtures into an isolated image-contained worktree, runs baseline tests
and evaluation, asks the assigned agent for a minimal allowlisted change, verifies
changed paths and a parser-version bump, and reruns gates. The installed host
consumer independently verifies protected source fixtures, tests and exact
candidate Git identity before direct deployment. Component learning requires
positive and negative held-out evidence from a different source work. Ordinary
route regressions bind exact pages and supported facts without requiring a
separate bibliography approval. Missing human confirmation is never invented.
Safety-sensitive or medium/high-risk work cannot auto-merge. No running worker
edits its own image, deploys itself, or accesses the Docker socket.

## Database roles and retirement

Five pairwise-distinct passwords provision four long-lived login roles plus the
bootstrap owner:

| Role | Boundary |
| --- | --- |
| `climbing` | database/bootstrap owner only |
| `climbing_migrator` | append-only migrations and exact ACL reconciliation |
| `climbing_runtime` | ingestion, capture, queues, review workflow, and parser automation |
| `climbing_api` | browser/API workflow, sealing, receipts, and append-only workspace audit |
| `climbing_backup` | read-only application snapshot plus scoped recovery receipts |

None is superuser, database/role creator, replication user, or RLS bypasser;
`PUBLIC` has no application database/schema privilege. Workers cannot create
human fact decisions, change model assignments or create sealed delivery.
New provider receipts and budget enforcement use the additive 054 schema;
credentials remain external protected files. Historical proxy objects and
credential tables remain retired.

Migration 028 drops those API-control objects and the historical
`climbing_model_proxy` role in the retirement phase. Migration 029 adds final
immutability guards. Migrations are append-only.

## Production isolation

[`ops/production/compose.yaml`](../ops/production/compose.yaml) is the sole
production state-host Compose input. Native images contain their runtime code;
direct releases pin completed image identities and exact source commits.
Application containers have no builds, host source mounts, Docker socket or host
application jobs. Host orchestration alone can stage and activate releases.

Networks are capability boundaries:

- internal application and database networks;
- external coordinated Platform/RockDB provider network, API only;
- loopback edge publication, gateway only;
- restricted capture egress, web-capture only;
- restricted provider HTTPS egress for the broker and task controllers;
- retained subscription and automation egress for rollback compatibility;
- restricted GitHub egress retained for additive rollback only.

The database/evidence/automation/recovery volumes are exact named resources.
Evidence and Restic storage use dedicated provisioned paths, checked ownership
and modes, encryption at rest, capacity alerts, and explicit retention/recovery
policy.

The profile-selected recovery executor can run only operation-allowlisted jobs
through the dedicated `topomare-recovery-executor` UID/GID 62013,
pinned-host-key SSH identity, account shell, and forced command. It alone has
Docker control. The `topomare-recovery` UID/GID 62007 remains confined to the
append-only Restic endpoint and cannot reach the Docker socket. Images must be
signed and digest-pinned, resources and I/O bounded, and ephemeral input,
credentials, and scratch held in tmpfs. Remote-configured work fails closed
instead of falling back to the state host.

## Direct releases

A clean `main` commit is deployed with `ops/direct-release/deploy.py` on the
state host. The command builds only specified roles and records local image
tags by source commit. Completed builds, source snapshots, source bundles, and
migration checkpoints are retained. A failed activation restores the previous
configuration and running images. See [Direct releases](DIRECT_RELEASES.md).

The old signed inventory, seven-image build, and restricted GitHub delivery
path are retired. Append-only migrations remain explicit with `--migrate` and
a verified database dump before changes to the schema or access rules.

## Observation and recovery

Private readiness and Prometheus metrics are published on loopback `3351`.
Signals cover core readiness, Codex auth, last success, backlog age, current
workload, rate-limit delay, host-pressure pause, heavy attempts, automation,
backup/restore age and failures, and evidence capacity. They contain no request,
credential, mutable user name, pricing, or token detail.

Backups bind PostgreSQL state and immutable evidence into one recovery epoch in
an encrypted Restic repository. Restore rehearsal runs in an isolated bounded
container (or the allowlisted remote recovery operation), verifies hashes,
ledger/ACL state, sealed proposal receipts, and positive/negative evidence
references, and never mutates production.
