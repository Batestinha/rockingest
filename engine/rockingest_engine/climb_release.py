"""Climb units whose answer releases a climb: ranked by the answers their climbs still need (train 18).

On 2026-11-21 no climb was delivered for over an hour while 3,111 were blocked. About 98 of them had a single
AI-answerable blocker, yet the ~360 units behind them were not even queued: climb admission took the oldest sources
first and any unit of a source by ordinal, and the waking tiers counted every climb a unit holds, released or not, so a
unit behind 500 climbs that each wait on more work outranked one whose answer delivers a climb (operator lift 1784746).

The first set (a requirement of a one-blocker climb lists the unit) released nothing: a container-map requirement lists
hundreds of units, so 21 of 27 units fronted that night were answered and no climb moved (sidecar-e7, 2026-11-21 21:00).
A climb's answers still needed are the open units across its current, blocking, unsatisfied requirements. A unit is
ONE_ANSWER when some one-blocker climb needs only it, FEW_ANSWERS when some one-blocker climb needs 2..FEW of them
(the operator selector that ran hourly that night: p3 = 1, p4 = 2..5). Both rank first within their source
(db._dispatch_units / _dispatch_media), their sources before plain age (climb_execution.preparation), and they
dispatch at ONE_ANSWER_PRIORITY / FEW_ANSWERS_PRIORITY, above the waking tiers and aged lifts (inference_lanes).
The set is read once per RELEASE_SECONDS (~40 ms on live data, 2026-11-22).
"""
import time

from .climb_requirements import current_generation_sql

RELEASE_SECONDS = 120
FEW = 5
ONE_ANSWER_PRIORITY = 3
FEW_ANSWERS_PRIORITY = 4
_cache = {'at': None, 'tiers': {}, 'one_answer_climbs': [], 'photo_climbs': []}


def _own_pending_line(requirement, work):
    return f"""({requirement}.kind='omission:line' AND {requirement}.state='pending'
        AND {requirement}.receipt IS NULL AND {requirement}.version_id={work}.version_id
        AND {requirement}.resource_key=coalesce({work}.climb_id,{work}.subject_id::text))"""


LINE_BLOCKER = """IN ('["pending_work:line"]'::jsonb,'["recovery_stalled:line"]'::jsonb)"""

NEEDED_SQL = f'''SELECT cw.id AS climb,cw.state,
    array_agg(DISTINCT u.id::text) FILTER (WHERE u.id IS NOT NULL AND u.receipt IS NULL) AS open_units,
    count(DISTINCT r.id)=1 AND bool_and(r.kind='photo-preparation' AND r.state='pending'
        AND r.receipt IS NULL AND cardinality(r.work_ids)=0) AS only_photo,
    bool_and({_own_pending_line('r', 'cw')}) AS only_line
    FROM climb_work cw
    JOIN climb_dependencies d ON d.work_id=cw.id AND d.blocking AND d.generation={current_generation_sql('cw')}
    JOIN climb_requirements r ON r.id=d.requirement_id AND NOT (r.state IN ('verified','absent') AND r.receipt IS NOT NULL)
    LEFT JOIN units u ON u.id=ANY(r.work_ids)
    WHERE (cw.state='blocked' AND jsonb_typeof(cw.blocker)='array' AND jsonb_array_length(cw.blocker)=1)
       OR (cw.state='pending' AND cw.blocker {LINE_BLOCKER})
    GROUP BY cw.id'''


def tiers_from(rows):
    """{unit id: priority} from (climb, open_units) rows: the best tier any of its climbs gives it."""
    tiers = {}
    for row in rows:
        units = row['open_units'] or []
        if len(units) == 1:
            priority = ONE_ANSWER_PRIORITY
        elif 2 <= len(units) <= FEW:
            priority = FEW_ANSWERS_PRIORITY
        else:
            continue
        for unit in units:
            tiers[str(unit)] = min(priority, tiers.get(str(unit), priority))
    return tiers


