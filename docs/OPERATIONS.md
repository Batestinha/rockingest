# Operations Runbook

## Start and Health Check

Run the app from the repository root:

```bash
docker compose up -d --build
```

Expected services:

- `db`: Postgres/PostGIS, healthy before the API starts.
- `api`: Fastify API on port `4100`.
- `worker`: ingestion worker.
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
docker compose logs --tail 120 console
docker compose logs --tail 120 tailscale
```

Safe-mode pauses are logged by the API scheduler and worker. A pause is expected when `automation.safeModeEnabled=true` or host pressure exceeds the configured thresholds.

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

## Backup and Restore

Back up both Postgres and local object storage. The database contains review decisions, runtime settings, campaign state, candidates, and canonical records. `storage/` contains source documents, rendered pages, artifacts, and local review exports.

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
- Upload, ingest, review, and promote API paths work manually.
- The original PDF convergence campaign is `passed`.
- No `eligible` high-severity parser gaps remain without an explicit `patching`, `merged`, `rejected`, or `superseded` decision.
- Secrets live in runtime settings or local env files, not in git.
