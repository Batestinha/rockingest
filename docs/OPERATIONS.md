# Operations Runbook

## Start and Health Check

For local development and candidate-image preparation, run the app from the
repository root:

```bash
cp .env.example .env
# Replace all three database passwords with distinct URL-safe random secrets
# of at least 32 characters before first use.
mkdir -p storage
chmod 0750 storage
sudo setfacl -m u:0:rx,u:10001:rwx,d:u:0:rx,d:u:10001:rwx storage
./ops/web_capture/prepare-storage.sh
docker compose up -d --build
```

Never use that build command for a release or cutover. Release launch is
manifest-gated as described below.

Postgres has no host-published port. The API and console bind loopback only,
and both browser-facing containers run as UID/GID 10001 with read-only root
filesystems, no Linux capabilities, and `no-new-privileges`. Before every
start, verify `storage/` is a real directory (not a symlink), is owned by the
reviewed checkout operator, and has ACL-mask mode `0770` after installing the
access/default ACL that grants UID 10001 `rwx` and grants UID 0 only `r-x` for
the capability-free review controllers. The API and ingestion worker both run
as 10001:10001; the checkout
operator can therefore prepare the separate web-capture subtree before the
containers start. For retained storage, take a `tar --acls --xattrs` backup,
inventory existing ACLs, then grant UID 10001 `rwX` and UID 0 `rX` on existing
paths, with matching default `rwx`/`r-x` ACLs on directories. Do not recursively
chown or chmod evidence.

The database has three explicit authority levels. `climbing` is the bootstrap
superuser and is used only inside the database container for initialization,
extension installation, credential rotation, and break-glass recovery.
`climbing_migrator` is a non-superuser one-shot schema owner. The `migrate`
service applies the hash-sealed migration ledger and reconciles grants, then
exits. Every long-lived API, parser, capture, patch, and review process uses
only `climbing_runtime`, which cannot create schema objects, use temporary
tables, inspect either migration ledger, or update/delete immutable Catalog
publication evidence.

For a fresh data directory, the Postgres entrypoint creates these roles and
pre-installs the four reviewed extensions before `migrate` runs. Never put the
bootstrap or migrator URL in a long-lived service or host automation setting.

For an existing `db-data` volume from the former single-role release, changing
the `.env` file does not create or rotate roles. This conversion is an offline
cutover. First quiesce every writer for the complete verified DB+storage backup
window described below. Perform that first backup from the retained legacy
checkout, before changing `.env` or recreating `db`, with
`CLIMBING_INGEST_BACKUP_DATABASE_ROLE=climbing`; the backup command then uses
the old container's existing `POSTGRES_PASSWORD` and does not assume the
migrator role already exists. Preserve the old `.env`, checkout, and backup
evidence. If the existing `schema_migrations` ledger is filename-only, complete
the separately
approved migration-ledger adoption below first, while the retained legacy
`climbing` credential still owns the application objects. Do not reverse those
two adoption steps. Then add
the three new distinct secrets to `.env`, recreate only `db` so the adoption
script receives them, and run the one-shot transaction:

```bash
docker compose stop api worker web_capture auto_patch codex_runtime_review codex_candidate_review
docker compose up -d --no-deps db
docker compose exec -T db /usr/local/bin/adopt-climbing-ingest-roles
docker compose run --rm migrate
docker compose exec -T db psql -U climbing -d climbing_guide_ingest -v ON_ERROR_STOP=1 \
  -c "SELECT rolname, rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls FROM pg_roles WHERE rolname IN ('climbing','climbing_migrator','climbing_runtime') ORDER BY rolname"
npm run test:database-roles
```

The adoption transaction keeps extension/database/schema ownership with the
bootstrap role, transfers only non-extension application objects to the
migrator, rotates the bootstrap credential, and creates the runtime role. It
fails rather than guessing after a partial prior conversion. Do not run the
fresh-install init script manually against an existing volume. Do not start a
long-lived client unless `migrate` and the database-role contract both pass.
If the adoption transaction fails, keep all writers stopped and investigate;
do not bypass it or restore by overlaying the old storage tree.

The storage preparation is non-destructive: it creates or validates only
`storage/web-capture` and never changes permissions on the wider `storage/`
tree. The capture container starts with only `SETUID`/`SETGID`, adopts that
directory's numeric owner, clears supplementary groups, and then runs the
worker with no effective capabilities. Files use ordinary shared-readable
0644/0755 modes so the ingestion worker can consume immutable snapshots.

If an older installation has a root-owned `storage/web-capture`, stop the
capture worker, back up storage, and assign only that subtree to the intended
non-root host account. Do not recursively chmod the shared storage root or
delete existing capture evidence. Re-run `prepare-storage.sh` before starting
the service.

### Codex automation identity and credentials