def _current(db, clock=time.monotonic):
    now = clock()
    if _cache['at'] is None or now - _cache['at'] >= RELEASE_SECONDS:
        rows = db.execute(NEEDED_SQL).fetchall()
        blocked = [r for r in rows if r['state'] == 'blocked']
        _cache.update(at=now, tiers=tiers_from(blocked),
                      one_answer_climbs=[str(r['climb']) for r in blocked if len(r['open_units'] or []) == 1],
                      photo_climbs=[str(r['climb']) for r in blocked if r.get('only_photo')],
                      line_climbs=[str(r['climb']) for r in rows if r.get('only_line')])
    return _cache


def tiers(db, *, clock=time.monotonic):
    """{open unit id (text): priority} for the units whose answers release climbs, cached for RELEASE_SECONDS."""
    return _current(db, clock)['tiers']


def units(db, *, clock=time.monotonic):
    """The open unit ids (text) whose answer releases at least one climb within FEW answers."""
    return frozenset(tiers(db, clock=clock))


def releases(db, unit_id):
    return str(unit_id) in units(db)


def release_priority(db, unit_id):
    """ONE_ANSWER_PRIORITY / FEW_ANSWERS_PRIORITY for a releasing unit, else None."""
    return tiers(db).get(str(unit_id))


# A source's ordinary extract seat can be held for hours by a queued question
# at priority 9. A priority-3 final question behind it never reaches DBOS.
# Use the cached tiers as a shortlist only. Recheck the current generation and
# every remaining blocking requirement before using one shared queue position.
NATIVE_DUE_SQL = f'''u.receipt IS NULL AND u.workflow_id IS NULL
    AND (u.error_code IS NULL OR (
        -- A retained capacity wait spent no native call. Ordinary retry must
        -- clear the old workflow before we return it to the priority seat.
        (u.error_code='inference_account_wait' OR (
            -- Recovery can replace an account wait before the page ever reaches
            -- the provider. Re-admit only the exact, terminal, unpaid attempt.
            u.error_code='worker_recovery' AND u.retry_at IS NULL
            AND u.kind IN ('review_interpretation','repair_interpretation','diagnose_interpretation')
            AND EXISTS (SELECT 1 FROM audit recovered JOIN dbos.workflow_status prior
                ON prior.workflow_uuid=recovered.details->>'previousWorkflowId'
                WHERE recovered.resource_id=u.id AND recovered.action='processing.workflow_recovered'
                AND recovered.details->>'attempt'=u.attempt::text
                AND recovered.details->>'previousAttempt'=(u.attempt-1)::text
                AND prior.name='unit' AND prior.workflow_uuid='unit:'||u.id::text||':'||(u.attempt-1)::text
                AND prior.status IN ('ERROR','CANCELLED','MAX_RECOVERY_ATTEMPTS_EXCEEDED'))
            AND NOT EXISTS (SELECT 1 FROM agent_attempts paid WHERE paid.unit_id=u.id)))
        AND u.eligible_at<=now()-make_interval(secs=>{RELEASE_SECONDS})
        AND EXISTS (SELECT 1 FROM provider_admissions p WHERE p.work_id=u.id AND p.state='waiting'
            AND p.wait_code='inference_account_wait' AND p.unit_attempt_at_request=u.attempt-1)) OR (
        u.error_code IN ('provider_rate_limited','subscription_rate_limited') AND u.retry_at IS NULL
        AND u.eligible_at<=now()-make_interval(secs=>{RELEASE_SECONDS})
        AND EXISTS (SELECT 1 FROM provider_admissions p JOIN agent_attempts a ON a.unit_id=p.work_id
            AND a.attempt=p.attempt AND a.connection_id=p.connection_id AND a.task=p.task
            WHERE p.work_id=u.id AND p.state='finished' AND p.finished_at IS NOT NULL
              AND p.unit_attempt_at_request=u.attempt-1 AND a.attempt=u.attempt-1
              AND a.state='failed' AND a.error_code=u.error_code AND a.reused_from_id IS NULL
              AND a.finished_at IS NOT NULL)))
    AND u.eligible_at<=now() AND (u.retry_at IS NULL OR u.retry_at<=now())
    AND NOT EXISTS (SELECT 1 FROM agent_attempts a WHERE a.unit_id=u.id AND a.state='running')'''

