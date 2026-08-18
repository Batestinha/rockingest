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
