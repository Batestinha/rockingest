"""Fresh-run completion policy; retained runs keep their historical semantics."""
from .db import reopen_version
POLICY = 'verified-completion-v1'


def enabled(db, version_id):
    row = db.execute('SELECT behavior_revision FROM interpretation_runs WHERE version_id=%s', (version_id,)).fetchone()
    return bool(row and row['behavior_revision'] == POLICY)


def block(db, row, unit, reason, details=None):
    """Close a bounded execution that cannot continue on its own strategy.

    'blocked' is transient: the next maintenance pass offers the one retained
    budget recovery and then settles whatever is still blocked
    (settle_blocked). No state may wait for a person; human review and feedback
    act on the settled result.
    """
    from psycopg.types.json import Jsonb
    from .db import audit
    db.execute("""UPDATE interpretation_units SET state='blocked',technical_blocker=%s,
        blocked_at=coalesce(blocked_at,now()),completed_at=NULL WHERE id=%s""", (reason,row['id']))
    reopen_version(db, row['version_id'])
    # Close this bounded execution, retaining the root's unfinished obligation.
    db.execute("""UPDATE units SET receipt=%s,completed_at=now(),retry_at=NULL,error_code=NULL
        WHERE id=%s AND receipt IS NULL""", (Jsonb({'technicalBlocker':reason,'acceptedCoverage':False}),unit['id']))
    audit(db,None,'interpretation.technically_blocked',row['id'],
          {'workId':str(unit['id']),'reason':reason,'acceptedCoverage':False,**(details or {})})


def admit_recovery(db,row,unit,packet,plan):
    """Word changes and new work IDs cannot renew an unsuccessful strategy."""
    from .db import digest,canonical
    from .interpretation import check_status, graph_for
    graph=graph_for(db,row)
    deps,checks=check_status(db,row,graph,packet)
    dependencies=digest({'dependencies':deps,'accepted':sorted(t for t,v in checks.items() if v=='accepted')})
    strategy=digest(sorted([{key:sorted(set(step.get(key) or [])) for key in ('targets','evidence')}
                            for step in plan],key=canonical))
    admitted=db.execute('''INSERT INTO interpretation_recovery_plans(interpretation_id,dependency_sha256,
        strategy_sha256,work_id) VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING work_id''',
        (row['id'],dependencies,strategy,unit['id'])).fetchone()
    if not admitted:
        block(db,row,unit,'repeated_recovery_plan')
    return bool(admitted)


INPUTS_CHANGED = 'reconciliation_inputs_changed'
# Settling republishes source readings; bound the work of one maintenance pass.
SETTLE_BATCH = 8


def await_inputs(db, row, unit, comparison):
    """Changed comparison inputs are a wait on automatic source work, never a blocker."""
    from psycopg.types.json import Jsonb
    from .db import audit
    db.execute("UPDATE interpretation_reconciliations SET status='dependencies' WHERE interpretation_id=%s",
               (comparison['interpretation_id'],))
    db.execute("""UPDATE interpretation_units SET state='waiting_dependencies',technical_blocker=NULL,
        blocked_at=NULL,completed_at=NULL WHERE id=%s""", (row['id'],))
    if unit is not None:
        db.execute("""UPDATE units SET receipt=%s,completed_at=now(),retry_at=NULL,error_code=NULL
            WHERE id=%s AND receipt IS NULL""", (Jsonb({'waitingFor':INPUTS_CHANGED,'acceptedCoverage':False}),unit['id']))
    audit(db, None, 'interpretation.reconciliation_inputs_changed', row['id'],
          {'workId': str(unit['id']) if unit else None, 'waitingFor': 'source_interpretations', 'acceptedCoverage': False})