FINAL_QUESTION_SQL = f'''SELECT u.id,u.kind,u.attempt,u.error_code,w.id work_id,r.id requirement_id
    FROM climb_work w JOIN versions v ON v.id=w.version_id AND v.source_id=w.source_id AND v.current
    JOIN sources s ON s.id=v.source_id AND s.climb_workflow='requirements-v1' AND s.retired_at IS NULL
    JOIN climb_dependencies d ON d.work_id=w.id AND d.blocking AND d.generation={current_generation_sql('w')}
    JOIN climb_requirements r ON r.id=d.requirement_id AND r.version_id=v.id
    -- Look up the listed unit IDs. A source can have 20,000 open questions.
    -- Its version is an integrity check after that lookup.
    JOIN units u ON u.id=ANY(r.work_ids) AND u.version_id IS NOT DISTINCT FROM r.version_id
    WHERE w.id=ANY(%s::uuid[]) AND w.state='blocked' AND (w.retry_at IS NULL OR w.retry_at<=now())
    AND (s.climb_rollout_subjects IS NULL OR w.subject_id=ANY(s.climb_rollout_subjects))
    AND starts_with(r.kind,'omission:') AND r.state='pending' AND r.receipt IS NULL
    AND w.blocker IN (jsonb_build_array('pending_work:'||split_part(r.kind,':',2)),
                      jsonb_build_array('recovery_stalled:'||split_part(r.kind,':',2)))
    AND NOT EXISTS (SELECT 1 FROM climb_dependencies other JOIN climb_requirements pending ON pending.id=other.requirement_id
        WHERE other.work_id=w.id AND other.generation=d.generation AND other.blocking AND other.requirement_id<>r.id
        AND NOT (pending.state IN ('verified','absent') AND pending.receipt IS NOT NULL))
    AND NOT EXISTS (SELECT 1 FROM units sibling WHERE sibling.id=ANY(r.work_ids) AND sibling.id<>u.id AND sibling.receipt IS NULL)
    AND u.kind IN ('climb_verify_absence','climb_assess')
    AND {NATIVE_DUE_SQL}
    AND NOT EXISTS (SELECT 1 FROM climb_source_rebuilds hold WHERE hold.source_id=s.id AND hold.released_at IS NULL)
    ORDER BY (u.error_code IS NOT NULL),(u.kind='climb_verify_absence') DESC,u.eligible_at,u.ordinal,w.id
    LIMIT 1 FOR NO KEY UPDATE OF v,w,u SKIP LOCKED'''


# Photo requirements do not list their native review unit IDs. The same
# 120-second one-blocker cache supplies work IDs even after a completion
# ticket has drained; these checks use each shortlisted work's primary key.
PHOTO_READY_SQL = f'''SELECT w.id work_id,r.id requirement_id,r.version_id,r.input
    FROM climb_work w JOIN versions v ON v.id=w.version_id AND v.source_id=w.source_id AND v.current
    JOIN sources s ON s.id=v.source_id AND s.climb_workflow='requirements-v1' AND s.retired_at IS NULL
    JOIN climb_dependencies d ON d.work_id=w.id AND d.blocking AND d.generation={current_generation_sql('w')}
    JOIN climb_requirements r ON r.id=d.requirement_id AND r.version_id=v.id
    WHERE w.state='blocked' AND (w.retry_at IS NULL OR w.retry_at<=now())
    AND (s.climb_rollout_subjects IS NULL OR w.subject_id=ANY(s.climb_rollout_subjects))
    AND r.kind='photo-preparation' AND r.state='pending' AND r.receipt IS NULL
    AND cardinality(r.work_ids)=0 AND r.input->>'displayPolicy'='clean-topo-pixels-v1'
    AND w.blocker=jsonb_build_array('unfinished_media:'||w.subject_id::text)
    AND NOT EXISTS (SELECT 1 FROM climb_dependencies other JOIN climb_requirements pending ON pending.id=other.requirement_id
        WHERE other.work_id=w.id AND other.generation=d.generation AND other.blocking AND other.requirement_id<>r.id
        AND NOT (pending.state IN ('verified','absent') AND pending.receipt IS NOT NULL))
    AND NOT EXISTS (SELECT 1 FROM climb_source_rebuilds hold WHERE hold.source_id=s.id AND hold.released_at IS NULL)
    '''
