# Implementation record

This records the repository state for the fresh-production design. It is not a
claim that the external Platform contract has been deployed or that production
has been commissioned.

## Application and ownership boundary — implemented

- Immutable document and web capture, rendered evidence, page artifacts,
  deterministic candidates, citations, and append-only human review are
  retained as Rockingest state.
- Parser/model output remains evidence. Safety-sensitive access, closure,
  parking, approach, and hazard fields require explicit human review.
- Human Final Stamp seals canonical JSON/evidence hashes and is tied at the
  database boundary to the same opaque Platform UUID used for submission.
- RockDB remains the sole Catalog owner. The only publication operation is the
  strict V1 `POST /v1/catalog/proposals`; receipts/conflicts are append-only and
  provider failure has no fallback.
- Historical local Catalog-shaped tables and pointers are retired by append-only
  migration 024. No replacement canonical schema exists in Rockingest.

## Browser V2 and administration — implemented locally, externally blocked

- The browser producer implements canonical-origin V2 with explicit Platform
  and RockDB route ownership, exact cookie preservation, browser bearer
  rejection, strict Host/Origin/CSRF checks, and strict submission/configuration
  authorization projections.
- Stable `climbing-ingest`, `CLIMBING_INGEST`, and
  `climbing_ingest.submit` identifiers are preserved;
  `climbing_ingest.configure` is required for browser administration.
- A narrow administration API/UI reports credential state/fingerprint,
  assignments, budget/usage, and recovery readiness; it rotates/revokes a
  write-only OpenAI key only after a fresh Platform grant check. A separate
  gateway-inaccessible rotation path accepts only the existing internal token
  and records the fixed machine commissioner.
- Generic runtime mutation paths are absent from the public gateway and require
  an internal mutation token when used internally.
- Production remains blocked until Platform publishes/deploys the matching V2
  contract and owner-only administrator grant. The executable provider verifier
  is the release gate.

## Model control plane — implemented

- Migration 025 adds versioned X25519 credential envelopes, append-only audits,
  fixed workload/model assignments, Europe/Lisbon daily/monthly ledgers,
  reservations/settlement, independent Codex usage cross-checks, heavy-work
  attempts, backup/restore receipts, and deployment receipts.
- Only `model-budget-proxy` has the X25519 private key and model egress. API has
  the public key; Codex clients receive only a proxy URL/token and empty
  temporary home.
- Key rotation validates upstream before activation; invalid rotation cannot
  replace a working key. Revocation pauses new model work.
- Codex CLI is fixed at 0.152.1. Runtime/candidate review uses `gpt-5.6-luna`
  with 8,000 maximum output tokens; patch synthesis uses `gpt-5.6-sol` with
  16,000. No fallback exists.
- A release-hashed/effective-dated price catalog, conservative FX plus 10%
  margin, worst-case locked reservations, and fail-closed missing usage enforce
  €20/day and €200/month ceilings.

## Automation and host-pressure safety — implemented

- Deterministic parser gaps, fixtures, tests, eval reports, isolated Git
  worktrees, strict generated-change allow/deny policies, risk scoring, PR
  creation, deployment status, and rollback requests remain auditable.
- The GitHub bot PAT is mounted only into auto-patch. Local merges are disabled.
  Low-risk parser-only changes may use repository auto-merge after required
  checks; medium/high risk remains human-reviewed draft work.
- A parser version becomes deployed only when a signed image release passes the
  host gate and its digest-bound deployment receipt is linked.
- Ingestion, capture, all Codex work, backup, and restore rehearsal share one
  PostgreSQL advisory lease and start only below load 6 with at least 1.5 GiB
  available memory. Pressure/OOM/failure attempts are retained and retried.

## Production runtime, storage, and recovery — implemented

- The sole production Compose input contains seven digest-pinned image
  identities and hardened core/profile services. It forbids builds, mutable
  tags, source mounts, host aliases, Docker socket, and host application
  runtimes, and fixes CPU/memory/PID/capability/network/secret boundaries.
- Six pairwise-distinct database roles separate bootstrap, migration, ordinary
  runtime, API credential/proposal authority, model cost/credential authority,
  and backup/restore authority. Reconciliation verifies positive and negative
  ACL invariants.
- Fresh evidence, restore scratch, and the root-only Restic repository are
  bind-backed to the encrypted HDD; PostgreSQL/images remain on NVMe.
  Platform-owned manifests describe mount, route, monitoring, and three
  restricted-egress policies.
- Container-only backup captures a repeatable-read database snapshot and exact
  referenced-evidence hash manifest into a scoped encrypted Restic repository.
  Daily 02:15 Lisbon backup, exact 30-day retention, monthly isolated restore,
  and readiness/alert age gates are defined.
- Loopback `3351` supplies liveness, composite readiness, and Prometheus
  metrics; gateway remains loopback `3350`.

## Release, rollout, and cleanup — implemented

- CI tests application/provider/database boundaries. Release builds/scans seven
  images, publishes immutable GHCR digests, verifies actual SPDX/SLSA
  attestations, emits Inventory V2/publication receipts, and signs inventory and
  minimal bundle keylessly with GitHub OIDC.
- Forced-command SSH accepts a bounded exact archive, verifies signer/artifact/
  image identity, and consumes only root-owned host configuration/secrets.
- First delivery stages core services and stops at owner commissioning. A
  separate completion workflow downloads and redelivers the identical retained
  artifact after model credential, first backup, and restore rehearsal are
  ready; only a successful ten-minute gate sets commissioned state.
- Later main releases back up before migrations, reassert roles, verify the
  previous API against the migrated schema, advance symlinks atomically, and
  record a deployment receipt. Failure restores previous code/environment but
  never reverses an applied migration.
- Host/GHCR/workspace cleanup is exact-scope and retention-aware. It protects
  active, previous, commissioning, and incident-held state and never runs a
  global Docker, volume, Git, home, or filesystem prune. Commit-bound
  automation Git volumes are retained and retired with their signed release.

## Remaining acceptance owned by deployment coordination

The following cannot be completed solely inside this repository:

1. Platform owner publishes/deploys V2, owner-only configuration grant, route
   gate, restricted egress, monitoring, and storage-readiness integration.
2. RockDB/Platform deployed commits are locked as release inputs and the
   provider verifier passes without modifying either checkout.
3. Operator provisions fresh host volumes/secrets, the root-only local Restic
   repository, reviewed Cosign/SSH boundary, and offline recovery escrow.
4. Isolated CI exercises database, container-network, backup/restore, key/PAT
   absence, budget races, low/medium/high automation, rollback, and cleanup
   drills.
5. The root-only commissioner performs credential commissioning; the Platform
   owner remains the sole human administrator. Positive/negative
   browser/Final-Stamp/proposal checks before the general route opens.

See [`OPERATIONS.md`](OPERATIONS.md) for the exact handoff.