def settle_blocked(db, version_id):
    """Finish every blocked unit automatically; ingestion never waits for manual input.

    Runs after interpretation_budget.recover in the same maintenance pass, so a
    budget block still receives its one retained recovery first. A source root
    publishes its current reading with unaccepted records marked uncertain and
    the open findings as notes. A comparison that could not be resolved is
    recorded as unresolved and its source readings return to review unchanged.
    """
    rows = db.execute("""SELECT i.* FROM interpretation_units i JOIN versions v ON v.id=i.version_id
        JOIN sources s ON s.id=v.source_id WHERE i.version_id=%s AND v.current AND s.retired_at IS NULL
        AND i.state='blocked'
        AND NOT EXISTS(SELECT 1 FROM units u WHERE u.input->>'interpretationId'=i.id::text AND u.receipt IS NULL)
        ORDER BY i.ordinal LIMIT %s FOR UPDATE OF i SKIP LOCKED""", (version_id, SETTLE_BATCH)).fetchall()
    settled, republish = [], set()
    for row in rows:
        reason = row['technical_blocker'] or 'technical_blocker_unrecorded'
        comparison = db.execute('SELECT * FROM interpretation_reconciliations WHERE interpretation_id=%s',
                                (row['id'],)).fetchone()
        if comparison and reason == INPUTS_CHANGED:
            await_inputs(db, row, None, comparison)
        elif comparison:
            settle_comparison(db, row, comparison, reason, republish)
        else:
            settle_root(db, row, reason)
        settled.append(str(row['id']))
    # Preparation withheld comparison inputs while they ran. Republishing each
    # finished source once restores exactly the readings it still stands behind.
    from .interpretation_publish import reconcile as reproject
    for identifier in sorted(republish):
        source = db.execute("SELECT * FROM interpretation_units WHERE id=%s AND state='complete'", (identifier,)).fetchone()
        if source:
            reproject(db, source, force=True, restore=True)
    return settled


def hold_root(db, row, reason, details=None):
    """End a source reading that cannot finish without publishing its unaccepted records (settlement mode 'hold').

    It completes unverified at its current reading; what its checks accepted stays published, nothing else is added,
    and its climbs say source_review_held:<root> (climb_readiness). Human feedback or a routing fix reopens it."""
    from .db import audit
    from .interpretation import finish_verified
    from .interpretation_budget import HELD_PREFIX
    db.execute('UPDATE interpretation_units SET settled_revision_id=NULL WHERE id=%s', (row['id'],))
    finish_verified(db, {**row, 'settled_revision_id': None}, verified=False)
    db.execute('UPDATE interpretation_units SET technical_blocker=NULL,blocked_at=NULL,settled_reason=%s WHERE id=%s',
               (HELD_PREFIX + reason, row['id']))
    woken = wake_requiring(db, row)
    audit(db, None, 'interpretation.source_review_held', row['id'],
          {'reason': reason, 'revisionId': str(row['revision_id']) if row['revision_id'] else None,
           'acceptedCoverage': False, 'climbsWoken': woken, **(details or {})})


def wake_requiring(db, row):
    """Judge again the climbs whose current requirements name this root, so they say it is held (source_review_held)
    instead of waiting for work that will not come. Returns how many."""
    from .climb_requirements import current_generation_sql
    return len(db.execute(f'''UPDATE climb_work w SET generation=generation+1,updated_at=now() WHERE w.version_id=%s
        AND w.state NOT IN ('imported','withdrawn','superseded') AND EXISTS(SELECT 1 FROM climb_dependencies d
            JOIN climb_requirements r ON r.id=d.requirement_id WHERE d.work_id=w.id AND d.generation={current_generation_sql('w')}
            AND r.version_id=%s AND r.input->>'rootId'=%s) RETURNING w.id''',
        (row['version_id'], row['version_id'], str(row['id']))).fetchall() or ())