The three Codex automation services are disabled unless the `auto-patch`
profile is selected. Their controller processes run as container root with a
small explicit capability set solely to create/reap UID-10002 subprocesses;
review controllers traverse retained storage only through its exact UID-0
read ACL, and the auto-patch controller receives write access to the reviewed
Git metadata bind. Every Codex/model process runs as the distinct 10002:10002
identity with no supplementary groups. Private PID namespaces,
`no-new-privileges`, `CAP_KILL`, and whole-UID cleanup ensure no helper survives
an invocation. Every disposable credential home lives on a bounded `/tmp`
tmpfs (the separate auto-patch work volume is mounted only at its reviewed
subpath), so a container crash cannot retain credentials in an image layer.
Generated parser verification additionally receives a fresh
disposable tree per command, no controller secrets, no network or process-
namespace escape syscalls, and read-only dependency inputs.

Do not mount the operator's ordinary Codex HOME directly into a model process.
With all automation services stopped, stage one minimal controller-only copy
of `auth.json`:

```bash
sudo ops/codex/prepare-runtime-auth.sh \
  "${CODEX_HOST_HOME:-$HOME/.codex}" \
  /run/topomare/climbing-ingest
```

The script rejects symlinks, hard links, group/other-readable input,
unexpected target entries, oversized or missing auth, and non-root execution.
It creates one root-owned mode-0400 controller copy. Every controller copies
that input into a disposable UID-10002 Codex HOME for one invocation and
destroys it before returning to trusted controller work. All jobs use strict
inline permission profiles that deny model-tool access to the disposable
`CODEX_HOME`, ignore operator config, disable tool network, and keep the
controller's own OpenAI transport separate from model tool authority.

Set `CODEX_CONTROLLER_HOST_HOME` only if the staged directory differs from the
default in `.env.example`. Compose uses the shared SELinux `z` label and
`create_host_path: false`, so all three read-only controller mounts can coexist
and a missing preparation step fails instead of silently creating an empty or
wrongly owned directory. Verify before launch:

```bash
stat -c '%u:%g:%a %n' \
  /run/topomare/climbing-ingest/codex-controller/auth.json
# exact: 0:0:400
```

At cutover, add `--profile auto-patch` to the manifest-wrapped Compose command
when automation is approved, while retaining `--no-build --pull never`; do not
invoke raw Compose. Never restore the removed checkout source or
`apps/api/dist` bind mounts: mutable host files must not override the sealed
automation image.

Expected services:

- `db`: Postgres/PostGIS, healthy before the API starts.
- `api`: Fastify API on port `4100`.
- `worker`: ingestion worker.
- `web_capture`: monitored website discovery and immutable snapshot worker.
- `web`: immutable static review-workbench image.
- `console`: Caddy on loopback `${WEB_PORT:-5174}` with the exact public browser API allowlist and web proxy.
- optional profile `auto-patch`: isolated patch, runtime-review, and
  candidate-review controllers with UID-10002 Codex subprocesses.

Verify the app:

```bash
curl -fsS http://localhost:4100/health
curl -fsS http://localhost:5174/
docker compose ps
```

The API health response should be `{"ok":true}` and the console should return the review-workbench HTML. A request such as `GET /api/documents` through the console must return 404; legacy/operator APIs are loopback-only.

## Logs

Use service-scoped logs first:

```bash
docker compose logs --tail 120 api
docker compose logs --tail 120 worker
docker compose logs --tail 120 web_capture
docker compose logs --tail 120 web
docker compose logs --tail 120 console
```

Safe-mode pauses are logged by the API scheduler and worker. A pause is expected when `automation.safeModeEnabled=true` or host pressure exceeds the configured thresholds.

## Monitored Website Sources

Website checks are queued through `/api/web-sources/:id/checks` or by the source's `checkIntervalMinutes`. Pausing a source prevents new scheduled checks; archiving it also cancels queued checks. Neither action deletes completed snapshots or review evidence.

Processing checks hold a renewable lease. If the capture process or host stops unexpectedly, an expired lease is reclaimed up to `WEB_CAPTURE_MAX_CHECK_ATTEMPTS`; stale work therefore cannot permanently block monitoring. Successful unchanged checks retain a manifest-backed observation but do not duplicate a ZIP or queue another ingestion run.

Inspect a source and its most recent capture state:

```bash
curl -fsS http://localhost:4100/api/web-sources/<source-id>
curl -fsS http://localhost:4100/api/web-sources/<source-id>/checks
curl -fsS 'http://localhost:4100/api/web-sources/<source-id>/changes?reviewStatus=pending'
docker compose logs --tail 120 web_capture
```

Crawler scope is fail-closed. Page traversal is limited to the start host and explicit `allowedHosts`; cross-origin images or documents require separate `allowedAssetHosts`. All hosts must resolve only to public addresses, redirects are revalidated, nonstandard ports and URL credentials are rejected, response/page/asset byte limits are enforced, and each origin's `robots.txt` is consulted. Do not broaden an allowlist merely to make a failing crawl pass; verify the site owns or intentionally references the host first.

