"""One durable admission queue for source, parser and account inference.

DBOS owns work/recovery. This queue owns the decision to start a native call:
available routes, FIFO account access, the shared two-call limit and credential
leases. Waiting creates no provider attempt and spends no semantic budget.
"""
from contextlib import contextmanager, ExitStack
from pathlib import Path

from psycopg.types.json import Jsonb
from climbing_ingest_worker.agent_runtime import subscription_slot, parallel_subscription, AgentError
from climbing_ingest_worker.task_routing import ordered_choices, primary_count, subscriptions_first, access_checked

from . import connection_health
from .account_health import available_accounts
from .db import digest

from .inference_capacity import SLOTS as CAPACITY
WAIT = 'inference_account_wait'
# A provider that rejects a model or its settings rejects every request for
# it. That route rests and admission moves on to the next configured route;
# work settles only once no route can take it (recovery.MODEL_REJECTIONS).
MODEL_REJECTION_SECONDS = 6 * 3600
NO_ROUTE_CODE = 'provider_routes_unavailable'


def route_key(account, choice):
    return 'route:' + digest({'connection': str(account['id']), 'model': choice['model'],
                              'reasoningSettings': choice.get('reasoningSettings') or {}})


# One "model unavailable" can be the provider's transient answer: the only Grok route rested
# 6 h after a single one following 17 successes, and all AI work stopped (2026-11-19). That code
# rests a route briefly at first, doubling while rejections continue; the full rest needs
# REJECTIONS_BEFORE_REST in a row. A rejected setting (reasoning effort) is not transient.
FIRST_REJECTION_SECONDS = 600
REJECTIONS_BEFORE_REST = 4
TRANSIENT_REJECTIONS = frozenset(('agent_model_unavailable',))


def rejection_seconds(db, account, choice, code):
    """How long a rejected route rests: short and doubling for a possibly transient rejection."""
    if code not in TRANSIENT_REJECTIONS:
        return MODEL_REJECTION_SECONDS
    recent = db.execute('''SELECT state, error_code FROM agent_attempts
        WHERE selection->'connection'->>'id'=%s AND selection->'choice'->>'model'=%s
        AND created_at>now()-interval '1 day' AND reused_from_id IS NULL AND state IN ('succeeded','failed')
        ORDER BY created_at DESC LIMIT %s''', (str(account['id']), choice['model'], REJECTIONS_BEFORE_REST)).fetchall()
    consecutive = 0
    for row in recent:
        if row['state'] == 'succeeded':
            break
        if row['error_code'] in TRANSIENT_REJECTIONS:
            consecutive += 1
    if consecutive >= REJECTIONS_BEFORE_REST:
        return MODEL_REJECTION_SECONDS
    return min(3600, FIRST_REJECTION_SECONDS * 2 ** max(0, consecutive - 1))


def reject_route(db, account, choice, code):
    db.execute('''INSERT INTO cooldowns(key,until_at,reason) VALUES(%s,now()+make_interval(secs=>%s),%s)
        ON CONFLICT(key) DO UPDATE SET until_at=greatest(cooldowns.until_at,excluded.until_at),reason=excluded.reason''',
               (route_key(account, choice), rejection_seconds(db, account, choice, code), code))


def limits(db):
    from .provider_circuits import states
    from .provider_spend import states as spending_states
    return db.execute("""SELECT key,greatest(0,ceil(extract(epoch FROM until_at-now())))::int AS seconds,
        reason FROM cooldowns WHERE reason<>'agent_credential_busy'""").fetchall() + connection_health.states(db) + states(db) + spending_states(db)


def lasting(limited):
    # Rate limits lift on their own; route rejections and sign-ins do not.
    return [r for r in limited if r['key'].startswith('route:') or r.get('reason') in connection_health.AUTH_ERRORS]


def remaining_routes(db, work_id):
    """Whether a route that has not rejected this work can still take it without a person."""
    request = db.execute('SELECT * FROM provider_admissions WHERE work_id=%s', (work_id,)).fetchone()
    settings = db.execute('SELECT configuration FROM settings WHERE id=1').fetchone()
    if not request or not settings:
        return False
    return bool(options(settings['configuration'], {**request, 'pinned': None}, lasting(limits(db))))


class Waiting(RuntimeError):
    def __init__(self, code=WAIT, seconds=5):
        super().__init__(code)
        self.error_code = code
        self.retry_after = max(1, min(60, seconds))


def exclusive_key(account):
    # Match the actual cross-container subscription lock, including two
    # commissioned files which share its directory. Do not disclose paths.
    if not parallel_subscription(account):
        return digest(str(Path(account['credential_file']).parent))
    return None


