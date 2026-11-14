"""Readiness of a climb's evidence, independent of unrelated source branches.

Native checks are consulted at their current dependency hashes. A completed
review on an earlier graph, or a human approval alone, cannot close newer work.
Optional characterisers may continue after import.
"""
import json

from . import blobs

REQUIRED_FIELDS = frozenset(('name', 'source_name', 'parent', 'subject_relation',
    'spatial_observation', 'latitude', 'longitude', 'map_position', 'climbing_problem',
    'rock_photo', 'topo_line', 'topo_reference', 'subject_kind',
    'location_description', 'whereabouts', 'source_whereabouts', 'served_by_parking', 'approach_route'))
REQUIRED_FEATURES = frozenset(('rock_photo','route_line','topo_reference','map_marker','map_figure'))


def settled_subjects(db, version_id, subjects=None):
    bindings = db.execute('''SELECT b.entity_key,b.source_subject_id FROM source_entity_bindings b
        JOIN entities e ON e.key=b.entity_key WHERE e.version_id=%s
        AND (%s::uuid[] IS NULL OR b.source_subject_id=ANY(%s::uuid[])) LIMIT 50001''',
        (version_id, subjects, subjects)).fetchall()
    if len(bindings)>50000:
        raise ValueError('climb_subject_bound')
    keys={r['entity_key']:str(r['source_subject_id']) for r in bindings}
    held=set()
    facts=db.execute('''SELECT f.id,f.subject_key,f.page_id,f.ready,f.field,
        EXISTS(SELECT 1 FROM decisions d JOIN decision_requests q ON q.id=d.request_id
          WHERE d.fact_id=f.id AND d.fact_sha256=f.fact_sha256 AND d.decision='approved' AND q.state='committed'
          AND NOT EXISTS(SELECT 1 FROM deliveries old WHERE old.id=q.id AND old.state='revoked')) approved
        FROM facts f WHERE f.version_id=%s AND NOT f.superseded AND f.subject_key=ANY(%s)
        AND f.field=ANY(%s) LIMIT 100001''', (version_id,list(keys),list(REQUIRED_FIELDS))).fetchall()
    if len(facts)>100000:
        raise ValueError('climb_readiness_bound')
    for fact in facts:
        if not fact['ready'] or not fact['approved']:
            held.add(keys[fact['subject_key']])
    units=db.execute('''SELECT i.* FROM interpretation_units i WHERE i.version_id=%s AND (
        EXISTS(SELECT 1 FROM interpretation_publications p JOIN facts f ON f.id=p.fact_id
          WHERE p.interpretation_id=i.id AND NOT f.superseded AND f.subject_key=ANY(%s))
        OR EXISTS(SELECT 1 FROM interpretation_reconciliations r WHERE r.interpretation_id=i.id AND r.subject_key=ANY(%s))
        OR i.page_ids ?| %s::text[]) LIMIT 10001''',
        (version_id,list(keys),list(keys),list({str(f['page_id']) for f in facts}))).fetchall()
    if len(units)>10000:
        raise ValueError('climb_readiness_bound')
    from .interpretation import graph_for,check_status
    from .interpretation_publish import projected_identities
    for unit in units:
        if not unit['revision_id']:
            # Until this page's native inventory exists, unfinished discovery
            # cannot be mistaken for absent photo, line or ancestry evidence.
            held.update(keys[f['subject_key']] for f in facts if str(f['page_id']) in unit['page_ids'])
            continue
        graph=graph_for(db,unit)
        packet=json.loads(blobs.read(unit['evidence_blob']))
        _,checks=check_status(db,unit,graph,packet)
        projected=projected_identities(unit,graph,packet)
        owners={ref:keys[p['key']] for ref,p in projected.items() if p['key'] in keys}
        for ref,subject in owners.items():
            required={'entity:'+ref}
            required.update('claim:'+c['id'] for c in graph['claims']
                if c['subjectId']==ref and c['field'] in REQUIRED_FIELDS)
            required.update('feature:'+f['id'] for f in graph['features']
                if ref in f.get('subjectIds',[]) and f['kind'] in REQUIRED_FEATURES)
            anchors={a for c in graph['claims'] if 'claim:'+c['id'] in required for a in c['evidence']}
            anchors.update(f['anchorId'] for f in graph['features'] if 'feature:'+f['id'] in required)
            required.update('coverage:'+anchor for anchor in anchors if 'coverage:'+anchor in checks)
            if any(checks.get(target)!='accepted' for target in required):
                held.add(subject)
    # Capture/render/extraction for these pages is a prerequisite. Native
    # interpretation jobs are checked above per target, not by whole-job state.
    pending=db.execute('''SELECT DISTINCT f.subject_key FROM units u JOIN facts f
        ON f.page_id::text=u.input->>'pageId' WHERE u.version_id=%s AND f.version_id=%s
        AND f.subject_key=ANY(%s) AND NOT f.superseded AND u.receipt IS NULL
        AND u.kind=ANY(%s)''',(version_id,version_id,list(keys),
        ['capture','render','render_web','extract','image_regions','map_calibration'])).fetchall()
    held.update(keys[r['subject_key']] for r in pending)
    return frozenset(keys.values())-held