`sourceRights` defaults to `unknown` and must be reviewed according to local use and source terms. Captures currently use server-rendered HTML only and do not execute JavaScript.

Meaningful page or asset changes create a new immutable source document and ingestion run. Review the resulting web change records and ordinary candidates independently. Approval of a web change records an operator decision only; it never promotes or edits canonical climbing data.

## Automation Safe Mode

Safe mode gates background autonomous work before it claims new work. Manual review, settings edits, uploads, and explicit operator actions remain available.

Before clearing safe mode:

```bash
uptime
free -m
docker stats --no-stream
```

Only clear safe mode after current load and memory are stable and the previous overload cause is understood. Clear it from the Settings page or with the runtime settings API:

```bash
curl -fsS -X PUT http://localhost:4100/api/runtime-settings/automation.safeModeEnabled \
  -H "content-type: application/json" \
  -d "{\"value\":false,\"sensitivity\":\"plain\"}"
curl -fsS -X PUT http://localhost:4100/api/runtime-settings/automation.safeModeReason \
  -H "content-type: application/json" \
  -d "{\"value\":\"\",\"sensitivity\":\"plain\"}"
```

Keep autonomous campaign `autoRunEnabled` and the `auto-patch` profile off unless the host has spare CPU, memory, and a configured patch provider.

## Parser Gap Closure

Eligible parser gaps are patch candidates. After a convergence campaign passes and a cluster is no longer actionable, mark it `superseded` through the parser gaps API. Use `rejected` only when the evidence is invalid or intentionally out of scope. Use `merged` only when a patch for the cluster has landed.

The app blocks manual status changes while a gap is in `patching` or `pr_opened`; finish, cancel, or roll back the patch run first.

## Catalog Proposal Submission

Production Compose fixes Central transport to exact internal origin
`http://topomare-central-api:3200`. Only the climbing-ingest API joins the
external, internal-only `topomare-browser-control` network created by the
Central release; Central publishes that alias only from its API container.
Start Central first and verify this network/alias before starting ingest. The
sole browser origin remains `https://rockingest.topomare.de`; no browser can
address the internal transport. `TOPOMARE_API_TIMEOUT_MS` bounds each Central
request to 500–30000 ms (default 5000). Local tests may still supply an exact
credential-free HTTPS transport origin.

Open the console, sign in through Topomare, inspect the visible source and extraction evidence, apply the Final Stamp, search the canonical Catalog for the exact update target and hierarchy parent, choose visibility, and confirm the immutable submission. There is no supported curl/bearer or raw-JSON browser workflow.

Crags and sectors additionally require `parentCatalogEntityId`; boulder problems require `boulderCatalogEntityId`. Updates require both `targetCatalogEntityId` and `baseCatalogVersion`. The reviewed name, grade, and description are derived from the final-stamped payload and cannot be caller-authored at this boundary.

Central is the confidential OIDC BFF. Its Secure cookies are host-only on the canonical public origin. POST logout, Final Stamp, and Catalog submission require the readable `__Host-topomare-csrf` cookie to match `X-Topomare-CSRF` and require the exact request Origin. The ingest proxy removes browser Authorization and forwards only the eight versioned Central mappings declared in `CLIMBING_INGEST_BROWSER_SESSION_BOUNDARY_V1`; Caddy blocks every other public API path. The raw Catalog mapping is not an authoring boundary: it accepts only a canonical envelope that already has an exact immutable local snapshot and submission receipt. Initial submission and lost-response recovery can run only through the local Final Stamp service.

Before opening a local transaction, the API asks Central for the strict v1 ACTIVE-account and effective-`climbing_ingest.submit` projection, then derives the actor UUID from that response. Only then does it seal the exact envelope, source-document digest, page/artifact digests, extraction metadata, citations, final decision, and mapping selection. Replays use the same central idempotency key and must match the immutable local snapshot and receipt, including recovery when Central persisted the proposal but its response was lost.

Before release, verify the cross-repository route/cookie declaration against the exact reviewed Central source:

```bash
TOPOMARE_PLATFORM_ROOT=/absolute/path/to/topomare-platform \
  npm run test:topomare-browser-contract
```

## Migration ledger integrity and legacy adoption

The steady migration runner owns `public.schema_migrations` outside the numbered migration sequence. No file under `db/migrations/` may create, alter, or write that table. The runner:

- reads every directory entry in deterministic filename order and rejects invalid names, gaps, duplicate versions, symbolic links, non-regular files, or invalid UTF-8;
- hashes the exact file bytes with SHA-256, without decoding/re-encoding or normalizing newlines;
- takes one session advisory lock before loading the manifest and holds it through ledger inspection and every migration;
- accepts only a strict hashed receipt prefix whose filenames and lowercase 64-hex digests exactly match disk; and
- commits each new numbered SQL file and its receipt in one transaction.

