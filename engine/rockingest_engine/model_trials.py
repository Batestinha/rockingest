"""Compare held-out source cases before admitting a bounded, reversible live trial."""
from uuid import uuid4

from psycopg.types.json import Jsonb

from . import model_policy as policy
from .db import audit, digest


def case_key(source, original=None, subject=None, sector=None, evidence=None):
    # Conservative grouping stops editions, translations, or several prompts about
    # the same photograph/subject from multiplying independent votes.
    if original:
        return digest(['original', original])
    if not source:
        return None
    if subject:
        return digest(['subject', str(source), str(subject)])
    if sector:
        return digest(['sector', str(source), str(sector)])
    if evidence:
        return digest(['evidence', str(source), str(evidence)])
    return None


def blind(key):
    return bool(key) and int(digest(['held-out-source-case-v1',key])[:8],16) % 3 == 0


def candidate(order, by_key, evidence, options, excluded=()):
    if not order:
        return None
    incumbent = order[0]
    rows = [r for r in evidence if r['kind'] in policy.AUTHORITY and r.get('source_key')
            and r.get('details',{}).get('grouped') and blind(r['case_key'])]
    incumbent_cases = {r['case_key'] for r in rows if r['configuration_key']==incumbent}
    winner = None
    for challenger in order[1:]:
        if challenger in excluded or by_key[incumbent]['accessType'] != by_key[challenger]['accessType']:
            continue
        common = incumbent_cases & {r['case_key'] for r in rows if r['configuration_key']==challenger}
        paired = [r for r in rows if r['case_key'] in common and r['configuration_key'] in (incumbent,challenger)]
        scores = policy.statistics(paired, options)
        left, right = scores.get(incumbent,{}), scores.get(challenger,{})
        if not left.get('qualified') or not right.get('qualified'):
            continue
        margin = right['lower'] - left['lower']
        if margin > .05 and (winner is None or margin > winner['margin']):
            winner = {'incumbent':incumbent,'challenger':challenger,'margin':margin,
                      'baseline':left['lower'],'pairs':len(common),'sources':right['sources'],
                      'digest':digest(sorted(r['id'] for r in paired))}
    return winner


def ranked_keys(choices, previous):
    by_key = {policy.key(c):c for c in choices}
    order = [k for k in previous if k in by_key]
    order.extend(k for k in by_key if k not in order)
    return sorted(order,key=lambda k:by_key[k]['accessType']!='subscription'),by_key


