ALTER TABLE parser_gap_clusters
  ADD COLUMN fixture_readiness text NOT NULL DEFAULT 'pending' CHECK(fixture_readiness IN('pending','ready','blocked')),
  ADD COLUMN fixture_evidence_digest text,
  ADD COLUMN fixture_review_digest text;
ALTER TABLE auto_patch_runs ADD COLUMN superseded_by uuid REFERENCES auto_patch_runs(id),
  ADD COLUMN fixture_evidence_digest text;

-- Reconcile only unstarted duplicate intents. Deployed/active work and historical
-- attempts are retained. An ambiguous active cluster makes the migration fail.
WITH ranked AS (
  SELECT id,first_value(id) OVER(PARTITION BY cluster_id ORDER BY (status<>'queued') DESC,created_at,id) keeper,
    row_number() OVER(PARTITION BY cluster_id ORDER BY (status<>'queued') DESC,created_at,id) n
  FROM auto_patch_runs WHERE status NOT IN('failed','cancelled','merged','rolled_back')
), superseded AS (
  UPDATE auto_patch_runs r SET status='cancelled',superseded_by=ranked.keeper,
    error_message='superseded_duplicate_repair_intent',completed_at=now(),updated_at=now()
  FROM ranked WHERE r.id=ranked.id AND ranked.n>1 AND r.status='queued'
  RETURNING r.id,r.cluster_id,r.superseded_by
)
INSERT INTO codex_runtime_events(workload,event_type,status,error_code,details_json)
 SELECT 'parser_patch','failure','failed','superseded_duplicate_repair_intent',
   jsonb_build_object('autoPatchRunId',id,'clusterId',cluster_id,'supersededBy',superseded_by) FROM superseded;

UPDATE codex_jobs j SET input_json=jsonb_set(j.input_json,'{autoPatchRunId}',to_jsonb(r.superseded_by::text)),updated_at=now()
 FROM auto_patch_runs r WHERE j.workload='parser_patch' AND j.state IN('queued','rate_limited')
   AND j.input_json->>'autoPatchRunId'=r.id::text AND r.superseded_by IS NOT NULL;
CREATE UNIQUE INDEX one_live_auto_patch_per_cluster ON auto_patch_runs(cluster_id)
  WHERE status NOT IN('failed','cancelled','merged','rolled_back');

CREATE FUNCTION rockingest_invalidate_gap_fixtures() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP='UPDATE' AND (to_jsonb(NEW)-'updated_at')=(to_jsonb(OLD)-'updated_at') THEN RETURN NEW; END IF;
  UPDATE parser_gap_clusters SET fixture_readiness='pending'
    WHERE id=CASE WHEN TG_OP='DELETE' THEN OLD.cluster_id ELSE NEW.cluster_id END;
  RETURN COALESCE(NEW,OLD);
END $$;
CREATE TRIGGER parser_gap_fixture_changed AFTER INSERT OR UPDATE OR DELETE ON parser_gap_evidence
  FOR EACH ROW EXECUTE FUNCTION rockingest_invalidate_gap_fixtures();

CREATE FUNCTION rockingest_invalidate_page_fixtures() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_TABLE_NAME='source_pages' THEN
    IF (NEW.text_content,NEW.artifact) IS NOT DISTINCT FROM (OLD.text_content,OLD.artifact) THEN RETURN NEW; END IF;
    UPDATE parser_gap_clusters SET fixture_readiness='pending'
      WHERE id IN(SELECT cluster_id FROM parser_gap_evidence WHERE source_page_id=NEW.id);
  ELSIF NEW.artifact_type='ocr_adjudicated_page_v1' THEN
    UPDATE parser_gap_clusters SET fixture_readiness='pending'
      WHERE id IN(SELECT cluster_id FROM parser_gap_evidence WHERE source_page_id=NEW.source_page_id);
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER parser_gap_page_changed AFTER UPDATE OF text_content,artifact ON source_pages
  FOR EACH ROW EXECUTE FUNCTION rockingest_invalidate_page_fixtures();
CREATE TRIGGER parser_gap_artifact_changed AFTER INSERT ON extraction_artifacts
  FOR EACH ROW EXECUTE FUNCTION rockingest_invalidate_page_fixtures();
CREATE INDEX parser_gap_fixture_pending ON parser_gap_clusters(created_at,id) WHERE fixture_readiness='pending';
