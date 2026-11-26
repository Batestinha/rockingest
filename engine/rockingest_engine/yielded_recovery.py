"""Resume the exact omission consumers that yielded to a busy native page."""
from .climb_requirements import current_generation_sql
from .db import audit

YIELDED = 'rocksuite.recheck_pending'
BUSY = 'recheck_work_in_progress'
RETRIED = 'rocksuite.yielded_recovery_retried'
POLICY = 'yielded-recovery-v2'
RETRY_BATCH = 10


def remember(db, root, request_id, key, omission):
    db.execute("""INSERT INTO climb_recovery_waits(root_id,assessment_id,climb_id,member,kind,request_id,pending_key)
        SELECT %s,%s,%s,%s,kind,%s,%s FROM unnest(%s::text[]) AS kinds(kind)
        ON CONFLICT DO NOTHING""", (root, omission['assessmentId'], omission['climbId'], omission['member'],
                                    request_id, key, omission['kinds']))


def handed_to_native(db, root, omission):
    db.execute("""DELETE FROM climb_recovery_waits WHERE root_id=%s AND assessment_id=%s
        AND climb_id=%s AND member=%s AND kind=ANY(%s)""",
        (root, omission['assessmentId'], omission['climbId'], omission['member'], omission['kinds']))


# Older individual requests name the assessment or its verifier. A grouped
# request uses a synthetic request id and names the original assessment separately.
# Look up each page's history by (resource_id,action), regardless of audit age.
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


# Limit each requirement lookup to the assessment's GIN matches before checking
# its edition. Combining both predicates in the index scan rereads all the
# version's requirements for each individual question on a large guide.
CONSUMERS = f"""SELECT w.id FROM (SELECT id,kind,version_id,input,resource_key FROM climb_requirements
        WHERE work_ids @> ARRAY[t.assessment_id] AND state='pending' OFFSET 0) r
    CROSS JOIN LATERAL (SELECT work_id,generation FROM climb_dependencies
        WHERE requirement_id=r.id AND blocking OFFSET 0) d
    JOIN climb_work w ON w.id=d.work_id
    WHERE w.version_id=v.id AND w.source_id=s.id AND r.version_id=v.id AND r.kind=t.kind
    AND (t.climb_id='' OR r.resource_key=t.climb_id) AND (t.member='' OR r.input->>'climbId'=t.member)
    AND d.generation={current_generation_sql('w')} AND w.state IN ('waiting','blocked','pending','running')
    AND (w.retry_at IS NULL OR w.retry_at<=now())
    AND (s.climb_rollout_subjects IS NULL OR w.subject_id=ANY(s.climb_rollout_subjects))"""

DUE_SQL = f"""SELECT t.*, consumers.work_ids FROM climb_recovery_waits t
    JOIN interpretation_units i ON i.id=t.root_id JOIN versions v ON v.id=i.version_id AND v.current
    JOIN sources s ON s.id=v.source_id AND s.retired_at IS NULL AND s.climb_workflow='requirements-v1'
    CROSS JOIN LATERAL (SELECT array_agg(DISTINCT c.id ORDER BY c.id) work_ids FROM ({CONSUMERS}) c) consumers
    WHERE consumers.work_ids IS NOT NULL AND NOT EXISTS (SELECT 1 FROM units busy
        WHERE busy.input->>'interpretationId'=t.root_id::text AND busy.receipt IS NULL)
    AND NOT EXISTS (SELECT 1 FROM climb_source_rebuilds h WHERE h.source_id=s.id AND h.released_at IS NULL)"""
IDENTITY = '(t.root_id,t.assessment_id,t.climb_id,t.member,t.kind)=(%s,%s,%s,%s,%s)'


def settled(db, req):
    """Retire a page interest once every omission in its recorded scope is settled."""
    db.execute("""DELETE FROM climb_recovery_waits t WHERE t.assessment_id=ANY(%s::uuid[]) AND t.kind=%s
        AND (t.climb_id='' OR t.climb_id=%s) AND (t.member='' OR t.member=%s)
        AND NOT EXISTS (SELECT 1 FROM climb_requirements r WHERE r.work_ids @> ARRAY[t.assessment_id]
            AND r.kind=t.kind AND (t.climb_id='' OR t.climb_id=r.resource_key)
            AND (t.member='' OR t.member=r.input->>'climbId') AND r.state NOT IN ('absent','verified'))""",
        (req['work_ids'], req['kind'], req['resource_key'], req['input'].get('climbId')))



def maintain(db):
    from .climb_work import count_wake

    # Transfer ownership atomically to durable climb work. If a page becomes
    # busy again the next real recheck re-arms its own interest. Unrelated
    # completed page jobs cannot consume retries or repeatedly wake the climb.
    waiting = db.execute(DUE_SQL + ' ORDER BY t.requested_at,t.root_id,t.assessment_id,t.climb_id,t.member,t.kind'
                         ' LIMIT %s FOR UPDATE OF t SKIP LOCKED', (RETRY_BATCH,)).fetchall()
    woken = set()
    for item in waiting:
        key = (item['root_id'], item['assessment_id'], item['climb_id'], item['member'], item['kind'])
        ids = item['work_ids']
        locked = db.execute('SELECT id FROM climb_work WHERE id=ANY(%s::uuid[]) ORDER BY id FOR NO KEY UPDATE SKIP LOCKED',
                            (ids,)).fetchall()
        if len(locked) != len(ids):
            continue
        current = db.execute(DUE_SQL + ' AND ' + IDENTITY, key).fetchone()
        if not current or current['work_ids'] != ids:
            continue
        # An already queued invocation will check the newly available page.
        # An invocation already claimed may have passed its receipt check, so
        # leave a successor generation for it even before it marks itself running.
        needed = """CASE WHEN state='running' OR EXISTS (SELECT 1 FROM dbos.workflow_status q
            WHERE q.workflow_uuid='complete-climb:'||w.id||':'||w.queued_generation AND q.status='PENDING')
            THEN w.queued_generation+1 ELSE w.completed_generation+1 END"""
        changed = db.execute(f"""UPDATE climb_work w SET generation={needed},updated_at=now()
            WHERE id=ANY(%s::uuid[]) AND generation<{needed} RETURNING id""", (ids,)).fetchall()
        woken.update(str(r['id']) for r in changed)
        db.execute('DELETE FROM climb_recovery_waits t WHERE ' + IDENTITY, key)
        audit(db, None, RETRIED, item['root_id'], {'key': item['pending_key'], 'requestId': item['request_id'],
              'assessmentId': str(item['assessment_id']), 'kind': item['kind'], 'woken': [str(i) for i in ids],
              'policy': POLICY})
    if woken:
        count_wake(db, 'yielded_recovery', len(woken))
    return sorted(woken)