def settle_root(db, row, reason):
    from .db import audit
    from .interpretation import finish_verified
    from .interpretation_publish import reconcile as reproject
    from .interpretation_budget import settlement_mode
    if settlement_mode(db) == 'hold':
        return hold_root(db, row, reason)
    published = 0
    if row['revision_id']:
        # settled_revision_id makes publication emit unaccepted records as
        # uncertain facts with their open findings (interpretation_budget.settled_notes);
        # structurally invalid records stay withheld.
        db.execute('UPDATE interpretation_units SET settled_revision_id=revision_id WHERE id=%s', (row['id'],))
        row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (row['id'],)).fetchone()
        reproject(db, row, force=True)
        published = db.execute('''SELECT count(DISTINCT p.fact_id) n FROM interpretation_publications p
            JOIN facts f ON f.id=p.fact_id WHERE p.interpretation_id=%s AND p.revision_id=%s
            AND f.ready AND NOT f.superseded AND NOT f.removed''', (row['id'], row['revision_id'])).fetchone()['n']
    finish_verified(db, row, verified=False)
    db.execute('UPDATE interpretation_units SET technical_blocker=NULL,blocked_at=NULL,settled_reason=%s WHERE id=%s',
               (reason, row['id']))
    audit(db, None, 'interpretation.settled_unverified', row['id'],
          {'reason': reason, 'revisionId': str(row['revision_id']) if row['revision_id'] else None,
           'publishedFacts': published, 'acceptedCoverage': False, 'humanInputRequired': False})


def settle_comparison(db, row, comparison, reason, republish):
    from .db import audit
    from .interpretation_publish import protected_sql
    # A partial resolution never stands in for the compared readings.
    withdrawn = db.execute(f'''UPDATE facts f SET ready=false WHERE ready AND NOT ({protected_sql()})
        AND id IN (SELECT fact_id FROM interpretation_publications WHERE interpretation_id=%s)
        RETURNING id''', (row['id'],)).fetchall()
    sources = sorted({s['interpretationId'] for s in comparison['input_snapshot']})
    republish.update(sources)
    db.execute("""UPDATE interpretation_reconciliations SET status='unresolved',active_proposal_id=NULL
        WHERE interpretation_id=%s""", (row['id'],))
    db.execute("""UPDATE interpretation_units SET state='complete',completed_at=now(),technical_blocker=NULL,
        blocked_at=NULL WHERE id=%s""", (row['id'],))
    db.execute('UPDATE interpretation_units SET settled_reason=%s WHERE id=%s', (reason, row['id']))
    audit(db, None, 'interpretation.reconciliation_unresolved', row['id'],
          {'reason': reason, 'generation': comparison['generation'], 'withdrawnOutputs': len(withdrawn),
           'republishedSources': sources, 'acceptedCoverage': False, 'humanInputRequired': False})


def reopen_settled(db, version_id, reasons, only=None):
    """Reopen work settled for the given reasons, e.g. after routing is fixed.

    Roots resume review from their current revision with a fresh allowance
    (the settled calls were rejected, not spent on the source). Comparisons
    return to pending at their current generation, withholding their inputs
    as preparation does; changed inputs are handled by the usual refresh.
    """
    import json
    from . import blobs
    from .db import audit
    from .interpretation import graph_for, next_review
    from .interpretation_publish import protected_sql
    db.execute('SELECT id FROM versions WHERE id=%s FOR UPDATE', (version_id,))
    rows = db.execute("""SELECT i.* FROM interpretation_units i WHERE i.version_id=%s AND i.state='complete'
        AND i.settled_reason=ANY(%s) AND (%s::uuid[] IS NULL OR i.id=ANY(%s::uuid[]))
        AND NOT EXISTS(SELECT 1 FROM units u WHERE u.input->>'interpretationId'=i.id::text AND u.receipt IS NULL)
        ORDER BY i.ordinal FOR UPDATE OF i""", (version_id, [*reasons, *('held:' + r for r in reasons)], only, only)).fetchall()
    reopened = []
    for row in rows:
        comparison = db.execute('SELECT * FROM interpretation_reconciliations WHERE interpretation_id=%s',
                                (row['id'],)).fetchone()
        if comparison:
            if comparison['status'] != 'unresolved':
                continue
            # A new generation keys new work: work is idempotent on its input,
            # and the same request would resolve to the settled run's finished
            # work, leaving the comparison active with nothing to do (2026-11-01).
            db.execute("""UPDATE interpretation_reconciliations SET status='pending',active_proposal_id=NULL,
                generation=generation+1 WHERE interpretation_id=%s""", (row['id'],))
            db.execute("""UPDATE interpretation_units SET state='pending',revision_id=NULL,completed_at=NULL,
                technical_blocker=NULL,blocked_at=NULL WHERE id=%s""", (row['id'],))
            db.execute(f'UPDATE facts f SET ready=false WHERE id=ANY(%s::uuid[]) AND NOT ({protected_sql()})',
                       (list(comparison['input_fact_ids']),))
        else:
            if not row['revision_id']:
                continue
            db.execute("""UPDATE interpretation_units SET settled_revision_id=NULL,budget_from=now()
                WHERE id=%s""", (row['id'],))
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (row['id'],)).fetchone()
            packet = json.loads(blobs.read(row['evidence_blob']))
            next_review(db, row, packet, graph_for(db, row), cycle='reopen:' + row['settled_reason'], lane='recovery')
        audit(db, None, 'interpretation.settlement_reopened', row['id'],
              {'reason': row['settled_reason'], 'comparison': bool(comparison)})
        reopened.append(str(row['id']))
    if reopened:
        reopen_version(db, version_id)
    return reopened


