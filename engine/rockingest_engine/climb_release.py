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

NEEDED_SQL = f'''SELECT cw.id AS climb,
    array_agg(DISTINCT u.id::text) FILTER (WHERE u.id IS NOT NULL AND u.receipt IS NULL) AS open_units,
    count(DISTINCT r.id)=1 AND bool_and(r.kind='photo-preparation' AND r.state='pending'
        AND r.receipt IS NULL AND cardinality(r.work_ids)=0) AS only_photo
    FROM climb_work cw
    JOIN climb_dependencies d ON d.work_id=cw.id AND d.blocking AND d.generation={current_generation_sql('cw')}
    JOIN climb_requirements r ON r.id=d.requirement_id AND NOT (r.state IN ('verified','absent') AND r.receipt IS NOT NULL)
    LEFT JOIN units u ON u.id=ANY(r.work_ids)
    WHERE cw.state='blocked' AND jsonb_typeof(cw.blocker)='array' AND jsonb_array_length(cw.blocker)=1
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
        _cache.update(at=now, tiers=tiers_from(rows),
                      one_answer_climbs=[str(r['climb']) for r in rows if len(r['open_units'] or []) == 1],
                      photo_climbs=[str(r['climb']) for r in rows if r.get('only_photo')])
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
        u.error_code='inference_account_wait' AND u.eligible_at<=now()-make_interval(secs=>{RELEASE_SECONDS})
        AND EXISTS (SELECT 1 FROM provider_admissions p WHERE p.work_id=u.id AND p.state='waiting'
            AND p.wait_code=u.error_code AND p.unit_attempt_at_request=u.attempt-1)) OR (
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
FINAL_PHOTO_CONFIRM_SQL = (PHOTO_READY_SQL +
    ' AND w.id=%s AND r.id=%s LIMIT 1 FOR NO KEY UPDATE OF v,w,r SKIP LOCKED')


def _final_photo(db, shortlist, quota_snapshot):
    from psycopg import Rollback

    if not shortlist:
        return None
    candidates = db.execute(FINAL_PHOTO_SQL, (shortlist,)).fetchall()
    seen = set()
    for item in candidates:
        if item['requirement_id'] in seen:
            continue
        if len(seen) == PHOTO_PROBE_LIMIT:
            break
        seen.add(item['requirement_id'])
        # Release the version and candidate locks immediately after a miss.
        with db.transaction():
            workflow = _photo_candidate(db, item, quota_snapshot)
            if workflow:
                return workflow
            raise Rollback()
    return None


def _photo_candidate(db, item, quota_snapshot):
    from . import climb_topos, climb_topo_review
    from .db import enqueue, audit

    data = item['input']
    asset_id, lines = data.get('assetId'), data.get('lines')
    if not isinstance(asset_id, str) or not isinstance(lines, list):
        return None
    root = climb_topos.key(asset_id, lines)
    # The binder and verifier both acquire version before unit or requirement.
    if not db.execute('SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE SKIP LOCKED',
                      (item['version_id'],)).fetchone():
        return None
    # Anchor on the newest descendant before testing eligibility or taking a
    # lock. A busy/newer review can never expose an old one through SKIP LOCKED.
    unit = db.execute(f'''WITH latest AS MATERIALIZED (
        SELECT id FROM units WHERE version_id=%s AND kind='climb_topo_verify'
        AND input_key=ANY(%s) ORDER BY ordinal DESC LIMIT 1)
        SELECT u.id,u.kind,u.attempt,u.error_code,u.input,c.receipt AS cleanup_receipt,a.sha256 AS original_sha
        FROM latest JOIN units u USING (id)
        JOIN units c ON c.id=(u.input->>'cleanupId')::uuid
        JOIN climb_media_assets a ON a.asset_id=(u.input->>'assetId')::uuid
        WHERE {NATIVE_DUE_SQL}
        FOR UPDATE OF u SKIP LOCKED''',
        (item['version_id'], climb_topo_review.keys(root))).fetchone()
    if not unit:
        return None
    if (not climb_topo_review.active(unit['input'])
            or unit['input']['topoVerification']['stage'] != 'review'
            or unit['input'].get('cleanupRootKey') != root
            or unit['input'].get('assetId') != asset_id or unit['input'].get('lines') != lines
            or unit['input'].get('originalSha256') != unit['original_sha']
            or not unit['cleanup_receipt'] or unit['cleanup_receipt'] != unit['input'].get('result')):
        return None
    if climb_topos.reusable(db, item['version_id'], asset_id, lines):
        return None
    # Recheck current generation, source eligibility and holds under locks.
    current = db.execute(FINAL_PHOTO_CONFIRM_SQL,
                         (item['work_id'], item['requirement_id'])).fetchone()
    if not current or current['input'] != data:
        return None
    if not _quota_route_available(db, unit, quota_snapshot):
        return None
    workflow = f"unit:{unit['id']}:{unit['attempt']}"
    db.execute('UPDATE units SET workflow_id=%s WHERE id=%s', (workflow, unit['id']))
    enqueue(db, 'unit', workflow, [str(unit['id']), unit['attempt']], queue='inference', priority=ONE_ANSWER_PRIORITY)
    audit(db, None, PHOTO_ADMITTED, unit['id'],
          {'workId': str(item['work_id']), 'requirementId': str(item['requirement_id']),
           'workflowId': workflow, 'priority': ONE_ANSWER_PRIORITY})
    return workflow


def photo_admitted(db, unit):
    """Recognize this exact priority seat on the native worker, not a stale tier cache."""
    ticket = db.execute('''SELECT details FROM audit WHERE resource_id=%s AND action=%s
        AND details->>'workflowId'=%s ORDER BY created_at DESC LIMIT 1''',
        (unit['id'], PHOTO_ADMITTED, unit.get('workflow_id'))).fetchone()
    if not ticket:
        return False
    details = ticket['details']
    current = db.execute(PHOTO_READY_SQL+' AND w.id=%s AND r.id=%s LIMIT 1',
                         (details['workId'], details['requirementId'])).fetchone()
    if not current or current['version_id'] != unit['version_id']:
        return False
    required = current['input']
    return required.get('assetId') == unit['input'].get('assetId') and required.get('lines') == unit['input'].get('lines')


def _quota_route_available(db, unit, snapshot):
    if unit['error_code'] not in ('provider_rate_limited', 'subscription_rate_limited'):
        return True
    from .provider import retry_route_offset
    from .provider_admission import limits, options
    request = db.execute('SELECT * FROM provider_admissions WHERE work_id=%s', (unit['id'],)).fetchone()
    expected_task = 'topo_extraction' if unit['kind'] == 'climb_assess' else 'topo_verification'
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
    # Topo cleaning no longer takes the priority-3 seat. The original photograph
    # is delivered first; the clean replacement runs at the idle tier.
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
