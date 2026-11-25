"""Schedule native work holding the last line requirement of an unfinished climb."""
import logging

from . import fairness_budget
from .climb_requirements import current_generation_sql
from .climb_release import NATIVE_DUE_SQL
from .yielded_recovery import BUSY, YIELDED

FLOOR = 'line_recovery'
INTERVAL_SECONDS = 900
KINDS = ('repair_interpretation', 'review_interpretation', 'diagnose_interpretation')

# A grouped reading can yield on somebody else's open work on the same page.
# This gives the holder a turn. Only the original per-climb requirement can
# later provide evidence for that line.
WAITERS_SQL = f"""WITH candidates AS MATERIALIZED (
    SELECT * FROM unnest(%(units)s::uuid[], %(roots)s::uuid[], %(versions)s::uuid[]) AS c(id,root,version_id)),
    lines AS MATERIALIZED (
        SELECT w.id work_id, r.work_ids, r.input->>'climbId' printed, v.id version_id
        FROM (SELECT DISTINCT version_id FROM candidates) cv
        JOIN versions v ON v.id=cv.version_id AND v.current
        JOIN sources s ON s.id=v.source_id AND s.climb_workflow='requirements-v1' AND s.retired_at IS NULL
        JOIN interpretation_runs run ON run.version_id=v.id AND run.state='active'
        JOIN LATERAL (SELECT id,subject_id,completed_generation,queued_generation FROM climb_work
            WHERE source_id=s.id AND version_id=v.id AND state='blocked'
            AND blocker IN ('["pending_work:line"]'::jsonb,'["recovery_stalled:line"]'::jsonb)
            AND (retry_at IS NULL OR retry_at<=now()) OFFSET 0) w ON true
        JOIN climb_dependencies d ON d.work_id=w.id AND d.generation={current_generation_sql('w')} AND d.blocking
        JOIN climb_requirements r ON r.id=d.requirement_id AND r.version_id=v.id
        WHERE r.kind='omission:line' AND r.state='pending' AND r.receipt IS NULL
        AND (s.climb_rollout_subjects IS NULL OR w.subject_id=ANY(s.climb_rollout_subjects))
        AND NOT EXISTS (SELECT 1 FROM climb_source_rebuilds h WHERE h.source_id=s.id AND h.released_at IS NULL)
        AND NOT EXISTS (SELECT 1 FROM climb_dependencies other JOIN climb_requirements pending ON pending.id=other.requirement_id
            WHERE other.work_id=w.id AND other.generation=d.generation AND other.blocking AND other.requirement_id<>r.id
            AND NOT (pending.state IN ('verified','absent') AND pending.receipt IS NOT NULL))),
    bindings AS MATERIALIZED (
        SELECT l.work_id, l.printed, l.version_id, linked.id FROM lines l CROSS JOIN LATERAL unnest(l.work_ids) linked(id)),
    links AS MATERIALIZED (
        SELECT c.id, b.work_id FROM bindings b JOIN candidates c ON c.id=b.id AND c.version_id=b.version_id
        UNION
        SELECT c.id, b.work_id FROM bindings b JOIN units repair ON repair.id=b.id AND repair.version_id=b.version_id
            AND repair.kind='repair_interpretation' AND repair.receipt IS NOT NULL AND repair.completed_at IS NOT NULL
        JOIN candidates c ON c.version_id=b.version_id AND c.root::text=repair.input->>'rootId'
        JOIN interpretation_units i ON i.id=c.root
        JOIN interpretation_revisions revision ON revision.id=i.revision_id AND revision.interpretation_id=i.id
            AND revision.work_id=repair.id
        JOIN units review ON review.id=c.id AND review.kind='review_interpretation'
            AND (review.input#>>'{{climbContext,climbId}}') IS NOT DISTINCT FROM (repair.input#>>'{{climbContext,climbId}}')
        UNION
        SELECT c.id, b.work_id FROM candidates c
        CROSS JOIN LATERAL (SELECT details->'sharedOmission' consumer, details->>'key' key FROM audit
            WHERE resource_id=c.root AND action=%(yielded)s AND details->>'code'=%(busy)s
            AND (details#>'{{sharedOmission,kinds}}') ? 'omission:line' OFFSET 0) a
        JOIN bindings b ON b.version_id=c.version_id AND b.printed=a.consumer->>'climbId'
            AND b.id::text=a.consumer->>'assessmentId'
        WHERE NOT EXISTS (SELECT 1 FROM audit retry WHERE retry.resource_id=c.root
            AND retry.action='rocksuite.yielded_recovery_retried' AND retry.details->>'key'=a.key
            AND (retry.details->'woken') ? b.work_id::text))
    SELECT c.id, array_agg(DISTINCT l.work_id ORDER BY l.work_id) work_ids
    FROM links l JOIN candidates c ON c.id=l.id
    JOIN units u ON u.id=c.id AND u.version_id=c.version_id
    JOIN interpretation_units i ON i.id=c.root AND i.version_id=c.version_id
        AND u.input->>'rootId'=i.id::text AND u.input->>'revisionId'=i.revision_id::text
    WHERE (u.kind,i.state) IN (('repair_interpretation','repairing'),('review_interpretation','verifying'),
        ('diagnose_interpretation','diagnosing')) AND u.completed_at IS NULL AND {NATIVE_DUE_SQL}
    GROUP BY c.id"""


def waiters(db, candidates):
    native = [c for c in candidates if c['kind'] in KINDS]
    if not native:
        return {}
    params = {'units': [c['id'] for c in native], 'roots': [c['input']['rootId'] for c in native],
              'versions': [c['version_id'] for c in native], 'yielded': YIELDED, 'busy': BUSY}
    try:
        with db.transaction():
            previous = db.execute("SHOW statement_timeout").fetchone()['statement_timeout']
            db.execute("SET LOCAL statement_timeout='1500ms'")
            rows = db.execute(WAITERS_SQL, params).fetchall()
            db.execute("SELECT set_config('statement_timeout',%s,true)", (previous,))
    except Exception:
        logging.getLogger(__name__).exception('line recovery waiters unavailable for this admission')
        return {}
    return {str(row['id']): [str(work) for work in row['work_ids']] for row in rows}


def available(db):
    return not db.execute("""SELECT 1 FROM audit WHERE resource_id=%s AND action=%s
        AND created_at>now()-make_interval(secs=>%s) AND details->>'floor'=%s LIMIT 1""",
        (fairness_budget.RESOURCE, fairness_budget.PICK, INTERVAL_SECONDS, FLOOR)).fetchone()


def choose(candidates, ranked):
    from .root_value import expected_seconds

    waits = ranked.get('line_waiters') or {}
    eligible = [c for c in candidates if str(c['id']) in waits]
    if not eligible:
        return None

    # More waiting climbs per remaining seat-minute first, oldest ticket on a tie.
    def order(c):
        cost = expected_seconds(c, ranked.get('durations'))
        return -len(waits[str(c['id'])]) / cost, c['eligible_at'], c['ordinal'], str(c['id'])
    return min(eligible, key=order)
