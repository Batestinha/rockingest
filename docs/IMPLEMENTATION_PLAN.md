# Implementation record

> Historical implementation plan. The current workspace is described in
> [Source extraction and fact review](SOURCE_EXTRACTION_UI.md); deployment
> instructions are in [Direct releases](DIRECT_RELEASES.md).

This records the repository implementation of the Rockingest workspace. It is
not evidence that Platform/RockDB contracts are deployed, production resources
are provisioned, or the two-phase cutover has been accepted.

## Workflow — implemented

- The responsive Ant Design/Lucide application has Dashboard, Sources, Review,
  and Operations areas plus a persistent shell, loading states, sign-in/session
  failure handling, and an application error boundary.
- File intake streams PDF, PNG, JPEG, WebP, TIFF, and BMP up to 250 MiB through
  one browser queue and one server upload lease. It hashes while streaming,
  verifies magic bytes, deduplicates by SHA-256, publishes on the same
  filesystem without overwrite, and cleans partial staging on every exit.
- URL intake defaults to a 1,440-minute interval, immediately queues its first
  check, and supports bounded sitemap discovery of at most 100 pages.
- File and web sources share five typed phases: capture, deterministic parse,
  Codex review, human Final Stamp, and RockDB submission. Active work polls at
  five seconds and idle work at thirty seconds.
- Review exposes immutable source/rendered evidence, citations, confidence,
  warnings, and explicit safety-sensitive facts. A human Final Stamp is
  mandatory before sealing and submission.
- Rockingest submits only strict V1 envelopes to
  `POST /v1/catalog/proposals`. It stores exact append-only RockDB receipts and
  never performs canonical Catalog SQL, dual writes, or fallback publication.
- Sources, source identity, extracted/rendered artifacts, captured assets, web
  snapshots, and snapshot pages have database-enforced immutability. Reingest
  and recapture append versions; there is no browser delete operation.

## Platform V3 browser boundary — implemented

- The public application contract is the strict `/api/workspace/v1` façade.
  Raw document, web-source, review, Catalog, internal mutation, and retired
  administration routes are denied at the gateway.
- Every request obtains a fresh Platform session and the applicable
  `climbing_ingest.review`, `operate`, `submit`, or `configure` projection.
  Schema/application/permission values are strict and every opaque Platform
  user UUID must match the session UUID.
- Browser mutations require canonical Host and Origin, exactly one preserved
  session credential, matching CSRF cookie/header, and no browser bearer
  authorization. Actor identity never comes from a request body or mutable
  name.
- Mutations append action/resource audit records attributed only to the
  Platform opaque UUID. Submit permission is checked separately from review.
- Stable identifiers `climbing-ingest`, `CLIMBING_INGEST`, and
  `climbing_ingest.submit` remain unchanged.

## Codex subscription runtime — implemented

- The signed automation image pins Codex CLI `0.153.4`.
- Exactly three controllers are enabled: runtime review on `gpt-5.6-luna`,
  candidate review on `gpt-5.6-luna`, and parser-patch synthesis on
  `gpt-5.6-sol`.
- The reviewed root-only auth consumer receives a systemd credential, rejects
  API-key/non-ChatGPT auth, preserves
  account identity, and installs one root-owned `0700/0400` cache atomically.
- Each controller validates and stages a private tmpfs copy, runs a distinct
  unprivileged child, bounds input/output/time/resources, reaps children, and
  synchronizes only a valid same-account refresh.
- Configure-authorized operators can explicitly replace the ChatGPT account
  through a bounded server-side device login without exposing auth cache bytes.
- Subscription egress is allowlisted to reviewed ChatGPT auth/product hosts.
  Direct `api.openai.com`, telemetry, updates, and arbitrary Internet access
  are denied.
- All three database queues are sequential and use bounded rate-limit backoff.
  Codex auth/rate-limit failure is visible and degrades only Codex work.
- Provider API keys, provider credential rotation, the model proxy, mutable assignments,
  price catalog, spending budget, reservation ledger, and token metering are
  retired from the current runtime.

## Operations and parser improvement — implemented

