-- Performance-only BRIN for the slow monitor's recent fact revision window.
-- Run only in the separately admitted index maintenance lane, without BEGIN.
-- An interrupted create can leave an invalid name: first run
-- read-indexes-check.sql and stop on any mismatched/invalid definition.
SET lock_timeout = '2s';
CREATE INDEX CONCURRENTLY source_fact_revisions_created_at_brin
    ON public.source_fact_revisions USING brin (created_at) WITH (pages_per_range=32);
