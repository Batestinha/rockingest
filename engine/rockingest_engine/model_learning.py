"""Durable model experiments and task-specific preference plans.

This changes provider preference only. Existing admission, retries, independent
verification, source budgets and publication authority remain in their owners.
"""
from datetime import datetime, timezone
from psycopg.types.json import Jsonb

from .db import digest, audit
from . import model_policy as p, model_history, model_trials
from . import model_roster

LAST_RESORT = 'xai'


def enabled(configuration, task):
    return p.policy(configuration.get('routing', {}).get('tasks', {}).get(task, {}))['enabled']


def observation(attempt, kind, passed, evidence_id, *, source=None, details=None, observed_at=None):
    choice = attempt.get('choice')
    if not choice or not choice.get('model') or attempt.get('reused_from_id'):
        return None
    return {'id': digest([kind, str(attempt['id']), evidence_id, passed]), 'task': attempt['task'],
        'configuration_key': p.key(choice), 'configuration': choice, 'task_profile':attempt.get('task_profile') or 'legacy',
        'case_key': attempt.get('case_group') or attempt['prompt_sha256'], 'source_key': source or attempt.get('source_key'),
        'attempt_id': str(attempt['id']), 'kind': kind, 'passed': passed,
        'observed_at': observed_at or attempt.get('finished_at') or attempt['created_at'],
        'details': {'evidenceId': evidence_id, 'grouped': bool(attempt.get('case_group')), **(details or {})}}


def retain(db, value):
    if value is None:
        return 0
    return db.execute('''INSERT INTO model_routing_evidence(id,task,configuration_key,configuration,case_key,
        source_key,attempt_id,kind,passed,observed_at,details,task_profile) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT(id) DO NOTHING''', (value['id'], value['task'], value['configuration_key'],
        Jsonb(value['configuration']), value['case_key'], value.get('source_key'), value['attempt_id'],
        value['kind'], value['passed'], value['observed_at'], Jsonb(value['details']),value.get('task_profile','legacy'))).rowcount


def attempt(db, identifier):
    row = db.execute('''SELECT a.id,a.unit_id,a.task,a.model,a.provider,a.prompt_sha256,a.created_at,a.finished_at,
        a.reused_from_id,a.state,a.selection->'choice' choice,v.source_id::text source_key,
        (SELECT d.task_profile FROM model_routing_decisions d WHERE d.work_id=a.unit_id AND d.attempt=a.attempt AND d.task=a.task) task_profile
        FROM agent_attempts a LEFT JOIN units u ON u.id=a.unit_id LEFT JOIN versions v ON v.id=u.version_id
        WHERE a.id=%s''', (identifier,)).fetchone()
    if row:
        row['case_group'] = model_history.group(db,row['unit_id'])
    return row


def assess(db, attempt_id, passed, evidence_id, *, kind='independent_review', reviewer_id=None, source=None, facet='answer', observed_at=None):
    if not attempt_id or type(passed) is not bool or kind not in p.AUTHORITY:
        return 0
    author = attempt(db, attempt_id)
    if not author or author['state'] != 'succeeded':
        return 0  # Synthetic tests and receipts without provenance earn nothing.
    if kind == 'independent_review':
        reviewer = attempt(db, reviewer_id) if reviewer_id else None
        if not reviewer or reviewer['state'] != 'succeeded' or reviewer['reused_from_id'] or (reviewer['provider'], reviewer['model']) == (author['provider'], author['model']):
            return 0
    added = retain(db, observation(author, kind, passed, evidence_id, source=source,
        details={'facetKey':facet,**({'reviewerAttemptId': str(reviewer_id)} if reviewer_id else {})},
        observed_at=observed_at or datetime.now(timezone.utc)))
    if added and not passed:
        model_trials.integrity_failure(db, attempt_id, kind + '_rejection', observed_at)
    return added


def execution(row):
    if row.get('reused_from_id') or row.get('account_check'):
        return None
    from .recovery import execution_wait
    if execution_wait(row.get('error_code') or ''):
        return None
    details = {'state': row['state'], 'errorCode': row.get('error_code'), 'usage': row.get('usage') or {}}
    if row.get('finished_at') and row.get('created_at'):
        details['seconds'] = max(0, (p.timestamp(row['finished_at']) - p.timestamp(row['created_at'])).total_seconds())
    # Completion is operational evidence, NEVER answer-quality evidence.
    return observation(row, 'execution', row['state'] == 'succeeded', str(row['id']), details=details)


