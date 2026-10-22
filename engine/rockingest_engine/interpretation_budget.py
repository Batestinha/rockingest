"""Per-root model-call budget shared by automatic repairs and dependent work.

Fresh runs retain accepted facts and an explicit technical blocker on exhaustion.
Historical runs preserve their original uncertain-fact settlement behavior.
Neither path grants human approval. Authentication failures consume no semantic
allowance, but remain in immutable attempt and cost accounting.
"""

BASE = 16
PER_TEN_TARGETS = 2
CEILING = 40
UNVERIFIED = 'Not independently verified within the automatic processing budget.'


def limit(packet):
    return min(CEILING, BASE + PER_TEN_TARGETS * (len(packet['targets']) // 10))


def used(db, row):
    from .connection_health import AUTH_ERRORS
    # Account availability does not consume semantic recovery allowance.
    # Any reported usage, including a mid-session limit, remains in cost metrics.
    return db.execute('''SELECT count(*) AS n FROM agent_attempts a JOIN units u ON u.id=a.unit_id
        WHERE u.input->>'interpretationId'=%s AND (%s::timestamptz IS NULL OR a.created_at>=%s)
        AND coalesce(a.error_code,'') NOT LIKE %s
        AND coalesce(a.error_code,'')<>ALL(%s)''',
        (str(row['id']), row.get('budget_from'), row.get('budget_from'), '%rate_limit%',
         [*AUTH_ERRORS,'agent_credential_busy'])).fetchone()['n']


def exhausted(db, row, packet):
    calls, budget = used(db, row), limit(packet)
    return {'calls': calls, 'budget': budget} if calls >= budget else None


def disputed(graph, deps, checks, open_issues):
    """Target -> verification note for every publishable record lacking an accepted check."""
    entities = {e['id']: e for e in graph['entities']}
    notes = {t: [UNVERIFIED] for t in deps
             if t.partition(':')[0] in ('entity', 'claim', 'feature') and checks.get(t) != 'accepted'}
    for issue in open_issues:
        text = f"Open review finding ({issue['code']}, {issue['property']}): {issue['reason']}"
        kind, _, ref = issue['target'].partition(':')
        if kind == 'coverage':
            # Completeness of an anchor concerns every subject defined there.
            targets = ['entity:' + e['id'] for e in graph['entities'] if ref in e['evidence']]
        elif issue['target'] == 'graph':
            targets = ['entity:' + e['id'] for e in graph['entities'] if e['parentId'] not in entities]
        else:
            targets = [issue['target']] if issue['target'] in deps else []
        for target in targets:
            notes.setdefault(target, [])
            if text not in notes[target]: notes[target].append(text)
    return {target: ' '.join(texts) for target, texts in notes.items()}


def settled_notes(db, row, graph, deps, checks):
    """Notes for a root settled at its current revision, else None (normal publication)."""
    if not row.get('settled_revision_id') or str(row['settled_revision_id']) != str(row['revision_id']):
        return None
    from .interpretation import findings
    return disputed(graph, deps, checks, findings(db, row['id']))


def settle(db, row, unit, spent):
    import json
    from . import blobs
    from .db import audit
    from .interpretation import check_status, finish_verified, graph_for
    from .interpretation_publish import publish
    from .completion_policy import enabled, block
    if enabled(db,row['version_id']):
        # A budget is an execution limit, not evidence of factual uncertainty.
        graph=graph_for(db,row);packet=json.loads(blobs.read(row['evidence_blob']))
        deps,checks=check_status(db,row,graph,packet)
        from .interpretation import findings
        publish(db,row,graph,packet,checks,deps,unit['id'],{f['target'] for f in findings(db,row['id'])})
        block(db,row,unit,'interpretation_budget_exhausted',spent)
        return
    db.execute('UPDATE interpretation_units SET settled_revision_id=revision_id WHERE id=%s', (row['id'],))
    row = {**row, 'settled_revision_id': row['revision_id']}
    graph = graph_for(db, row); packet = json.loads(blobs.read(row['evidence_blob']))
    deps, checks = check_status(db, row, graph, packet)
    notes = settled_notes(db, row, graph, deps, checks)
    published = publish(db, row, graph, packet, checks, deps, unit['id'], set())
    finish_verified(db, row, verified=False)
    audit(db, None, 'interpretation.budget_settled', row['id'],
          {'workId': str(unit['id']), 'revisionId': str(row['revision_id']), **spent,
           'disputedTargets': len(notes), 'published': published, 'acceptedCoverage': False})