An absent ledger or a genuinely empty legacy ledger can be made strict safely. Any nonempty ledger with no `sha256` column, a null digest, a changed digest, an unknown/missing receipt, or invalid append-only guards stops startup before numbered SQL runs. There is no automatic backfill or compatibility mode.

### One-time offline adoption of a populated filename-only ledger

Backfilled hashes are an operator attestation about the reviewed files on disk, not proof of which historical bytes an old runner executed. Adoption therefore requires an offline, database-specific plan and a separate exact approval artifact. Perform it once per target database:

1. Stop every API instance, deployment restart loop, one-off migration job, and old migration runner that can reach the database. The new advisory lock cannot serialize an already-running legacy runner that does not take that lock.
2. Take and verify a database backup. Keep the deployed application and migration files unchanged until adoption completes.
3. From the exact release checkout, install dependencies. On an already split
   database, use the dedicated `climbing_migrator` owner. On a former
   single-role database, that role does not exist yet and cannot be created
   before this adoption; while every writer remains stopped, explicitly use
   the retained legacy `climbing` owner for this one plan/apply only. Complete
   role adoption immediately afterward and never reuse the bootstrap URL for
   steady migration or application work. Require verified TLS
   (`sslmode=verify-full`) for a remote database. Inject the one-shot URL from
   a secret manager or read it without shell-history exposure; do not type it
   on a command line. The command intentionally ignores `DATABASE_URL` and all
   application configuration:

   ```bash
   (
     trap 'unset CLIMBING_INGEST_MIGRATION_DATABASE_URL' EXIT HUP INT TERM
     read -rsp 'Migration database URL: ' CLIMBING_INGEST_MIGRATION_DATABASE_URL
     echo
     export CLIMBING_INGEST_MIGRATION_DATABASE_URL
     npm run db:migration-ledger:adopt -- plan --output migration-ledger-plan.json
   )
   ```

   The output file is mode `0600`, canonical JSON. It contains a credential-free database fingerprint (cluster system identifier, database OID/name, and server version), the exact legacy filename/timestamp inventory, and the ordered raw-byte manifest. The command prints its plan and manifest digests but never the database URL.
4. Review the database identity, every legacy receipt, every filename, byte size, and digest against the release and backup evidence. Create `migration-ledger-approval.json` with exactly the following sorted keys, two-space JSON indentation, and one final newline. Replace only the three marked values; never put a URL, password, token, or other credential in either artifact:

   ```json
   {
     "acknowledgement": "I verified the plan, stopped every application and legacy migration runner, and approve the exact database-specific adoption identified by approvedPlanSha256.",
     "action": "approve-climbing-ingest-migration-ledger-adoption",
     "approvedAt": "<UTC timestamp from new Date().toISOString()>",
     "approvedPlanSha256": "<exact planSha256 printed by the plan command>",
     "formatVersion": 1,
     "operator": "<stable-operator-id>"
   }
   ```

   The operator identifier may contain only letters, digits, `.`, `_`, `@`, or `-`. Compute the digest of the exact approval bytes:

   ```bash
   sha256sum migration-ledger-approval.json
   ```

5. Apply the exact artifacts, supplying the lowercase digest printed by `sha256sum`:

   ```bash
   (
     trap 'unset CLIMBING_INGEST_MIGRATION_DATABASE_URL' EXIT HUP INT TERM
     read -rsp 'Migration database URL: ' CLIMBING_INGEST_MIGRATION_DATABASE_URL
     echo
     export CLIMBING_INGEST_MIGRATION_DATABASE_URL
     npm run db:migration-ledger:adopt -- apply \
       --plan migration-ledger-plan.json \
       --approval migration-ledger-approval.json \
       --approval-sha256 <approval-sha256>
   )
   ```

   Apply takes the same session advisory lock as normal startup, begins a transaction, takes `ACCESS EXCLUSIVE` on the ledger, reloads the disk manifest and live database plan, and requires byte-for-byte equality with the approved plan. Only then does it backfill digests, enforce exact receipt constraints and append-only guards, and store the exact plan and approval bytes plus their digests in immutable `public.schema_migration_adoptions` evidence. Any changed file, receipt, database identity, plan, approval, or evidence row rolls the whole transaction back. Reapplying the same unchanged plan and approval is idempotent.
6. Retain both credential-free artifacts and the command output with the backup/release evidence. The command subshell has already removed the dedicated URL. Remove local artifact copies if the release evidence store owns them. On a former single-role volume, now complete the role-adoption procedure in **Start and Health Check**; it transfers the newly strict ledger and immutable adoption evidence to `climbing_migrator`, and preinstalls `pgcrypto` under the bootstrap owner before that migrator applies migration 023. On an already split database, proceed directly. In either case, use the one-shot migrator rather than the host runtime URL:

   ```bash
   docker compose run --rm migrate
   ```

If adoption refuses, do not edit the ledger or bypass its guards. Preserve the database, artifacts, release checkout, and error text for investigation. Generate a new plan only after understanding and approving the changed state.