def record_execution(db, attempt_id):
    row = db.execute("""SELECT a.id,a.task,a.state,a.selection->'choice' choice,a.prompt_sha256,
        a.created_at,a.finished_at,a.error_code,a.usage,a.reused_from_id,v.source_id::text source_key,
        (SELECT d.task_profile FROM model_routing_decisions d WHERE d.work_id=a.unit_id AND d.attempt=a.attempt AND d.task=a.task) task_profile
        FROM agent_attempts a JOIN units u ON u.id=a.unit_id JOIN versions v ON v.id=u.version_id
        WHERE a.id=%s AND a.finished_at IS NOT NULL""", (attempt_id,)).fetchone()
    return retain(db, execution(row)) if row else 0


def active_campaign(db, version=None):
    return bool(db.execute("""SELECT 1 FROM model_trial_sources m JOIN versions v ON v.id=m.version_id
        WHERE v.current AND v.sha256=m.source_sha256 AND m.enabled
        AND (%s::uuid IS NULL OR v.id=%s) LIMIT 1""", (version,version)).fetchone())


def collect_executions(db, limit=500):
    cursor = db.execute('SELECT * FROM model_routing_refresh WHERE id=1').fetchone()
    if cursor['execution_history_complete']:
        return 0
    rows = db.execute('''WITH batch AS MATERIALIZED (
        SELECT id,unit_id,task,state,model,provider,selection->'choice' choice,prompt_sha256,
            created_at,finished_at,error_code,usage,reused_from_id FROM agent_attempts
        WHERE id>%s ORDER BY id LIMIT %s)
        SELECT b.*,v.source_id::text source_key,t.id IS NOT NULL account_check,
        (SELECT d.task_profile FROM model_routing_decisions d WHERE d.work_id=b.unit_id AND d.attempt=b.attempt AND d.task=b.task) task_profile FROM batch b
        LEFT JOIN units u ON u.id=b.unit_id LEFT JOIN versions v ON v.id=u.version_id
        LEFT JOIN account_tasks t ON t.id=b.unit_id ORDER BY b.id''',
        (cursor['cursor_id'], limit)).fetchall()
    for row in rows:
        if row['finished_at']:
            retain(db, execution(row))
    db.execute('UPDATE model_routing_refresh SET cursor_id=%s,execution_history_complete=%s WHERE id=1',
               (rows[-1]['id'] if rows else cursor['cursor_id'],len(rows)<limit))
    return len(rows)


def refresh(db, configuration, *, force=False):
    campaigns = active_campaign(db)
    tasks = [task for task, route in configuration.get('routing', {}).get('tasks', {}).items() if enabled(configuration, task) or campaigns and route.get('primary')]
    if not tasks:
        return False
    if not db.execute("SELECT pg_try_advisory_xact_lock(hashtext('rockingest-model-learning')) held").fetchone()['held']:
        return False
    if not force and not db.execute('SELECT 1 FROM model_routing_refresh WHERE id=1 AND next_at<=now()').fetchone():
        return False
    cursor = db.execute('SELECT * FROM model_routing_refresh WHERE id=1').fetchone()
    collected = max(collect_executions(db,128),model_history.seed_human(db,cursor,128),model_history.seed_reviews(db,cursor,128))
    for task, profile in ((task, profile) for task in tasks for profile in model_roster.PROFILES):
        options = p.policy(configuration['routing']['tasks'][task])
        choices = p.candidate_pool(configuration, task, vision=task not in ('parser_repair', 'targeted_repair'))
        catalog=model_roster.entries(configuration)
        explicit=list(p.configurations(configuration['routing']['tasks'][task]))
        suited=[c for c in choices if model_roster.suitable(c,profile,catalog) or
                profile=='reasoning' and c in explicit and model_roster.metadata(c['provider'],c['model'],catalog.get((c['provider'],c['model'])))['modelClass']=='unknown']
        choices=suited or [c for c in choices if c in list(p.configurations(configuration['routing']['tasks'][task]))]
        # Bounded metadata only; no image/prompt/blob reads in maintenance.
        evidence = db.execute('''SELECT id,configuration_key,case_key,source_key,kind,passed,observed_at,details
            FROM model_routing_evidence WHERE task=%s AND task_profile=%s AND observed_at>now()-interval '180 days'
            ORDER BY observed_at DESC,id DESC LIMIT 50000''', (task,profile)).fetchall()
        config_sha = digest({'policy': options, 'choices': choices})
        evidence_sha = digest(sorted(r['id'] for r in evidence))
        old = db.execute('SELECT * FROM model_routing_plans WHERE task=%s AND task_profile=%s', (task,profile)).fetchone()
        # One daily age refresh; new observations/configurations refresh sooner.
        active_trial = db.execute("SELECT 1 FROM model_routing_trials WHERE task=%s AND task_profile=%s AND (state='canary' OR decided_at>%s) LIMIT 1", (task,profile,old['updated_at'] if old else None)).fetchone()
        if (old and not active_trial and old['configuration_sha256'] == config_sha and old['evidence_sha256'] == evidence_sha
                and old['updated_at'].date() == datetime.now(timezone.utc).date()):
            continue
        stats = p.statistics(evidence, options)
        order, reasons = model_trials.update(db, task, choices, [p.key(c) for c in old['ordering']] if old else (), evidence, options,profile=profile)
        by_key = {p.key(c): c for c in choices}
        ordered = [by_key[k] for k in order]
        if old and old['ordering']==ordered and old['evidence_sha256']==evidence_sha and old['configuration_sha256']==config_sha and old['statistics']==stats:
            continue
        revision = (old['revision'] if old else 0) + 1
        db.execute('''INSERT INTO model_routing_plans(task,revision,configuration_sha256,evidence_sha256,ordering,statistics,task_profile)
            VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(task,task_profile) DO UPDATE SET revision=excluded.revision,
            configuration_sha256=excluded.configuration_sha256,evidence_sha256=excluded.evidence_sha256,
            ordering=excluded.ordering,statistics=excluded.statistics,updated_at=clock_timestamp()''',
            (task, revision, config_sha, evidence_sha, Jsonb(ordered), Jsonb(stats),profile))
        if not old or old['ordering'] != ordered:
            db.execute('''INSERT INTO model_routing_changes(task,revision,previous_order,ordering,reasons,evidence_sha256,task_profile)
                VALUES(%s,%s,%s,%s,%s,%s,%s)''', (task, revision, Jsonb(old['ordering'] if old else []),
                Jsonb(ordered), Jsonb(reasons or [{'reason': 'commissioned_pool_changed'}]), evidence_sha,profile))
            audit(db, None, 'routing.learned_order', None, {'task': task, 'planRevision': revision,
                'evidenceSha256': evidence_sha, 'reasons': reasons, 'taskProfile':profile})
    db.execute("UPDATE model_routing_refresh SET next_at=now()+make_interval(secs=>%s) WHERE id=1",
               (30 if collected == 128 else 600,))
    return True


