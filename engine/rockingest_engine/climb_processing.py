"""Visibility of verified subsets is independent of unfinished processing.

Only enumerated work blockers can become visible processing state. Identity,
authorization, graph conflicts and changed evidence remain delivery blockers.
"""
from .db import stable_id


WORK = {
    'unfinished_subject': 'source_review', 'required_processing_pending': 'source_review',
    'climb_requirements_pending': 'source_review', 'unfinished_media': 'topo_render',
    'container_neighbour_evidence_pending': 'container_maps',
    'container_map_assessment_pending': 'container_maps',
    'container_outline_maps_pending': 'container_maps',
    'container_outline_maps_unresolved': 'container_maps',
    'container_map_staging_pending': 'container_maps',
    'approach_routing_pending': 'access', 'approach_classification_pending': 'access',
}


def expose_processing(candidate):
    if not candidate.get('records'):
        return
    details = candidate['records'][0]['fields']['climb']
    processing = {p['key']: p for p in details.get('processing', [])}
    blocked = []
    for error in candidate['errors']:
        element = WORK.get(error.split(':', 1)[0])
        if element is None:
            blocked.append(error)
            continue
        key = stable_id('climb-processing-v2', candidate['id'], error)
        processing[key] = dict(key=key, element=element, status='PENDING', reason=error)
    details['processing'] = sorted(processing.values(), key=lambda p: p['key'])
    candidate['errors'] = blocked


def pending_element(candidate, element, reason):
    details = candidate['records'][0]['fields']['climb']
    key = stable_id('climb-processing-v2', candidate['id'], element, reason)
    values = {p['key']: p for p in details.get('processing', [])}
    values[key] = dict(key=key, element=element, status='PENDING', reason=reason)
    details['processing'] = sorted(values.values(), key=lambda p: p['key'])


def declared_pending(candidate, element):
    return any(p['element'] == element for p in candidate['records'][0]['fields']['climb'].get('processing', []))


def reflect_failed_work(db, candidate):
    """Display actual failed requirements without converting them to absence."""
    if not candidate.get('_workId') or not candidate.get('records'):
        return
    failures = db.execute('''SELECT r.id,r.kind FROM climb_dependencies d
        JOIN climb_requirements r ON r.id=d.requirement_id
        WHERE d.work_id=%s AND d.generation=%s AND d.blocking
          AND r.state NOT IN ('verified','absent') AND
          (r.state='failed' OR EXISTS(SELECT 1 FROM units u WHERE u.id=ANY(r.work_ids) AND u.error_code IS NOT NULL AND u.completed_at IS NULL))
        ORDER BY r.id LIMIT 513''', (candidate['_workId'], candidate['_generation'])).fetchall()
    if len(failures) > 512:
        raise ValueError('climb_processing_bound')
    details = candidate['records'][0]['fields']['climb']
    processing = {p['key']: p for p in details.get('processing', [])}
    for failure in failures:
        kind = failure['kind']
        element = ('topo_render' if any(word in kind for word in ('topo', 'photo', 'image')) else
                   'access' if any(word in kind for word in ('approach', 'access')) else
                   'container_maps' if any(word in kind for word in ('container', 'map')) else 'source_review')
        key = stable_id('climb-processing-failed-v2', str(failure['id']))
        processing[key] = dict(key=key, element=element, status='FAILED',
            reason='Required processing failed; verified information remains available')
        if element == 'topo_render':
            for media in candidate['records'][0]['fields']['media']:
                if media.get('imageView'):
                    media['imageView']['processing'] = 'FAILED'
    details['processing'] = sorted(processing.values(), key=lambda p: p['key'])