def rerun_unresolved_comparisons(db, version_id):
    """Run unresolved comparisons once more after a fix changes what they can do.

    Only comparisons: source roots keep their settlement and spent allowance.
    Each gets a fresh call allowance and forgets its recovery plans, because the
    plan guard compares across generations and would refuse the repeat before
    the changed behaviour could run. The inputs are withheld as preparation does
    and return through the usual settlement if this attempt also fails.
    """
    from .db import audit
    from .interpretation_publish import protected_sql
    db.execute('SELECT id FROM versions WHERE id=%s FOR UPDATE', (version_id,))
    rows = db.execute("""SELECT i.id,i.settled_reason,r.input_fact_ids FROM interpretation_units i
        JOIN interpretation_reconciliations r ON r.interpretation_id=i.id
        WHERE i.version_id=%s AND i.state='complete' AND r.status='unresolved'
        AND NOT EXISTS(SELECT 1 FROM units u WHERE u.input->>'interpretationId'=i.id::text AND u.receipt IS NULL)
        ORDER BY i.ordinal FOR UPDATE OF i""", (version_id,)).fetchall()
    for row in rows:
        forgotten = db.execute('DELETE FROM interpretation_recovery_plans WHERE interpretation_id=%s RETURNING work_id',
                               (row['id'],)).fetchall()
        db.execute("""UPDATE interpretation_reconciliations SET status='pending',active_proposal_id=NULL,
            generation=generation+1 WHERE interpretation_id=%s""", (row['id'],))
        db.execute("""UPDATE interpretation_units SET state='pending',revision_id=NULL,completed_at=NULL,
            technical_blocker=NULL,blocked_at=NULL,settled_reason=NULL,budget_from=now() WHERE id=%s""", (row['id'],))
        db.execute(f'UPDATE facts f SET ready=false WHERE id=ANY(%s::uuid[]) AND NOT ({protected_sql()})',
                   (list(row['input_fact_ids']),))
        audit(db, None, 'interpretation.settlement_reopened', row['id'],
              {'reason': row['settled_reason'], 'comparison': True, 'rerun': True, 'forgottenPlans': len(forgotten)})
    if rows:
        reopen_version(db, version_id)
    return [str(row['id']) for row in rows]


# Work settled because no route could take it; reopened when routing changes.
ROUTE_SETTLEMENTS = ('agent_model_unavailable', 'agent_reasoning_effort_invalid', 'provider_routes_unavailable')


