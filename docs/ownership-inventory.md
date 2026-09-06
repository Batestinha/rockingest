# Ownership and host-run inventory

Recorded 2026-09-03. This inventory describes authority; it does not authorize
moving, deleting, adopting, or cleaning any pre-existing host resource.

## Rockingest repository ownership

- `apps/api` — browser API, Final Stamp/sealing, strict proposal producer,
  administration, credential envelopes, metered proxy, and monitoring.
- `apps/web` — Ant Design/Lucide review and administration workbench.
- `apps/development-mobile` — development-only client; never a production
  input.
- `packages/core` — candidate/extraction contracts, never RockDB canonical
  tables.
- `workers/ingestion` — deterministic parsing, Codex review controller,
  campaigns, and patch orchestration.
- `workers/web_capture` — bounded immutable website capture.
- `workers/auto_patch` — isolated release-bound automation image.
- `db/migrations` — append-only Rockingest workflow/control-plane migrations.
- `ops/production` — the sole production Compose file, validator, host
  launchers, systemd definitions, and release price catalog.
- `ops/backup` — container-only recovery-set capture and isolated verification.
- `ops/integration` — declarative changes that Platform owners must review and
  install; Rockingest does not apply them to Platform.
- `storage` — development fixtures/placeholders in this clone, not live
  evidence.

## Explicitly protected provenance

Every path matching `/home/sidecar/climbing-guide-ingest*`, including the known
checkouts below and any live storage beneath them, is read-only provenance and
outside Rockingest ownership:

- `/home/sidecar/climbing-guide-ingest`
- `/home/sidecar/climbing-guide-ingest-release-20260818`
- `/home/sidecar/climbing-guide-ingest-browser-ui-20260818`
- `/home/sidecar/climbing-guide-ingest-catalog-bridge-20260817`
- `/home/sidecar/climbing-guide-ingest-integration-20260818`
- `/home/sidecar/climbing-guide-ingest-migration-ledger-20260818`

No fresh deployment step inspects, migrates, mounts, alters, or cleans those
paths, repositories, volumes, credentials, or remotes.

## External authority

Platform owns:

- IAM, session cookies, users, applications, roles, and grants;
- the `climbing_ingest.submit` and `climbing_ingest.configure` projections;
- the canonical external origin and commissioning/general route gates;
- external monitoring/alert delivery, storage-readiness coordination, and
  restricted-egress enforcement.

RockDB owns:

- all canonical Catalog tables and publication state;
- Catalog search/tree APIs and strict V1 proposal authorization/disposition.

Rockingest owns neither provider's database, volume, source tree, secrets, or
container lifecycle. The shared `topomare-providers-v1` network is retained as
a coordinated provider boundary, not adopted by Rockingest.

The host storage owner owns the encrypted `/srv/topomare-data` media and mount
availability. Rockingest owns only its root-only Restic repository directory,
encryption password, recovery receipts, and prune policy. The local repository
shares the evidence HDD fault domain and therefore does not cover host or media
loss. GitHub owns Actions/GHCR infrastructure; Rockingest owns its seven package
namespaces, workflow policies, signed inventories, and retention inputs.

## Fresh production host resources

Rockingest may provision only the following fresh resources.

### Root-owned configuration and release state

- `/etc/topomare/rockingest/static.env`
- `/etc/topomare/rockingest/environments/<40-char-commit>.env`
- `/etc/topomare/rockingest/production.env`, `previous.env`, and
  `commissioning.env` symlinks
- `/etc/topomare/rockingest/secrets/*`
- `/etc/topomare/rockingest/deploy-ssh/sshd_config`
- `/etc/topomare/rockingest/deploy-ssh/authorized_keys`
- `/etc/topomare/rockingest/deploy-ssh/github-actions-ed25519` and `.pub`
- `/etc/topomare/rockingest/deploy-ssh/ssh-host-ed25519` and `.pub`
- `/etc/topomare/rockingest/deploy-ssh/github-actions-known-hosts`
- `/etc/topomare/rockingest/deploy-ssh/github-actions-endpoint.env`
- SELinux local port assignment `ssh_port_t/tcp/2222`, when SELinux is enabled
- `/etc/topomare/rockingest/platform-contract.commit`
- `/etc/topomare/rockingest/rockdb-contract.commit`
- `/etc/topomare/rockingest/incident-holds/<40-char-commit>`
- `/opt/topomare/rockingest/releases/<40-char-commit>`
- `/opt/topomare/rockingest/current`, `previous`, and `commissioning` symlinks
- `/opt/topomare/rockingest/commissioning-pending` and
  `previous-retired-at` state markers