FINAL_PHOTO_SQL = (PHOTO_READY_SQL +
    ' AND w.id=ANY(%s::uuid[]) ORDER BY w.last_progress_at DESC,w.id LIMIT 128')
PHOTO_PROBE_LIMIT = 16
PHOTO_ADMITTED = 'rocksuite.final_photo_admitted'


# A staged original can deliver immediately. When the source actually contains a
# drawn line, the owner also needs its trace registered to verified display pixels.
# Assembly already bound that trace to this climb and photo. Only its independent
# review can make this particular drawing available. Several page questions may
# reference that one line. Keep each requirement and choose one stable audit ID.
LINE_PHOTO_FLOOR = 'final_line_photo'
LINE_PHOTO_INTERVAL = 1800
LINE_PHOTO_BINDING = f"""SELECT w.id work_id,r.id requirement_id,line.id line_id,w.version_id,w.source_id,
    w.last_progress_at,r.input,r.updated_at,r.receipt->'preparation' preparation
    FROM climb_work w JOIN versions v ON v.id=w.version_id AND v.source_id=w.source_id AND v.current
    JOIN sources s ON s.id=w.source_id AND s.climb_workflow='requirements-v1' AND s.retired_at IS NULL
    JOIN climb_dependencies d ON d.work_id=w.id AND d.generation={current_generation_sql('w')} AND NOT d.blocking
    JOIN climb_requirements r ON r.id=d.requirement_id AND r.version_id=v.id AND r.kind='photo-preparation'
    JOIN LATERAL (
        SELECT (array_agg(pending.id ORDER BY pending.id))[1] line_id
        FROM climb_dependencies owed JOIN climb_requirements pending ON pending.id=owed.requirement_id
        WHERE owed.work_id=w.id AND owed.generation=d.generation AND owed.blocking
        AND NOT (pending.state IN ('verified','absent') AND pending.receipt IS NOT NULL)
        HAVING bool_and({_own_pending_line('pending', 'w')})
    ) remaining ON true
    JOIN climb_requirements line ON line.id=remaining.line_id
    WHERE w.state IN ('blocked','pending') AND w.blocker {LINE_BLOCKER}
    AND (w.retry_at IS NULL OR w.retry_at<=now()) AND (s.climb_rollout_subjects IS NULL OR w.subject_id=ANY(s.climb_rollout_subjects))
    AND r.input->>'displayPolicy'='clean-topo-pixels-v1'
    AND r.input->'lines' @> jsonb_build_array(jsonb_build_object('subjectId',w.subject_id::text))
    AND EXISTS (SELECT 1 FROM climb_dependencies staged JOIN climb_requirements asset ON asset.id=staged.requirement_id
        WHERE staged.work_id=w.id AND staged.generation=d.generation AND asset.version_id=v.id AND asset.kind='media-staging'
        AND asset.state='verified' AND asset.receipt IS NOT NULL AND asset.input->>'assetId'=r.input->>'assetId')
    AND NOT EXISTS (SELECT 1 FROM climb_source_rebuilds hold WHERE hold.source_id=s.id AND hold.released_at IS NULL)"""

LINE_PHOTO_SQL = LINE_PHOTO_BINDING+" AND r.state='pending' AND r.receipt IS NULL"


def _final_photo(db, shortlist, quota_snapshot):
    if not shortlist:
        return None
    from . import fairness_budget
    if db.execute("""SELECT 1 FROM audit WHERE resource_id=%s AND action=%s AND details->>'floor'=%s
            AND created_at>now()-make_interval(secs=>%s) LIMIT 1""",
            (fairness_budget.RESOURCE, fairness_budget.PICK, LINE_PHOTO_FLOOR, LINE_PHOTO_INTERVAL)).fetchone():
        return None
    return _next_photo(db, shortlist, quota_snapshot, cleanup=False)


def final_line_cleanup(db):
    """One exact line photo per native cleanup run, on its ordinary serialized worker."""
    return _next_photo(db, _current(db).get('line_climbs', []), {}, cleanup=True)


