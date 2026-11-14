"""Keep auxiliary source calls behind earlier eligible source work.

Interpretation already arbitrates oldest source families. Maps, photo checks
and climb preparation can also reach the inference queue through per-source
maintenance. Check them before admission and before any new paid call, including
work queued by an older release. Running calls and retained results are never
interrupted or discarded; ordinary durable retries return to arbitration.
"""
from .inference_admission import AI_KINDS
from .inference_lanes import PARSER_KINDS


def blocked(db, unit):
    from .interpretation import KINDS, enabled
    if unit['kind'] not in AI_KINDS or unit['kind'] in (*KINDS,*PARSER_KINDS) or not enabled(db):
        return False
    if db.execute("""SELECT 1 FROM agent_attempts WHERE unit_id=%s
        AND (state='running' OR state='succeeded' AND output_blob IS NOT NULL) LIMIT 1""",(unit['id'],)).fetchone():
        return False
    # An already running unit, a future retry or an obsolete source cannot hold
    # an idle slot. Queued work still waiting to start is eligible. No row locks
    # are acquired across sources, and no interpretation inputs are rewritten.
    return db.execute("""SELECT EXISTS(
        SELECT 1 FROM units u JOIN versions v ON v.id=u.version_id
        JOIN sources s ON s.id=v.source_id LEFT JOIN sources parent ON parent.id=s.parent_id
        LEFT JOIN dbos.workflow_status w ON w.workflow_uuid=u.workflow_id
        JOIN versions own_version ON own_version.id=%s JOIN sources own ON own.id=own_version.source_id
        LEFT JOIN sources family ON family.id=own.parent_id
        WHERE v.current AND s.retired_at IS NULL AND u.receipt IS NULL
        AND u.kind=ANY(%s) AND (u.retry_at IS NULL OR u.retry_at<=now())
        AND (u.workflow_id IS NULL OR w.status='ENQUEUED')
        AND NOT EXISTS(SELECT 1 FROM agent_attempts a WHERE a.unit_id=u.id AND a.state='running')
        AND NOT EXISTS(SELECT 1 FROM units r JOIN dbos.workflow_status rw ON rw.workflow_uuid=r.workflow_id
            WHERE r.id<>u.id AND r.receipt IS NULL AND rw.status IN ('ENQUEUED','PENDING')
            AND r.input->>'rootId'=u.input->>'rootId')
        AND (coalesce(parent.created_at,s.created_at),s.created_at,v.id)
          < (coalesce(family.created_at,own.created_at),own.created_at,own_version.id)
        ) AS blocked""",(unit['version_id'],[k for k in AI_KINDS if k not in PARSER_KINDS])).fetchone()['blocked']