Migration `023_catalog_proposal_source_evidence.sql` deliberately refuses to run if migration 022 already contains snapshot rows: the missing relation bindings and exact JSON bytes cannot be guessed safely. Before releasing a build containing migration 023, run this preflight against every target database and retain its output with the release evidence:

```bash
docker compose exec -T db psql -U climbing -d climbing_guide_ingest -v ON_ERROR_STOP=1 <<'SQL'
DO $$
DECLARE
  legacy_snapshot_count bigint := 0;
BEGIN
  IF to_regclass('public.catalog_proposal_snapshots') IS NOT NULL THEN
    EXECUTE 'SELECT count(*) FROM public.catalog_proposal_snapshots'
      INTO legacy_snapshot_count;
  END IF;
  IF legacy_snapshot_count <> 0 THEN
    RAISE EXCEPTION
      'migration 023 release blocked: % legacy migration-022 Catalog snapshot rows require a reviewed offline reissue plan',
      legacy_snapshot_count;
  END IF;
  RAISE NOTICE 'migration 023 preflight passed: zero legacy Catalog snapshot rows';
END;
$$;
SQL
```

A nonzero result is a release stop: keep that deployment on its current version, preserve a database backup and row inventory, and design and test a separate offline Catalog reissue procedure. There is no supported in-place replay, row deletion, or guard bypass for that state. A missing table or a zero count is the only supported migration-023 release input.

An `original_only` document deletion commits `metadata.originalDeletedAt` with `originalDeletionStatus: "pending"` before touching storage. Catalog sealing and upload reuse fail closed as soon as that logical marker is durable. Successful byte removal advances the marker to `completed`; a storage failure leaves `pending` and the same deletion request is the idempotent recovery action.

## Exact release image boundary

Build and test candidate images before the deployment window. Once all image
and database/storage rehearsal gates pass, record the exact clean source
commit and five locally available images with `ops/release/image_manifest.py`.
The manifest is external release evidence: do not commit it into the source
commit it identifies, and do not store it beside mutable application secrets.

For a local rehearsal, supply the exact `sha256:...` image IDs that were
tested. The values below are placeholders, not image names or mutable tags:

```bash
python3 ops/release/image_manifest.py record \
  --mode local-rehearsal \
  --output /protected/release-evidence/climbing-ingest-rehearsal-images.json \
  --api-ref sha256:<api-image-id> \
  --web-ref sha256:<web-image-id> \
  --worker-ref sha256:<ingestion-worker-image-id> \
  --web-capture-ref sha256:<web-capture-image-id> \
  --automation-ref sha256:<automation-image-id>
```

For production, first publish the same tested image content and ensure each
digest reference is present locally. Use fully qualified, digest-only
references; tags and `tag@digest` aliases are refused:

```bash
python3 ops/release/image_manifest.py record \
  --mode production \
  --output /protected/release-evidence/climbing-ingest-production-images.json \
  --api-ref registry.example/topomare/climbing-ingest-api@sha256:<registry-digest> \
  --web-ref registry.example/topomare/climbing-ingest-web@sha256:<registry-digest> \
  --worker-ref registry.example/topomare/climbing-ingest-worker@sha256:<registry-digest> \
  --web-capture-ref registry.example/topomare/climbing-ingest-web-capture@sha256:<registry-digest> \
  --automation-ref registry.example/topomare/climbing-ingest-automation@sha256:<registry-digest>
```

`record` refuses a dirty checkout, creates a new mode-0600 canonical JSON file
without overwriting, inspects every reference without pulling, and prints the
detached SHA-256 of the exact manifest bytes. Retain that printed digest in a
separate protected release record. Registry manifest digests and local Docker
configuration image IDs are different identifiers and are both retained.

Immediately before cutover, start from the exact clean commit and make the
manifest path, detached digest, and non-downgradable operator-selected mode
available to the wrapper:

This public-only release permanently retires the former Tailscale sidecar.
Before the first launch from an older Compose deployment, remove the legacy
`climbing-guide-ingest` device in the Tailscale admin console if it is still
registered and retain any separately required audit evidence. The wrapper
then removes the local sidecar container and destroys its `tailscale-state`
and `tailscale-status` named volumes; those node keys and status files are not
part of the application backup and cannot be recovered through this runbook.

```bash
export CLIMBING_INGEST_RELEASE_IMAGE_MANIFEST=/protected/release-evidence/climbing-ingest-production-images.json
export CLIMBING_INGEST_RELEASE_IMAGE_MANIFEST_SHA256=sha256:<detached-manifest-digest>
export CLIMBING_INGEST_RELEASE_MODE=production

python3 ops/release/image_manifest.py verify \
  --manifest "$CLIMBING_INGEST_RELEASE_IMAGE_MANIFEST" \
  --manifest-sha256 "$CLIMBING_INGEST_RELEASE_IMAGE_MANIFEST_SHA256" \
  --mode "$CLIMBING_INGEST_RELEASE_MODE"

python3 ops/release/image_manifest.py run \
  --manifest "$CLIMBING_INGEST_RELEASE_IMAGE_MANIFEST" \
  --manifest-sha256 "$CLIMBING_INGEST_RELEASE_IMAGE_MANIFEST_SHA256" \
  --mode "$CLIMBING_INGEST_RELEASE_MODE" \
  -- docker compose up -d --no-build --pull never --remove-orphans
```