def routing_digest(db, configuration):
    """What admission can use: routes, enabled accounts, their sign-in state and checks.

    Route rests and check timestamps are excluded, so neither an expiring rest
    nor a keep-alive check reopens anything.
    """
    from .db import digest
    healthy = {str(r['connection_id']): r['state'] == 'available' for r in
               db.execute('SELECT connection_id,state FROM connection_health').fetchall()}
    keys = ('model', 'reasoningSettings', 'nativeContract', 'vision', 'registryVersion', 'reasoningEffort')
    accounts = sorted(({'id': a['id'], 'provider': a['provider'], 'access': a['access_type'],
        'available': healthy.get(a['id'], True),
        'checks': sorted({digest({k: v.get(k) for k in keys})
                          for v in (a.get('capabilities') or {}).get('verifiedConfigurations', [])}),
        'tested': sorted((a.get('capabilities') or {}).get('testedModels', []))}
        for a in configuration.get('connections', []) if a.get('enabled') and a.get('credential_file')),
        key=lambda a: a['id'])
    return digest({'routing': configuration.get('routing', {}).get('tasks', {}), 'accounts': accounts})


def reopen_on_routing_change(db):
    """A sign-in, a newly passed check or a routing edit reopens route-settled work."""
    settings = db.execute('SELECT configuration FROM settings WHERE id=1').fetchone()
    if not settings:
        return []
    current = routing_digest(db, settings['configuration'])
    prior = db.execute('SELECT digest FROM routing_epoch WHERE id=1 FOR UPDATE').fetchone()
    if prior and prior['digest'] == current:
        return []
    db.execute("""INSERT INTO routing_epoch(id,digest) VALUES(1,%s) ON CONFLICT(id)
        DO UPDATE SET digest=excluded.digest,updated_at=now()""", (current,))
    if not prior:
        return []
    from .account_health import wake_parked_quota_checks
    wake_parked_quota_checks(db)
    from .db import audit
    reopened = []
    versions = db.execute("""SELECT DISTINCT i.version_id FROM interpretation_units i JOIN versions v ON v.id=i.version_id
        JOIN sources s ON s.id=v.source_id WHERE v.current AND s.retired_at IS NULL AND i.state='complete'
        AND i.settled_reason=ANY(%s)""", (list(ROUTE_SETTLEMENTS),)).fetchall()
    for version in versions:
        reopened += reopen_settled(db, version['version_id'], ROUTE_SETTLEMENTS)
    audit(db, None, 'interpretation.routing_changed', None, {'reopened': len(reopened)})
    return reopened


# A reading held only because its provider kept failing is no verdict on the source: Penoita 6aeaa45e was held at
# 2026-11-21 19:44 (held:repeated_recovery_plan) after Grok cut its diagnose and repair answers short
# (agent_incomplete_output) while Grok was the only route; OpenAI came back at ~21:10 without any routing change, so
# reopen_on_routing_change never saw it. Such a hold reopens ONCE (audited, a fresh allowance via reopen_settled) when
# an enabled account of a provider that did not fail it is available; held again after that, it stays held (sidecar-e7,
# 2026-11-21 21:50).
TECHNICAL_HOLDS = ('repeated_recovery_plan',)
TECHNICAL_REOPENED = 'interpretation.technical_hold_reopened'
TECHNICAL_REOPEN_EVERY_SECONDS = 600
TECHNICAL_REOPEN_BATCH = 5
TECHNICAL_HOLDS_READ = 50
_technical_checked = [float('-inf')]


def technical_reopen_due(codes, failed_providers, available_providers, reopened_before):
    """Whether a technically held root reopens: never twice; only when every recovery it took followed a technical
    error; and only when an available provider is one its failures did not come from."""
    from .recovery import TECHNICAL_ERRORS
    if reopened_before or not codes or not failed_providers:
        return False
    if not set(codes) <= set(TECHNICAL_ERRORS):
        return False
    return bool(set(available_providers) - set(failed_providers))


