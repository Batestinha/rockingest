-- Read-only, repeat-safe preflight and postflight for the two operator indexes.
-- Run with psql -X -v ON_ERROR_STOP=1. A valid identical index reports present;
-- an absent index reports absent; an invalid or different same-name object errors.
SET lock_timeout = '2s';
SET statement_timeout = '5s';
DO $$ DECLARE entry record; BEGIN
  FOR entry IN
    SELECT expected.name,expected.definition,c.oid,i.indexrelid,i.indisvalid,i.indisready,i.indislive
    FROM (VALUES
      ('facts_source_map_decision_scope',
       'CREATE INDEX facts_source_map_decision_scope ON public.facts USING btree (version_id, id) WHERE (subject_kind = ANY (ARRAY[''region''::text, ''area''::text, ''sector''::text]))'),
      ('source_fact_revisions_created_at_brin',
       'CREATE INDEX source_fact_revisions_created_at_brin ON public.source_fact_revisions USING brin (created_at) WITH (pages_per_range=''32'')')
    ) expected(name,definition)
    LEFT JOIN pg_class c ON c.oid=to_regclass('public.'||expected.name)
    LEFT JOIN pg_index i ON i.indexrelid=c.oid
  LOOP
    IF entry.oid IS NOT NULL AND
       (entry.indisvalid IS DISTINCT FROM TRUE OR entry.indisready IS DISTINCT FROM TRUE
        OR entry.indislive IS DISTINCT FROM TRUE
        OR pg_get_indexdef(entry.indexrelid) IS DISTINCT FROM entry.definition) THEN
      RAISE EXCEPTION 'index % exists but is invalid or differs from the reviewed definition',entry.name;
    END IF;
  END LOOP;
END $$;
SELECT expected.name,CASE WHEN to_regclass('public.'||expected.name) IS NULL THEN 'absent' ELSE 'present' END status
FROM (VALUES ('facts_source_map_decision_scope'),('source_fact_revisions_created_at_brin')) expected(name)
ORDER BY expected.name;