The `run` process repeats all verification, injects the five exact manifest
references into the same child process (overriding shell or `.env` image
values), accepts only the exact Compose-up grammar shown above, and constructs
the actual command with this checkout's absolute `docker-compose.yml` plus the
fixed `climbing-guide-ingest` project name. It rejects caller or `.env`
`COMPOSE_*` controls, renders the full model (including the optional automation
profile), and requires all ten service images to equal the five manifest
references or the pinned PostGIS digest before exec. It never
builds, pulls, tags, or otherwise changes an image. A missing image, changed
local ID, dirty or different source commit, altered manifest, wrong mode,
detached-digest mismatch, model drift, or duplicate/unknown command argument
stops before Compose runs. The external PostGIS image must also already be
present for `--pull never`.

After those checks pass, the wrapper discovers only containers carrying the
exact Compose project/service labels
`climbing-guide-ingest`/`tailscale` and volumes carrying that exact project
label plus the logical names `tailscale-state` or `tailscale-status`. It
inspects every discovered target and verifies the labels again before the
first removal, then force-removes the retired container. The final Compose
model no longer mounts the status volume, but the old API container may still
hold it even while stopped. The wrapper therefore also selects only an exact
project/service-labelled `api` container that actually mounts the discovered
status volume. It removes those stateless mount holders, destroys both
sensitive volumes, and then replaces its process with Compose `up` using
`--remove-orphans`. Any inspection or removal failure stops before new
services start; a retry safely continues the monotonic retirement, and an
already retired installation is a valid no-op.
If this first upgrade was requested with a service subset that omits `api`, the
wrapper adds `api` to that one Compose invocation so the old status-volume
mount is released; subsequent service-scoped releases remain unchanged.
The cleanup does not contact the Tailscale control plane; the stale
device-record removal described above remains an operator action.

### Cleanup-only retirement while ingest remains stopped

If the legacy stack is already stopped but production images or the release
environment are not ready, retire only its local Tailscale material with the
two-step cleanup workflow. This path does not require an image manifest,
inspect an image, render Compose, invoke Compose, or start a service. Remove
the old `climbing-guide-ingest` device in the Tailscale admin console first;
that control-plane action is still separate.

Create the mandatory dry-run plan from the exact clean release commit. The
output must be a new path outside the checkout:

```bash
umask 077
python3 ops/release/image_manifest.py retire-legacy-tailscale-plan \
  --output /protected/release-evidence/climbing-ingest-tailscale-retirement-plan.json
```

The command binds canonical mode-0600 JSON to the clean source commit, local
Docker engine ID, exact stopped resource IDs/names, and an internal payload
digest. It fails if any container bearing the exact
`com.docker.compose.project=climbing-guide-ingest` label is running. Its only
container candidates are one exact-label `tailscale` sidecar and one
exact-label `api` container that mounts the exact legacy status volume. Its
only volume candidates are the exact project-labelled
`climbing-guide-ingest_tailscale-state` and
`climbing-guide-ingest_tailscale-status` volumes. Review the complete plan and
retain the printed `planSha256` separately.

Apply exactly those unchanged targets with both the detached digest and the
literal confirmation sentinel:

```bash
python3 ops/release/image_manifest.py retire-legacy-tailscale-apply \
  --plan /protected/release-evidence/climbing-ingest-tailscale-retirement-plan.json \
  --plan-sha256 'sha256:<exact-plan-file-digest>' \
  --confirm RETIRE_STOPPED_CLIMBING_INGEST_LEGACY_TAILSCALE
```

Apply rechecks the clean commit, plan bytes, Docker engine ID, exact labels,
mounts, names, and stopped state before the first removal. It deliberately
uses non-forced container removal, so a target that starts during the final
check is refused instead of stopped. It never selects the database container,
`db-data`, the bind-mounted `storage/` tree, or another Compose project such as
WABP. Retain the canonical one-line apply result with the plan and digest.

The sidecar node key and status bytes are permanently destroyed and are not
recoverable from the application database/storage backup. Removing the
stopped legacy API container removes only that replaceable container/mount
holder; it does not delete bind-mounted evidence or the database volume. If an
apply stops after a partial Docker failure, do not guess or reuse the stale
plan: inspect the remaining stopped state, create and approve a new plan, and
apply that exact digest.

The auto-patch deployer requires the same three exported variables. After its
fast-forward update it additionally checks that `HEAD` is the exact queued
deployment commit, then enters the same manifest wrapper. A merged patch that
does not yet have a tested image manifest remains undeployed; never re-enable
deployment-time rebuilds to bypass that gate.