def options(configuration, request, limited, *, subscription_guard=True):
    from .provider import configured_accounts
    routing = configuration['routing']
    policy = routing['tasks'].get(request['task'])
    if not policy:
        return []
    choices = request.get('_adaptive_choices')
    if choices is None:
        choices = ordered_choices(policy, request['work_id'])
    if not choices:
        return []
    if '_adaptive_choices' in request or request['quality_first']:
        start = 0
    elif primary_count(policy) > 1:
        # Equal primaries are shared out by work item, not rotated by attempt;
        # a route offset still moves past the routes that left it unanswered.
        start = request['route_offset'] % len(choices)
    else:
        start = (request['attempt'] + request['route_offset']) % len(choices)
    choices = subscriptions_first(choices[start:] + choices[:start])
    probe = request.get('health_probe')
    rested = {r['key'] for r in limited if r['key'].startswith('route:') and r.get('seconds', 0) > 0}
    result = []
    for choice in choices:
        accounts = [a for a in configured_accounts(configuration, choice) if route_key(a, choice) not in rested]
        if probe:
            accounts = [a for a in accounts if a['id'] == probe['connectionId']]
        elif primary_count(policy) > 1:
            accounts = [a for a in accounts if access_checked(a, choice['model'],
                choice.get('reasoningSettings', {}), request['needs_vision'])]
        states = [r for r in limited if not (probe and r['key'] == 'provider:' + probe['connectionId']
                  and r.get('reason') in connection_health.AUTH_ERRORS)]
        preferences = [*choice.get('accountPreferences', []), routing.get('preferredAccountId')]
        for account in available_accounts(accounts, preferences, states):
            pinned = request.get('pinned')
            if pinned and (account['id'] != pinned['connection']['id'] or choice != pinned['choice']):
                continue
            result.append((account, choice))
    # Partition before capacity/credential locks. Busy subscriptions still
    # prohibit paid fallback. A pinned API experiment must also respect the
    # real task's ordinary subscription routes, not just its chosen provider.
    if subscription_guard:
        subscriptions=[pair for pair in result if pair[0]['access_type']=='subscription']
        if subscriptions:
            return subscriptions
        if any(pair[0]['access_type']=='api' for pair in result):
            ordinary={**request,'pinned':None,'health_probe':None}
            ordinary.pop('_adaptive_choices',None)
            if any(a['access_type']=='subscription' for a,_ in options(configuration,ordinary,limited,subscription_guard=False)):
                return []
    return result


def plan(requests, configuration, limited, occupied=(), slots=CAPACITY, active_versions=()):
    """Oldest waiter gets a seat.

    options() lists only usable routes, in performance order (the configured
    prior when nothing has been measured): signed in, model not rejected,
    account enabled. A taken seat — exclusive lock, credential lease, or the
    shared call cap — is busy, and busy still counts as usable. Two or more
    usable providers follow that order, so a busy best provider is waited for
    and a free worse one is not given the job. Exactly one usable provider is
    used at once, including a last-resort model. A provider that cannot take
    the job is absent here and is not waited for.
    """
    occupied = set(occupied)
    result = {}
    served=set(str(v) for v in active_versions if v)
    ready_versions={str(r['version_id']) for r in requests if r.get('version_id') and options(configuration,r,limited)}
    for request in requests:
        if len(result) >= slots:
            break
        version=str(request.get('version_id') or '')
        if version and version in served and ready_versions-served:
            continue
        seats = {}
        providers = []
        for account, choice in options(configuration, request, limited):
            provider = account['provider']
            if provider not in seats:
                providers.append(provider)
                seats[provider] = []
            seats[provider].append((account, choice, exclusive_key(account)))
        if len(providers) > 1:
            providers = providers[:1]
        for provider in providers:
            taken = False
            for account, choice, key in seats[provider]:
                if key and key in occupied:
                    continue
                result[str(request['work_id'])] = account, choice
                if version: served.add(version)
                if key:
                    occupied.add(key)
                taken = True
                break
            if taken:
                break
    return result


def lock_key(work_id):
    return 'rockingest-provider-admission:' + str(work_id)


