"""Bounded source interpretation, with progress credit and reserved verification.

Fresh work budgets use semantic review targets, not source block count. Durable
epochs survive retries, new work IDs and deployments; only actual human feedback
starts a new epoch. Historical completion semantics remain unchanged.
"""

from psycopg.types.json import Jsonb

BASE = 16
PER_TEN_TARGETS = 2
CEILING = 40
POLICY = 'semantic-progress-v1'
EXTENSION = 8
MAX_EXTENSIONS = 2
REVIEW_RESERVE = 4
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
        AND coalesce(a.error_code,'')<>ALL(%s) AND a.reused_from_id IS NULL''',
        (str(row['id']), row.get('budget_from'), row.get('budget_from'), '%rate_limit%',
         [*AUTH_ERRORS,'agent_credential_busy'])).fetchone()['n']


def spent_root(row):
    """A source whose allowance is gone at its current reading, so review cannot run.

    A technical recheck keeps the original budget, so reopening this source only
    blocks and republishes it again, changing the inputs of every comparison
    that cites it (Cabo 2026-11-02: one root settled 37 times).
    """
    return row['technical_blocker']=='interpretation_budget_exhausted' or (
        row['settled_reason']=='interpretation_budget_exhausted' and bool(row['settled_revision_id'])
        and str(row['settled_revision_id'])==str(row['revision_id']))


def epoch(row):
    return row['budget_from'].isoformat() if row.get('budget_from') else 'initial'


def semantic_limit(targets):
    return min(CEILING, BASE + PER_TEN_TARGETS * (targets // 10))


def checkpoint(db, row, deps, checks):
    return {'accepted': {target: deps[target] for target, state in checks.items()
                         if state == 'accepted' and target in deps},
            'findings': [str(r['id']) for r in db.execute(
                "SELECT id FROM interpretation_findings WHERE interpretation_id=%s AND state='open' ORDER BY id",
                (row['id'],)).fetchall()],
            'reviewId': db.execute("SELECT coalesce(max(id),0) n FROM audit WHERE resource_id=%s AND action='interpretation.review'",
                                   (row['id'],)).fetchone()['n']}


def allowance(db, row, packet, graph):
    """Caller holds the interpretation lock; only this root's budget is written."""
    from .db import audit
    from .interpretation import check_status
    deps, checks = check_status(db, row, graph, packet)
    current = checkpoint(db, row, deps, checks)
    initial = semantic_limit(len(deps))
    db.execute('''INSERT INTO interpretation_budgets(interpretation_id,epoch,policy,target_count,
        initial_limit,call_limit,progress) VALUES(%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT(interpretation_id,epoch) DO NOTHING''',
        (row['id'], epoch(row), POLICY, len(deps), initial, initial, Jsonb(current)))
    budget = db.execute('SELECT * FROM interpretation_budgets WHERE interpretation_id=%s AND epoch=%s FOR UPDATE',
                        (row['id'], epoch(row))).fetchone()
    # A first extraction can reveal hundreds of checks behind a single image.
    # Added scope raises the original allowance only up to the fixed ceiling.
    if initial > budget['initial_limit']:
        budget = db.execute('''UPDATE interpretation_budgets SET target_count=%s,initial_limit=%s,
            call_limit=call_limit+%s,updated_at=now() WHERE interpretation_id=%s AND epoch=%s RETURNING *''',
            (len(deps), initial, initial-budget['initial_limit'], row['id'], epoch(row))).fetchone()
        audit(db, None, 'interpretation.budget_scope_expanded', row['id'],
              {'policy': POLICY, 'epoch': epoch(row), 'targets': len(deps), 'budget': budget['call_limit']})
    return budget, current


def advancing(db, row, previous, current):
    before, after = previous['accepted'], current['accepted']
    gained = {key for key, value in after.items() if before.get(key) != value}
    resolved = set(previous['findings']) - set(current['findings'])
    if len(after) < len(before) or not (gained or resolved):
        return False
    # Old successful work cannot keep financing a currently stagnant loop.
    from .connection_health import AUTH_ERRORS
    since = db.execute('''SELECT min(created_at) since FROM (SELECT a.created_at FROM agent_attempts a
        JOIN units u ON u.id=a.unit_id WHERE u.input->>'interpretationId'=%s
        AND (%s::timestamptz IS NULL OR a.created_at>=%s) AND a.reused_from_id IS NULL
        AND coalesce(a.error_code,'') NOT LIKE %s AND coalesce(a.error_code,'')<>ALL(%s)
        ORDER BY a.created_at DESC,a.id DESC LIMIT %s) recent''',
        (str(row['id']), row.get('budget_from'), row.get('budget_from'), '%rate_limit%',
         [*AUTH_ERRORS,'agent_credential_busy'], EXTENSION)).fetchone()['since']
    recent = db.execute("""SELECT details->'progress' progress FROM audit WHERE resource_id=%s
        AND action='interpretation.review' AND id>%s AND created_at>=coalesce(%s,created_at)
        ORDER BY id DESC LIMIT 2""", (row['id'], previous['reviewId'], since)).fetchall()
    return any(r['progress'] and r['progress'].get('advanced')
               and (r['progress'].get('newlyVerified', 0) > 0 or r['progress'].get('resolved', 0) > 0)
               and not r['progress'].get('regressions', 0) for r in recent)


def exhausted(db, row, packet, *, unit=None, graph=None):
    from .completion_policy import enabled
    if not enabled(db, row['version_id']):
        calls, budget = used(db, row), limit(packet)
        return {'calls': calls, 'budget': budget} if calls >= budget else None
    from .db import audit
    from .interpretation import graph_for
    from .inference_admission import Deferred
    # The budget belongs to this interpretation, not the guidebook. Source
    # maintenance and another climb's handoff may keep the version mutex busy
    # continuously. They cannot block this root's already selected native work.
    # Take no version lock after this root lock: allowance only writes its own
    # budget and audit. Provider admission rechecks source/settings eligibility,
    # and result publication retains the version-before-root locking order.
    current = db.execute('SELECT * FROM interpretation_units WHERE id=%s FOR UPDATE SKIP LOCKED', (row['id'],)).fetchone()
    if current is None:
        raise Deferred('inference_source_busy')
    if current['revision_id'] != row['revision_id'] or current['budget_from'] != row.get('budget_from'):
        raise ValueError('interpretation_budget_context_changed')
    budget, progress = allowance(db, current, packet, graph if graph is not None else graph_for(db, current))
    calls = used(db, current)
    # Reserve is accessible only to independent review; repairs and diagnosis
    # cannot consume the final opportunity to check their output.
    review = bool(unit and unit['kind'] == 'review_interpretation')
    if calls >= budget['call_limit'] and budget['extensions'] < MAX_EXTENSIONS and advancing(db, current, budget['progress'], progress):
        budget = db.execute('''UPDATE interpretation_budgets SET call_limit=call_limit+%s,
            extensions=extensions+1,progress=%s,updated_at=now()
            WHERE interpretation_id=%s AND epoch=%s RETURNING *''',
            (EXTENSION, Jsonb(progress), row['id'], epoch(row))).fetchone()
        audit(db, None, 'interpretation.budget_extended', row['id'],
              {'policy': POLICY, 'epoch': epoch(row), 'calls': calls, 'budget': budget['call_limit'],
               'extension': budget['extensions'], 'maximumExtensions': MAX_EXTENSIONS,
               'reason': 'independent_review_progress'})
    ceiling = budget['call_limit'] + (REVIEW_RESERVE if review else 0)
    return {'calls': calls, 'budget': ceiling, 'workBudget': budget['call_limit'],
            'reviewReserve': REVIEW_RESERVE, 'extensions': budget['extensions'], 'policy': POLICY} if calls >= ceiling else None


def recover(db, version_id):
    """Reconsider retained budget blocks once, without refunding spent calls."""
    from . import blobs
    from .db import audit
    from .interpretation import graph_for, next_review
    from .completion_policy import enabled
    import json
    if not enabled(db, version_id):
        return []
    db.execute('SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE', (version_id,))
    rows = db.execute("""SELECT i.* FROM interpretation_units i JOIN versions v ON v.id=i.version_id
        JOIN sources s ON s.id=v.source_id WHERE i.version_id=%s AND v.current AND s.retired_at IS NULL
        AND i.state='blocked' AND i.technical_blocker='interpretation_budget_exhausted' AND i.revision_id IS NOT NULL
        AND NOT EXISTS(SELECT 1 FROM units u WHERE u.input->>'interpretationId'=i.id::text AND u.receipt IS NULL)
        ORDER BY i.id FOR UPDATE OF i SKIP LOCKED""", (version_id,)).fetchall()
    recovered = []
    for row in rows:
        packet = json.loads(blobs.read(row['evidence_blob'])); graph = graph_for(db, row)
        if not graph.get('entities') and not graph.get('claims') and not graph.get('features'):
            continue
        budget, _ = allowance(db, row, packet, graph)
        if budget['recovered'] or used(db, row) >= budget['call_limit'] + REVIEW_RESERVE:
            continue
        db.execute('UPDATE interpretation_budgets SET recovered=true,updated_at=now() WHERE interpretation_id=%s AND epoch=%s',
                   (row['id'], epoch(row)))
        work = next_review(db, row, packet, graph, cycle=POLICY+':'+epoch(row), lane='recovery')
        db.execute('UPDATE interpretation_units SET technical_blocker=NULL,blocked_at=NULL WHERE id=%s', (row['id'],))
        audit(db, None, 'interpretation.budget_recovered', row['id'],
              {'policy': POLICY, 'epoch': epoch(row), 'workId': str(work), 'spentCalls': used(db, row),
               'workBudget': budget['call_limit'], 'reviewReserve': REVIEW_RESERVE, 'acceptedChecksPreserved': True})
        recovered.append(str(row['id']))
    return recovered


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
