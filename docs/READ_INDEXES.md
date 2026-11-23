# Source-map and recent-revision read indexes

The fresh Rockingest engine schema provisions two read-only performance indexes on zero-byte heaps:

- `facts_source_map_decision_scope`: btree `(version_id, id)` on `public.facts`, restricted to region, area and sector facts.
- `source_fact_revisions_created_at_brin`: BRIN `created_at`, `pages_per_range=32`, on `public.source_fact_revisions`.

`engine/rockingest_engine/schema.sql` runs only on a new engine database or the historical pre-57 bootstrap path. It validates an existing same-name index's exact PostgreSQL 16 definition and readiness. It creates a missing index only when `pg_relation_size` of its table is **zero**. A populated restore or older engine database never starts a heavy index build through ordinary startup. No schema-version bump or startup maintenance job is introduced; migration 072 belongs to the guidebook grouping change.

For a populated database, run `ops/engine/read-indexes-check.sql` in a read-only `psql -X -v ON_ERROR_STOP=1` session. Each line is `present` or `absent`; a same-name invalid or different index is an error. When both are `present`, stop: do not rebuild. When either is `absent`, use the separately admitted maintenance lane, the host's guarded build/resource/lock checks, and one autocommit session per missing index:

- `ops/engine/source-map-decision-facts-index.sql` for the facts index.
- `ops/engine/factflap-revisions-index.sql` for the BRIN index.

Both operator scripts use `CREATE INDEX CONCURRENTLY` without `IF NOT EXISTS`. Re-run the read-only checker after each creation. If an interrupted creation leaves an invalid index, stop and review the exact catalog and lease before a separately authorized `DROP INDEX CONCURRENTLY` and retry. Never hide an invalid index behind `IF NOT EXISTS`. The operator scripts are source definitions, not permission to start maintenance while services or another storage lease are active. Restore/replay should preserve valid matching indexes; otherwise use this same enrollment path.
