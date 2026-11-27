"""Learn review capacity from native receipts, with bounded continuation turns."""
import json

from psycopg.types.json import Jsonb

from .db import audit

POLICY = 'native-review-continuation-v1'
ORDER_POLICY = 'climb-dependency-review-order-v1'
UUID_TEXT = '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$'


def ordered_targets(graph, targets):
    """Put physical identities and required evidence before optional attributes.

    This orders work only. Every target remains pending until its own native
    check passes. Explicit native plans retain their supplied order elsewhere.
    """
    from .climb_readiness import REQUIRED_FIELDS
    entities = {e['id']: e for e in graph['entities']}
    claims = {c['id']: c for c in graph['claims']}
    required = REQUIRED_FIELDS | {'location', 'discipline'}
    depths = {}

    def depth(ref):
        if ref not in depths:
            seen = set()
            parent = entities.get(ref, {}).get('parentId')
            while parent in entities and parent not in seen:
                seen.add(parent)
                parent = entities[parent].get('parentId')
            depths[ref] = len(seen)
        return depths[ref]

    def score(target):
        kind, _, ref = target.partition(':')
        if kind == 'entity':
            return 0, depth(ref), target
        if kind == 'claim' and claims.get(ref, {}).get('field') in required:
            return 1, 0, target
        return {'feature': 2, 'coverage': 3, 'claim': 4}.get(kind, 5), 0, target

    return sorted(set(targets), key=score)


def batch_size(remaining, previous, requested, checked, advanced):
    if remaining <= 0:
        return 0
    previous = max(1, previous)
    if not advanced or not checked:
        capacity = max(1, previous // 2)
    elif checked < requested:
        capacity = checked
    else:
        # Admission may add renewed identity checks to an old, small batch.
        # A complete response to that larger request proves usable capacity.
        capacity = max(previous * 2, checked)
    return min(remaining, capacity)


def followup(data, work_id, advanced, checked):
    old = data.get('reviewFollowup', {})
    return {'policy': POLICY, 'afterWorkId': str(work_id),
            'preferred': bool(advanced and checked and not (
                old.get('policy') == POLICY and old.get('preferred')))}


def preferred_review(data, previous):
    marker = data.get('reviewFollowup', {})
    return bool(data.get('lane', 'recovery') == 'recovery'
                and marker.get('policy') == POLICY and marker.get('preferred')
                and previous.get('kind') == 'review_interpretation'
                and previous.get('outcome') == 'completed'
                and marker.get('afterWorkId') == previous.get('unit_id'))


def refresh(db, version_id):
    """Adopt the policy for untouched queued remainders, never paid attempts.

    Only queue requests change. Current graphs, checks, facts, approvals and
    already attempted requests retain their exact authority and identities.
    """
    from . import blobs, interpretation as engine, knowledge as k

    # Start with the pending review and look up its predecessor and root by primary key.
    # Older cycles can be labels. Only the original canonical UUID spelling is a reference.
    pending = db.execute('''SELECT u.*,p.id AS prior_id,p.input AS prior_input,
        p.receipt AS prior_receipt FROM units u
        JOIN units p ON p.id=CASE WHEN u.input->>'cycle' ~ %(uuid_text)s
            THEN (u.input->>'cycle')::uuid END AND p.version_id=u.version_id
        JOIN interpretation_units i ON i.id=CASE WHEN u.input->>'rootId' ~ %(uuid_text)s
            THEN (u.input->>'rootId')::uuid END
        WHERE u.version_id=%(version)s AND u.kind='review_interpretation'
        AND u.receipt IS NULL AND u.workflow_id IS NULL AND u.attempt=0
        AND (u.retry_at IS NULL OR u.retry_at<=now())
        AND u.input ? 'checkBatchSize' AND NOT(u.input ? 'scope')
        AND (NOT(u.input ? 'repairPlan') OR u.input->'repairPlan'='[]'::jsonb)
        AND coalesce(u.input->'reviewFollowup'->>'policy','')<>%(policy)s
        AND i.state='verifying' AND i.revision_id::text=u.input->>'revisionId'
        AND p.input->>'revisionId'=i.revision_id::text
        AND p.input->>'rootId'=u.input->>'rootId'
        AND p.kind='review_interpretation' AND p.receipt IS NOT NULL
        AND p.receipt->'progress'->>'advanced'='true'
        AND jsonb_typeof(p.receipt->'assessment'->'checks')='array'
        AND p.receipt->'assessment'->'checks'<>'[]'::jsonb
        AND NOT EXISTS(SELECT 1 FROM interpretation_findings f
            WHERE f.interpretation_id=i.id AND f.state='open')
        AND NOT EXISTS(SELECT 1 FROM agent_attempts a WHERE a.unit_id=u.id)
        AND NOT EXISTS(SELECT 1 FROM execution_spans s WHERE s.unit_id=u.id)
        ORDER BY u.ordinal LIMIT 8 FOR UPDATE OF u SKIP LOCKED''',
        {'uuid_text': UUID_TEXT, 'version': version_id, 'policy': POLICY}).fetchall()
    refreshed = 0
    for unit in pending:
        row = db.execute('SELECT * FROM interpretation_units WHERE id=%s FOR UPDATE',
                         (unit['input']['rootId'],)).fetchone()
        packet = json.loads(blobs.read(row['evidence_blob']))
        graph = engine.graph_for(db, row)
        if engine.findings(db, row['id']) or k.validate(graph, packet):
            continue
        deps, checks = engine.check_status(db, row, graph, packet)
        if any(checks.get(target) == 'rejected' for target in deps):
            continue
        remaining = ordered_targets(graph, (target for target in deps if checks.get(target) != 'accepted'))
        requested = set(unit['prior_input'].get('targets', []))
        checked = len({check['target'] for check in
                       unit['prior_receipt'].get('assessment', {}).get('checks', [])
                       if check['target'] in requested})
        if not remaining or not checked:
            continue
        extra = {key: value for key, value in unit['input'].items() if key not in
                 ('recipe', 'interpretationId', 'rootId', 'evidenceBlob', 'revisionId', 'strategy')}
        size = batch_size(len(remaining), extra['checkBatchSize'], len(requested), checked, True)
        extra.update(targets=remaining[:size], findings=[], checkBatchSize=size,
                     reviewFollowup=followup(unit['prior_input'], unit['prior_id'], True, checked))
        replacement = engine.work(db, row, 'review_interpretation', packet,
                                  _prepared_handoff=packet, **extra)
        assert str(replacement) != str(unit['id'])
        db.execute('''UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL,retry_at=NULL
            WHERE id=%s''', (Jsonb({'replacedByReviewBatch': str(replacement),
                                  'policy': POLICY, 'acceptedCoverage': False}), unit['id']))
        audit(db, None, 'interpretation.review_followup_adopted', row['id'],
              {'previousWorkId': str(unit['id']), 'workId': str(replacement),
               'nativePredecessor': str(unit['prior_id']), 'nativeChecksReturned': checked,
               'previousBatch': unit['input']['checkBatchSize'], 'nextBatch': size,
               'remainingChecks': len(remaining), 'candidateChanged': False,
               'nativeChecksChanged': False, 'policy': POLICY})
        refreshed += 1
    return refreshed