- Operations reports Codex readiness/backlog/current work/rate-limit/pressure,
  runtime findings, deterministic feedback, parser gaps, campaigns, patch
  runs, rollback/cancel actions, allowlisted settings, and opaque-UUID audit
  history according to the four Platform grants.
- Accepted evidence can form parser-gap clusters and bounded fixtures.
  Parser-patch work runs from release-contained code in an isolated worktree.
- Generated changes are mechanically limited to the deterministic parser,
  parser version, exact tests, and generated eval fixtures. Baseline/patched
  tests and evals are stored before a PR can be opened.
- Local merges and self-deployment are forbidden. Only eligible low-risk
  parser-only changes can request repository auto-merge after required checks;
  safety-sensitive and medium/high-risk work remains human controlled.
- Heavy ingestion, capture, Codex, parser automation, backup, and restore work
  shares pressure checks and a global PostgreSQL advisory lease. Compose also
  sets explicit CPU, memory, PID, capability, filesystem, tmpfs, secret, and
  network bounds.

## Production, delivery, and recovery — implemented

- The sole production Compose input uses seven digest-qualified images and no
  builds, mutable tags, source mounts, Docker socket, host aliases, or host
  application runtime.
- Five pairwise-distinct passwords provision the bootstrap owner and four
  long-lived roles: migrator, runtime, API, and backup. Positive and negative
  ACL reconciliation prevents current services from regaining historical
  provider-control authority.
- Evidence uses the dedicated bulk-storage path; restore scratch, database,
  automation, and the encrypted Restic repository use `/var/lib/topomare` state
  paths with exact ownership/modes/ACLs and capacity checks.
- Remote recovery uses the distinct `topomare-recovery-executor` UID/GID
  62013, a dedicated client-IP-bound sshd, a restricted account shell, and a
  forced operation allowlist. The append-only `topomare-recovery` UID/GID
  62007 has no Docker access. The signed digest image and registry input are
  bounded, credentials live only in `/run`, work runs in tmpfs without
  network, and remote configuration has no local fallback.
- Local Git, bounded builds and the loopback mutual-TLS registry produce locally
  signed Inventory V4. The restricted consumer verifies the exact archive,
  signer, source, image digests, provider commits, phase and ceiling. Historical
  Inventory V3 remains readable for retained rollback evidence. See
  [Direct releases](DIRECT_RELEASES.md) for the current deployment procedure.
- Container-only backup captures a database/evidence recovery epoch. Daily
  backup, 30-day retention, monthly isolated restore rehearsal, recovery
  receipts, metrics, and alerts are defined.

## Append-only two-phase rollout — implemented

1. `subscription_additive` is signed with ceiling
   `027_workspace_and_codex_subscription.sql`. It deploys the V3 workspace and
   subscription controllers while current roles are denied access to retained
   rollback-only API-control objects.
2. Operators complete one post-baseline file flow and one monitored-URL flow,
   each including candidate review, human Final Stamp, strict submission, and
   RockDB receipt.
3. The argument-free root acceptance launcher queries those flows and writes an
   immutable mode-`0400` receipt bound to the additive deployment.
4. `api_control_retirement` is signed with ceiling
   `029_immutable_source_artifacts.sql`. The deployer revalidates the receipt,
   applies migrations 028/029, removes only exact legacy secrets/container and
   empty owned networks, and enforces final evidence immutability.

The migration runner validates the complete ledger but applies only through the
signed ceiling. A failed deployment restores the previous release/environment,
never reverses an applied migration, and permits an additive rollback release
to restart against the later ledger.

## Verification status

Repository checks cover façade auth/UUID/CSRF failures, upload limits and magic
types, immutable evidence, Final Stamp and strict proposal sealing, Codex child
and environment isolation, queue behavior, retirement schema, production
validation positives/negatives, signed host delivery, browser boundary, backup,
restore, cleanup, and release inventory.

Database-role, Docker-network, browser-runtime, image, backup/restore, and full
end-to-end acceptance drills intentionally run only in isolated CI. The
remaining work is deployment coordination: owners must deploy the matching
Platform/RockDB commits, provision the fresh boundaries, exercise both real
acceptance flows, record the additive receipt, and explicitly authorize the
retirement phase. See [`OPERATIONS.md`](OPERATIONS.md).
