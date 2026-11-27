"""Share a bounded inference turn among native readings holding a climb's final omission."""
import logging

from . import fairness_budget
from .climb_requirements import current_generation_sql
from .climb_release import NATIVE_DUE_SQL
from .review_batches import POLICY as REVIEW_CONTINUATION
from .yielded_recovery import BUSY, YIELDED

FLOOR = 'line_recovery'
LOCATION_FLOOR = 'location_recovery'
INTERVAL_SECONDS = 900
KINDS = ('repair_interpretation', 'review_interpretation', 'diagnose_interpretation')

# A current omission requirement can name the review that requested a repair.
# The repair itself and its independent review have different work IDs. Follow
# the immutable request and publication on the same page and climb context.
# A shared line question owes each member its own geometry. Only the line's
# named climb can claim the repair. Location evidence can serve a whole sector.
# A new shared location assessment can also explicitly request a page review.
# The current requirement must bind both that assessment and the requested unit.
# A preferred second batch can finish that exact review on its current revision.
OMISSION_FOLLOWUP = """(EXISTS (
    SELECT 1 FROM unnest(r.work_ids) linked(id)
    JOIN units prior ON prior.id=linked.id AND prior.version_id=u.version_id AND prior.kind='review_interpretation'
        AND prior.error_code IS NULL AND prior.receipt IS NOT NULL AND prior.completed_at IS NOT NULL
    LEFT JOIN interpretation_revisions published ON u.kind='review_interpretation'
        AND published.id=i.revision_id AND published.interpretation_id=i.id
    JOIN units repair ON repair.id=CASE u.kind WHEN 'repair_interpretation' THEN u.id
        WHEN 'review_interpretation' THEN published.work_id END
    WHERE repair.version_id=u.version_id AND repair.kind='repair_interpretation'
    AND prior.input->>'rootId'=i.id::text AND repair.input->>'rootId'=i.id::text
    AND repair.input->>'cycle'=prior.id::text AND repair.input->>'revisionId'=prior.input->>'revisionId'
    AND nullif(prior.input#>>'{climbContext,climbId}','')=repair.input#>>'{climbContext,climbId}'
    AND u.input#>>'{climbContext,climbId}'=repair.input#>>'{climbContext,climbId}'
    AND (r.kind='omission:location' OR u.input#>>'{climbContext,climbId}'=r.resource_key)
    AND (repair.id=u.id OR (repair.error_code IS NULL AND repair.receipt IS NOT NULL AND repair.completed_at IS NOT NULL)))
    OR (r.kind='omission:location' AND u.kind='review_interpretation' AND EXISTS (
        SELECT 1 FROM unnest(r.work_ids) linked(id)
        JOIN units requested ON requested.id=linked.id AND requested.version_id=u.version_id AND requested.kind=u.kind
        JOIN units direct ON direct.id=CASE WHEN u.input#>>'{reviewFollowup,policy}'='__CONTINUATION__'
            AND u.input#>'{reviewFollowup,preferred}'='true'::jsonb AND coalesce(u.input->>'lane','recovery')='recovery'
            AND u.input#>>'{reviewFollowup,afterWorkId}'=u.input->>'cycle'
            AND u.input->>'cycle' ~ '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$'
            THEN (u.input->>'cycle')::uuid ELSE u.id END
        JOIN units assessment ON assessment.id=ANY(r.work_ids) AND assessment.version_id=u.version_id
            AND assessment.id::text=requested.input->>'cycle'
        WHERE (requested.id=direct.id OR requested.receipt->>'replacedByIdentityHandoff'=direct.id::text)
        AND requested.input->>'rootId'=i.id::text AND requested.input->>'revisionId'=i.revision_id::text
        AND direct.kind=u.kind AND direct.version_id=u.version_id AND direct.input->>'rootId'=i.id::text
        AND direct.input->>'revisionId'=i.revision_id::text AND direct.input->>'cycle'=assessment.id::text
        AND (direct.id=u.id OR (direct.completed_at IS NOT NULL AND direct.error_code IS NULL
            AND direct.receipt#>'{progress,advanced}'='true'::jsonb))
        AND assessment.kind='climb_assess'
        AND assessment.error_code IS NULL AND assessment.completed_at IS NOT NULL
        AND assessment.input->'elements'='["location"]'::jsonb
        AND assessment.receipt->'assessments' @> '[{"element":"location","status":"PRESENT"}]'::jsonb)))""".replace(
            '__CONTINUATION__', REVIEW_CONTINUATION)

