"""A versioned native work boundary for one climb and its shared context.

This selects work, never truth. Exact native target checks still authorize
publication. A parent can be checked and reused while the rest of its source
graph remains unfinished; a scope is never a whole-source completion receipt.
"""
import json

from psycopg.types.json import Jsonb

from . import knowledge as k
from .db import audit, digest

POLICY = 'climb-context-work-v1'
GUIDANCE = '''Finish the supplied climbContext and its physical dependencies.
The complete candidate and originals remain source context, not a request to
finish every neighbouring climb. Inspect every requested target and all evidence
needed for its identity, ownership and relationships. Correct actual conflicts
in that context; never guess a parent, omit supported information or declare
unfinished source work absent. Leave unrelated records and findings pending.
An accepted context is reusable by neighbouring climbs, not acceptance of the
whole source. Native target checks and ordinary publication rules still apply.'''


def active(context):
    return isinstance(context, dict) and context.get('policy') == POLICY


def carry(data):
    from .climb_plan_checkpoint import carry as carry_checkpoint
    return {'climbContext': data['climbContext'], **carry_checkpoint(data)} if active(data.get('climbContext')) else {}


def pending(graph, packet, data, checks, issues):
    """Keep the boundary until its actual checks and findings are satisfied."""
    context = data.get('climbContext')
    if not active(context):
        return False
    scope = targets(graph, packet, context)
    return (any(checks.get(t) != 'accepted' for t in scope)
            or any(f['target'] in scope or f['target'] == 'graph' for f in issues))


def targets(graph, packet, context):
    """Physical dependency closure, without a reverse edge to sibling climbs.

    Coverage checks inspect their whole original anchor, but do not accept each
    entity or value on it. Those records retain their own independent checks.
    Removing a required record still owes coverage of its retained originals.
    """
    index = k.index_graph(graph)
    collections = {'entity': 'entities', 'claim': 'claims', 'feature': 'features', 'coverage': 'coverage'}
    known = {prefix+':'+ref for prefix, collection in collections.items() for ref in index[collection]}
    known.update('coverage:'+ref for ref in packet['targets'])
    pending = list(context['targets'])
    if set(pending)-known:
        pending += ['coverage:'+ref for ref in context.get('evidence', []) if 'coverage:'+ref in known]
    result = set()
    while pending:
        target = pending.pop()
        if target in result or target not in known:
            continue
        result.add(target)
        kind, _, ref = target.partition(':')
        item = index[collections[kind]].get(ref)
        if kind == 'entity':
            if item['parentId']:
                pending.append('entity:'+item['parentId'])
            if not (item['name'].strip() or item['label'].strip()):
                pending += ['feature:'+f['id'] for f in k.anonymous_identity_features(item, graph, packet)]
                pending += ['claim:'+c['id'] for c in k.anonymous_identity_claims(item, graph, packet)]
                # A malformed defining claim is still required repair work.
                # Eligibility for acceptance remains with knowledge validation;
                # hiding its error here would repeatedly review an invalid rock.
                pending += ['claim:'+c['id'] for c in graph['claims'] if c['subjectId'] == ref
                            and c['field'] in ('location_description', 'whereabouts', 'source_whereabouts')]
        elif kind == 'claim':
            pending.append('entity:'+item['subjectId'])
            if item.get('targetId'):
                pending.append('entity:'+item['targetId'])
            if item.get('featureId'):
                pending.append('feature:'+item['featureId'])
            if item['field'] in ('location_description', 'whereabouts', 'source_whereabouts'):
                pending += ['coverage:'+a for a in set(item['evidence']) & set(packet['targets'])]
        elif kind == 'feature':
            subjects,features=k.feature_requirements(item,index)
            pending += ['entity:'+s for s in subjects]
            pending += ['feature:'+f for f in features]
            if item['kind'] in ('symbol', 'legend'):
                pending.append('coverage:'+item['anchorId'])
    return result


def evidence(graph, context):
    index = k.index_graph(graph)
    refs = set()
    for target in context['targets']:
        kind, _, ref = target.partition(':')
        if kind == 'coverage':
            refs.add(ref)
        else:
            item = index[{'entity': 'entities', 'claim': 'claims', 'feature': 'features'}[kind]].get(ref)
            if item:
                refs.update(item.get('evidence', []))
                if item.get('anchorId'):
                    refs.add(item['anchorId'])
    return sorted(refs)


def manifest(graph, packet, context):
    dependencies = k.dependencies(graph, packet)
    return {'policy': POLICY, 'climbId': context['climbId'], 'rootId': context['rootId'],
            'targets': {t: dependencies[t] for t in sorted(targets(graph, packet, context)) if t in dependencies}}