- `/opt/topomare/rockingest/incoming/validation.*` bounded transient trees
- `/run/topomare/rockingest-ingress-disabled` transient first-deploy marker

Signed releases contain only the minimal Compose/catalog/parser/runtime-image
metadata and publication evidence. They never contain application secrets or
the plaintext provider key.

### Reviewed host executables and units

- `/usr/local/bin/cosign` — independently verified signature verifier
- `/usr/local/libexec/topomare-rockingest-restricted-deploy`
- `/usr/local/libexec/topomare-rockingest-deploy-release`
- `/usr/local/libexec/topomare-rockingest-container-launcher`
- `/usr/local/libexec/topomare-rockingest-provision-deploy-transport`
- `/usr/local/libexec/topomare-rockingest-provision-storage`
- `/usr/local/libexec/topomare-rockingest-cleanup`
- `topomare-rockingest.service`
- `topomare-rockingest-deploy-ssh.service`
- `topomare-rockingest-backup.service` and `.timer`
- `topomare-rockingest-restore-rehearsal.service` and `.timer`

The host unit runs Docker Compose only. Backup/restore timers call only the
reviewed container launcher. No host Node, Python, parser, application, Codex,
or arbitrary deployment shell job is allowed.

### Docker volumes

- `rockingest-database-volume-v1` — fresh PostgreSQL state on the NVMe-backed
  Docker root
- `rockingest-immutable-evidence-v1` — bind-backed to encrypted HDD path
  `/srv/topomare-data/apps/rockingest/evidence`, UID/GID 10001
- `rockingest-backup-scratch-v1` — bind-backed to encrypted HDD path
  `/srv/topomare-data/apps/rockingest/restore-scratch`, root-controlled with
  only traverse access for the pinned database-image PostgreSQL UID
- `rockingest-backup-repository-v1` — bind-backed to encrypted HDD path
  `/srv/topomare-data/apps/rockingest/restic-repository`, root-owned mode `0700`
  and mounted read-write only by the backup profile
- `rockingest-automation-git-<40-char-commit>` — deployer-created and labelled
  Git metadata for exactly one verified release
- `rockingest-automation-work-v1` — generated worktrees and automation state

No RockDB or Platform storage is mounted. Evidence originals, rendered files,
and web snapshots are immutable. A database recovery epoch and its evidence
manifest are one indivisible recovery set.

### Docker networks

- `rockingest-app-v1` — internal
- `rockingest-database-network-v1` — internal
- `rockingest-model-client-v1` — internal
- `rockingest-edge-v1` — gateway publication to loopback only
- `rockingest-capture-egress-v1` — Platform-filtered, web capture only
- `rockingest-model-egress-v1` — Platform-filtered, model proxy only
- `rockingest-github-egress-v1` — Platform-filtered, auto-patch only
- `topomare-providers-v1` — pre-existing coordinated Platform/RockDB network,
  joined only by the API

The externally managed egress networks must carry the exact reviewed policy
labels before Rockingest starts. A Docker network by itself is not an egress
filter.

### Images and ports

Seven GHCR packages are Rockingest-scoped: `rockingest-database`,
`rockingest-api`, `rockingest-web`, `rockingest-gateway`,
`rockingest-ingestion`, `rockingest-web-capture`, and
`rockingest-automation`. Production refers to immutable digests only. The API
image supplies migration, ACL, and proxy processes; the database image supplies
backup/rehearsal without creating additional image identities.

Only these host transport endpoints are owned:

- `127.0.0.1:3350` — application gateway for Platform routing
- `127.0.0.1:3351` — private liveness/readiness/Prometheus target
- `127.0.0.1:2222` — dedicated forced-command deployment sshd
- Tailscale Funnel TLS-terminated TCP `10000` — public forwarding only to
  `127.0.0.1:2222`; GitHub verifies the Funnel certificate and pinned SSH host
  key, and the host's ordinary SSH listener is never exposed

Historical development loopback ports 4100/5174 are not production inputs.

## Known legacy resources outside fresh deployment

- `/run/topomare/climbing-ingest/codex-controller`
- `climbing-auto-patch-deployer.service` and `.timer`
- `climbing-guide-ingest_db-data`
- `climbing-guide-ingest_auto-patch-work`
- `topomare-browser-control`
- any checkout/source-mount based deployment

Retirement of these resources is a separate owner-controlled task. Rockingest
deployment and cleanup scripts intentionally do not disable, delete, move,
prune, or adopt them.
