# Authoritative dirty-worktree preservation record

Source path: `/home/sidecar/climbing-guide-ingest`

- HEAD: `f38fcd9f59107aac517ccadcbb66d430e1657bf6`
- HEAD tree: `a751e425e8d77f50a059e675c7246290dc478e55`
- tracked binary diff SHA-256:
  `459ccbc08f526a54510dd108628af1c1f47aa566b2dc5153dd929e93632a4a73`
- extraction status: dirty; left untouched

## Modified tracked paths

```text
.env.example
.gitignore
README.md
apps/api/src/promotion/candidates.test.ts
apps/api/src/promotion/candidates.ts
apps/api/src/routes/documents.ts
apps/api/src/routes/extraction.ts
apps/api/src/routes/runtimeReviews.ts
apps/api/src/routes/trainingCampaigns.ts
apps/api/src/server.ts
docker-compose.yml
docs/OPERATIONS.md
package-lock.json
package.json
packages/core/src/schemas.ts
workers/ingestion/src/climbing_ingest_worker/candidates.py
workers/ingestion/src/climbing_ingest_worker/codex_review.py
workers/ingestion/src/climbing_ingest_worker/db.py
workers/ingestion/src/climbing_ingest_worker/llm.py
workers/ingestion/src/climbing_ingest_worker/main.py
workers/ingestion/src/climbing_ingest_worker/parser_version.py
workers/ingestion/src/climbing_ingest_worker/parsers.py
workers/ingestion/tests/test_candidates.py
workers/ingestion/tests/test_codex_review.py
workers/ingestion/tests/test_llm.py
workers/ingestion/tests/test_parsers.py
```

## Untracked paths

```text
apps/api/src/routes/documents.test.ts
apps/api/src/routes/webSources.test.ts
apps/api/src/routes/webSources.ts
apps/development-mobile/
db/migrations/017_immutable_ingestion_pages.sql
db/migrations/018_monitored_web_sources.sql
db/migrations/019_web_source_citation_provenance.sql
db/migrations/020_web_capture_observation_leases.sql
db/migrations/021_logical_source_document_sha_identity.sql
ops/web_capture/
packages/core/src/schemas.test.ts
storage/web-capture/
workers/ingestion/tests/test_db.py
workers/ingestion/tests/test_main.py
workers/web_capture/
```

The release baseline independently contains the newer web capture, immutable
source, review/candidate, parser, worker, and mobile lineages, and most compared
files were byte-identical. The dirty checkout remains authoritative for any
future reconciliation; no blind overlay was performed.

Dirty-only `apps/api/src/promotion/candidates.ts` was quarantined because it
writes local canonical-shaped tables and conflicts with the Rockingest/RockDB
boundary. Preserving it means preserving the untouched source checkout and
this inventory, not copying it into the standalone runtime. Untracked
`storage/web-capture/` may contain live evidence and was neither inspected
recursively, copied, nor modified.
