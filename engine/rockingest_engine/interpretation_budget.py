"""Per-root model-call budget.

A root whose review and repair cannot converge must not loop for hours. Once
its calls since the budget window opened reach the limit, no further model call
is made: every supported record is published for human review, and anything not
independently accepted is published as uncertain with the open review finding
as its verification note. Nothing is approved and no value is invented; the
person reviewing the source decides. The window reopens after a verified
completion or a human recheck, never after a settlement, so automatic reopening
of a settled root settles again without spending more calls.
"""

BASE = 16
PER_TEN_TARGETS = 2
CEILING = 40
UNVERIFIED = 'Not independently verified within the automatic processing budget.'


def limit(packet):
    return min(CEILING, BASE + PER_TEN_TARGETS * (len(packet['targets']) // 10))


def used(db, row):
    # A rate-limited attempt never reached the model; it is the account's state, not this root's cost.
    return db.execute('''SELECT count(*) AS n FROM agent_attempts a JOIN units u ON u.id=a.unit_id
        WHERE u.input->>'interpretationId'=%s AND (%s::timestamptz IS NULL OR a.created_at>=%s)
        AND coalesce(a.error_code,'') NOT LIKE %s''',
        (str(row['id']), row.get('budget_from'), row.get('budget_from'), '%rate_limit%')).fetchone()['n']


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
