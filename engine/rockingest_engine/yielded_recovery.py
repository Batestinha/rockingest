"""Historical omission wait records and their recorded consumers."""

YIELDED = 'rocksuite.recheck_pending'
BUSY = 'recheck_work_in_progress'


def restore(db, roots):
    db.execute("""WITH history AS MATERIALIZED (
        SELECT root.id root,root.version_id,a.details,a.created_at,
            coalesce(a.details#>>'{sharedOmission,assessmentId}',a.details->>'requestId') reading
        FROM interpretation_units root CROSS JOIN LATERAL (SELECT details,created_at FROM audit
            WHERE resource_id=root.id AND action=%s AND details->>'code'=%s
            AND NOT details ? 'omission' OFFSET 0) a WHERE root.id=ANY(%s::uuid[])),
        candidates AS MATERIALIZED (
        SELECT h.*,q.id assessment, coalesce(h.details->'sharedOmission'->>'climbId','') member,
            CASE WHEN h.details ? 'sharedOmission' OR q.input#>>'{climb,kind}' IN ('SECTOR','AREA','REGION')
                THEN '' ELSE coalesce(q.input#>>'{climb,id}','') END climb_id,
            CASE WHEN h.details ? 'sharedOmission' THEN h.details#>'{sharedOmission,kinds}'
                ELSE (SELECT jsonb_agg('omission:'||element) FROM jsonb_array_elements_text(q.input->'elements') element) END kinds
        FROM history h JOIN units u ON u.id=CASE WHEN h.reading ~* '^[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}$'
            THEN h.reading::uuid END AND u.version_id=h.version_id AND u.kind IN ('climb_assess','climb_verify_absence')
        JOIN units q ON q.version_id=u.version_id AND q.kind='climb_assess' AND q.input_key=u.input_key)
        INSERT INTO climb_recovery_waits(root_id,assessment_id,climb_id,member,kind,request_id,pending_key,requested_at)
        SELECT DISTINCT ON (c.root,c.assessment,c.climb_id,c.member,k.kind)
            c.root,c.assessment,c.climb_id,c.member,k.kind,c.details->>'requestId',
            coalesce(c.details->>'key',c.details->>'requestId'),c.created_at
        FROM candidates c CROSS JOIN LATERAL jsonb_array_elements_text(c.kinds) k(kind)
        WHERE c.details->>'requestId' IS NOT NULL AND EXISTS (SELECT 1 FROM (
            SELECT version_id,kind,input,resource_key FROM climb_requirements
            WHERE work_ids @> ARRAY[c.assessment] AND state='pending' OFFSET 0) r
            WHERE r.version_id=c.version_id AND r.kind=k.kind AND (c.member='' OR r.input->>'climbId'=c.member)
            AND (c.climb_id='' OR r.resource_key=c.climb_id))
        AND NOT EXISTS (SELECT 1 FROM audit done WHERE done.resource_id=c.root
            AND done.action='interpretation.claim_recheck_requested' AND done.details->>'requestId'=c.details->>'requestId')
        ORDER BY c.root,c.assessment,c.climb_id,c.member,k.kind,c.created_at DESC
        ON CONFLICT DO NOTHING""", (YIELDED, BUSY, roots))


def settled(db, req):
    """Retire a page interest once every omission in its recorded scope is settled."""
    db.execute("""DELETE FROM climb_recovery_waits t WHERE t.assessment_id=ANY(%s::uuid[]) AND t.kind=%s
        AND (t.climb_id='' OR t.climb_id=%s) AND (t.member='' OR t.member=%s)
        AND NOT EXISTS (SELECT 1 FROM climb_requirements r WHERE r.work_ids @> ARRAY[t.assessment_id]
            AND r.kind=t.kind AND (t.climb_id='' OR t.climb_id=r.resource_key)
            AND (t.member='' OR t.member=r.input->>'climbId') AND r.state NOT IN ('absent','verified'))""",
        (req['work_ids'], req['kind'], req['resource_key'], req['input'].get('climbId')))