## Backup and Restore

The database and `storage/` are one application state. Never dump a live
writer-active database and archive storage at a different point in time.
Never use `pg_restore --clean`, and never extract a backup over an existing
storage tree. Either operation can create database rows whose immutable source
bytes are missing or different.

Before taking the two artifacts, stop every process that can mutate the
database or storage and keep it stopped through the final checksum manifest:

```bash
docker compose stop api worker web_capture auto_patch codex_runtime_review codex_candidate_review migrate
unexpected=$(docker compose ps --services --status running | grep -Ev '^(db|console|web)$' || true)
test -z "$unexpected" || { printf 'writer still running: %s\n' "$unexpected" >&2; exit 1; }
```

Create both artifacts as private partial files, then atomically rename and
hash them. The database container already has the migrator secret; the command
below does not put it in host argv or shell history. The default is the
post-split migrator. For the mandatory pre-split backup described above, export
`CLIMBING_INGEST_BACKUP_DATABASE_ROLE=climbing` while still operating the
retained legacy checkout/container:

```bash
umask 077
export CLIMBING_INGEST_BACKUP_DIR=/protected/release-evidence/climbing-ingest-backup-20260818T000000Z
export CLIMBING_INGEST_BACKUP_DATABASE_ROLE=${CLIMBING_INGEST_BACKUP_DATABASE_ROLE:-climbing_migrator}
case "$CLIMBING_INGEST_BACKUP_DATABASE_ROLE" in
  climbing|climbing_migrator) ;;
  *) printf 'unsupported backup database role\n' >&2; exit 1 ;;
esac
repo_root=$(realpath -e -- "$(git rev-parse --show-toplevel)")
case "$CLIMBING_INGEST_BACKUP_DIR" in
  /*) ;;
  *) printf 'backup directory must be absolute\n' >&2; exit 1 ;;
esac
install -d -m 0700 -- "$CLIMBING_INGEST_BACKUP_DIR"
backup_root=$(realpath -e -- "$CLIMBING_INGEST_BACKUP_DIR")
test ! -L "$CLIMBING_INGEST_BACKUP_DIR"
case "$backup_root/" in
  "$repo_root"/*) printf 'backup directory must be outside the Git worktree\n' >&2; exit 1 ;;
esac
test -z "$(find "$backup_root" -mindepth 1 -print -quit)" || {
  printf 'backup directory must start empty\n' >&2
  exit 1
}

docker compose exec -T \
  -e CLIMBING_INGEST_BACKUP_DATABASE_ROLE="$CLIMBING_INGEST_BACKUP_DATABASE_ROLE" \
  db sh -euc '
  case "$CLIMBING_INGEST_BACKUP_DATABASE_ROLE" in
    climbing) export PGPASSWORD="$POSTGRES_PASSWORD" ;;
    climbing_migrator) export PGPASSWORD="$CLIMBING_INGEST_MIGRATOR_PASSWORD" ;;
    *) exit 78 ;;
  esac
  exec pg_dump --username "$CLIMBING_INGEST_BACKUP_DATABASE_ROLE" \
    --dbname climbing_guide_ingest \
    --format=custom --no-owner --no-privileges \
    --exclude-schema=tiger --exclude-schema=tiger_data --exclude-schema=topology \
    --exclude-table-data=public.spatial_ref_sys
' >"$backup_root/database.dump.partial"
mv "$backup_root/database.dump.partial" "$backup_root/database.dump"

if find storage -xdev -mindepth 1 ! -type f ! -type d -print -quit | grep -q .; then
  printf 'storage contains a symlink or non-regular entry\n' >&2
  exit 1
fi
tar --acls --xattrs --numeric-owner -C . -czf \
  "$backup_root/storage.tar.gz.partial" storage
mv "$backup_root/storage.tar.gz.partial" "$backup_root/storage.tar.gz"

{
  printf 'source_git_commit=%s\n' "$(git rev-parse HEAD)"
  printf 'database_dump_role=%s\n' "$CLIMBING_INGEST_BACKUP_DATABASE_ROLE"
  printf 'release_manifest=%s\n' "$CLIMBING_INGEST_RELEASE_IMAGE_MANIFEST"
  printf 'release_manifest_sha256=%s\n' "$CLIMBING_INGEST_RELEASE_IMAGE_MANIFEST_SHA256"
} >"$backup_root/RELEASE-METADATA"
(
  cd "$backup_root"
  sha256sum database.dump storage.tar.gz RELEASE-METADATA >SHA256SUMS.partial
  mv SHA256SUMS.partial SHA256SUMS
  sha256sum --check SHA256SUMS
)
```

If any command fails, keep writers stopped. A database-only or storage-only
artifact is not a backup. Retain the exact release manifest, detached manifest
digest, source commit, and `SHA256SUMS` with the backup evidence.