def reconcile(db):
    rows = db.execute("""SELECT r.*,u.id AS unit_id,u.version_id,u.receipt,u.attempt AS unit_attempt,
        s.retired_at,v.current,t.state AS account_state
        FROM provider_admissions r LEFT JOIN units u ON u.id=r.work_id
        LEFT JOIN versions v ON v.id=u.version_id LEFT JOIN sources s ON s.id=v.source_id
        LEFT JOIN account_tasks t ON t.id=r.work_id
        WHERE r.state IN ('waiting','running') ORDER BY r.requested_at,r.work_id""").fetchall()
    for row in rows:
        if row['state'] == 'running':
            key = lock_key(row['work_id'])
            if not db.execute('SELECT pg_try_advisory_lock(hashtextextended(%s,0)) AS acquired', (key,)).fetchone()['acquired']:
                continue  # A live native call retains its slot until completion.
            db.execute('SELECT pg_advisory_unlock(hashtextextended(%s,0))', (key,))
        obsolete = bool(row['unit_id'] and (row['receipt'] is not None or row['retired_at'] or not row['current']))
        obsolete |= row['account_state'] is not None and row['account_state'] not in ('queued', 'running')
        obsolete |= row['unit_id'] is None and row['account_state'] is None
        # Rewritten only when it changes: every waiting row used to be rewritten on
        # every reconcile, about 35 identical updates a second (2026-11-08).
        state = 'cancelled' if obsolete else 'waiting'
        if row['state'] == state and row['connection_id'] is None and row['exclusive_key'] is None and \
                (row['finished_at'] is not None) == bool(obsolete):
            continue
        db.execute("""UPDATE provider_admissions SET state=%s,connection_id=NULL,exclusive_key=NULL,
            finished_at=CASE WHEN %s THEN clock_timestamp() ELSE NULL END WHERE work_id=%s""",
            (state, bool(obsolete), row['work_id']))


def waiting_reason(configuration, request, limited):
    # A healthy account occupied locally is waiting, even if another route is
    # quarantined. Do not mislabel Grok contention as Claude authentication.
    if options(configuration, request, limited):
        return WAIT
    from .provider import configured_accounts
    policy = configuration['routing']['tasks'].get(request['task'], {})
    ids = {a['id'] for choice in [policy.get('primary'), *policy.get('fallbacks', [])]
           if choice for a in configured_accounts(configuration, choice)}
    if ids and not options(configuration, request, lasting(limited)):
        # No route can take this work until a person acts (every route rejected
        # the model, waits for a sign-in or is unchecked). Report it so the work
        # settles instead of waiting; a sign-in or routing change reopens it.
        from .recovery import NO_ROUTE
        return NO_ROUTE
    states = [r for r in limited if r['key'].removeprefix('provider:') in ids]
    if any(r.get('reason')=='provider_monthly_budget_exhausted' for r in states):
        return 'provider_monthly_budget_exhausted'
    if any(r.get('reason') not in connection_health.AUTH_ERRORS and r.get('seconds', 0) > 0 for r in states):
        return 'provider_rate_limited'
    return 'provider_authentication_required' if any(r.get('reason') in connection_health.AUTH_ERRORS for r in states) else 'provider_account_unavailable'


