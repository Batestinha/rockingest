# Ownership and host-run inventory

Recorded 2026-09-07. This is an authority and allowlist record; it does not
authorize moving, deleting, adopting, or cleaning any pre-existing resource.

## Repository ownership

- `apps/api` — browser/workspace façade, capture metadata, review and Final
  Stamp, strict proposal production, operations, and private monitoring.
- `apps/web` — Ant Design/Lucide Dashboard, Sources, Review, and Operations
  workspace.
- `apps/development-mobile` — development-only client; never production input.
- `packages/core` — extraction/candidate/proposal contracts, never canonical
  RockDB tables.
- `workers/ingestion` — deterministic parsing, sequential Codex review,
  campaigns, and parser-patch orchestration.
- `workers/web_capture` — bounded immutable website capture.
- `workers/auto_patch` — isolated release-bound parser-improvement image.
- `db/migrations` — append-only Rockingest workflow migrations.
- `ops/production` — sole production Compose, validator, reviewed launchers,
  delivery transport, units, and cutover acceptance consumer.
- `ops/backup` — container-only recovery-set capture and isolated verification.
- `ops/integration` — declarations for Platform owners to review and install;
  Rockingest does not mutate Platform from this repository.
- `storage` — development fixtures/placeholders only, not live evidence.

## Protected provenance

Every historical checkout and live-storage source is read-only provenance
outside Rockingest ownership. No deployment, migration, cleanup, or recovery
operation may mount, alter, adopt, or delete it.

## External authority

Platform owns:

- all IAM, users, sessions, roles, grants, and browser identity;
- the V3 canonical-origin route boundary and the strict `review`, `operate`,
  `submit`, and `configure` projections;
- enforcement of capture/Codex/GitHub restricted egress;
- external monitoring/alert routing and storage-readiness coordination.

RockDB owns:

- all canonical Catalog tables and publication state;
- Catalog lookup APIs and strict V1 proposal authorization/disposition.

Rockingest owns neither provider's database, volume, source tree, credentials,
nor container lifecycle. `topomare-providers-v1` is a coordinated external
network joined only by the Rockingest API.

The infrastructure owner owns the encrypted `/srv/topomare-data` mount.
Rockingest owns only the fixed paths and storage classes listed below. The local
Restic repository shares the evidence-media fault domain and is not sufficient
off-host recovery by itself.

A profile-selected recovery node may be used only through the dedicated
`topomare-recovery-executor` account, pinned host key, restricted account
shell, forced recovery command, signed image allowlist, and explicitly
provisioned runtime tmpfs. That account can reach rootful Docker solely so the
reviewed launcher can stage and run the fixed image; it has no general shell,
sudo, PTY, forwarding, or unrelated filesystem authority. The separate
`topomare-recovery` append-only repository account has no Docker access.

GitHub owns Actions and GHCR infrastructure. Rockingest owns its workflow
policy, signed Inventory V3 bundles, release evidence, and seven package
namespaces.

## Root-owned configuration and state

Current production may create or manage only these state-host paths:

- `/etc/topomare/rockingest/runtime.env` and the signed-release `release.env` link
- `/etc/topomare/rockingest/static.env` (retained historical delivery only)
- `/etc/topomare/rockingest/environments/<40-char-commit>.env`
- `/etc/topomare/rockingest/production.env` and `previous.env` symlinks
- `/etc/topomare/rockingest/secrets/*`, including the sole
  `codex-subscription/auth.json`
- `/etc/topomare/rockingest/deploy-ssh/{sshd_config,authorized_keys,*ed25519*,github-actions-known-hosts,github-actions-endpoint.env}`
- `/etc/topomare/rockingest/{platform-contract,rockdb-contract}.commit`
- `/etc/topomare/rockingest/incident-holds/<40-char-commit>`
- `/opt/topomare/rockingest/releases/<40-char-commit>`
- `/opt/topomare/rockingest/current` and `previous` symlinks
- `/opt/topomare/rockingest/previous-retired-at`
- `/opt/topomare/rockingest/cutover-acceptance/<additive-commit>.json`
- `/opt/topomare/rockingest/incoming/{envelope,validation}.*` bounded transient
  trees
- `/run/topomare/rockingest-ingress-disabled` transient deployment gate
- `/run/topomare-rockingest-recovery-egress-firewall.sha256` live firewall
  receipt

Signed release directories contain minimal runtime files and verification
evidence, never application secrets or a ChatGPT auth cache. There is no
current commissioning release/environment alias.

## Reviewed host executables and units

- `/usr/local/bin/cosign` — independently pinned signature verifier.
- `/usr/local/libexec/topomare-rockingest-restricted-deploy`
- `/usr/local/libexec/topomare-rockingest-deploy-release`
- `/usr/local/libexec/topomare-rockingest-container-launcher`
- `/usr/local/libexec/topomare-rockingest-provision-deploy-transport`
- `/usr/local/libexec/topomare-rockingest-provision-storage`
- `/usr/local/libexec/topomare-rockingest-recovery-egress`
- `/usr/local/libexec/topomare-rockingest-provision-recovery-executor`
- `/usr/local/libexec/topomare-rockingest-cleanup`
- `/usr/local/libexec/topomare-rockingest-codex-auth-import`
- `/usr/local/libexec/topomare-rockingest-record-subscription-cutover-acceptance`
- `topomare-rockingest.service`
- `topomare-rockingest-deploy-ssh.service`
- `topomare-rockingest-backup.service` and `.timer`
- `topomare-rockingest-restore-rehearsal.service` and `.timer`
- the exact recovery-egress drop-in for the shared egress firewall unit.

