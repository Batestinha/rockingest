-- Performance-only index for source_maps.input_digest's exact decision arm.
-- Run in the ordinary separately admitted maintenance lane, without BEGIN.
-- An interrupted create may leave an invalid index. Deliberately reject an
-- existing name; inspect its definition and validity before any retry.
SET lock_timeout = '2s';
CREATE INDEX CONCURRENTLY facts_source_map_decision_scope ON public.facts (version_id, id)
    WHERE subject_kind IN ('region','area','sector');
