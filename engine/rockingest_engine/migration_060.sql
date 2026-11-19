-- The legacy climb workflow is retired (user, 2026-11-19: "retire the old pipeline"). Every source runs the
-- climb-requirements workflow, and a guidebook file also reads its verified outline. Any source still on the
-- legacy value moves with the same audited transition as climb_workflow_rollout; maintenance discovers its
-- climbs. Intake gives every new source the climb-requirements workflow explicitly. The column default and
-- the 'legacy' value remain only for test fixtures that keep another source out of climb work.
WITH moved AS (
  UPDATE sources SET climb_workflow='requirements-v1',
    structure_policy=CASE WHEN kind='file' AND scope IS DISTINCT FROM 'attachment' THEN coalesce(structure_policy,'guide-outline-v1')
      ELSE structure_policy END
  WHERE climb_workflow='legacy' AND retired_at IS NULL RETURNING id)
INSERT INTO audit(actor_id,action,resource_id,details)
SELECT NULL,'rocksuite.climb_workflow_changed',id,jsonb_build_object('requestId','migration-060-retire-legacy-workflow',
  'before',jsonb_build_object('policy','legacy','subjects',NULL),'after',jsonb_build_object('policy','requirements-v1','subjects',NULL),
  'changed',true,'applied',true) FROM moved;
INSERT INTO engine_schema(version) SELECT 60 WHERE NOT EXISTS(SELECT 1 FROM engine_schema WHERE version=60);