def maintain(db):
    row = db.execute('SELECT configuration,paused FROM settings WHERE id=1').fetchone()
    if row and not row['paused']:
        changed = refresh(db, row['configuration'])
        if changed:
            discover(db, row['configuration'])
        return changed
    return False


def decorate(db, configuration, requests):
    """Called under the existing global admission lock; no experiment races."""
    from climbing_ingest_worker.task_routing import ordered_choices
    for request in requests:
        task = request['task']
        if request.get('health_probe') or request.get('pinned') or not request.get('unit_id'):
            continue
        if not enabled(configuration, task) and (not request.get('version_id') or not active_campaign(db, request['version_id'])):
            continue
        config = p.policy(configuration['routing']['tasks'][task])
        profile=model_roster.task_profile(request)
        saved = db.execute('SELECT * FROM model_routing_plans WHERE task=%s AND task_profile=%s', (task,profile)).fetchone()
        pool = p.candidate_pool(configuration, task, vision=request['needs_vision'])
        if not pool:
            continue
        catalog=model_roster.entries(configuration)
        explicit=list(p.configurations(configuration['routing']['tasks'][task]))
        suited=[c for c in pool if model_roster.suitable(c,profile,catalog) or
                profile=='reasoning' and c in explicit and model_roster.metadata(c['provider'],c['model'],catalog.get((c['provider'],c['model'])))['modelClass']=='unknown']
        pool=suited or [c for c in pool if c in list(p.configurations(configuration['routing']['tasks'][task]))]
        by_key = {p.key(c): c for c in pool}
        policy = configuration['routing']['tasks'][task]
        configured = [c for c in ordered_choices(policy, request['work_id']) if p.key(c) in by_key]
        stats = (saved or {}).get('statistics') or {}
        # Only the held-out + live-canary machinery may promote a challenger.
        # Raw execution statistics cannot silently bypass those gates.
        ordered=(saved or {}).get('ordering') or configured or pool
        order=list(dict.fromkeys([p.key(c) for c in ordered if p.key(c) in by_key]+
                                 [p.key(c) for c in configured if p.key(c) in by_key]))
        blocked={r['challenger'] for r in db.execute("SELECT challenger FROM model_routing_trials WHERE task=%s AND task_profile=%s AND state='reverted'",(task,profile))}
        order=[k for k in order if k not in blocked]
        if not order:
            continue
        # Quality-first reads use the same order and do not rotate away from it.
        if not request['quality_first']:
            offset = request['route_offset'] or request['attempt'] or 0
            offset %= len(order)
            order = order[offset:] + order[:offset]
        # Grok stayed last after it led topo verification and timed out at 240 s (2026-11-18).
        # That hold is only the no-measurement prior. Measurements may rank it first.
        if not p.any_measured(stats):
            order.sort(key=lambda k: by_key[k]['provider'] == LAST_RESORT)
        prior = db.execute('SELECT * FROM model_routing_decisions WHERE work_id=%s AND attempt=%s AND task=%s',
                           (request['work_id'], request['attempt'], task)).fetchone()
        challenger = None
        trial = None
        group = None
        if prior:
            k = prior['configuration_key']
            # A replay may not silently switch configurations if access changed.
            order = [k] if k in order else []
        elif order and not request['attempt'] and not request['route_offset']:
            used = model_trials.allowance(db)
            cap = min(12, config['maxDailyExplorations'])
            preferred_access = by_key[order[0]]['accessType']
            if used < cap and not request['attempt'] and not request['route_offset']:
                group = model_history.group(db,request['work_id'])
                if group and not model_trials.blind(group):
                    trial = model_trials.next_canary(db,task,group,list(by_key),profile=profile)
                if trial:
                    challenger = trial['challenger']
                else:
                    turns={r['provider']:r['n'] for r in db.execute("""SELECT choice->>'provider' provider,count(*) n
                        FROM model_routing_decisions WHERE mode IN ('explore','canary')
                        AND created_at>=(date_trunc('day',now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC')
                        GROUP BY choice->>'provider'""").fetchall()}
                    contenders=model_roster.experiment_order([c for c in pool if c['accessType']==preferred_access
                        and p.key(c) not in blocked and p.key(c)!=order[0]
                        and not stats.get(p.key(c),{}).get('qualified')],configuration,profile,provider_turns=turns)
                    if contenders and int(digest(str(request['work_id']))[:16],16)%config['explorationEvery']==0:
                        challenger=p.key(contenders[0])
            if challenger:
                if challenger in order: order.remove(challenger)
                order.insert(0, challenger)
        request['_adaptive_choices'] = [by_key[k] for k in order]
        request['_adaptive'] = {'revision': saved['revision'] if saved else 0, 'challenger': challenger,
                                'first': order[0] if order else None, 'prior': prior, 'trial':trial, 'group':group,'profile':profile}