def _next_photo(db, shortlist, quota_snapshot, *, cleanup):
    from psycopg import Rollback
    from . import fairness_budget
    from .inference_lanes import DIRECT_FLOOR
    from .operation_modes import unattended_sql

    if not shortlist:
        return None
    if cleanup:
        mode = ' AND ' + unattended_sql()
        ready = "u.kind='climb_topo_cleanup' AND u.workflow_id IS NULL"
        rank = "CASE WHEN u.input ? 'previousVerificationId' OR u.input ? 'sourceLineRegistration' THEN 0 ELSE 1 END"
    else:
        mode = ''
        ready = f"""u.kind='climb_topo_verify'
            AND u.input#>>'{{topoVerification,stage}}' IN ('review','ink','ink_regions','ink_region','ink_join')
            AND (u.workflow_id IS NULL OR EXISTS (SELECT 1 FROM dbos.workflow_status q WHERE q.workflow_uuid=u.workflow_id
                AND q.queue_name='inference' AND q.status='ENQUEUED' AND q.priority>={DIRECT_FLOOR}))"""
        rank = """CASE WHEN u.input#>>'{topoVerification,stage}'='review'
            AND (u.input ? 'previousVerificationId' OR u.input ? 'sourceLineRegistration') THEN 0
            WHEN u.input#>>'{topoVerification,stage}'='ink_join' THEN 1
            WHEN u.input#>>'{topoVerification,stage}'='review' AND u.attempt=0 AND u.error_code IS NULL
                AND u.eligible_at<now()-interval '1 day'
                AND NOT EXISTS (SELECT 1 FROM turns t JOIN units picked ON picked.id=t.unit_id
                    WHERE t.created_at>=now()-interval '1 hour' AND picked.input#>>'{topoVerification,stage}'='review'
                    AND NOT (picked.input ? 'previousVerificationId' OR picked.input ? 'sourceLineRegistration'))
                AND NOT EXISTS (SELECT 1 FROM units newer WHERE newer.version_id=u.version_id AND newer.kind=u.kind
                    AND newer.input->>'assetId'=u.input->>'assetId' AND newer.input->'lines'=u.input->'lines'
                    AND newer.ordinal>u.ordinal) THEN 2
            WHEN u.input#>>'{topoVerification,stage}'<>'review' THEN 3 ELSE 4 END"""
    # A source edition often has several climbs on the same photograph. Read
    # its open photo steps once, then rank only steps matching the exact lines.
    # Ink localization can fan out into many crops. Share those turns across
    # sources and photographs. After an hour without an initial review, let
    # an untouched day-old whole photo use a crop turn. Corrections and joins
    # still finish first and the half-hour admission limit stays shared.
    candidates = db.execute("WITH bound AS MATERIALIZED (" + LINE_PHOTO_SQL + mode + """
        AND w.id=ANY(%s::uuid[])), turns AS MATERIALIZED (
            SELECT w.source_id,p.requirement_id,p.unit_id,p.created_at FROM (
                SELECT created_at,(details->>'workId')::uuid work_id,(details->>'requirementId')::uuid requirement_id,
                    (details->>'unitId')::uuid unit_id
                FROM audit WHERE resource_id=%s AND action=%s AND details->>'floor'=%s
                AND created_at>=now()-interval '2 days' ORDER BY created_at DESC LIMIT 96) p
            JOIN climb_work w ON w.id=p.work_id), steps AS MATERIALIZED (
            SELECT u.version_id,u.input->>'assetId' asset,u.input->'lines' lines, min(""" + rank + """) preference,
                   min(u.eligible_at) ready_since
            FROM (SELECT version_id,array_agg(DISTINCT input->>'assetId') assets FROM bound GROUP BY version_id) scope
            JOIN units u ON u.version_id=scope.version_id AND u.input->>'assetId'=ANY(scope.assets)
            WHERE """ + ready + """ AND u.receipt IS NULL AND u.eligible_at<=now()
            AND (u.retry_at IS NULL OR u.retry_at<=now())
            GROUP BY u.version_id,u.input->>'assetId',u.input->'lines')
        SELECT b.* FROM bound b JOIN steps ON steps.version_id=b.version_id
            AND steps.asset=b.input->>'assetId' AND steps.lines=b.input->'lines'
        ORDER BY steps.preference,
                 CASE WHEN steps.preference=2 THEN steps.ready_since END,
                 CASE WHEN steps.preference=3 THEN
                    (SELECT max(t.created_at) FROM turns t WHERE t.source_id=b.source_id) END NULLS FIRST,
                 CASE WHEN steps.preference=3 THEN
                    (SELECT max(t.created_at) FROM turns t WHERE t.requirement_id=b.requirement_id) END NULLS FIRST,
                 CASE WHEN steps.preference=3 THEN steps.ready_since END,
                 EXISTS (SELECT 1 FROM climb_work served WHERE served.source_id=b.source_id AND served.state='imported'),
                 EXISTS (SELECT 1 FROM audit past WHERE past.resource_id=b.work_id AND past.action='rocksuite.climb_work.completed'
                    AND past.details->>'state'='imported'),
                 b.last_progress_at,b.work_id,b.requirement_id LIMIT 128""",
                 (shortlist, fairness_budget.RESOURCE, fairness_budget.PICK, LINE_PHOTO_FLOOR)).fetchall()
    seen = set()
    for item in candidates:
        if item['requirement_id'] in seen:
            continue
        if len(seen) == PHOTO_PROBE_LIMIT:
            break
        seen.add(item['requirement_id'])
        # Release the version and candidate locks immediately after a miss.
        with db.transaction():
            selected = _photo_candidate(db, item, quota_snapshot, cleanup=cleanup)
            if selected:
                return selected
            raise Rollback()
    return None


