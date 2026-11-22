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
    # An omission recovery with nothing live behind it (recovery_stalls): visible, and preparation still runs beside it.
    'recovery_stalled': 'stalled',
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
# An operator's audited hold (operator_held:<reason>) waits for its fix as well, as the issue views already say (views.py):
# it is a visible hold, never a failure (sidecar-e7, 2026-11-22: the 11-21 REGION map hold made 137 climbs also say
# required_work_failed:omission:guidebook_map, and the backlog reports counted it as a failed omission question).
WAIT_PREFIXES = ('host_', 'inference_', 'operator_held:')


def waiting_codes():
    from climbing_ingest_worker.agent_runtime import WAITING_CODES
    return sorted({*WAITING_CODES, 'administrative_pause', 'provider_rate_limited', 'provider_account_unavailable',
                   'worker_recovery'})


def reflect_failed_work(db, candidate):
    """A failed requirement blocks the climb and stays visible as a failure, never as absence. Work that only waits its
    turn is not a failure: the climb shows it pending."""
    if not candidate.get('_workId') or not candidate.get('records'):
        return
    failures = db.execute('''SELECT r.id,r.kind FROM climb_dependencies d
        JOIN climb_requirements r ON r.id=d.requirement_id
        WHERE d.work_id=%s AND d.generation=%s AND d.blocking
          AND r.state NOT IN ('verified','absent') AND
          (r.state='failed' OR EXISTS(SELECT 1 FROM units u WHERE u.id=ANY(r.work_ids) AND u.error_code IS NOT NULL AND u.completed_at IS NULL
            AND NOT (u.error_code=ANY(%s) OR EXISTS(SELECT 1 FROM unnest(%s::text[]) p WHERE starts_with(u.error_code,p)))))
        ORDER BY r.id LIMIT 513''', (candidate['_workId'], candidate['_generation'], waiting_codes(), list(WAIT_PREFIXES))).fetchall()
    if len(failures) > 512:
        raise ValueError('climb_processing_bound')
    if failures:
        candidate['errors'] = sorted({*candidate['errors'], *('required_work_failed:' + f['kind'] for f in failures)})
        candidate['failedWork'] = [{'requirementId': str(f['id']), 'kind': f['kind']} for f in failures]
