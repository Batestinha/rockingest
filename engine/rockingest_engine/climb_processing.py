"""Unfinished or failed Rockingest work keeps a climb from delivery.

Rules 4 delivered a climb while its own source review, topo cleanup, maps or
access were still pending, and listed that work in `climb.processing`: 242 of the
first 291 v2 deliveries went out that way. The user decided on 2026-11-18 that a
climb is delivered only when all of its Rockingest work is done. Genuine source
gaps confirmed by an independent check stay allowed, as verified omissions; there
is no placeholder for an unknown rock. Rules 5 (shared package 2.1.0) refuses any
`processing` entry at the owner as well.

Pending work therefore stays an explicit blocker on the candidate and its
climb_work row. It is still *work*, not a defect: preparation and omission
assessment keep running beside it, so finishing a review does not start a
second, sequential wait for maps or access.
"""
from .db import stable_id


# Work a climb may still be waiting for, by blocker prefix. These never stop
# preparation; any other error (identity, authorization, graph conflict, changed
# evidence) does.
WORK = {
    'unfinished_subject': 'source_review', 'required_processing_pending': 'source_review',
    'climb_requirements_pending': 'source_review', 'unfinished_media': 'topo_render',
    'container_neighbour_evidence_pending': 'container_maps',
    'container_map_assessment_pending': 'container_maps',
    'container_outline_maps_pending': 'container_maps',
    'container_outline_maps_unresolved': 'container_maps',
    'container_map_staging_pending': 'container_maps',
    'approach_routing_pending': 'access', 'approach_classification_pending': 'access',
    'pending_work': 'pending', 'required_work_failed': 'failed',
    # A person reviews the import proposal (climb_proposals); preparation continues meanwhile.
    'awaiting_human_review': 'review',
}


def is_work(error):
    return error.split(':', 1)[0] in WORK


def only_work(candidate):
    """True when nothing but owed work stands between the candidate and delivery."""
    return all(is_work(error) for error in candidate['errors'])


def expose_processing(candidate):
    """No processing state is ever delivered; pending work stays in `errors`."""
    if candidate.get('records'):
        candidate['records'][0]['fields']['climb'].pop('processing', None)


def pending_element(candidate, element, reason):
    """Record work the climb still owes as a blocker, with its reason for display."""
    candidate['errors'] = sorted({*candidate['errors'], 'pending_work:' + element})
    owed = candidate.setdefault('pendingWork', [])
    entry = {'key': stable_id('climb-pending-work-v1', candidate['id'], element, reason), 'element': element, 'reason': reason}
    if entry not in owed:
        owed.append(entry)


def declared_pending(candidate, element):
    """Rules 4 let a declared pending element pass the seal. Nothing is declared now."""
    return False


# A unit's code that says its work waits its turn (capacity, an account, a worker's recovery), not that it failed
# (ingestion speed, 2026-11-20: 110 climbs said required_work_failed while every one only waited:
# inference_account_wait 60, worker_recovery 16, host_capacity_paused 5).
WAIT_PREFIXES = ('host_', 'inference_', 'worker_')


def waiting_codes():
    from climbing_ingest_worker.agent_runtime import WAITING_CODES
    return sorted({*WAITING_CODES, 'administrative_pause', 'provider_rate_limited', 'provider_account_unavailable',
                   'worker_recovery'})


# A timed-out unit that will run again (a queued, running or delayed workflow, or a retry time) only waits, for its first
# RETRY_WAIT_ATTEMPTS attempts: Altos Picos' inventory read timed out and was queued again while its climbs said
# required_work_failed (ingestion quality, 2026-11-20). Bounded, so a unit failing the same way in a backoff loop reads as
# failed again, never as waiting for good; other codes stay failures until a bounded, visible retry wait exists.
RETRY_WAIT_CODES = ('agent_timeout',)
RETRY_WAIT_ATTEMPTS = 3
RETRYING = f"""(u.error_code IN ({','.join("'" + code + "'" for code in RETRY_WAIT_CODES)}) AND u.attempt<={RETRY_WAIT_ATTEMPTS}
    AND (u.retry_at IS NOT NULL OR EXISTS(SELECT 1 FROM dbos.workflow_status retry
        WHERE retry.workflow_uuid=u.workflow_id AND retry.status IN ('ENQUEUED','PENDING','DELAYED'))))"""