def _photo_candidate(db, item, quota_snapshot, *, cleanup):
    from . import climb_topos, line_photo_recovery
    from .db import enqueue, audit
    from .inference_lanes import DIRECT_FLOOR

    data = item['input']
    asset_id, lines = data.get('assetId'), data.get('lines')
    if not isinstance(asset_id, str) or not isinstance(lines, list):
        return None
    root = climb_topos.key(asset_id, lines)
    # The binder and verifier both acquire version before unit or requirement.
    if not db.execute('SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE SKIP LOCKED',
                      (item['version_id'],)).fetchone():
        return None
    lookup = line_photo_recovery.cleanup if cleanup else line_photo_recovery.verification
    unit = lookup(db, item['version_id'], root, asset_id, lines)
    if not unit:
        return None
    if climb_topos.reusable(db, item['version_id'], asset_id, lines):
        return None
    # Recheck current generation, source eligibility and holds under locks.
    from .operation_modes import unattended_sql
    mode = ' AND ' + unattended_sql() if cleanup else ''
    current = db.execute(LINE_PHOTO_SQL + mode + """
        AND w.id=%s AND r.id=%s AND line.id=%s LIMIT 1 FOR NO KEY UPDATE OF v,w,r,line SKIP LOCKED""",
        (item['work_id'], item['requirement_id'], item['line_id'])).fetchone()
    if not current or current['input'] != data:
        return None
    details = {'workId': str(item['work_id']), 'requirementId': str(item['requirement_id']),
               'lineRequirementId': str(item['line_id']), 'assetId': asset_id}
    if cleanup:
        audit(db, None, 'rocksuite.final_line_cleanup', unit['id'], details)
        return unit
    if not _quota_route_available(db, unit, quota_snapshot):
        return None
    workflow = f"unit:{unit['id']}:{unit['attempt']}"
    if unit['workflow_id']:
        promoted = db.execute("""UPDATE dbos.workflow_status SET priority=%s WHERE workflow_uuid=(
            SELECT workflow_uuid FROM dbos.workflow_status WHERE workflow_uuid=%s AND queue_name='inference'
            AND name='unit' AND status='ENQUEUED' AND priority>=%s FOR UPDATE SKIP LOCKED) RETURNING workflow_uuid""",
            (ONE_ANSWER_PRIORITY, workflow, DIRECT_FLOOR)).fetchone()
        if not promoted:
            return None
    else:
        db.execute('UPDATE units SET workflow_id=%s WHERE id=%s', (workflow, unit['id']))
        enqueue(db, 'unit', workflow, [str(unit['id']), unit['attempt']], queue='inference', priority=ONE_ANSWER_PRIORITY)
    details.update(workflowId=workflow, priority=ONE_ANSWER_PRIORITY, stage=unit['input']['topoVerification']['stage'])
    audit(db, None, PHOTO_ADMITTED, unit['id'], details)
    from . import fairness_budget
    fairness_budget.record(db, LINE_PHOTO_FLOOR, unit, details)
    return workflow


