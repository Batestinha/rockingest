"""The climb lane's aged share: an old climb-holding question gets its turn (19g, 2026-11-22).

On 2026-11-22 ~3,180 climb-holding climb questions had waited over 12 h (Cabo 2,719; Penha 96, 70 of them over 24 h; Serra da
Freita 21, Capuchos 9, Mexilhoeiro 6 over 24 h) while climb_assess got ~12 of the ~90 calls an hour. climb_work_order's ranked
window (256 candidates by kind, stage and ordinal) never reached the old ones of the small sources behind Cabo's volume. This is
fairness, not throughput: grouped questions are the throughput lever (quality, train 20).

When a version's extract lane picks climb work, its OLDEST question of KINDS eligible more than AGED_SECONDS that a live climb's
current blocking requirement lists takes the turn instead of the ranked choice, at most PER_SOURCE_HOUR per source and PER_HOUR in
all (sidecar-e7 approved 1 and 6). It keeps its own tier priority (inference_lanes.extract_priority), so interpretation keeps its
first claim. A question no live climb waits on is never picked. Each pick is audited (PICK); the caps read that audit through its
(resource_id, action, created_at) index. A version with nothing aged is not looked at again for EMPTY_SECONDS.
"""
import time
import uuid

AGED_SECONDS = 12 * 3600
PER_SOURCE_HOUR = 1
PER_HOUR = 6
KINDS = ('climb_assess', 'climb_inventory_read', 'climb_inventory_verify')
PICK = 'rocksuite.climb_lane_aged_pick'
RESOURCE = str(uuid.uuid5(uuid.NAMESPACE_URL, 'rockingest:' + PICK))
EMPTY_SECONDS = 600
_empty = {}


def pick(db, version_id, kinds, *, clock=time.monotonic):
    """The version's oldest aged climb-holding question (a full units row), or None: caps reached, nothing aged, or no kind."""
    from .climb_requirements import current_generation_sql
    kinds = [k for k in kinds if k in KINDS]
    if not kinds:
        return None
    now, key = clock(), str(version_id)
    if key in _empty and now - _empty[key] < EMPTY_SECONDS:
        return None
    used = db.execute('''SELECT count(*) AS n, count(*) FILTER (WHERE details->>'versionId'=%s) AS mine FROM audit
        WHERE resource_id=%s AND action=%s AND created_at > now()-interval '1 hour' ''', (key, RESOURCE, PICK)).fetchone()
    if used['n'] >= PER_HOUR or used['mine'] >= PER_SOURCE_HOUR:
        return None
    # Walk the due questions in age order. The lateral lookup follows each
    # question's requirement IDs and stops at its first live blocking edge.
    # Without that order, PostgreSQL compared every due question on Cabo
    # against the materialized requirements for all climbs before sorting.
    found = db.execute(f'''SELECT u.id FROM (
            SELECT id,eligible_at,ordinal FROM units WHERE version_id=%s AND kind=ANY(%s)
            AND receipt IS NULL AND workflow_id IS NULL AND (retry_at IS NULL OR retry_at<=now())
            AND eligible_at < now()-make_interval(secs=>%s) ORDER BY eligible_at,ordinal OFFSET 0) u
        CROSS JOIN LATERAL (
            SELECT 1 FROM climb_requirements r
            CROSS JOIN LATERAL (SELECT d.work_id,d.generation FROM climb_dependencies d
                WHERE d.requirement_id=r.id AND d.blocking OFFSET 0) edge
            JOIN climb_work cw ON cw.id=edge.work_id AND edge.generation={current_generation_sql('cw')}
                AND cw.state NOT IN ('imported','withdrawn','superseded')
            WHERE r.work_ids @> ARRAY[u.id] AND NOT (r.state IN ('verified','absent') AND r.receipt IS NOT NULL)
            LIMIT 1) holding
        ORDER BY u.eligible_at, u.ordinal LIMIT 1''', (version_id, kinds, AGED_SECONDS)).fetchone()
    if not found:
        _empty[key] = now
        return None
    return db.execute('SELECT * FROM units WHERE id=%s', (found['id'],)).fetchone()


def record(db, row):
    """Audit one aged pick (it counts toward both caps at once)."""
    from .db import audit
    audit(db, None, PICK, RESOURCE, {'versionId': str(row['version_id']), 'unitId': str(row['id']), 'kind': row['kind'],
                                     'eligibleAt': row['eligible_at'].isoformat() if row.get('eligible_at') else None,
                                     'policy': 'climb-lane-aged-v1'})
