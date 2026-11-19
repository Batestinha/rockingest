"""Keep auxiliary source calls behind earlier eligible source work.

Interpretation already arbitrates oldest source families. Maps, photo checks
and climb preparation can also reach the inference queue through per-source
maintenance. Check them before admission and before any new paid call, including
work queued by an older release. Running calls and retained results are never
interrupted or discarded; ordinary durable retries return to arbitration.
"""
from .inference_admission import AI_KINDS
from .inference_lanes import PARSER_KINDS


# Auxiliary kinds whose results are live without a climb delivery.
SHARED_KINDS = ('map_calibration', 'categorize_source')


def blocked(db, unit):
    from .interpretation import KINDS, enabled
    if unit['kind'] not in AI_KINDS or unit['kind'] in (*KINDS,*PARSER_KINDS) or not enabled(db):
        return False
    if db.execute("""SELECT 1 FROM agent_attempts WHERE unit_id=%s
        AND (state='running' OR state='succeeded' AND output_blob IS NOT NULL) LIMIT 1""",(unit['id'],)).fetchone():
        return False
    # An already running unit, a future retry or an obsolete source cannot hold
    # an idle slot. No row locks are acquired across sources, and no
    # interpretation inputs are rewritten.
    # An older source that already has a call queued or running has its turn; it
    # does not also hold every newer source's slot. Cabo da Roca, the oldest
    # source, always has thousands of unfinished units, most never admissible, so
    # strict order froze every other guide's photo, map and omission work from
    # 2026-11-17 until 11-19 (map placements stuck at inference_source_order).
    # Only for work that can show for it: a migrated source's climbs, or map
    # placement and categorisation, which feed live pages. A legacy guide's climb
    # work cannot deliver until the guide is migrated (one at a time, user
    # 2026-11-18), so it keeps strict order behind older sources.
    kinds=[k for k in AI_KINDS if k not in PARSER_KINDS]
    shared=unit['kind'] in SHARED_KINDS or bool(db.execute("""SELECT 1 FROM versions v JOIN sources s ON s.id=v.source_id
        WHERE v.id=%s AND s.climb_workflow<>'legacy'""",(unit['version_id'],)).fetchone())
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
        AND NOT (%s AND EXISTS(SELECT 1 FROM units f JOIN dbos.workflow_status fw ON fw.workflow_uuid=f.workflow_id
            WHERE f.version_id=v.id AND f.receipt IS NULL AND f.kind=ANY(%s) AND fw.status IN ('ENQUEUED','PENDING')))
        ) AS blocked""",(unit['version_id'],kinds,shared,kinds)).fetchone()['blocked']