def scoped(graph, packet, extra):
    """Bind a new immutable request to its actual current dependency hashes."""
    context = extra.get('climbContext')
    if not active(context):
        return extra
    scope = targets(graph, packet, context)
    return {**extra, 'scope': sorted(scope),
            'targets': [t for t in extra.get('targets', []) if t in scope],
            'findings': [f for f in extra.get('findings', []) if f['target'] in scope or f['target'] == 'graph'],
            'climbContext': {**context, 'dependencySha256': digest(manifest(graph, packet, context))}}


def admit(db, unit):
    """Select required work at an unspent request boundary.

    Paid inputs, human feedback and image inspections keep their requests.
    An unspent native plan can checkpoint for a different required dependency;
    its exact intent resumes after that context passes independent review.
    """
    data = unit['input']
    focus = unit.get('climb_focus') or {}
    from .climb_plan_checkpoint import eligible, KEY, POLICY as CHECKPOINT_POLICY
    checkpoint = focus.get('nativePlanCheckpoint') and eligible(unit)
    protected = ('imageVariantComparison', 'reconciliationProtocol', 'feedbackId',
                 'imageInspectionStage', 'planInspectionPolicy', 'formatSourceBlob')
    if (unit['kind'] not in ('review_interpretation', 'repair_interpretation', 'diagnose_interpretation')
            or not focus.get('requiredTargets') or active(data.get('climbContext'))
            or any(data.get(key) for key in protected)
            or not checkpoint and (data.get('scope') or data.get('repairPlan')
                                   or data.get('recipeId') or data.get('evidenceScope') is not None)
            or focus.get('requiredRevisionId') != data.get('revisionId')
            or db.execute('SELECT 1 FROM agent_attempts WHERE unit_id=%s LIMIT 1', (unit['id'],)).fetchone()):
        return unit
    from . import blobs, interpretation as engine
    row = db.execute('SELECT * FROM interpretation_units WHERE id=%s FOR UPDATE', (data['rootId'],)).fetchone()
    if not row or str(row['revision_id']) != data['revisionId']:
        return unit
    packet = json.loads(blobs.read(row['evidence_blob']))
    graph = engine.graph_for(db, row)
    issues = engine.findings(db, row['id'])
    # A malformed graph cannot be made valid by hiding its global defect.
    if any(f['target'] == 'graph' for f in issues + k.validate(graph, packet)):
        return unit
    context = {'policy': POLICY, 'climbId': focus['climbId'], 'rootId': data['rootId'],
               'originRevisionId': data['revisionId'], 'targets': sorted(set(focus['requiredTargets']))}
    context['evidence'] = evidence(graph, context)
    scope = targets(graph, packet, context)
    if not scope:
        return unit
    extra = {key: value for key, value in data.items() if key not in
             ('recipe', 'interpretationId', 'rootId', 'evidenceBlob', 'revisionId', 'strategy')}
    if checkpoint:
        extra = {KEY: {'policy': CHECKPOINT_POLICY, 'workId': str(unit['id'])}}
    extra.update(climbContext=context, contextFrom=str(unit['id']), findings=issues)
    selected_issues = [f for f in issues if f['target'] in scope]
    mechanical = [f for f in k.validate(graph, packet) if f['target'] in scope]
    extra['findings'] += [f for f in mechanical if f not in extra['findings']]
    kind = ('diagnose_interpretation' if unit['kind'] == 'diagnose_interpretation' else
            'repair_interpretation' if selected_issues or mechanical else 'review_interpretation')
    if kind == 'review_interpretation':
        _, checks = engine.check_status(db, row, graph, packet)
        extra['targets'] = sorted(t for t in scope if checks.get(t) != 'accepted')
    replacement = engine.work(db, row, kind, packet, **extra)
    if str(replacement) == str(unit['id']):
        return unit
    db.execute('''UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL,retry_at=NULL
        WHERE id=%s AND receipt IS NULL''',
        (Jsonb({'replacedByClimbContext': str(replacement), 'policy': POLICY, 'acceptedCoverage': False,
                **({'checkpointedForClimb': focus['climbId']} if checkpoint else {})}), unit['id']))
    result = db.execute('SELECT * FROM units WHERE id=%s', (replacement,)).fetchone()
    db.execute('UPDATE interpretation_units SET state=%s,completed_at=NULL WHERE id=%s',
               ('diagnosing' if result['kind'] == 'diagnose_interpretation' else
                'repairing' if result['kind'] == 'repair_interpretation' else 'verifying', row['id']))
    result.update({key: unit[key] for key in ('climb_work', 'climb_focus', 'climb_anchor') if key in unit})
    audit(db, None, 'rocksuite.climb_context_admitted', row['id'], {
        'policy': POLICY, 'climbId': focus['climbId'], 'previousWorkId': str(unit['id']),
        'workId': str(replacement), 'targets': sorted(scope), 'candidateChanged': False,
        'nativeChecksAuthored': False, 'acceptedCoverage': False})
    return result
