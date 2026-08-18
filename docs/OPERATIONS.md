# Operations Runbook

## Start and Health Check

Run the app from the repository root:

```bash
./ops/web_capture/prepare-storage.sh
docker compose up -d --build
```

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

Expected services:

- `db`: Postgres/PostGIS, healthy before the API starts.
- `api`: Fastify API on port `4100`.
- `worker`: ingestion worker.
- `web_capture`: monitored website discovery and immutable snapshot worker.
- `console`: Caddy proxy on `${WEB_PORT:-5174}` with an API proxy and placeholder root response.
- `tailscale`: private console access sidecar.

Verify the app:

```bash
curl -fsS http://localhost:4100/health
curl -fsS http://localhost:5174/
docker compose ps
```

The API health response should be `{"ok":true}` and the console should return the no-UI placeholder response.

## Logs

Use service-scoped logs first:

```bash
docker compose logs --tail 120 api
docker compose logs --tail 120 worker
docker compose logs --tail 120 web_capture
docker compose logs --tail 120 console
docker compose logs --tail 120 tailscale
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

Set `TOPOMARE_API_ORIGIN` to the exact credential-free HTTPS origin of the central Topomare API. `TOPOMARE_API_TIMEOUT_MS` bounds the authenticated request to 500–30000 ms (default 5000). After a human finalizes a Codex candidate proposal, submit a supported candidate with that Topomare user’s short-lived bearer token:

```bash
curl -fsS -X POST \
  "http://localhost:4100/api/codex/candidate-decision-proposals/<final-stamp-id>/catalog-proposal" \
  -H "authorization: Bearer <topomare-user-access-token>" \
  -H "content-type: application/json" \
  -d '{"selection":{"visibility":"MEMBERS"}}'
```

Crags and sectors additionally require `parentCatalogEntityId`; boulder problems require `boulderCatalogEntityId`. Updates require both `targetCatalogEntityId` and `baseCatalogVersion`. The reviewed name, grade, and description are derived from the final-stamped payload and cannot be caller-authored at this boundary.

The API holds no bearer-token copy. Before opening a local transaction, it asks Central for the strict v1 ACTIVE-account and effective-`climbing_ingest.submit` projection, then derives the actor UUID from that response. Only then does it seal the exact envelope, source-document digest, page/artifact digests, extraction metadata, citations, final decision, and mapping selection. Replays use the same central idempotency key and must match the immutable local snapshot and receipt, including recovery when Central persisted the proposal but its response was lost.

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
3. From the exact release checkout, install dependencies and use a dedicated migration owner with only the DDL privileges this schema requires. Require verified TLS (`sslmode=verify-full`) for a remote database. Inject the one-shot URL from a secret manager or read it without shell-history exposure; do not type it on a command line. The command intentionally ignores `DATABASE_URL` and all application configuration:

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
6. Retain both credential-free artifacts and the command output with the backup/release evidence. The command subshell has already removed the dedicated URL. Remove local artifact copies if the release evidence store owns them, and only then restart the new application:

   ```bash
   npm run db:migrate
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

## Backup and Restore

Back up both Postgres and local object storage. The database contains review decisions, runtime settings, campaign state, monitored-source/check/snapshot history, candidates, immutable Catalog submission snapshots/receipts, and historical local climbing rows that are not a publication authority. `storage/` contains source documents, web capture evidence, rendered pages, artifacts, and local review exports.

Database backup:

```bash
docker compose exec -T db pg_dump -U climbing -d climbing_guide_ingest --format=custom > backups/climbing-guide-ingest.dump
```

Storage backup:

```bash
tar -czf backups/climbing-guide-storage.tgz storage
```

Restore database into a stopped or freshly created stack:

```bash
docker compose up -d db
docker compose exec -T db pg_restore -U climbing -d climbing_guide_ingest --clean --if-exists < backups/climbing-guide-ingest.dump
```

Restore storage:

```bash
tar -xzf backups/climbing-guide-storage.tgz
```

## V1 Release Checklist

- `npm run typecheck` passes.
- `npm test` passes.
- `npm run test:worker` passes.
- `npm run build` passes without application chunk warnings.
- `docker compose up -d --build` starts the default stack.
- `/health` returns `{"ok":true}`.
- The console placeholder loads on `${WEB_PORT:-5174}` and `/api/*` proxies correctly.
- Upload, ingest, review, Final Stamp, and authenticated Catalog proposal paths work manually.
- A fixture or approved monitored website can complete an initial check, create a frozen snapshot, queue ingestion, and record an unchanged follow-up without another ingestion run.
- The original PDF convergence campaign is `passed`.
- No `eligible` high-severity parser gaps remain without an explicit `patching`, `merged`, `rejected`, or `superseded` decision.
- Secrets live in runtime settings or local env files, not in git.
