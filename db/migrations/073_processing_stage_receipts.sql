-- Checkpoint reads must remain bounded as large sources accumulate receipts.
CREATE INDEX processing_checkpoints_stage_latest_idx
  ON processing_checkpoints(resource_type,resource_id,phase,created_at DESC,id DESC)
  WHERE state='verified';
