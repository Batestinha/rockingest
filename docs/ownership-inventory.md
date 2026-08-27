# Ownership and host-run inventory

Recorded 2026-08-20. This is an inventory, not authorization to move, delete,
adopt, or clean any listed host resource.

## Standalone repository paths

- `/home/sidecar/rockingest/apps/api` — Rockingest API and proposal logic.
- `/home/sidecar/rockingest/apps/web` — browser workbench.
- `/home/sidecar/rockingest/apps/development-mobile` — development-only client.
- `/home/sidecar/rockingest/packages/core` — candidate/extraction contracts.
- `/home/sidecar/rockingest/workers/ingestion` — parser, review, campaign, and
  auto-patch implementation.
- `/home/sidecar/rockingest/workers/web_capture` — immutable web capture.
- `/home/sidecar/rockingest/workers/auto_patch` — automation image definition.
- `/home/sidecar/rockingest/db` — Rockingest database migrations only.
- `/home/sidecar/rockingest/ops` — repository-owned image/runtime definitions.
- `/home/sidecar/rockingest/storage` — development placeholders/evals only in
  this clone; it is not the authoritative live evidence directory.

## Read-only provenance inputs

- `/home/sidecar/climbing-guide-ingest` — authoritative newer dirty worktree;
  includes `/storage` and must not be overwritten or cleaned.
- `/home/sidecar/climbing-guide-ingest-release-20260818` — extraction baseline.
- `/home/sidecar/climbing-guide-ingest-browser-ui-20260818`
- `/home/sidecar/climbing-guide-ingest-catalog-bridge-20260817`
- `/home/sidecar/climbing-guide-ingest-integration-20260818`
- `/home/sidecar/climbing-guide-ingest-migration-ledger-20260818`

Rockingest does not own any of those paths or their remotes/data.

## Discovered legacy host/runtime paths

- `/run/topomare/climbing-ingest/codex-controller` — former auth directory.
- `/home/sidecar/climbing-guide-ingest` — former deploy checkout/current dirty authority.
- `climbing-auto-patch-deployer.service` and `.timer` — former host deployer units.
- `climbing-guide-ingest_db-data` — historical development DB volume.
- `climbing-guide-ingest_auto-patch-work` — historical automation volume.
- `topomare-browser-control` — historical shared browser-control network.
- loopback ports 4100 and 5174 — development API/web defaults.

Host deployer definitions were intentionally excluded from active Rockingest
operations. Production scheduling may invoke only a reviewed container
launcher; it may not execute Python/Node/domain shell logic on the host.
Retiring installed units, volumes, checkouts, credentials, or live data is an
owner-run cutover task and was not performed here.

## Production resources to provision

- Rockingest database and immutable-evidence volumes (evidence UID/GID 10001).
- Private app/database, loopback edge publication, exact shared provider, and restricted capture-egress networks.
- Six distinct protected secret files in `ops/production/.env.example`; the
  automation credential is never mounted into core services.

Optional automation adds a release-specific Git metadata volume, a work volume,
a model-egress network, and one controller credential declared by the same
reviewed production environment.

RockDB and Platform databases, source trees, secrets, and storage volumes are
explicitly outside Rockingest ownership.
