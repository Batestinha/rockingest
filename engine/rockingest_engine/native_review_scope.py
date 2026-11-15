"""Preserve an existing native repair step's boundary through its review."""
import json

from psycopg.types.json import Jsonb

from .climb_context_work import active, targets, evidence
from .db import audit

POLICY = 'native-step-review-boundary-v1'
KEY = 'nativeReviewScope'


def boundary(data):
    if active(data.get('climbContext')):
        return None
    retained = data.get(KEY)
    if retained and retained.get('policy') == POLICY:
        return retained
    if data.get('scope') and data.get('repairPlan') is not None:
        return {'policy': POLICY, 'targets': sorted(set(data['scope'])),
                'evidence': sorted(set(data.get('evidenceScope') or []))}
    return None


def carry(data):
    step = boundary(data)
    return {KEY: step, 'scope': step['targets'], 'evidenceScope': step['evidence']} if step else {}


def scope(graph, packet, step):
    # A native plan can explicitly ask to extract/check an entire original
    # anchor. That intent includes its newly introduced records. Coverage owed
    # only because an entity was removed does not expand to sibling records.
    selected = set(step['targets'])
    anchors = {t.removeprefix('coverage:') for t in selected if t.startswith('coverage:')}
    for prefix, collection in (('entity', 'entities'), ('claim', 'claims'), ('feature', 'features')):
        selected.update(prefix+':'+item['id'] for item in graph[collection]
                        if anchors & set(item.get('evidence', [])) or item.get('anchorId') in anchors)
    return targets(graph, packet, {**step, 'targets': sorted(selected)})


def limit(graph, packet, extra):
    step = boundary(extra)
    if not step:
        return extra
    if not extra.get(KEY):
        step = {**step, 'evidence': sorted(set(step['evidence']) | set(evidence(graph, step)))}
    selected = scope(graph, packet, step)
    return {**extra, KEY: step, 'scope': extra.get('scope') or step['targets'],
            'targets': [t for t in extra.get('targets', []) if t in selected],
            'findings': [f for f in extra.get('findings', []) if f['target'] in selected or f['target'] == 'graph']}


def continue_step(db, row, graph, packet, unit, checks, issues):
    """Missing checks finish this step before its remaining plan advances."""
    step = boundary(unit['input'])
    if not step:
        return False
    selected = scope(graph, packet, step)
    required = sorted(t for t in selected if checks.get(t) != 'accepted')
    findings = [f for f in issues if f['target'] in selected or f['target'] == 'graph']
    if not required and not findings:
        return False
    from . import interpretation as engine
    extra = {**carry(unit['input']), 'repairPlan': unit['input'].get('repairPlan'),
             'cycle': str(unit['id'])}
    if findings:
        engine.queue_repair(db, row, packet, graph, **extra)
    else:
        engine.work(db, row, 'review_interpretation', packet, targets=required, findings=[], **extra)
    return True


def admit(db, unit):
    """Bound an unspent old review without changing its native plan or evidence."""
    data = unit['input']
    if (unit['kind'] != 'review_interpretation' or not boundary(data)
            or any(data.get(key) for key in ('feedbackId', 'imageInspectionStage',
                'reconciliationProtocol', 'imageVariantComparison', 'formatSourceBlob'))
            or db.execute('SELECT 1 FROM agent_attempts WHERE unit_id=%s LIMIT 1', (unit['id'],)).fetchone()):
        return unit
    from . import blobs, interpretation as engine
    row = db.execute('SELECT * FROM interpretation_units WHERE id=%s FOR UPDATE', (data['rootId'],)).fetchone()
    if not row or str(row['revision_id']) != data['revisionId']:
        return unit
    packet = json.loads(blobs.read(row['evidence_blob']))
    graph = engine.graph_for(db, row)
    extra = {key: value for key, value in data.items() if key not in
             ('recipe', 'interpretationId', 'rootId', 'evidenceBlob', 'revisionId', 'strategy')}
    bounded = limit(graph, packet, extra)
    if bounded['targets'] == extra.get('targets', []):
        return unit
    identifier = engine.work(db, row, unit['kind'], packet, **bounded)
    if str(identifier) == str(unit['id']):
        return unit
    db.execute('''UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL,retry_at=NULL
        WHERE id=%s AND receipt IS NULL''', (Jsonb({'replacedByNativeStepReview': str(identifier),
            'policy': POLICY, 'acceptedCoverage': False}), unit['id']))
    result = db.execute('SELECT * FROM units WHERE id=%s', (identifier,)).fetchone()
    db.execute('UPDATE interpretation_units SET state=%s,completed_at=NULL WHERE id=%s',
               ('diagnosing' if result['kind'] == 'diagnose_interpretation' else 'verifying', row['id']))
    result.update({key: unit[key] for key in ('climb_work', 'climb_focus', 'climb_anchor') if key in unit})
    audit(db, None, 'interpretation.native_step_review_bounded', row['id'], {
        'policy': POLICY, 'previousWorkId': str(unit['id']), 'workId': str(identifier),
        'previousTargets': len(data.get('targets', [])), 'targets': result['input'].get('targets', []),
        'remainingPlanSteps': len(data.get('repairPlan') or []),
        'candidateChanged': False, 'nativeChecksAuthored': False, 'acceptedCoverage': False})
    return result