def photo_admitted(db, unit):
    """Recognize this exact priority seat on the native worker, not a stale tier cache."""
    ticket = db.execute('''SELECT details FROM audit WHERE resource_id=%s AND action=%s
        AND details->>'workflowId'=%s ORDER BY created_at DESC LIMIT 1''',
        (unit['id'], PHOTO_ADMITTED, unit.get('workflow_id'))).fetchone()
    if not ticket:
        return False
    details = ticket['details']
    if details.get('lineRequirementId'):
        current = db.execute(LINE_PHOTO_SQL+' AND w.id=%s AND r.id=%s AND line.id=%s LIMIT 1',
            (details['workId'], details['requirementId'], details['lineRequirementId'])).fetchone()
    else:
        current = db.execute(PHOTO_READY_SQL+' AND w.id=%s AND r.id=%s LIMIT 1',
                             (details['workId'], details['requirementId'])).fetchone()
    if not current or current['version_id'] != unit['version_id']:
        return False
    required = current['input']
    if details.get('lineRequirementId'):
        from . import climb_topos, line_photo_recovery
        root = climb_topos.key(required['assetId'], required['lines'])
        head = line_photo_recovery.latest(db, unit['version_id'], root)
        if str(unit['id']) not in {str(i) for i in line_photo_recovery.members(head)}:
            return False
    return required.get('assetId') == unit['input'].get('assetId') and required.get('lines') == unit['input'].get('lines')


def photo_reassessment(db, action):
    from . import fairness_budget
    # One review can verify several climbs' line sets. The proof belongs to
    # every current consumer, including reviews done outside the priority lane.
    shortlist = _current(db).get('line_climbs', [])
    if not shortlist:
        return None
    return db.execute("""WITH bound AS MATERIALIZED ("""+LINE_PHOTO_BINDING+"""
        AND w.id=ANY(%s::uuid[]) AND r.state='verified'
        AND r.receipt#>>'{preparation,outcome}' IN ('CLEANED','ALREADY_CLEAN'))
        SELECT CASE WHEN w.queued_generation>w.completed_generation THEN q.workflow_uuid END workflow_uuid,
            b.work_id,b.line_id requirement_id,u.id review_id,w.generation,w.completed_generation
        FROM bound b JOIN units u ON u.id=coalesce(b.preparation->>'verificationId',(
            SELECT a.details->>'unitId' FROM audit a WHERE a.resource_id=%s AND a.action=%s
            AND a.details->>'floor'=%s AND a.details->>'workId'=b.work_id::text
            AND a.details->>'requirementId'=b.requirement_id::text AND a.details->>'lineRequirementId'=b.line_id::text
            AND a.created_at>now()-interval '1 day' ORDER BY a.created_at DESC LIMIT 1))::uuid
            AND u.receipt->'preparation'=b.preparation AND u.receipt->>'outcome'=b.preparation->>'outcome'
            AND u.completed_at IS NOT NULL AND u.error_code IS NULL AND u.input->>'assetId'=b.input->>'assetId'
            AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(b.input->'lines') wanted(line)
                WHERE NOT EXISTS (SELECT 1 FROM jsonb_array_elements(u.input->'lines') checked(line) WHERE checked.line=wanted.line))
        JOIN climb_work w ON w.id=b.work_id
        LEFT JOIN dbos.workflow_status q ON q.workflow_uuid='complete-climb:'||w.id||':'||w.queued_generation
        WHERE u.version_id=b.version_id AND u.kind='climb_topo_verify'
        AND ((w.queued_generation>w.completed_generation AND q.name='complete_climb' AND q.queue_name='climbs'
                AND q.status='ENQUEUED' AND q.priority IN (1,100))
            OR (w.queued_generation<=w.completed_generation AND coalesce(q.status,'') NOT IN ('ENQUEUED','PENDING','DELAYED')))
        AND NOT EXISTS (SELECT 1 FROM audit last WHERE last.resource_id=w.id AND last.action='rocksuite.climb_work.completed'
            AND last.created_at>=b.updated_at AND coalesce((last.details->>'receiptCheckStartedAt')::timestamptz,last.created_at)>=b.updated_at)
        AND NOT EXISTS (SELECT 1 FROM audit used WHERE used.resource_id=w.id AND used.action=%s
            AND used.details->>'reviewId'=u.id::text)
        ORDER BY b.updated_at,w.id LIMIT 1 FOR UPDATE OF w SKIP LOCKED""",
        (shortlist, fairness_budget.RESOURCE, fairness_budget.PICK, LINE_PHOTO_FLOOR, action)).fetchone()