The host runs only Docker Compose and reviewed launchers. Backup and restore
timers invoke only the operation-allowlisted container launcher. No host Node,
Python, parser, Codex, application, or arbitrary scheduler job is owned.

On a remote recovery node, the only Rockingest execution boundary is the
dedicated forced SSH entry point and installed recovery-executor launcher,
guarded by the client-IP firewall and dedicated sshd units.
Its accepted operations are `boundary-status`, `stage-image`, and
`restore-rehearsal` for one exact database-image digest.

## Persistent paths and volumes

| Resource | Backing/role |
| --- | --- |
| `/srv/topomare-data/apps/rockingest/evidence` | encrypted HDD; immutable originals/evidence; `62005:62005` mode `0750` with exact ACL |
| `/var/lib/topomare/rockingest/backup-scratch` | root-only bounded recovery staging; mode `0700` |
| `/var/lib/topomare/rockingest/restic-repository` | root-only encrypted repository; mode `0700`, 30-day retention |
| `topomare-rockingest-postgres-v1` | PostgreSQL state under `/var/lib/topomare/rockingest` |
| `topomare-rockingest-evidence-v1` | exact bind volume for the evidence path |
| `topomare-rockingest-backup-scratch-v1` | exact bind volume for restore scratch |
| `topomare-rockingest-restic-v1` | exact bind volume for the Restic path |
| `topomare-rockingest-automation-work-v1` | generated worktrees and automation state |
| `topomare-rockingest-automation-git-v1` | clean-start automation Git metadata, reset to the enabled signed release before each queued run |

No Platform or RockDB storage is mounted. Source originals, rendered evidence,
extraction artifacts, captured assets, page versions, and web snapshots are
append-only. A database snapshot and evidence manifest form one indivisible
recovery epoch.

## Database principals

Exactly five login credentials are provisioned:

- `climbing` — bootstrap/database owner;
- `climbing_migrator` — append-only migration and ACL reconciliation;
- `climbing_runtime` — workers, review state, queues, and automation;
- `climbing_api` — browser/API workflow, sealing, audit, and receipts;
- `climbing_backup` — scoped backup/recovery access.

The historical `climbing_model_proxy` role is rollback-only in the additive
phase and absent after retirement. Current API/runtime roles cannot access its
historical relations even while those relations remain.

## Docker networks

- `rockingest-app-v1` — internal application network.
- `rockingest-database-network-v1` — internal database network.
- `rockingest-edge-v1` — gateway publication to loopback only.
- `rockingest-capture-egress-v1` — Platform-filtered capture traffic;
  `web-capture` only.
- `rockingest-codex-subscription-egress-v1` — ChatGPT auth/product traffic;
  exactly the two review controllers.
- `rockingest-automation-egress-v1` — reviewed ChatGPT auth/product and GitHub
  HTTPS traffic on one default route; parser-patch controller only.
- `rockingest-github-egress-v1` — GitHub traffic retained for additive rollback.
- `rockingest-recovery-egress-v1` — host-firewalled SSH to the exact endpoint
  selected by the signed host profile; backup container only.
- `topomare-providers-v1` — external coordinated Platform/RockDB network; API
  only.

The egress networks require both exact labels and active enforcement. The Codex
network permits `auth.openai.com:443` and `chatgpt.com:443`. The automation
network adds only `github.com:443` and `api.github.com:443`. Both explicitly
deny `api.openai.com:443`, telemetry, updates, and arbitrary Internet traffic.

## Images and endpoints

The seven digest-only GHCR package identities are
`rockingest-database`, `rockingest-api`, `rockingest-web`,
`rockingest-gateway`, `rockingest-ingestion`,
`rockingest-web-capture`, and `rockingest-automation`.

Only these state-host endpoints are owned:

- `127.0.0.1:3350` — gateway upstream for Platform routing;
- `127.0.0.1:3351` — private health/readiness/Prometheus target;
- `127.0.0.1:2222` — dedicated forced-command delivery sshd;
- `deploy.topomare.de` through Cloudflare Tunnel and Access Service Auth —
  public forwarding only to the dedicated loopback sshd.

Historical development ports 4100/5174 are not production inputs.

## Retirement-only legacy scope

The `api_control_retirement` deployment may remove only the explicitly
recognized historical provider-control secret files, the exact orphaned
`model-budget-proxy` Compose container, the `climbing_model_proxy` database
role/relations through append-only migration 028, and these empty,
Rockingest-owned networks:

- `rockingest-model-client-v1`;
- `rockingest-model-egress-v1`.

It refuses foreign, occupied, linked, multiply hard-linked, or unexpectedly
permissive targets. Other legacy services, volumes, source checkouts, and
provenance remain outside this rollout and require separate owner-controlled
retirement.
