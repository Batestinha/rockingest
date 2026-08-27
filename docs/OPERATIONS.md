# Rockingest operations

## Production authority

`ops/production/compose.yaml` plus a validated release environment with immutable image
references are the production inputs. `compose.development.yaml`, repository
source, host Node/Python, old systemd deployers, local image tags, and source
mounts are forbidden production inputs.

Deployment validation:

```bash
npm run build:production-release -- --output /absolute/new-release-directory
npm run publish:production-release -- \
  --inventory /absolute/new-release-directory/inventory.json \
  --receipts /absolute/new-receipt-directory
npm run audit:production
npm run production:validate -- release --env /protected/rockingest-release.env
```

The replacement validator reads the rendered Compose model and actual image and
secret metadata. It has no dependency on Git cleanliness, documentation text,
historical evidence, backup receipts, or optional automation.

The scoped audit covers the API and web image dependency closures; Expo/mobile
development dependencies are outside both production images. Run these checks
in CI or a reviewed operator image. The production host starts the
validated release with Docker only and always supplies `--no-build --pull never`.
The six core images are bound to the exact current source tree; a clean Git
checkout is not required. Optional automation images remain outside the core
release and are not built unless that overlay is selected.

## Cutover order

1. Stop all legacy Rockingest writers and web capture.
2. Snapshot the authoritative database and immutable source storage in one
   named epoch; record hashes, owners, permissions, image digests, and routes.
3. Query every legacy local Catalog table named by migration 024. If any row
   exists, export it, reconcile it with RockDB, and obtain owner verification.
4. Provision fresh exact private networks, secrets, database volume, and evidence
   volume. Join the coordinated
   internal external-Compose networks only by the exact names
   `topomare-providers-v1`; verify its reviewed isolation. Platform Caddy must
   reach only `127.0.0.1:$ROCKINGEST_GATEWAY_LOOPBACK_PORT`, while API
   must resolve `platform-api:3200` and `rockdb-api:3200` on providers.
5. Restore Rockingest-owned evidence/workflow state only. Do not restore a
   RockDB or Platform schema into this database.
6. Run the `migration` one-shot. It takes exclusive retirement locks and fails
   if canonical-shaped rows, legacy canonical pointers, or mismatched historical
   Final Stamp/submitter snapshots remain. PostGIS stays bootstrap-owned as the
   final historical-chain continuity boundary; no clean-bootstrap replacement is
   required, and the migrator must not be elevated to remove it.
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
submission projection, a human Final Stamp applied by that same projected user,
a sealed local snapshot, and a strict RockDB V1 envelope whose
`submittedByUserId` is that projected user.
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

The core stack never mounts model credentials or automation resources. When
wanted, enable the optional container-only review/patch profiles explicitly
from the same reviewed production Compose input:

```bash
# Validate the already-running core release before enabling automation profiles.
npm run production:validate -- live --env /protected/rockingest-release.env
docker compose --env-file /protected/rockingest-release.env \
  -f ops/production/compose.yaml \
  --profile codex-review --profile auto-patch \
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
