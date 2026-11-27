"""Give a current climb a completion turn when both omission readings agree."""
from psycopg.types.json import Jsonb

from .climb_requirements import current_generation_sql
from .db import audit, enqueue, stable_id

ACTION = 'rocksuite.verified_omission_reassessment'
RESOURCE = stable_id(ACTION)
INTERVAL_SECONDS = 90
BACKFILL_BATCH = 24


def remember(db, verification_id):
    from .climb_assessment import shared_entries
    from .climb_omission_evidence import SHARED_PHOTO_POLICY

    row = db.execute("""SELECT v.id,v.version_id,a.id assessment_id,v.receipt verdict,a.receipt proposal,
        v.input->>'questionPolicy' policy,greatest(v.completed_at,a.completed_at) available_at
        FROM units v JOIN units a ON a.version_id=v.version_id AND a.kind='climb_assess' AND a.input_key=v.input_key
        WHERE v.id=%s AND v.kind='climb_verify_absence' AND v.error_code IS NULL AND a.error_code IS NULL
        AND v.completed_at IS NOT NULL AND a.completed_at IS NOT NULL AND v.receipt IS NOT NULL AND a.receipt IS NOT NULL""",
        (verification_id,)).fetchone()
    if not row:
        return
    proposal, verdict = row['proposal'], row['verdict']
    dependency, evidence = verdict.get('dependencySha256'), verdict.get('evidenceSha256')
    if not dependency or not evidence or (dependency, evidence) != (proposal.get('dependencySha256'), proposal.get('evidenceSha256')):
        return
    shared = row['policy'] == SHARED_PHOTO_POLICY
    if not shared and (verdict.get('absenceVerified') is not True or len(verdict.get('assessments', [])) != 1):
        return
    first, second = shared_entries(proposal), shared_entries(verdict)
    if not first or not second:
        return
    answers = {}
    for (member, element), entry in second.items():
        if element and bool(member) == shared and entry.get('status') == 'ABSENT' and first.get((member, element), {}).get('status') == 'ABSENT':
            answers.setdefault(element, []).append(member or '')
    if answers:
        db.execute("""INSERT INTO climb_omission_answers(assessment_id,verification_id,version_id,dependency,evidence,answers,available_at)
            VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
            (row['assessment_id'], row['id'], row['version_id'], dependency, evidence, Jsonb(answers), row['available_at']))


def backfill(db):
    from .yielded_recovery import restore

    for kind, parent in (('page', 'interpretation_units'), ('verifier', 'units')):
        # The insert later needs KEY SHARE on its native parent. Skip parents
        # held by native work before taking a batch slot. An already removed
        # parent can be consumed as an empty replay.
        batch = db.execute(f"""SELECT b.reading_id FROM climb_reading_backfill b WHERE b.kind=%s
            AND (EXISTS (SELECT 1 FROM {parent} p WHERE p.id=b.reading_id FOR KEY SHARE SKIP LOCKED)
                OR NOT EXISTS (SELECT 1 FROM {parent} p WHERE p.id=b.reading_id OFFSET 0))
            ORDER BY b.reading_id LIMIT %s FOR UPDATE OF b SKIP LOCKED""", (kind, BACKFILL_BATCH)).fetchall()
        ids = [r['reading_id'] for r in batch]
        if not ids:
            continue
        if kind == 'page':
            restore(db, ids)
        else:
            for verification in ids:
                remember(db, verification)
        db.execute('DELETE FROM climb_reading_backfill WHERE kind=%s AND reading_id=ANY(%s::uuid[])', (kind, ids))


# Start with the compact matching answers, then use the requirement work_ids
# index. A verifier can finish before a particular climb adopts the question.
# Its assessment ID remains the same in both orderings.
PICK_SQL = f"""WITH matches AS MATERIALIZED (
    SELECT a.verification_id,a.version_id,r.id requirement_id,greatest(a.available_at,r.created_at) ready_at
    FROM climb_omission_answers a CROSS JOIN LATERAL (
        SELECT id,version_id,kind,input,created_at FROM climb_requirements WHERE work_ids @> ARRAY[a.assessment_id]
        AND state='pending' AND receipt IS NULL AND starts_with(kind,'omission:') OFFSET 0) r
    WHERE r.version_id=a.version_id AND r.input#>>'{{question,dependencySha256}}'=a.dependency
    AND r.input->>'slice'=a.evidence AND (a.answers->substr(r.kind,10)) ? coalesce(r.input->>'climbId','')),
    edges AS MATERIALIZED (
        SELECT m.*,d.work_id,d.generation FROM matches m CROSS JOIN LATERAL (
            SELECT work_id,generation FROM climb_dependencies WHERE requirement_id=m.requirement_id AND blocking OFFSET 0) d)
    SELECT w.id work_id,w.generation,w.queued_generation,w.completed_generation,w.version_id,
        q.workflow_uuid,q.status,d.verification_id,d.requirement_id,
        'omission-reassessment:'||w.id||':'||d.requirement_id||':'||d.verification_id event_key
    FROM edges d JOIN climb_work w ON w.id=d.work_id AND w.version_id=d.version_id
    JOIN versions v ON v.id=w.version_id AND v.current
    JOIN sources s ON s.id=w.source_id AND s.id=v.source_id AND s.climb_workflow='requirements-v1' AND s.retired_at IS NULL
    LEFT JOIN dbos.workflow_status q ON q.workflow_uuid='complete-climb:'||w.id||':'||w.queued_generation
    WHERE d.generation={current_generation_sql('w')}
    AND w.state IN ('blocked','pending','waiting') AND (w.retry_at IS NULL OR w.retry_at<=now())
    AND (s.climb_rollout_subjects IS NULL OR w.subject_id=ANY(s.climb_rollout_subjects))
    AND NOT EXISTS(SELECT 1 FROM climb_source_rebuilds h WHERE h.source_id=s.id AND h.released_at IS NULL)
    AND ((w.queued_generation>w.completed_generation AND q.status='ENQUEUED'
        AND q.queue_name='climbs' AND q.name='complete_climb' AND q.priority IN (0,1,100))
        OR (w.queued_generation<=w.completed_generation AND coalesce(q.status,'') NOT IN ('PENDING','ENQUEUED','DELAYED')))
    AND NOT EXISTS(SELECT 1 FROM climb_work_events e WHERE e.version_id=w.version_id
        AND e.event_key='omission-reassessment:'||w.id||':'||d.requirement_id||':'||d.verification_id OFFSET 0)
    AND NOT EXISTS(SELECT 1 FROM audit judged WHERE judged.resource_id=w.id AND judged.action='rocksuite.climb_work.completed'
        AND judged.created_at>=d.ready_at
        AND (judged.details->>'receiptCheckStartedAt')::timestamptz>=d.ready_at
        AND EXISTS(SELECT 1 FROM climb_dependencies checked WHERE checked.work_id=w.id
            AND checked.generation=(judged.details->>'generation')::bigint AND checked.requirement_id=d.requirement_id AND checked.blocking))
    ORDER BY d.ready_at,w.id,d.requirement_id LIMIT 1 FOR UPDATE OF w SKIP LOCKED"""


def enqueue_reassessment(db, pick):
    """Create the next completion ticket while the caller holds the idle climb's row lock."""
    from .climb_execution import QUEUE
    from .climb_work import PREEMPT_PRIORITY

    work_id = str(pick['work_id'])
    generation = max(pick['generation'], pick['completed_generation'] + 1)
    job = f'complete-climb:{work_id}:{generation}'
    enqueue(db, 'complete_climb', job, [work_id, generation], queue=QUEUE, priority=PREEMPT_PRIORITY)
    db.execute('UPDATE climb_work SET generation=%s,queued_generation=%s,updated_at=now() WHERE id=%s',
               (generation, generation, work_id))
    return job


def reassess(db):
    from .climb_execution import QUEUE
    from .climb_work import PREEMPT_PRIORITY

    if not db.execute("SELECT pg_try_advisory_xact_lock(hashtext(%s)) ok", (ACTION,)).fetchone()['ok']:
        return
    # At most one of these targeted checks in flight, and ordinary queue
    # admission continues between turns, even with many old receipts to use.
    prior = db.execute("""SELECT details->>'workflowId' job,created_at>now()-make_interval(secs=>%s) recent
        FROM audit WHERE resource_id=%s AND action=%s ORDER BY created_at DESC,id DESC LIMIT 1""",
        (INTERVAL_SECONDS, RESOURCE, ACTION)).fetchone()
    if prior and (prior['recent'] or db.execute("""SELECT 1 FROM dbos.workflow_status WHERE workflow_uuid=%s
            AND status IN ('ENQUEUED','PENDING','DELAYED')""", (prior['job'],)).fetchone()):
        return
    pick = db.execute(PICK_SQL).fetchone()
    if not pick:
        return
    work_id = str(pick['work_id'])
    if pick['queued_generation'] > pick['completed_generation']:
        job = pick['workflow_uuid']
        if not db.execute("""UPDATE dbos.workflow_status SET priority=%s WHERE workflow_uuid=%s AND status='ENQUEUED'
                AND queue_name=%s AND name='complete_climb' AND priority IN (0,1,100) RETURNING workflow_uuid""",
                (PREEMPT_PRIORITY, job, QUEUE)).fetchone():
            return
    else:
        job = enqueue_reassessment(db, pick)
    db.execute('INSERT INTO climb_work_events(version_id,event_key) VALUES(%s,%s) ON CONFLICT DO NOTHING',
               (pick['version_id'], pick['event_key']))
    audit(db, None, ACTION, RESOURCE, {'workId': work_id, 'workflowId': job, 'requirementId': str(pick['requirement_id']),
                                      'verificationId': str(pick['verification_id'])})
    return job
