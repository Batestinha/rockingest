# Rockingest production operations

Rockingest uses direct, resumable releases on `strongsidecar`. See
[Direct releases](DIRECT_RELEASES.md) for the commands and retained checkpoints.
The old local release authority, its timer, signed inventory, registry
publication, and seven-image qualification are retired.

## Application boundaries

Rockingest owns immutable capture, extraction evidence, candidates, reviews,
parser improvement, sealed proposals, and submission receipts. Platform owns
IAM, sessions, users, roles, and grants. RockDB owns canonical Catalog data.
The browser gateway exposes static assets, Platform auth, four authorization
projections, and `/api/workspace/v1`. A human Final Stamp is required before
sealing or submission. Parser and Codex output remains candidate evidence.

`ops/production/compose.yaml` is the production Compose input. It uses selected
local images and does not build at service startup. The direct release command
builds only roles named with `--role`, then records their image references in
`/etc/topomare/rockingest/direct-releases/current.env`. Other roles keep their
current image references. The active source tree and source bundle live under
`/opt/topomare/rockingest`; completed image builds and source snapshots are
retained across deployment failures.

## Release

Use a clean checkout of `main` and run:

```sh
sudo python3 ops/direct-release/deploy.py plan --source "$PWD" --role api
sudo python3 ops/direct-release/deploy.py deploy --source "$PWD" --role api
```

Choose only changed roles. Add `--migrate` for schema or database access changes.
A migration saves and verifies a PostgreSQL dump under
`/srv/topomare-data/rockingest-migration-backups` before running. Completed
builds, migration steps, and the source bundle have persistent checkpoints.
If activation fails, the command restores the prior Compose environment and
service images; fix the cause and rerun against the same commit to reuse them.
If code must change, commit the fix and build only the affected roles.

The service reads `/etc/topomare/rockingest/runtime.env` and
`/etc/topomare/rockingest/direct-releases/current.env` from the isolated
`/opt/topomare/rockingest/direct-current` source link. Keep production
secrets in `/etc/topomare/rockingest/secrets`; never put them in Git, command
arguments, or release logs. Keep the encrypted `/srv/topomare-data` mount and
persistent evidence and database volumes available. The service startup guard
checks the mount and volumes before Compose starts.

After deployment, check the API/database health, web and gateway status, the
public route, and the workflow affected by the change. Avoid replaying work
whose checkpoint already succeeded. Never rewrite an applied migration.

The read-only live review gate is `scripts/tests/live-machine-review-browser.mjs`.
Run it inside the reviewed browser container with one unexpired Platform machine
credential mounted read-only. It completes the normal password and TOTP flow,
verifies the Rockingest reviewer projection, and checks Cabo text citations and
Baía image regions on desktop or mobile. It fails if the browser makes a
Rockingest mutation after authentication and writes only sanitized screenshots
and a JSON report to a new private evidence directory.

## Backup and recovery

The existing backup and restore timers call
`/usr/local/libexec/topomare-rockingest-container-launcher`. It accepts
`backup`, `restore-rehearsal`, or `restic-init` and runs the backup container
with the active Compose configuration. Backups couple a database dump with an
exact evidence manifest. If an evidence original is missing, preserve the
failure and investigate the underlying record or storage; do not erase a
record merely to make the backup pass. Migration dumps are separate from the
full evidence backup.

The native engine's separate daily backup timer
(`topomare-rockingest-engine-backup`) preserves its existing encrypted snapshot
scope: PostgreSQL dump, counts and checksum, the complete immutable evidence tree,
and the four commissioned recovery credential paths. Its Restic parent family is
the exact source-path set plus the `rockingest-engine-v1` tag
(`--group-by paths,tags`), independent of a disposable container's random hostname.
A stable snapshot hostname is additionally recorded for future diagnostics.
Restic's tag filter also matches snapshots with additional tags, so the service
selects the exact tag/path group from the latest candidate groups and passes the
full parent ID explicitly. When the exact family does not exist it uses a
truthful first full backup with no parent. Older same-scope/tag snapshots can be
selected immediately; a snapshot with a different tag set or source-path set is
never the parent of this workflow. This changes incremental reading, not what
is backed up, and does not run forget,
prune, rewrite old snapshots, or alter existing retention/recovery policies.

Every successful native backup reads back the exact saved snapshot ID (never
"latest") and records its parent ID, new/changed/unmodified file counts,
processed bytes and newly-added bytes in the existing private service and
database receipt. A missing parent is explicit for a new family. Failed metadata
readback retains any reported snapshot address as unconfirmed, not a completed
backup; the normal timer failure remains visible. After deployment, monitor the
next naturally scheduled backup's parent and count totals rather than initiating
a second production run merely to demonstrate the incremental fix.

The local Restic repository shares the evidence disk's fault domain. Maintain
separate encrypted off-host recovery coverage and test retrieval under the
infrastructure owner's policy. Never restore into the production database as
a rehearsal.

## Monitoring

Platform scrapes loopback `127.0.0.1:3351`. Watch readiness, automation,
backup/restore age, queue delays, and evidence capacity. On database or
evidence integrity failure, preserve the active source, database, and recovery
artifacts before repair. Use targeted tests for changes; run destructive
recovery drills only in isolated infrastructure.