# A grouped reading can yield on somebody else's open work on the same page.
# This gives the holder a turn. Only the original per-climb requirement can
# later provide evidence for that line.
WAITERS_SQL = f"""WITH candidates AS MATERIALIZED (
    SELECT * FROM unnest(%(units)s::uuid[], %(roots)s::uuid[], %(versions)s::uuid[]) AS c(id,root,version_id)),
    repairs AS MATERIALIZED (
        SELECT details FROM audit WHERE resource_id='{fairness_budget.RESOURCE}' AND action='{fairness_budget.PICK}'
        AND created_at>now()-interval '1 day' AND details->>'floor'='{FLOOR}' AND details->>'kind'='repair_interpretation'
        ORDER BY created_at DESC LIMIT 96),
    omissions AS MATERIALIZED (
        SELECT w.id work_id, w.state, w.climb_id, r.kind, r.work_ids, r.resource_key, r.input->>'climbId' printed, v.id version_id
        FROM (SELECT DISTINCT version_id FROM candidates) cv
        JOIN versions v ON v.id=cv.version_id AND v.current
        JOIN sources s ON s.id=v.source_id AND s.climb_workflow='requirements-v1' AND s.retired_at IS NULL
        JOIN interpretation_runs run ON run.version_id=v.id AND run.state='active'
        JOIN LATERAL (SELECT id,state,subject_id,climb_id,blocker,completed_generation,queued_generation FROM climb_work
            WHERE source_id=s.id AND version_id=v.id AND (state='blocked' OR
                (state='pending' AND generation>completed_generation AND completed_generation>0))
            AND blocker IN ('["pending_work:line"]'::jsonb,'["recovery_stalled:line"]'::jsonb,
                '["pending_work:location"]'::jsonb,'["recovery_stalled:location"]'::jsonb)
            AND (retry_at IS NULL OR retry_at<=now()) OFFSET 0) w ON true
        JOIN climb_dependencies d ON d.work_id=w.id AND d.generation={current_generation_sql('w')} AND d.blocking
        JOIN climb_requirements r ON r.id=d.requirement_id AND r.version_id=v.id
        WHERE ((r.kind='omission:line' AND w.blocker IN ('["pending_work:line"]'::jsonb,'["recovery_stalled:line"]'::jsonb))
            OR (r.kind='omission:location' AND r.resource_key=w.climb_id
                AND w.blocker IN ('["pending_work:location"]'::jsonb,'["recovery_stalled:location"]'::jsonb)))
        AND r.state='pending' AND r.receipt IS NULL
        AND (s.climb_rollout_subjects IS NULL OR w.subject_id=ANY(s.climb_rollout_subjects))
        AND NOT EXISTS (SELECT 1 FROM climb_source_rebuilds h WHERE h.source_id=s.id AND h.released_at IS NULL)
        AND NOT EXISTS (SELECT 1 FROM climb_dependencies other JOIN climb_requirements pending ON pending.id=other.requirement_id
            WHERE other.work_id=w.id AND other.generation=d.generation AND other.blocking AND other.requirement_id<>r.id
            AND NOT (pending.state IN ('verified','absent') AND pending.receipt IS NOT NULL))),
    bindings AS MATERIALIZED (
        SELECT l.work_id, l.resource_key, l.printed, l.version_id, linked.id FROM omissions l
        CROSS JOIN LATERAL unnest(l.work_ids) linked(id) WHERE l.kind='omission:line'),
    bound_roots AS MATERIALIZED (
        SELECT DISTINCT r.work_id,r.version_id,bound.input->>'rootId' root
        FROM omissions r CROSS JOIN LATERAL unnest(r.work_ids) linked(id)
        JOIN units bound ON bound.id=linked.id AND bound.version_id=r.version_id AND bound.kind='review_interpretation'
        WHERE r.kind='omission:location' OR (r.resource_key=r.climb_id AND bound.input#>>'{{climbContext,climbId}}'=r.climb_id)),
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
        SELECT c.id,b.work_id FROM candidates c JOIN climb_recovery_waits t ON t.root_id=c.root AND t.kind='omission:line'
        JOIN bindings b ON b.version_id=c.version_id AND b.id=t.assessment_id
            AND (t.climb_id='' OR b.resource_key=t.climb_id) AND (t.member='' OR b.printed=t.member)
        UNION
        SELECT c.id, b.work_id FROM candidates c
        CROSS JOIN LATERAL (SELECT details->'sharedOmission' consumer, details->>'key' key FROM audit
            WHERE resource_id=c.root AND action=%(yielded)s AND details->>'code'=%(busy)s
            AND (details#>'{{sharedOmission,kinds}}') ? 'omission:line' OFFSET 0) a
        JOIN bindings b ON b.version_id=c.version_id AND b.printed=a.consumer->>'climbId'
            AND b.id::text=a.consumer->>'assessmentId'
        WHERE NOT EXISTS (SELECT 1 FROM audit retry WHERE retry.resource_id=c.root
            AND retry.action='rocksuite.yielded_recovery_retried' AND retry.details->>'key'=a.key
            AND (retry.details->'woken') ? b.work_id::text)
        UNION
        SELECT c.id,r.work_id FROM bound_roots held JOIN candidates c ON c.version_id=held.version_id AND c.root::text=held.root
        JOIN omissions r ON r.work_id=held.work_id
        JOIN units u ON u.id=c.id JOIN interpretation_units i ON i.id=c.root
        WHERE {OMISSION_FOLLOWUP})
    SELECT c.id, jsonb_object_agg(l.work_id::text,waiting.kind) consumers
    FROM links l JOIN candidates c ON c.id=l.id JOIN omissions waiting ON waiting.work_id=l.work_id
    JOIN units u ON u.id=c.id AND u.version_id=c.version_id
    JOIN interpretation_units i ON i.id=c.root AND i.version_id=c.version_id
        AND u.input->>'rootId'=i.id::text AND u.input->>'revisionId'=i.revision_id::text
    WHERE (u.kind,i.state) IN (('repair_interpretation','repairing'),('review_interpretation','verifying'),
        ('diagnose_interpretation','diagnosing')) AND u.completed_at IS NULL AND {NATIVE_DUE_SQL}
    -- Rediscovery marks climbs pending when their repair publishes. Keep its independent
    -- review eligible on the exact revision and only for consumers that still have this line binding.
    AND (waiting.state='blocked' OR (u.kind='review_interpretation' AND (waiting.kind='omission:location' OR EXISTS (
        SELECT 1 FROM repairs p JOIN units corrected ON corrected.id=(p.details->>'unitId')::uuid
        JOIN interpretation_revisions rev ON rev.id=i.revision_id AND rev.interpretation_id=i.id AND rev.work_id=corrected.id
        WHERE p.details->>'rootId'=i.id::text AND (p.details->'climbWorkIds') ? waiting.work_id::text
        AND corrected.version_id=u.version_id AND corrected.receipt IS NOT NULL AND corrected.completed_at IS NOT NULL
        AND corrected.error_code IS NULL AND (u.input#>>'{{climbContext,climbId}}')
            IS NOT DISTINCT FROM (corrected.input#>>'{{climbContext,climbId}}')))))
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
        logging.getLogger(__name__).exception('final omission waiters unavailable for this admission')
        return {}
    return {str(row['id']): row['consumers'] for row in rows}


def available(db):
    return not db.execute("""SELECT 1 FROM audit WHERE resource_id=%s AND action=%s
        AND created_at>now()-make_interval(secs=>%s) AND details->>'floor'=ANY(%s) LIMIT 1""",
        (fairness_budget.RESOURCE, fairness_budget.PICK, INTERVAL_SECONDS, [FLOOR, LOCATION_FLOOR])).fetchone()


def choose(candidates, ranked):
    from .root_value import expected_seconds

    waits = ranked.get('omission_waiters') or {}
    eligible = [c for c in candidates if str(c['id']) in waits]
    if not eligible:
        return None

    # More waiting climbs per remaining seat-minute first, oldest ticket on a tie.
    def order(c):
        cost = expected_seconds(c, ranked.get('durations'))
        return -len(waits[str(c['id'])]) / cost, c['eligible_at'], c['ordinal'], str(c['id'])
    return min(eligible, key=order)


REASSESS = 'rocksuite.final_line_reassessment'
LOCATION_REASSESS = 'rocksuite.final_location_reassessment'

# The admission receipt identifies the page and the consumers that justified
# its turn. A shared location repair may wake only the climb named in its
# context. Its neighbours can have an old ticket or no ticket at all.
REASSESS_SQL = f"""WITH picks AS MATERIALIZED (
    SELECT details FROM audit WHERE resource_id=%(resource)s AND action=%(pick)s
    AND created_at>now()-interval '1 day' AND details->>'floor'=ANY(%(floors)s)
    ORDER BY created_at DESC LIMIT 96),
    reviews AS MATERIALIZED (
        SELECT u.id, u.version_id, u.completed_at, i.id root, i.revision_id,
            p.details->>'qualifiedUnitId' qualified, p.details->'climbWorkIds' waiters
        FROM picks p JOIN units u ON u.id=(p.details->>'unitId')::uuid
        JOIN interpretation_units i ON i.id=(p.details->>'rootId')::uuid AND i.version_id=u.version_id
        WHERE u.kind='review_interpretation' AND u.error_code IS NULL AND u.completed_at IS NOT NULL
        AND u.input->>'revisionId'=i.revision_id::text AND u.receipt IS NOT NULL
        AND (u.receipt#>>'{{progress,advanced}}'='true' OR EXISTS (
            SELECT 1 FROM audit closed WHERE closed.resource_id=i.id AND closed.action='rocksuite.native_requirement_completed'
            AND closed.details->>'workId'=u.id::text))
        AND NOT EXISTS (SELECT 1 FROM units busy WHERE busy.input->>'rootId'=i.id::text AND busy.receipt IS NULL))
    SELECT CASE WHEN w.queued_generation>w.completed_generation THEN q.workflow_uuid END workflow_uuid,
        w.id work_id, w.generation, w.completed_generation, r.id requirement_id, review.id review_id,r.kind
    FROM reviews review CROSS JOIN LATERAL jsonb_array_elements_text(review.waiters) affected(id)
    JOIN climb_work w ON w.id=affected.id::uuid AND w.version_id=review.version_id
    JOIN versions v ON v.id=w.version_id AND v.source_id=w.source_id AND v.current
    JOIN sources s ON s.id=w.source_id AND s.climb_workflow='requirements-v1' AND s.retired_at IS NULL
    JOIN climb_dependencies d ON d.work_id=w.id AND d.generation={current_generation_sql('w')} AND d.blocking
    JOIN climb_requirements r ON r.id=d.requirement_id AND r.version_id=w.version_id
    LEFT JOIN dbos.workflow_status q ON q.workflow_uuid='complete-climb:'||w.id||':'||w.queued_generation
    WHERE ((w.queued_generation>w.completed_generation AND q.queue_name='climbs' AND q.name='complete_climb'
            AND q.status='ENQUEUED' AND q.priority IN (1,100))
        OR (w.queued_generation<=w.completed_generation
            AND coalesce(q.status,'') NOT IN ('ENQUEUED','PENDING','DELAYED')))
    AND w.state IN ('blocked','pending')
    AND (w.retry_at IS NULL OR w.retry_at<=now()) AND (s.climb_rollout_subjects IS NULL OR w.subject_id=ANY(s.climb_rollout_subjects))
    AND NOT EXISTS (SELECT 1 FROM climb_source_rebuilds h WHERE h.source_id=s.id AND h.released_at IS NULL)
    AND r.state='pending' AND r.receipt IS NULL
    AND ((r.kind='omission:line' AND w.queued_generation>w.completed_generation
        AND w.blocker IN ('["pending_work:line"]'::jsonb,'["recovery_stalled:line"]'::jsonb)
        AND (r.work_ids && ARRAY[review.id,review.qualified::uuid] OR EXISTS (
        SELECT 1 FROM interpretation_revisions rev WHERE rev.id=review.revision_id AND rev.work_id=ANY(r.work_ids))
        OR EXISTS (SELECT 1 FROM audit a WHERE a.resource_id=review.root AND a.action=%(yielded)s
            AND a.details->>'code'=%(busy)s AND (a.details#>'{{sharedOmission,kinds}}') ? r.kind
            AND a.details#>>'{{sharedOmission,climbId}}'=r.input->>'climbId'
            AND a.details#>>'{{sharedOmission,assessmentId}}'=ANY(r.work_ids::text[]))))
        OR (r.resource_key=w.climb_id AND ((r.kind='omission:location'
            AND w.blocker IN ('["pending_work:location"]'::jsonb,'["recovery_stalled:location"]'::jsonb))
            OR (r.kind='omission:line' AND w.blocker IN ('["pending_work:line"]'::jsonb,'["recovery_stalled:line"]'::jsonb)))
            AND EXISTS (SELECT 1 FROM units u JOIN interpretation_units i ON i.id=review.root
                WHERE u.id=review.id AND {OMISSION_FOLLOWUP})))
    AND NOT EXISTS (SELECT 1 FROM climb_dependencies other JOIN climb_requirements pending ON pending.id=other.requirement_id
        WHERE other.work_id=w.id AND other.generation=d.generation AND other.blocking AND other.requirement_id<>r.id
        AND NOT (pending.state IN ('verified','absent') AND pending.receipt IS NOT NULL))
    AND NOT EXISTS (SELECT 1 FROM audit last WHERE last.resource_id=w.id AND last.action='rocksuite.climb_work.completed'
        AND last.created_at>=review.completed_at
        AND coalesce((last.details->>'receiptCheckStartedAt')::timestamptz,last.created_at)>=review.completed_at)
    AND NOT EXISTS (SELECT 1 FROM audit used WHERE used.resource_id=w.id AND used.action=ANY(%(reassess)s)
        AND used.details->>'reviewId'=review.id::text)
    ORDER BY review.completed_at,w.queued_generation>w.completed_generation DESC,w.id
    LIMIT 1 FOR UPDATE OF w SKIP LOCKED"""


def reassess(db):
    from .climb_work import PREEMPT_PRIORITY
    from .db import audit

    # Share the existing completion priority. Leave one ticket at this priority
    # at a time while normal discovery and aged batches continue to run.
    if not db.execute("SELECT pg_try_advisory_xact_lock(hashtext(%s)) acquired", (REASSESS,)).fetchone()['acquired']:
        return
    if db.execute("""SELECT 1 FROM dbos.workflow_status WHERE queue_name='climbs' AND status='ENQUEUED'
            AND priority=%s LIMIT 1""", (PREEMPT_PRIORITY,)).fetchone():
        return
    pick = db.execute(REASSESS_SQL, {'resource': fairness_budget.RESOURCE, 'pick': fairness_budget.PICK,
        'floors': [FLOOR, LOCATION_FLOOR], 'yielded': YIELDED, 'busy': BUSY,
        'reassess': [REASSESS, LOCATION_REASSESS]}).fetchone()
    if not pick:
        from .climb_release import photo_reassessment
        pick = photo_reassessment(db, REASSESS)
    if pick:
        job = pick['workflow_uuid']
        if job:
            if not db.execute("""UPDATE dbos.workflow_status SET priority=%s WHERE workflow_uuid=(
                    SELECT workflow_uuid FROM dbos.workflow_status WHERE workflow_uuid=%s
                    AND status='ENQUEUED' AND priority IN (1,100) FOR UPDATE SKIP LOCKED) RETURNING workflow_uuid""",
                    (PREEMPT_PRIORITY, job)).fetchone():
                return
        else:
            from .omission_reassessment import enqueue_reassessment
            job = enqueue_reassessment(db, pick)
        action = LOCATION_REASSESS if pick.get('kind') == 'omission:location' else REASSESS
        audit(db, None, action, pick['work_id'], {'reviewId': str(pick['review_id']),
              'requirementId': str(pick['requirement_id']), 'workflowId': job})