def _quota_route_available(db, unit, snapshot):
    if unit['error_code'] not in ('provider_rate_limited', 'subscription_rate_limited'):
        return True
    from .provider import retry_route_offset
    from .provider_admission import limits, options
    request = db.execute('SELECT * FROM provider_admissions WHERE work_id=%s', (unit['id'],)).fetchone()
    from . import topo_cleanup_recovery
    expected_task = 'topo_extraction' if unit['kind'] == 'climb_assess' else topo_cleanup_recovery.task(unit.get('input') or {})
    if not request or request['task'] != expected_task:
        return False
    if not snapshot:
        snapshot['settings'] = db.execute('SELECT configuration FROM settings WHERE id=1').fetchone()
        snapshot['limits'] = limits(db)
    settings = snapshot['settings']
    if not settings:
        return False
    # Use the ordinary route order and durable account/cooldown filters. This
    # only queues work: the executing worker still acquires the live capacity
    # and credential leases under normal arbitration.
    next_request = {**request, 'attempt': unit['attempt'], 'pinned': None,
                    'route_offset': retry_route_offset(db, expected_task, unit['id'], settings)}
    return bool(options(settings['configuration'], next_request, snapshot['limits']))


def dispatch_final_question(db):
    """Expose one final native question to the normal two-slot inference queue."""
    from .inference_admission import dispatch_paused
    if dispatch_paused() or db.execute('SELECT paused FROM settings WHERE id=1').fetchone()['paused']:
        return None
    if not db.execute("SELECT pg_try_advisory_xact_lock(hashtext('rockingest-final-question')) AS locked").fetchone()['locked']:
        return None
    # Priority 4 also serves the fairness floor. Its backlog cannot reserve
    # the priority-3 position for a final answer.
    if db.execute("""SELECT 1 FROM dbos.workflow_status WHERE queue_name='inference'
            AND status IN ('ENQUEUED','PENDING') AND priority=%s LIMIT 1""", (ONE_ANSWER_PRIORITY,)).fetchone():
        return None
    current = _current(db)
    quota_snapshot = {}
    # At most one existing final-answer position per half hour goes to the
    # checked, cleaned photo that can supply a climb's only missing line.
    photo = _final_photo(db, current.get('line_climbs', []), quota_snapshot)
    if photo:
        return photo
    return _final_omission(db, current['one_answer_climbs'], quota_snapshot)


def _final_omission(db, shortlist, quota_snapshot):
    from psycopg import Rollback
    from .db import audit, enqueue

    remaining = set(shortlist)
    for _ in range(min(len(remaining), 8)):
        with db.transaction():
            row = db.execute(FINAL_QUESTION_SQL, (sorted(remaining),)).fetchone()
            if not row:
                return None
            if not _quota_route_available(db, row, quota_snapshot):
                # A cooled account must not mask a different due climb or
                # keep the rejected candidate's version locked for this tick.
                remaining.discard(str(row['work_id']))
                raise Rollback()
            workflow = f"unit:{row['id']}:{row['attempt']}"
            db.execute('UPDATE units SET workflow_id=%s WHERE id=%s', (workflow, row['id']))
            enqueue(db, 'unit', workflow, [str(row['id']), row['attempt']], queue='inference', priority=ONE_ANSWER_PRIORITY)
            audit(db, None, 'rocksuite.final_question_enqueued', row['work_id'],
                  {'unitId': str(row['id']), 'requirementId': str(row['requirement_id']), 'workflowId': workflow,
                   'kind': row['kind'], 'priority': ONE_ANSWER_PRIORITY})
            return workflow
    return None