def update(db, task, choices, previous, evidence, options, *, profile='reasoning'):
    order, by_key = ranked_keys(choices, previous)
    trials = db.execute('SELECT * FROM model_routing_trials WHERE task=%s AND task_profile=%s ORDER BY started_at,id FOR UPDATE', (task,profile)).fetchall()
    changes = []
    banned = {t['challenger'] for t in trials if t['state'] in ('reverted','rejected')}
    # A reverted configuration stays behind its incumbent after a process restart.
    for trial in trials:
        if trial['state']=='reverted' and trial['challenger'] in order and trial['incumbent'] in order:
            a,b=trial['challenger'],trial['incumbent']
            if order.index(a)<order.index(b):
                order.remove(a);order.insert(order.index(b)+1,a)
                changes.append({'reason':'integrity_rollback','trial':str(trial['id'])})
    live = next((t for t in trials if t['state']=='canary'),None)
    if live:
        if live['challenger'] not in order or not order or order[0]!=live['incumbent']:
            db.execute("""UPDATE model_routing_trials SET state='rejected',decided_at=now(),verdict=%s WHERE id=%s""",
                       (Jsonb({'reason':'commissioned_order_changed'}),live['id']))
            return order,changes
        results=db.execute("""SELECT DISTINCT e.id,e.kind,e.configuration_key,e.case_key,e.source_key,
             e.observed_at,e.passed,e.details FROM model_routing_decisions d
             JOIN agent_attempts a ON a.unit_id=d.work_id AND a.attempt=d.attempt
             JOIN model_routing_evidence e ON e.attempt_id=a.id AND e.case_key=d.case_key
             WHERE d.trial_id=%s AND d.mode='canary' AND e.kind<>'execution' AND e.passed IS NOT NULL
               AND e.configuration_key=d.configuration_key AND e.task_profile=d.task_profile""",(live['id'],)).fetchall()
        score=policy.statistics(results,options).get(live['challenger'],{})
        if score.get('cases',0)<10:
            incomplete=db.execute("""SELECT count(*) issued,bool_or(a.state IN ('partial','failed')) failed,
                clock_timestamp()-%s>interval '14 days' expired FROM model_routing_decisions d
                LEFT JOIN agent_attempts a ON a.unit_id=d.work_id AND a.attempt=d.attempt
                WHERE d.trial_id=%s AND d.mode='canary'""",(live['started_at'],live['id'])).fetchone()
            if incomplete['expired'] or (incomplete['issued']>=10 and incomplete['failed']):
                reason={'reason':'insufficient_independently_scored_canaries','issued':incomplete['issued'],'scored':score.get('cases',0)}
                db.execute("UPDATE model_routing_trials SET state='rejected',decided_at=clock_timestamp(),verdict=%s WHERE id=%s",
                           (Jsonb(reason),live['id']))
                audit(db,None,'routing.canary_rejected',live['id'],reason)
            return order,changes
        passed = score['lower'] > live['baseline_lower'] + .05
        verdict={'cases':score['cases'],'lower':score['lower'],'baselineLower':live['baseline_lower'],
                 'evidence':digest(sorted(r['id'] for r in results))}
        state='promoted' if passed else 'rejected'
        db.execute('UPDATE model_routing_trials SET state=%s,verdict=%s,decided_at=clock_timestamp() WHERE id=%s',
                   (state,Jsonb(verdict),live['id']))
        audit(db,None,'routing.canary_'+state,live['id'],verdict)
        if passed:
            order.remove(live['challenger']);order.insert(0,live['challenger'])
            changes.append({'reason':'held_out_and_live_canary','trial':str(live['id']),**verdict})
        return order,changes
    proposed=candidate(order,by_key,evidence,options,banned)
    if proposed:
        uid=uuid4()
        created=db.execute("""INSERT INTO model_routing_trials(id,task,incumbent,challenger,evidence_sha256,baseline_lower,state,task_profile)
            VALUES(%s,%s,%s,%s,%s,%s,'canary',%s) ON CONFLICT DO NOTHING RETURNING id""",
            (uid,task,proposed['incumbent'],proposed['challenger'],proposed['digest'],proposed['baseline'],profile)).fetchone()
        if created:
            audit(db,None,'routing.canary_started',uid,proposed)
    return order,changes


def integrity_failure(db, attempt_id, reason, observed_at=None):
    """Fence further dispatch as soon as a current trial's own answer fails integrity."""
    trial=db.execute("""SELECT t.* FROM agent_attempts a JOIN model_routing_decisions d
        ON d.work_id=a.unit_id AND d.attempt=a.attempt JOIN model_routing_trials t
        ON t.task=d.task AND t.task_profile=d.task_profile AND t.challenger=d.configuration_key AND a.created_at>=t.started_at
        WHERE a.id=%s AND a.reused_from_id IS NULL AND coalesce(%s::timestamptz,clock_timestamp())>=t.started_at
        AND t.state IN ('promoted','canary') ORDER BY t.started_at DESC LIMIT 1 FOR UPDATE OF t""",(attempt_id,observed_at)).fetchone()
    if not trial:
        return
    verdict={'reason':reason,'attemptId':str(attempt_id)}
    db.execute("UPDATE model_routing_trials SET state='reverted',verdict=%s,decided_at=clock_timestamp() WHERE id=%s",
               (Jsonb(verdict),trial['id']))
    db.execute('UPDATE model_routing_refresh SET next_at=now() WHERE id=1')
    audit(db,None,'routing.integrity_rollback',trial['id'],verdict)


def allowance(db):
    return db.execute("""SELECT (SELECT count(*) FROM model_routing_decisions WHERE mode IN ('explore','canary') AND created_at>=today)
        + (SELECT count(*) FROM account_tasks WHERE input->>'adaptiveCanary'='true' AND created_at>=today) n
        FROM (SELECT date_trunc('day',now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC' today) bounds""").fetchone()['n']


def next_canary(db,task,group,order,*,profile='reasoning'):
    if not group:
        return None
    trial=db.execute("""SELECT t.id,t.challenger FROM model_routing_trials t
        WHERE t.task=%s AND t.task_profile=%s AND t.state='canary'
        AND (SELECT count(*) FROM model_routing_decisions d WHERE d.trial_id=t.id AND d.mode='canary')<10
        AND NOT EXISTS(SELECT 1 FROM model_routing_decisions d WHERE d.trial_id=t.id AND d.case_key=%s)""",(task,profile,group)).fetchone()
    return trial if trial and trial['challenger'] in order else None