def available_providers(db):
    """Providers with an enabled, signed-in account whose health is available (as routing_digest reads them)."""
    settings = db.execute('SELECT configuration FROM settings WHERE id=1').fetchone()
    if not settings:
        return set()
    healthy = {str(r['connection_id']): r['state'] == 'available' for r in
               db.execute('SELECT connection_id,state FROM connection_health').fetchall()}
    return {a['provider'] for a in (settings['configuration'] or {}).get('connections', [])
            if a.get('enabled') and a.get('credential_file') and healthy.get(str(a.get('id')), True)}


def reopen_technical_holds(db, *, clock=None):
    """Reopen, once each, roots held only after technical failures on providers that are not the only ones now."""
    import time
    from .db import audit
    from .recovery import TECHNICAL_ERRORS
    now = (clock or time.monotonic)()
    if now - _technical_checked[0] < TECHNICAL_REOPEN_EVERY_SECONDS:
        return []
    _technical_checked[0] = now
    roots = db.execute("""SELECT i.id,i.version_id FROM interpretation_units i JOIN versions v ON v.id=i.version_id AND v.current
        JOIN sources s ON s.id=v.source_id AND s.retired_at IS NULL
        WHERE i.state='complete' AND i.settled_reason=ANY(%s)
        AND NOT EXISTS(SELECT 1 FROM audit a WHERE a.resource_id=i.id AND a.action=%s)
        ORDER BY i.completed_at LIMIT %s""", (['held:' + r for r in TECHNICAL_HOLDS], TECHNICAL_REOPENED,
                                              TECHNICAL_HOLDS_READ)).fetchall()
    if not roots:
        return []
    available = available_providers(db)
    reopened = []
    for root in roots:
        if len(reopened) >= TECHNICAL_REOPEN_BATCH:
            break
        key = str(root['id'])
        codes = [r['code'] for r in db.execute("""SELECT DISTINCT u.receipt->>'replannedAfter' code FROM units u
            WHERE u.input->>'interpretationId'=%s AND u.receipt ? 'replannedAfter'""", (key,)).fetchall()]
        failed = [r['provider'] for r in db.execute("""SELECT DISTINCT a.provider FROM units u JOIN agent_attempts a ON a.unit_id=u.id
            WHERE u.input->>'interpretationId'=%s AND a.error_code=ANY(%s) AND a.provider IS NOT NULL""",
            (key, sorted(TECHNICAL_ERRORS))).fetchall()]
        if not technical_reopen_due(codes, failed, available, False):
            continue
        done = reopen_settled(db, root['version_id'], TECHNICAL_HOLDS, only=[key])
        audit(db, None, TECHNICAL_REOPENED, key, {'codes': sorted(codes), 'failedProviders': sorted(failed),
              'availableProviders': sorted(available), 'reopened': bool(done), 'policy': 'technical-hold-once-v1'})
        reopened += done
    return reopened


# A root held for repeating the same validation error (interpretation_budget.REPEATED_VALIDATION) is never stuck for
# good (sidecar-e7, 2026-11-22): a person's recheck or a new revision already release it (interpretation.stays_held);
# here, when the engine revision or its evidence changed since it was last judged, its current reading is validated
# again without any provider call, and it reopens (reopen_settled: a fresh allowance) when the errors differ. Unchanged,
# the check is recorded so it is not repeated until something changes again.
VALIDATION_CHECKED = 'interpretation.validation_loop_checked'
VALIDATION_REOPENED = 'interpretation.validation_loop_reopened'
VALIDATION_REOPEN_EVERY_SECONDS = 600
VALIDATION_HOLDS_READ = 50
VALIDATION_CHECKS_PER_PASS = 5
_validation_checked = [float('-inf')]


def validation_recheck_due(last_state, now_state):
    """Whether a held root is validated again: something its verdict depends on changed since it was last judged."""
    return any((last_state or {}).get(key) != value for key, value in now_state.items())


def validation_reopen_due(held, fresh):
    """Whether the errors the reading gives now differ from those it was held for (the baseline, else the repairs')."""
    expected = held.get('baseline')
    if expected is None:
        expected = held.get('errors') or []
    return {tuple(e) for e in expected} != {tuple(e) for e in fresh}


