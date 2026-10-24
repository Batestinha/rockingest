"""Versioned native comparison of exact line geometry with source pixels.

Diagnostics and dependency renewal confer no semantic or approval authority.
Old graphs, paid receipts and budgets are retained for the native reviewer.
"""
import json

from .db import audit, canonical, digest

POLICY = 'labelled-source-line-comparison-v1'
KINDS = {'route_line', 'access_path'}
MAX_LINES = 8
GUIDANCE = '''For each required line feature, compare its labelled diagnostic with
the unmarked original beside it, then check the full original for omitted paths.
The pink line is the exact candidate; its label is a candidate identifier, not a
source marking. Check that line's actual bends, start, exit and printed number.
A correct description of the intended route does not validate different coordinates.
Use the original image coordinate frame, not coordinates within a diagnostic crop.
Report concrete mismatches as findings; do not accept a line merely because its
label or associated climb is correct. Keep unrelated accepted records unchanged.'''


def pin(packet):
    return packet if packet.get('geometryReviewPolicy') == POLICY else {**packet, 'geometryReviewPolicy': POLICY}


def dependencies(values, graph, packet):
    if packet.get('geometryReviewPolicy') != POLICY:
        return values
    targets = {'feature:' + f['id'] for f in graph['features'] if f['kind'] in KINDS}
    return {target: digest({'dependency': value, 'geometryReviewPolicy': POLICY})
            if target in targets else value for target, value in values.items()}


def batch(graph, packet, extra):
    """Bound ordinary line comparisons; existing continuation retains the rest.

Explicit native repair plans and multi-original inspections keep their scopes.
The whole graph and originals remain visible; omitted checks stay pending.
"""
    if (packet.get('geometryReviewPolicy') != POLICY or extra.get('scope')
            or extra.get('repairPlan') or extra.get('imageInspectionStage')):
        return extra
    lines = {'feature:' + f['id']: f['anchorId'] for f in graph['features'] if f['kind'] in KINDS}
    requested = extra.get('targets', [])
    deferred = [target for target in requested if target in lines][MAX_LINES:]
    if not deferred:
        return extra
    withheld = set(deferred) | {'coverage:' + lines[target] for target in deferred}
    return {**extra, 'targets': [target for target in requested if target not in withheld]}


def refresh(db, version_id):
    """Once per completed legacy graph, request real review of affected lines."""
    from . import blobs, interpretation as engine, knowledge as k
    rows = db.execute('''SELECT i.* FROM interpretation_units i WHERE i.version_id=%s
        AND i.state='complete' AND i.revision_id IS NOT NULL
        AND NOT EXISTS(SELECT 1 FROM units u WHERE u.input->>'rootId'=i.id::text AND u.receipt IS NULL)
        AND NOT EXISTS(SELECT 1 FROM audit a WHERE a.resource_id=i.id
            AND a.action='interpretation.geometry_review_upgraded' AND a.details->>'policy'=%s
            AND a.details->>'revisionId'=i.revision_id::text)
        ORDER BY i.ordinal LIMIT 8 FOR UPDATE OF i SKIP LOCKED''', (version_id, POLICY)).fetchall()
    queued = 0
    for row in rows:
        packet = json.loads(blobs.read(row['evidence_blob']))
        graph = engine.graph_for(db, row)
        upgraded = pin(packet)
        before, after = k.dependencies(graph, packet), k.dependencies(graph, upgraded)
        targets = sorted(target for target in after if before.get(target) != after[target])
        if targets:
            db.execute('UPDATE interpretation_units SET evidence_blob=%s WHERE id=%s',
                       (blobs.put(canonical(upgraded)), row['id']))
            engine.next_review(db, row, upgraded, graph, cycle=POLICY, instructions=GUIDANCE)
            db.execute("UPDATE interpretation_runs SET state='active',completed_at=NULL WHERE version_id=%s", (version_id,))
            db.execute('UPDATE versions SET complete_at=NULL WHERE id=%s', (version_id,))
            queued += 1
        audit(db, None, 'interpretation.geometry_review_upgraded', row['id'], {
            'policy': POLICY, 'revisionId': str(row['revision_id']), 'targets': targets,
            'candidateChanged': False, 'nativeChecksAuthored': False, 'humanApprovalCreated': False})
    return queued
