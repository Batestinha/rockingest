# Rockingest ownership and host inventory

## Boundaries

Rockingest owns immutable capture and extraction evidence, candidate review,
parser improvement, sealed proposals, submission receipts, and its application
containers. RockDB owns canonical Catalog data. Platform owns IAM, sessions,
users, roles, grants, and the public route. Historical checkouts and unrelated
host storage remain outside Rockingest ownership.

The infrastructure owner owns the encrypted `/srv/topomare-data` mount.
Rockingest requires its evidence path, database volume, backup repository, and
migration dumps on that mount or their provisioned backing storage. The local
Restic repository shares the evidence disk's fault domain and needs separate
off-host recovery coverage.

## Source and release state

- `/home/strongsidecar/rockingest-direct-deploy-20260923` — current source
  checkout; the active source identity is always an exact clean `main` commit.
- `/srv/topomare-data/rockingest.git` — bare source repository.
- `/srv/topomare-data/rockingest-build-inputs` — retained pinned build inputs.
- `/opt/topomare/rockingest/releases/<commit>` — immutable staged source.
- `/opt/topomare/rockingest/source-bundles/<commit>/source.bundle` — source
  history consumed by automation; `/opt/topomare/rockingest/source.bundle`
  points to the active bundle.
- `/opt/topomare/rockingest/direct-current` — active direct source symlink.
- `/etc/topomare/rockingest/runtime.env` — host runtime configuration.
- `/etc/topomare/rockingest/direct-releases/current.env` — active image and
  source references, separate from coordinated release-set links.
- `/var/lib/topomare/rockingest/direct-release/<commit>` — completed step
  markers and activation receipts.
- `/srv/topomare-data/rockingest-migration-backups/<commit>.dump` — verified
  database checkpoint before a migration.

`ops/direct-release/deploy.py` selects only changed image roles. Completed
images and source snapshots remain available after failure. The old release
authority, seven-image build, signed inventory, registry publication, and
restricted deploy sshd are retired. See [Direct releases](DIRECT_RELEASES.md).

## Persistent application classes

| Resource | Purpose |
| --- | --- |
| `/srv/topomare-data/apps/rockingest/evidence` | immutable originals and derived evidence |
| `/var/lib/topomare/rockingest/backup-scratch` | bounded recovery staging |
| `/var/lib/topomare/rockingest/restic-repository` | encrypted local backup repository |
| `topomare-rockingest-postgres-v1` | PostgreSQL state |
| `topomare-rockingest-automation-work-v1` | generated parser worktrees and automation state |
| `topomare-rockingest-automation-git-v1` | automation Git metadata from the active source bundle |

Secrets remain under `/etc/topomare/rockingest/secrets`. The active Compose
file is `ops/production/compose.yaml`. The host runs the application Compose
unit, backup and restore timers, and their reviewed container launcher. Its
public upstream is `127.0.0.1:3350`; private readiness and metrics are on
`127.0.0.1:3351`. No application container receives the host Docker socket.

The recovery executor, when selected by the host profile, uses its own pinned
SSH identity and constrained command. That recovery boundary is separate from
application delivery. A remote configured recovery operation must fail rather
than silently run on the state host.