Restore only into a newly initialized, empty Postgres data volume and a newly
created empty parent directory. First verify `SHA256SUMS` and reject archive
entries outside `storage/`, absolute paths, `.`/`..` components, symlinks, and
other non-regular entries. Extract with `tar --acls --xattrs --numeric-owner`;
do not overlay. Let the bootstrap entrypoint preinstall the seven reviewed
PostGIS/application extensions and create the two non-superuser roles. Build a
`pg_restore --list` allowlist that comments out exactly those extensions'
CREATE and COMMENT entries and rejects every unexpected extension entry, then
restore with all of these options:

```text
pg_restore --exit-on-error --no-owner --no-privileges \
  --role climbing_migrator --use-list <reviewed-restore-list> \
  --username climbing --dbname climbing_guide_ingest database.dump
```

Before running the migration command on the restored database, verify its
ledger read-only against the exact 23 packaged migration filenames and raw-byte
SHA-256 digests. This ordering matters: running migrations first could mask a
missing tail receipt. Then run the idempotent migrator/grant reconciliation and
verify all of the following while application services remain stopped:

- migration 023 is present and the legacy-migration-022 inventory is zero for
  any target that had not yet installed 023;
- every Catalog snapshot has canonical JSON bytes and matching SHA-256,
  proposal/decision/candidate/run/source/page relations, receipt digest, and
  exact sealed/submitted audit cardinality;
- every database storage reference is a contained regular file beneath the
  restored root, has no symlink component, and matches its recorded SHA-256
  where a digest exists;
- the restored root retains its UID-10001 read/write and UID-0 read-only access/default ACLs, SELinux relabel
  permits the exact API image to read/write/delete a probe, and no wider
  ownership rewrite was used;
- the locked-down exact API image reaches healthy state against the restored
  database and storage before any writer is restarted.

The required non-vacuous disposable rehearsal implements that complete
sequence, including source destruction, empty-target restore, exact ledger
verification before migration, Catalog invariants, referenced-byte hashes,
ACL/SELinux access, and restored API health:

```bash
CLIMBING_INGEST_API_IMAGE=sha256:<exact-tested-api-image-id> \
  npm run test:backup-restore-rehearsal
```

It uses the same PostGIS digest pinned in Compose and rejects overrides. Retain
its successful output with the release evidence. A rehearsal pass does not
authorize restoring over a live volume or shortening the quiescence window.

## V1 Release Checklist

- `npm run typecheck` passes.
- `npm test` passes.
- `npm run test:worker` passes.
- `npm run build` passes without application chunk warnings.
- `npm run test:database-roles` passes for both a fresh database and the reviewed existing-volume adoption path.
- The migration-023 preflight proves zero legacy migration-022 Catalog snapshots on every target and its output is retained.
- The exact API image passes `npm run test:backup-restore-rehearsal`; the output, backup checksums, and release metadata are retained.
- The prepared storage root is non-symlink ACL-mask mode 0770 with reviewed UID-10001 read/write and UID-0 read-only access/default ACLs, and the API→ingestion-worker→review-controller→API storage permission smoke passes.
- Codex auth is staged only as an exact root-owned `0:0:0400` controller source, each invocation uses and destroys a disposable UID-10002 copy, the automation image contains `libseccomp2` and UID/GID 10002, and the root-only process/credential boundary smoke passes.
- The rendered model contains no worker-source or generated API-dist bind mount; all three automation services are confined to the explicit `auto-patch` profile and the exact automation image.
- Postgres has no published host port and no fixed/example credential remains in the rendered Compose model.
- The external release manifest and detached digest verify against the exact clean source commit and all five locally available image IDs.
- The manifest wrapper or the hash-bound cleanup-only apply reports the retired Tailscale sidecar/API mount-holder/state/status volume counts, the exact old resources are absent, and the legacy device record is removed from the Tailscale admin console.
- The manifest-gated `docker compose up -d --no-build --pull never --remove-orphans` starts the default stack without rebuilding or pulling.
- `/health` returns `{"ok":true}`.
- The review workbench loads on `${WEB_PORT:-5174}` through Caddy and only the canonical gateway publishes it.
- The exact eight Central mappings and four review paths (queue, source image, Final Stamp, submit) work; a legacy path such as console `/api/documents` returns 404.
- Canonical login/session/logout, alternate-host rejection, CSRF-negative, permission-revocation, Catalog search, Final Stamp, and proposal replay paths pass.
- Upload and ingest work through the loopback/internal operator API; review, Final Stamp, and authenticated Catalog proposal work through the console.
- A fixture or approved monitored website can complete an initial check, create a frozen snapshot, queue ingestion, and record an unchanged follow-up without another ingestion run.
- The original PDF convergence campaign is `passed`.
- No `eligible` high-severity parser gaps remain without an explicit `patching`, `merged`, `rejected`, or `superseded` decision.
- Secrets live in runtime settings or local env files, not in git.