def reopen_validation_holds(db, *, clock=None):
    """Reopen roots held for a repeated validation error whose current reading now validates differently."""
    import time
    from .db import audit
    from .interpretation_budget import (HELD_PREFIX, REPEATED_VALIDATION, VALIDATION_HELD, current_validation,
                                        validation_state)
    now = (clock or time.monotonic)()
    if now - _validation_checked[0] < VALIDATION_REOPEN_EVERY_SECONDS:
        return []
    _validation_checked[0] = now
    roots = db.execute("""SELECT i.* FROM interpretation_units i JOIN versions v ON v.id=i.version_id AND v.current
        JOIN sources s ON s.id=v.source_id AND s.retired_at IS NULL
        WHERE i.state='complete' AND i.settled_reason=%s ORDER BY i.completed_at LIMIT %s""",
        (HELD_PREFIX + REPEATED_VALIDATION, VALIDATION_HOLDS_READ)).fetchall()
    reopened, checked = [], 0
    for root in roots:
        if checked >= VALIDATION_CHECKS_PER_PASS:
            break
        key = str(root['id'])
        held = db.execute('SELECT details FROM audit WHERE resource_id=%s AND action=%s ORDER BY created_at DESC LIMIT 1',
                          (key, VALIDATION_HELD)).fetchone()
        if not held:
            continue
        last = db.execute('SELECT details FROM audit WHERE resource_id=%s AND action=ANY(%s) ORDER BY created_at DESC LIMIT 1',
                          (key, [VALIDATION_HELD, VALIDATION_CHECKED])).fetchone()
        state = validation_state(root)
        if not validation_recheck_due(last['details'] if last else None, state):
            continue
        checked += 1
        fresh = [list(e) for e in sorted(current_validation(db, root))]
        if not validation_reopen_due(held['details'] or {}, fresh):
            audit(db, None, VALIDATION_CHECKED, key, {'errors': fresh, 'same': True, **state})
            continue
        done = reopen_settled(db, root['version_id'], (REPEATED_VALIDATION,), only=[key])
        audit(db, None, VALIDATION_REOPENED, key, {'before': (held['details'] or {}).get('baseline') or
              (held['details'] or {}).get('errors'), 'after': fresh, 'reopened': bool(done), **state})
        reopened += done
    return reopened


ORPHANED = 'active_without_work'
ACTIVE_STATES = ('interpreting', 'verifying', 'repairing', 'diagnosing')


def block_orphaned(db, version_id, grace='10 minutes'):
    """An active unit with no open work waits forever: block it so it settles.

    Every step queues its successor in the same transaction, so this only
    happens through a defect (2026-11-01: reopened comparisons resolved to their
    finished work). Settling keeps ingestion moving; the audit names the defect.
    """
    from .db import audit
    rows = db.execute(f"""SELECT i.* FROM interpretation_units i WHERE i.version_id=%s AND i.state=ANY(%s)
        AND NOT EXISTS(SELECT 1 FROM units u WHERE u.receipt IS NULL
            AND (u.input->>'interpretationId'=i.id::text OR u.input->>'rootId'=i.id::text))
        AND NOT EXISTS(SELECT 1 FROM units u WHERE u.completed_at>now()-interval '{grace}'
            AND (u.input->>'interpretationId'=i.id::text OR u.input->>'rootId'=i.id::text))
        AND coalesce(i.activated_at,'-infinity')<now()-interval '{grace}'
        ORDER BY i.ordinal LIMIT %s FOR UPDATE OF i SKIP LOCKED""",
        (version_id, list(ACTIVE_STATES), SETTLE_BATCH)).fetchall()
    for row in rows:
        db.execute("""UPDATE interpretation_units SET state='blocked',technical_blocker=%s,
            blocked_at=coalesce(blocked_at,now()),completed_at=NULL WHERE id=%s""", (ORPHANED, row['id']))
        audit(db, None, 'interpretation.active_without_work', row['id'], {'state': row['state']})
    return [str(r['id']) for r in rows]