def admitted(db, request, choice):
    meta = request.get('_adaptive')
    if not meta:
        return
    k = p.key(choice)
    mode = 'explore' if k == meta['challenger'] else 'prefer' if k == meta['first'] else 'fallback'
    trial = meta['trial'] if mode=='explore' else None
    if trial:
        mode='canary'
    db.execute('''INSERT INTO model_routing_decisions(work_id,attempt,task,plan_revision,configuration_key,choice,mode,reason,trial_id,case_key,task_profile)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(work_id,attempt,task) DO NOTHING''',
        (request['work_id'], request['attempt'], request['task'], meta['revision'], k, Jsonb(choice), mode,
         'live_canary' if trial else 'bounded_task_experiment' if mode == 'explore' else 'learned_task_order',
         trial['id'] if trial else None,meta['group'],meta['profile']))


def trace(db, work_id, attempt_number, task, configuration):
    row = db.execute('''SELECT plan_revision,configuration_key,mode,reason,task_profile FROM model_routing_decisions
        WHERE work_id=%s AND attempt=%s AND task=%s''', (work_id, attempt_number, task)).fetchone()
    return dict(row) if row else None


def discover(db, configuration):
    """At most two new native vision/JSON canaries per UTC day, one in flight.

    Discovery uses connected providers' catalogs. It has no credential, account
    enabling, source approval or publishing authority.
    """
    campaign = active_campaign(db)
    if not any((enabled(configuration, t) or campaign) and p.policy(v)['discoverModels']
               for t, v in configuration.get('routing', {}).get('tasks', {}).items()):
        return
    if not db.execute("SELECT pg_try_advisory_xact_lock(hashtext('rockingest-provider-admission')) held").fetchone()['held']:
        return
    if model_trials.allowance(db) >= 12:
        return
    if db.execute("""SELECT 1 FROM account_tasks WHERE input->>'adaptiveCanary'='true'
        AND state IN ('queued','running','awaiting_user') LIMIT 1""").fetchone():
        return
    if db.execute("""SELECT count(*) n FROM account_tasks WHERE input->>'adaptiveCanary'='true'
        AND created_at>=date_trunc('day',now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'""").fetchone()['n'] >= 2:
        return
    from . import accounts, connection_health, provider_admission
    limited=provider_admission.limits(db)
    request={'work_id':'discovery','task':'topo_verification','attempt':0,'route_offset':0,
             'quality_first':True,'needs_vision':True}
    subscriptions=any(a['access_type']=='subscription' for a,_ in provider_admission.options(configuration,request,limited))
    blocked_accounts={r['key'].removeprefix('provider:') for r in limited if r['key'].startswith('provider:') and r.get('seconds',0)>0}
    candidates=[];by_key={}
    for account in configuration['connections']:
        if (not account.get('enabled') or not account.get('credential_file') or account['id'] in blocked_accounts
                or account['access_type']=='api' and subscriptions):
            continue
        caps = account.get('capabilities') or {}
        for entry in caps.get('modelCatalog', {}).get('entries', []):
            model = entry['model']
            if ('image' not in entry.get('inputModalities', ['image'])
                    or p.profile(account['provider'], model).get('vision') is False):
                continue
            if any(v.get('model') == model and v.get('vision') is True
                   and v.get('nativeContract') == '2026-10-06.1' for v in caps.get('verifiedConfigurations', [])):
                continue
            if p.settings_error(account['provider'], model, account['access_type'], entry, {}):
                continue
            if db.execute("""SELECT 1 FROM account_tasks WHERE connection_id=%s AND kind='test'
                AND input->>'model'=%s AND (state IN ('queued','running') OR created_at>now()-interval '7 days') LIMIT 1""",
                (account['id'], model)).fetchone():
                continue
            choice={'provider':account['provider'],'accessType':account['access_type'],'endpoint':account.get('endpoint'),
                    'model':model,'reasoningSettings':{}}
            key=p.key(choice)
            if key not in by_key:
                by_key[key]=account;candidates.append(choice)
    turns={r['provider']:r['n'] for r in db.execute("""SELECT c->>'provider' provider,count(*) n
        FROM account_tasks t JOIN settings s ON s.id=1
        CROSS JOIN LATERAL jsonb_array_elements(s.configuration->'connections') c
        WHERE c->>'id'=t.connection_id::text AND t.input->>'adaptiveCanary'='true'
        AND t.created_at>=now()-interval '7 days' GROUP BY c->>'provider'""").fetchall()}
    ordered=model_roster.experiment_order(candidates,configuration,None,provider_turns=turns)
    if ordered:
        choice=ordered[0];account=by_key[p.key(choice)]
        return accounts.task(db,account['id'],'test',{'model':choice['model'],'reasoningSettings':{},
            'needsVision':True,'adaptiveCanary':True,'credentialGeneration':connection_health.generation(account)})


