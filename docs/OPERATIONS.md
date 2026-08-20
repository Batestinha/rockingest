# Rockingest operations

## Production authority

`ops/production/compose.yaml` plus an owner-approved release environment and
receipt are the only production inputs. `compose.development.yaml`, repository
source, host Node/Python, old systemd deployers, local image tags, and source
mounts are forbidden production inputs.

Static release validation:

```bash
node ops/production/validate.mjs /protected/rockingest-release.env
```

Run that in CI or a reviewed operator image. The production host starts the
validated release with Docker only and always supplies `--no-build --pull never`.

## Cutover order

1. Stop all legacy Rockingest writers and web capture.
2. Snapshot the authoritative database and immutable source storage in one
   named epoch; record hashes, owners, permissions, image digests, and routes.
3. Query every legacy local Catalog table named by migration 024. If any row
   exists, export it, reconcile it with RockDB, and obtain owner verification.
4. Provision fresh exact networks, secrets, database volume, evidence volume,
   and release-specific automation volumes.
5. Restore Rockingest-owned evidence/workflow state only. Do not restore a
   RockDB or Platform schema into this database.
6. Run the `migration` one-shot. It fails if canonical-shaped rows or unexpected
   PostGIS dependencies remain.
7. Run `runtime-access`, then independently verify runtime ACLs and final schema
   absence of the retired tables/columns.
8. Start steady services and verify health, immutable-source reads, Platform
   session/grant projection, RockDB search/tree, and a non-production proposal
   fixture with the designated human reviewer.
9. Open ingress only after positive and negative cross-repository checks pass.

Rollback restores code, database, evidence, network, secrets, and route state
from the same epoch. It is not a dual-write compatibility mode.

## Proposal submission

A submission requires the exact Rockingest public Host, matching Origin, the
host-bound Platform cookie, matching CSRF cookie/header, an ACTIVE Platform
submission projection, a human Final Stamp, a sealed local snapshot, and a
strict RockDB V1 envelope whose `submittedByUserId` is that projected user.
Provider failure returns an error; there is no local IAM or direct SQL fallback.

RockDB proposal conflicts and receipts are retained in append-only local tables
for exact replay/reconciliation. Never reconstruct an envelope from mutable
candidate state after sealing.

## Immutable evidence

The production evidence volume is external, pre-provisioned, and owned by
UID/GID 10001. API/parser/capture services share only that Rockingest volume.
RockDB storage is never mounted. Backups must preserve bytes, paths, ownership,
database references, and content hashes as one recovery set.

Website capture alone receives the restricted capture-egress network. The
parser consumes frozen archives and must not fetch live sources.

## Automation

The automation image contains a release-bound Git snapshot. A fresh
release-specific named volume receives only its `.git` metadata, while generated
worktrees use a separate volume. No checkout or Docker socket is mounted.
Production defaults to shadow mode and cannot open/push a PR until an owner
reviews the GitHub credential delivery and egress policy. Parser patches never
deploy themselves or promote data.

After the controller secret and restricted model egress are reviewed, the
container-only review/patch loops are enabled explicitly:

```bash
docker compose --env-file /protected/rockingest-release.env \
  -f ops/production/compose.yaml --profile codex-review --profile auto-patch \
  up -d --no-build --pull never
```

Legacy host unit/script/path evidence is listed in
`docs/ownership-inventory.md`. This milestone did not disable, delete, move, or
clean any installed unit, live volume, source checkout, or credential.

## Development

Local builds, host toolchains, loopback ports, and source mounts are confined to:

```bash
docker compose -f compose.development.yaml up --build
```

Never combine this file or its environment with production Compose.
