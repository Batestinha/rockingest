# Rockingest repository instructions

## RockSuite and climb delivery

RockSuite is the official collective name for Rockingest, Rockexplorer, RockDev
and RockDB. There is no RockSuite repository. The shared climbing model is the
suite's language. Follow the accepted direction in
`docs/rocksuite-climb-delivery.md`: Rockingest owns raw-fact interpretation and
climb assembly; one climb is the import unit. Named genuinely incomplete climbs
are allowed with explicit omissions. Pending or failed ingestion is not genuine
absence. The document distinguishes this required migration from deployed legacy
fact delivery; do not report the ownership transfer as implemented before cutover.

## Boundaries

- Rockingest owns immutable capture, extraction, candidates, fact reviews,
  parser improvement, exact approved-fact delivery, sealed proposals and receipts.
- Rockexplorer owns canonical climbing records and the semantic definitions
  used by this producer. Generate structured claims against its pinned schemas;
  retain source evidence and uncertainty rather than overwriting human corrections.
  Existing RockDB delivery endpoints remain compatible during the checked core
  migration. Never add canonical tables, direct
  Catalog SQL, dual writes, or publication fallback. Preserve strict V1
  `POST /v1/catalog/proposals`. The separately versioned approved-fact intake
  at `POST /v1/catalog/approved-deliveries` remains compatible with sealed V1
  deliveries. V2 approved facts use `POST /v2/catalog/approved-deliveries`.
  Rockingest is the single source-review and approval surface. RockDB validates,
  stores and exposes approved source-scoped facts without another source-curation
  gate; canonical identity matching must not block their availability.
- Platform alone owns IAM/session/grants. Keep the thin, strict session and
  submission-authorization projections; never copy IAM or accept user identity
  from mutable names/request bodies.
- Preserve the exact human browser credential and bind
  `submittedByUserId` to Platform's opaque UUID. Do not invent service
  delegation for proposal V1.
- Provider connections use native APIs or official subscription clients through
  the reviewed private agent broker. Commissioning has no human review, IAM or
  publication authority. Never expose private broker routes at the gateway.
- Parser/LLM output is candidate evidence, never truth. An authenticated human
  approves exact values and evidence. Automatic post-approval delivery must bind
  that actual opaque Platform UUID, immutable payload hash and authorization;
  a service cannot manufacture an approval. Safety-sensitive facts stay explicit.
- Source originals, rendered evidence, and web snapshots are immutable.

## Product promise

- Follow the unattended-processing contract in `README.md` and
  `docs/CAPTURE_AND_DOCUMENT_REVIEW.md`. After source addition, humans review,
  correct, approve, or refuse extracted facts; the application owns technical
  processing and recovery until those facts are ready for approval.
- Required manual start, advance, retry, repair, or resume actions are product
  gaps, not acceptable prerequisites for source reviewers. Automation must also
  resume technical work caused by review feedback and process new monitored
  source versions without another processing action.
- Preserve bounded execution, durable work, source evidence, authorization, and
  actual human fact approval. Report implementation gaps honestly; never mark missing
  evidence, failed jobs, or incomplete review as success to satisfy the promise.

## Runtime

- `ops/production/compose.yaml` is the state-host application Compose input.
  The direct release command builds only explicitly selected image roles and
  records the local image tag for each exact Git commit. Keep persistent
  volumes, secrets, and the Docker socket out of application containers.
- Recovery execution is selected only by `topomare.host-profile.v1`: `local`
  or `pinned-ssh` through the `topomare.recovery-executor.v1` forced-command
  boundary. A recovery node may retain only explicitly provisioned Rockingest storage classes, such as
  encrypted Restic repositories, backups, evidence, database replicas, or
  automation work. Every persistent class needs a fixed dedicated path,
  ownership and mode checks, encryption at rest, capacity monitoring, an
  explicit retention/recovery policy, and positive and negative validator
  tests. Undeclared paths and plaintext provider credentials remain forbidden.
  Compute jobs still require bounded input/output, explicit CPU/memory/time
  limits, and tmpfs for ephemeral input, credentials, and scratch.
- Remote recovery orchestration must use a dedicated pinned-host-key SSH
  identity and fixed forced command with reviewed operation-specific compute
  and storage allowlists in `topomare-rockingest-recovery-executor`. Never
  request interactive SSH, sudo, or browser authentication. A workload
  configured for remote execution or storage must fail closed rather than
  silently fall back to the state host. Registry or repository authentication
  may be received only on stdin into `/run` and must be destroyed on every
  exit.
- `compose.development.yaml` is development-only and may build/mount source.
- Release from an exact, clean `main` commit with
  `ops/direct-release/deploy.py`. Specify only the roles changed by the work.
  A completed image remains available by its commit tag after a later check or
  activation fails; the next invocation must reuse it. Existing compatible
  images may be passed with `--reuse ROLE=IMAGE`. Never rerun a completed build
  merely because a later stage failed. Run the migration step only when the
  schema or access rules changed. See `docs/DIRECT_RELEASES.md`.
- The former local release authority and seven-image verification pipeline are
  retired. Do not invoke, repair, or recreate them. Keep old image bytes and
  Git history available for rollback until they are no longer needed.
- Do not run application or candidate code as host Node/Python jobs. The
  direct release command orchestrates Git and Docker on the host. It executes
  application code in containers and serializes deployments with a host lock.
- Provider credentials supplied for unattended work must be named by a
  root-owned mode `0400` file path under Rockingest's secret directory. Agents
  may invoke the reviewed consumer but must never print, copy into argv or an
  environment variable, or persist plaintext beyond that source file.
- Provider and model choices belong to versioned processing settings. Preserve
  existing assignments until explicitly changed, test new assignments with a
  native vision/structured-output canary, and pin each attempt and fallback.
  Official subscription caches refresh only for the same commissioned account.
  Never display credential/cache bytes, ask for credentials in chat, or mutate
  IAM/session data to commission a connection.
- The host parser-promotion consumer may independently verify narrow parser
  bundles and orchestrate Git/Docker releases. Candidate code and evaluation
  execute in isolated containers. Promotion requires fresh backup and restore
  receipts; it has no IAM, fact-approval or Catalog-publication authority.

## Change hygiene

- Do not alter, clean, or delete retained pre-migration provenance checkouts,
  source releases, or archived experimental storage.
- Keep stable wire identifiers (`CLIMBING_INGEST`, `climbing-ingest`,
  `climbing_ingest.submit`) unless owners version the contracts together.
- Use append-only migrations. Never rewrite an applied migration.
- Prefer targeted type/static/unit checks; run Docker/database/integration tests
  only when explicitly authorized and required infrastructure is isolated.
- Frontend remains Ant Design with Lucide icons; do not create substitute
  component/icon systems.

## Brand wording

User-facing Portuguese uses “Topo & Maré” without an article: “de Topo & Maré”,
“em Topo & Maré”, and “para Topo & Maré”. Use “Hub” as the Hub header subtitle.
Presentation names do not change stable application identifiers.