def _literal(text):
    return "'" + str(text).replace("'", "''").replace('%', '%%') + "'"


def failing_sql(requirement='r'):
    """SQL (for a query with parameters): the requirement failed, or a unit of it stopped on an error that is no wait and
    that nothing will run again."""
    waiting = ','.join(_literal(code) for code in waiting_codes())
    prefixes = ' OR '.join(f'starts_with(u.error_code,{_literal(prefix)})' for prefix in WAIT_PREFIXES)
    return f"""({requirement}.state='failed' OR EXISTS(SELECT 1 FROM units u WHERE u.id=ANY({requirement}.work_ids)
        AND u.error_code IS NOT NULL AND u.completed_at IS NULL
        AND NOT (u.error_code IN ({waiting}) OR {prefixes}) AND NOT {RETRYING}))"""


def reflect_failed_work(db, candidate):
    """A failed requirement blocks the climb and stays visible as a failure, never as absence. Work that only waits its
    turn is not a failure: the climb shows it pending."""
    if not candidate.get('_workId') or not candidate.get('records'):
        return
    failures = db.execute(f'''SELECT r.id,r.kind FROM climb_dependencies d
        JOIN climb_requirements r ON r.id=d.requirement_id
        WHERE d.work_id=%s AND d.generation=%s AND d.blocking
          AND r.state NOT IN ('verified','absent') AND {failing_sql('r')}
        ORDER BY r.id LIMIT 513''', (candidate['_workId'], candidate['_generation'])).fetchall()
    if len(failures) > 512:
        raise ValueError('climb_processing_bound')
    if failures:
        candidate['errors'] = sorted({*candidate['errors'], *('required_work_failed:' + f['kind'] for f in failures)})
        candidate['failedWork'] = [{'requirementId': str(f['id']), 'kind': f['kind']} for f in failures]


RECOVERED = 'rocksuite.climb_work.failed_work_recovered'
RECOVERED_PER_PASS = 25
RECOVERED_EVERY_SECONDS = 300
_recovered_checked = {'at': None}


def maintain_recovered(db, *, clock=None):
    """From climb_work.maintain: a climb judged while its work failed says required_work_failed until it is judged again,
    and nothing wakes it when that work is queued again or turns out only to wait (12 climbs for 9 h, 2026-11-20). Those
    whose current requirements no longer fail are judged again, RECOVERED_PER_PASS a pass, oldest first. Self-limiting:
    judged, they no longer say it (or it is true again), and a climb already woken waits for its own completion."""
    import time
    from .climb_requirements import current_generation_sql
    from .db import audit
    now = (clock or time.monotonic)()
    if _recovered_checked['at'] is not None and now - _recovered_checked['at'] < RECOVERED_EVERY_SECONDS:
        return 0
    _recovered_checked['at'] = now
    rows = db.execute(f'''UPDATE climb_work SET generation=generation+1,updated_at=now() WHERE id IN (
        SELECT w.id FROM climb_work w JOIN versions v ON v.id=w.version_id AND v.current
        WHERE w.state NOT IN ('imported','withdrawn','superseded','running') AND w.completed_generation>=w.generation
          AND w.blocker::text LIKE '%%required\\_work\\_failed:%%'
          AND NOT EXISTS(SELECT 1 FROM climb_dependencies d JOIN climb_requirements r ON r.id=d.requirement_id
              WHERE d.work_id=w.id AND d.generation={current_generation_sql('w')} AND d.blocking
              AND r.state NOT IN ('verified','absent') AND {failing_sql('r')})
        ORDER BY w.updated_at,w.id LIMIT %s FOR UPDATE OF w SKIP LOCKED) RETURNING id''', (RECOVERED_PER_PASS,)).fetchall()
    if rows:
        audit(db, None, RECOVERED, None, {'climbs': sorted(str(r['id']) for r in rows), 'policy': 'failed-work-recovered-v1'})
    return len(rows)