def human_decision(db, fact, decision, evidence_id, source, *, observed_at=None):
    """Only the exact original answer gets credit; inherited facts do not."""
    if fact.get('inherited_decision_id'):
        return 0
    rows = db.execute("""SELECT DISTINCT revision.id revision_id,p.target
        FROM interpretation_publications p JOIN interpretation_revisions revision ON revision.id=p.revision_id
        JOIN units author ON author.id=revision.work_id WHERE p.fact_id=%s
        AND author.kind IN ('understand','repair_interpretation')""", (fact['id'],)).fetchall()
    cache={}
    authors={model_history.target_author(db,r['revision_id'],r['target'],cache) for r in rows}
    authors.discard(None)
    if len(authors) == 1:
        return assess(db, authors.pop(), decision == 'approved', 'decision:' + str(evidence_id),
                      kind='human_review', source=str(source), observed_at=observed_at,
                      facet='fact:' + str(fact['id']) + ':' + fact['fact_sha256'])
    return 0


def preview(db, configuration):
    campaign = active_campaign(db)
    result = {}
    for task, value in configuration['routing']['tasks'].items():
        if not enabled(configuration, task) and not campaign:
            continue
        plan = db.execute("SELECT * FROM model_routing_plans WHERE task=%s AND task_profile='reasoning'", (task,)).fetchone()
        choices = p.candidate_pool(configuration, task, vision=task not in ('parser_repair', 'targeted_repair'))
        by_key = {p.key(c): c for c in choices}
        order = [c for c in plan['ordering'] if p.key(c) in by_key] if plan else []
        order += [c for c in choices if p.key(c) not in {p.key(v) for v in order}]
        result[task] = {'ordering': order, 'statistics': plan['statistics'] if plan else {},
            'revision': plan['revision'] if plan else 0, 'policy': p.policy(value)}
    return result