@contextmanager
def reserve(db, task, work_id, attempt, settings, *, needs_vision=False,
            quality_first=False, route_offset=0, health_probe=None, pinned=None, execution_scope=None):
    """Keep only session/file locks across native execution, never a transaction."""
    key = lock_key(work_id)
    admitted = False
    reason = WAIT
    with ExitStack() as leases:
        with db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(hashtext('rockingest-provider-admission'))")
            reconcile(db)
            unit = db.execute('''SELECT u.attempt,v.current,s.retired_at FROM units u
                JOIN versions v ON v.id=u.version_id JOIN sources s ON s.id=v.source_id
                WHERE u.id=%s''', (work_id,)).fetchone()
            latest = db.execute('SELECT revision,paused,configuration FROM settings WHERE id=1 FOR SHARE').fetchone()
            if execution_scope is not None:
                from . import provider_scope
                constrained = provider_scope.current(db, execution_scope, task, attempt, settings,
                                                      needs_vision=needs_vision)
                if pinned != constrained:
                    raise RuntimeError('provider_scope_prior_mismatch')
            if unit:
                if unit['retired_at'] or not unit['current']:
                    raise Waiting('inference_source_unavailable')
                if latest and latest['paused']:
                    raise Waiting('administrative_pause')
                if latest and latest['revision'] != settings['revision']:
                    raise Waiting('inference_settings_changed')
            durable = unit is not None or db.execute('SELECT 1 FROM account_tasks WHERE id=%s', (work_id,)).fetchone() is not None
            db.execute("""INSERT INTO provider_admissions(work_id,attempt,unit_attempt_at_request,task,
                needs_vision,quality_first,route_offset,health_probe,pinned)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT(work_id) DO UPDATE SET attempt=excluded.attempt,
                unit_attempt_at_request=excluded.unit_attempt_at_request,task=excluded.task,
                needs_vision=excluded.needs_vision,quality_first=excluded.quality_first,
                route_offset=excluded.route_offset,health_probe=excluded.health_probe,pinned=excluded.pinned,
                requested_at=CASE WHEN provider_admissions.state='waiting' THEN provider_admissions.requested_at ELSE clock_timestamp() END,
                renewed_at=clock_timestamp(),
                state='waiting',finished_at=NULL WHERE provider_admissions.state<>'running'""",
                (work_id, attempt, unit['attempt'] if unit else None, task, needs_vision, quality_first,
                 route_offset, Jsonb(health_probe) if health_probe else None, Jsonb(pinned) if pinned else None))
            rows = db.execute("""SELECT r.*,u.id AS unit_id,u.version_id,u.kind AS unit_kind,
                (u.id IS NULL OR (w.status='PENDING' AND EXISTS(
                    SELECT 1 FROM execution_spans s WHERE s.unit_id=u.id AND s.attempt=u.attempt
                    AND s.outcome='running' AND s.heartbeat_at>clock_timestamp()-interval '15 seconds'))) AS live
                FROM provider_admissions r
                LEFT JOIN units u ON u.id=r.work_id LEFT JOIN dbos.workflow_status w ON w.workflow_uuid=u.workflow_id
                WHERE r.state IN ('waiting','running') ORDER BY r.requested_at,r.work_id""").fetchall()
            active = [r for r in rows if r['state'] == 'running']
            # Source arbitration owns which work runs next. Only its current
            # caller and other workers actually executing may claim free native
            # capacity. Merely ENQUEUED or recently retried work has no worker to
            # consume that reservation. It keeps its FIFO timestamp for when it
            # runs again, but cannot defeat a newly selected climb's priority.
            # Existing paid calls retain their actual session/credential leases.
            waiting = [r for r in rows if r['state'] == 'waiting' and (r['live'] or str(r['work_id']) == str(work_id)) and not (
                latest and latest['paused'] and r['unit_id'])]
            limited = limits(db)
            configuration = settings['configuration']
            from . import model_learning
            model_learning.decorate(db, configuration, waiting)
            current = next(r for r in rows if str(r['work_id']) == str(work_id))
            chosen = plan(waiting, configuration, limited, [r['exclusive_key'] for r in active if r['exclusive_key']],
                          max(0, CAPACITY-len(active)),[r.get('version_id') for r in active]).get(str(work_id))
            if chosen:
                account, choice = chosen
                if account['access_type']=='api' and latest:
                    ordinary={**current,'pinned':None,'health_probe':None}
                    ordinary.pop('_adaptive_choices',None)
                    if any(a['access_type']=='subscription' for a,_ in options(latest['configuration'],ordinary,limited,subscription_guard=False)):
                        chosen=None
                        reason='inference_subscription_preferred'
            if chosen:
                account, choice = chosen
                from .provider_circuits import claim as claim_probe
                if connection_health.admits(db, account, health_probe) and claim_probe(db,account,work_id):
                    try:
                        leases.enter_context(subscription_slot(account, timeout=0))
                    except AgentError as error:
                        if error.error_code != 'agent_credential_busy':
                            raise
                    else:
                        admitted = db.execute('SELECT pg_try_advisory_lock(hashtextextended(%s,0)) AS acquired', (key,)).fetchone()['acquired']
                        if admitted:
                            model_learning.admitted(db, current, choice)
                            db.execute("""UPDATE provider_admissions SET state='running',connection_id=%s,
                                exclusive_key=%s,choice=%s,settings_revision=%s,admitted_at=clock_timestamp(),wait_code=NULL
                                WHERE work_id=%s""", (account['id'], exclusive_key(account), Jsonb(choice), settings['revision'], work_id))
                else:
                    reason = 'provider_authentication_required'
            else:
                reason = waiting_reason(configuration, current, limited)
                if unit and reason == NO_ROUTE_CODE:
                    # Only real work: account checks pin a single route of their own.
                    from .notifications import record_route_gap
                    record_route_gap(db, task)
            if not admitted:
                db.execute("UPDATE provider_admissions SET wait_code=%s,state=%s WHERE work_id=%s AND state='waiting'",
                           (reason, 'waiting' if durable else 'cancelled', work_id))
        if not admitted:
            raise Waiting(reason)
        try:
            yield account, choice, settings['revision']
        finally:
            try:
                with db.transaction():
                    db.execute("UPDATE provider_admissions SET state='finished',finished_at=clock_timestamp() WHERE work_id=%s", (work_id,))
            finally:
                db.execute('SELECT pg_advisory_unlock(hashtextextended(%s,0))', (key,))
