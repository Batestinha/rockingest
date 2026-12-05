"""Bounded, read-only observations of a frozen complete-source run.

Run in the engine image. This observes receipts, not queue activity or model
completion. An engineering observation cannot become a qualification pass.
Reference inventories and field comparisons must be independently prepared;
missing evidence is reported as unproven, never filled from current work.
"""
import argparse
from hashlib import sha256
from datetime import datetime, timezone
import json
import os
from pathlib import Path

from .db import canonical, connect, digest
from .climb_requirements import current_generation_sql
from . import provider_spend
from . import native_client_qualification as client_window


def policy(configuration):
    return {'accounts':sorted(({'id':a['id'],'provider':a['provider'],'accessType':a['access_type'],
        'enabled':a['enabled']} for a in configuration['connections']),key=lambda a:a['id']),
        'routing':configuration['routing']}


def source_observation(db,source):
    version=source['versionId']
    original=db.execute('''SELECT v.current,v.sha256,v.source_id,v.capture_closed,s.retired_at
        FROM versions v JOIN sources s ON s.id=v.source_id WHERE v.id=%s''',(version,)).fetchone()
    if not original or str(original['source_id'])!=source['sourceId']:
        raise ValueError('frozen_source_version_missing')
    work=db.execute('SELECT state,count(*) n FROM climb_work WHERE source_id=%s AND version_id=%s GROUP BY state',
        (source['sourceId'],version)).fetchall()
    units=db.execute('''SELECT count(*) n FROM units WHERE version_id=%s AND receipt IS NULL''',(version,)).fetchone()['n']
    roots=db.execute("""SELECT count(*) FILTER(WHERE state<>'complete') open,
        count(*) FILTER(WHERE technical_blocker IS NOT NULL) blocked
        FROM interpretation_units WHERE version_id=%s""",(version,)).fetchone()
    dependencies=db.execute('''SELECT count(DISTINCT r.id) n FROM climb_work w
        JOIN climb_dependencies d ON d.work_id=w.id AND d.blocking AND d.generation='''+current_generation_sql()+'''
        JOIN climb_requirements r ON r.id=d.requirement_id WHERE w.source_id=%s AND w.version_id=%s
        AND w.state NOT IN ('withdrawn','superseded') AND (r.state NOT IN ('verified','absent') OR r.receipt IS NULL)''',
        (source['sourceId'],version)).fetchone()['n']
    delivered=db.execute('''SELECT DISTINCT ON(climb_id) climb_id,payload_sha256,receipt,delivered_at
        FROM climb_outbox WHERE version_id=%s AND state='delivered' ORDER BY climb_id,revision DESC''',(version,)).fetchall()
    owner=db.execute('SELECT inventory,checked_at,publication_observation FROM climb_reconciliation WHERE source_id=%s',
        (source['sourceId'],)).fetchone()
    valid=[r for r in delivered if r['receipt'] and r['receipt'].get('payloadSha256')==r['payload_sha256']]
    imported=[{'climbId':r['climb_id'],'payloadSha256':r['payload_sha256'],
            'receiptId':r['receipt'].get('id'),'at':r['delivered_at'].isoformat() if r['delivered_at'] else None}
        for r in valid if r['receipt'].get('operation')=='UPSERT']
    inventory=(owner or {}).get('inventory') or []
    observed=(owner or {}).get('publication_observation') or {}
    if (observed.get('sourceVersion'),observed.get('sourceSha256'))!=(version,source['originalSha256']):
        observed={}
    omissions=observed.get('verifiedOmissions',{})
    return {'sourceId':source['sourceId'],'versionId':version,
        'originalSha256':original['sha256'],'current':original['current'],'retired':bool(original['retired_at']),
        'captureClosed':original['capture_closed'],'work':{r['state']:r['n'] for r in work},
        'openUnits':units,'openRoots':roots['open'],'blockedRoots':roots['blocked'],
        'unresolvedRequirements':dependencies,'receipts':imported,'invalidReceipts':len(delivered)-len(valid),
        'ownerReceivedIds':sorted(r['id'] for r in inventory),
        'ownerIds':sorted(r['id'] for r in inventory if r.get('complete') or r['id'] in omissions),
        'ownerCompleteIds':sorted(r['id'] for r in inventory if r.get('complete')),
        'verifiedSourceOmissionIds':sorted(omissions),
        'ownerContentSha256':observed.get('ownerContentSha256'),
        'ownerCheckedAt':owner['checked_at'].isoformat() if owner else None}


def snapshot(db, manifest, cursor=None):
    db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
    settings=db.execute('SELECT configuration,paused,operation_mode FROM settings WHERE id=1').fetchone()
    observed=db.execute('SELECT clock_timestamp() at').fetchone()['at']
    accounts=settings['configuration']['connections']
    budgets=provider_spend.snapshots(db,accounts)
    result={'observedAt':observed.isoformat(),'engineRevision':os.environ.get('ROCKINGEST_ENGINE_REVISION'),
        'policySha256':digest([policy(settings['configuration']),{k:v['monthlyLimit'] for k,v in budgets.items()}]),'paused':settings['paused'],
        'operationMode':settings['operation_mode'],'accounts':policy(settings['configuration'])['accounts'],
        'budgets':budgets,'sources':[]}
    result['sources']=[source_observation(db,source) for source in manifest['sources']]
    upper=db.execute('SELECT coalesce(max(id),0) id FROM audit').fetchone()['id']
    rows=db.execute('''SELECT id,action,resource_id FROM audit WHERE id>%s AND id<=%s
        ORDER BY id LIMIT 10000''',(cursor if cursor is not None else upper,upper)).fetchall()
    # Read the bounded PK range before filtering, so a long quiet period never
    # turns into an unbounded search for the next human event.
    events=db.execute('SELECT id,action,resource_id FROM audit WHERE id=ANY(%s::bigint[]) AND actor_id IS NOT NULL',
        ([r['id'] for r in rows],)).fetchall() if rows else []
    result.update(auditCursor=rows[-1]['id'] if rows else upper,auditThrough=upper,
        actorEvents=[{'id':r['id'],'action':r['action'],'resourceId':str(r['resource_id']) if r['resource_id'] else None} for r in events])
    # Timestamp the completed, consistent read. A read that crosses the
    # deadline cannot prove that its result was observed before the deadline.
    result['observedAt']=db.execute('SELECT clock_timestamp() at').fetchone()['at'].isoformat()
    return result


def pending_work(row):
    open_work=sum(n for state,n in row['work'].items() if state not in ('imported','withdrawn','superseded'))
    return open_work+row['openUnits']+row['openRoots']+row['blockedRoots']+row['unresolvedRequirements']


def operationally_complete(row):
    receipts={r['climbId'] for r in row['receipts']}
    return bool(receipts and row.get('ownerContentSha256') and row['captureClosed'] and not pending_work(row)
        and not row['invalidReceipts'] and receipts==set(row['ownerIds'])==set(row.get('ownerReceivedIds',())))


def completion_evidence(manifest, baseline, observation):
    if not observation:return False
    elapsed=(datetime.fromisoformat(observation['observedAt'])-datetime.fromisoformat(
        baseline.get('qualificationStartedAt',baseline['observedAt']))).total_seconds()
    frozen={s['sourceId']:s for s in manifest['sources']}
    return bool(0<=elapsed<=manifest['deadlineHours']*3600
        and observation['engineRevision']==baseline['engineRevision']
        and observation.get('nativeClientWindow')==baseline.get('nativeClientWindow')
        and observation['policySha256']==baseline['policySha256']
        and not observation['paused'] and observation['operationMode']=='automatic'
        and {s['sourceId'] for s in observation['sources']}==set(frozen)
        and all(s['current'] and not s['retired'] and operationally_complete(s)
            and s['versionId']==frozen[s['sourceId']]['versionId']
            and s['originalSha256']==frozen[s['sourceId']]['originalSha256'] for s in observation['sources']))


def output_digest(observation):
    # Ignore polling and reconciliation timestamps. Every climb payload and
    # owner-confirmed identity must still be the output seen before deadline.
    return digest(sorted(({'sourceId':s['sourceId'],'versionId':s['versionId'],
        'receipts':sorted(s['receipts'],key=lambda r:r['climbId']),
        'ownerIds':sorted(s['ownerIds']),'ownerContentSha256':s.get('ownerContentSha256')}
        for s in observation['sources']),key=lambda s:s['sourceId']))


def evaluate(manifest, baseline, current, *, actor_events=(), comparison=None, prior_failures=(), completed=None):
    start=datetime.fromisoformat(baseline.get('qualificationStartedAt',baseline['observedAt']));now=datetime.fromisoformat(current['observedAt'])
    seconds=(now-start).total_seconds();hours=seconds/3600
    # A later healthy sample cannot erase an observed pause, policy change or
    # other failure during the elapsed acceptance window.
    failures=list(prior_failures);unproven=[]
    if seconds<0:failures.append('observation_clock_regressed')
    if current['engineRevision']!=baseline['engineRevision']:failures.append('candidate_changed')
    if current.get('nativeClientWindow')!=baseline.get('nativeClientWindow'):
        failures.append('native_client_window_changed')
    if current['policySha256']!=baseline['policySha256']:failures.append('processing_policy_changed')
    if current['paused'] or current['operationMode']!='automatic':failures.append('processing_not_automatic')
    if actor_events:failures.append('operator_interventions_observed')
    if current['auditCursor']<current['auditThrough']:unproven.append('audit_cursor_catching_up')
    if any(a['enabled'] and a['provider']=='anthropic' and a['accessType']=='subscription' for a in current['accounts']):
        failures.append('excluded_subscription_enabled')
    for account,budget in current['budgets'].items():
        if budget['spent']+budget['reserved']>budget['monthlyLimit']:failures.append('api_allowance_exceeded:'+account)
        if not budget['accountingReady'] or budget['unknownCalls']:unproven.append('incomplete_billing:'+account)
    sources=[]
    previous={s['sourceId']:s for s in baseline['sources']}
    frozen={s['sourceId']:s for s in manifest['sources']}
    for row in current['sources']:
        identifier=row['sourceId'];source=frozen[identifier]
        if row['versionId']!=source['versionId'] or row['originalSha256']!=source['originalSha256'] or not row['current'] or row['retired']:
            failures.append('source_changed:'+identifier)
        before={r['climbId'] for r in previous[identifier]['receipts']}
        delivered={r['climbId'] for r in row['receipts']}
        owner=set(row['ownerIds'])
        pending=pending_work(row)
        complete=operationally_complete(row)
        sources.append({'sourceId':identifier,'newImports':len(delivered-before),'deliveredTotal':len(delivered),
            'ownerReceivedTotal':len(delivered & set(row.get('ownerReceivedIds',row['ownerIds']))),
            'ownerConfirmedTotal':len(delivered&owner),
            'ownerCompleteTotal':len(delivered & set(row.get('ownerCompleteIds',row['ownerIds']))),
            'verifiedSourceOmissionTotal':len(delivered & set(row.get('verifiedSourceOmissionIds',()))),
            'pending':pending,'operationallyComplete':complete,
            'remaining':{k:row[k] for k in ('work','openUnits','openRoots','blockedRoots','unresolvedRequirements')}})
    if set(frozen)!={s['sourceId'] for s in sources}:failures.append('source_inventory_changed')
    if completion_evidence(manifest,baseline,current):completed=current
    timely=completion_evidence(manifest,baseline,completed)
    same_output=bool(timely and output_digest(completed)==output_digest(current))
    if hours>=manifest['deadlineHours']:
        if not timely:unproven.append('completion_by_deadline_not_proven')
        elif not same_output:failures.append('completed_output_changed_after_deadline')
    # Compare the exact current observation or retained timely evidence with
    # identical outputs. Later quality repairs cannot qualify an earlier run.
    reference=manifest.get('completeSourceGoldSha256')
    observation_hashes={digest(current)}
    if same_output:observation_hashes.add(digest(completed))
    compared=bool(reference and comparison and comparison.get('referenceSha256')==reference
        and comparison.get('observationSha256') in observation_hashes
        and comparison.get('sourceVersions')=={s['sourceId']:s['versionId'] for s in manifest['sources']}
        and comparison.get('scope')=='complete_sources' and comparison.get('independent') is True)
    if not compared:unproven.append('independent_complete_source_comparison_missing')
    elif comparison.get('passed') is not True:failures.append('independent_complete_source_comparison_failed')
    if hours>=manifest['deadlineHours'] and any(not s['operationallyComplete'] for s in sources):
        failures.append('completion_deadline_missed')
    qualified=manifest.get('status')=='qualified_run' and bool(reference)
    if not qualified:unproven.append('qualification_clock_not_started')
    elif hours<manifest['deadlineHours']:unproven.append('qualification_window_in_progress')
    return {'schemaVersion':'rockingest.unattended-observation.v1','status':'fail' if failures else 'unproven' if unproven else 'pass',
        'observedAt':current['observedAt'],'startedAt':baseline.get('qualificationStartedAt',baseline['observedAt']),'elapsedHours':round(hours,3),
        'elapsedSeconds':seconds,'completionObservedAt':completed['observedAt'] if timely else None,
        'completionObservationSha256':digest(completed) if timely else None,
        'deadlineHours':manifest['deadlineHours'],'elapsedTimeExcludesNothing':True,'qualificationClockStarted':qualified,
        'failures':sorted(set(failures)),'unproven':unproven,'sources':sources,'actorEvents':list(actor_events),
        'budgets':current['budgets'],'observationSha256':digest(current),
        **({'nativeClientWindow':current['nativeClientWindow']} if current.get('nativeClientWindow') else {})}


def write(path, value):
    temporary=path.with_suffix(path.suffix+'.pending')
    with temporary.open('wb') as stream:
        stream.write(canonical(value)+b'\n');stream.flush();os.fsync(stream.fileno())
    temporary.replace(path)


def qualified_window(manifest,base,*,verify=client_window.verify_runtime,acquire=client_window.acquire):
    freeze=client_window.validate(manifest.get('nativeClientFreeze'))
    witness=manifest.get('nativeClientWitness')
    client_window.need(isinstance(witness,dict) and witness.get('contract')=='rockingest.unattended-client-witness.v1' and
        client_window.digest(witness)==manifest.get('nativeClientWitnessSha256') and
        witness.get('freeze')==freeze,'unattended_native_client_witness_missing')
    live=verify(freeze)
    client_window.need(live['engineBuildReceiptSha256']==witness['roles']['engine']['buildReceiptSha256'] and
        all(witness['roles'][r]['imageId']==image for r,image in freeze['roleImages'].items()),
        'unattended_native_client_witness_runtime_changed')
    window,created=acquire(freeze)
    # A process dying after durable start but before atomic baseline file
    # retention cannot relabel a later observation as its initial state.
    if not created and not base.exists():
        raise ValueError('unattended_baseline_missing_after_native_freeze_start')
    if window['closure'] and window['closure']['outcome']=='interrupted':
        raise ValueError('unattended_qualification_aborted')
    marker={'windowId':freeze['windowId'],'manifestSha256':window['manifestSha256'],'auditId':window['auditId'],
       'startedAt':window['startedAt'],'untilAt':window['untilAt'],'releaseCommit':freeze['releaseCommit'],
       'releaseTree':freeze['releaseTree'],'pinsSha256':freeze['pinsSha256'],'roleImages':freeze['roleImages'],
       'clients':freeze['clients'],'engineBuildReceiptSha256':live['engineBuildReceiptSha256'],
       'witnessSha256':manifest['nativeClientWitnessSha256']}
    return window,marker


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--manifest',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--comparison',type=Path)
    parser.add_argument('--abort',choices=('operator_abort','source_changed','resource_pressure','baseline_lost'))
    args=parser.parse_args();manifest=json.loads(args.manifest.read_text())
    if len(manifest['sources'])!=3 or manifest['deadlineHours']!=48:raise ValueError('three_frozen_sources_and_48_hours_required')
    if manifest.get('status')=='qualified_run' and not manifest.get('completeSourceGoldSha256'):
        raise ValueError('complete_source_gold_required_before_qualification_start')
    args.output.mkdir(parents=True,exist_ok=True,mode=0o700)
    base=args.output/'baseline.json';state_file=args.output/'cursor.json'
    state=json.loads(state_file.read_text()) if state_file.exists() else {}
    if state and state['manifestSha256']!=digest(manifest):raise ValueError('frozen_manifest_changed_start_a_new_run')
    qualified=manifest.get('status')=='qualified_run'
    window=None;marker=None
    if args.abort:
        if not qualified:raise ValueError('unattended_qualified_run_required_for_abort')
        frozen=client_window.validate(manifest.get('nativeClientFreeze'))
        # Abort a specific existing durable window even if baseline creation
        # was interrupted. Do not acquire a new window merely to abort it.
        with connect(5000) as db:
            existing=client_window.window(db,frozen['windowId'])
        if not existing or existing['manifest']!=frozen:raise ValueError('unattended_native_client_freeze_missing')
        abort=args.output/'abort.json'
        result={'contract':'rockingest.unattended-qualification-abort.v1','windowId':frozen['windowId'],
                'manifestSha256':existing['manifestSha256'],'outcome':'interrupted','reason':args.abort}
        if abort.exists() and json.loads(abort.read_text())!=result:raise ValueError('unattended_abort_receipt_changed')
        if not abort.exists():write(abort,result)
        client_window.close(frozen,sha256(abort.read_bytes()).hexdigest(),'interrupted')
        print(json.dumps({'status':'fail','reason':'qualification_aborted','windowId':frozen['windowId']}));return
    if qualified:
        window,marker=qualified_window(manifest,base)
    # Resume from the actual prior cursor, including the crash gap after
    # baseline fsync but before cursor fsync. A fresh qualified run starts
    # actor accounting at its durable freeze event, not the snapshot's upper.
    cursor=state.get('auditCursor')
    if cursor is None and base.exists():
        cursor=json.loads(base.read_text()).get('auditCursor')
    if cursor is None and marker:cursor=marker['auditId']
    with connect(5000) as db:current=snapshot(db,manifest,cursor)
    if marker:
        current.update(nativeClientWindow=marker,qualificationStartedAt=client_window.timestamp(marker['startedAt']),
                       qualificationManifestSha256=digest(manifest))
    if not base.exists():write(base,current)
    baseline=json.loads(base.read_text())
    if marker and (baseline.get('nativeClientWindow')!=marker or baseline.get('qualificationStartedAt')!=current['qualificationStartedAt'] or
                   baseline.get('qualificationManifestSha256')!=digest(manifest)):
        raise ValueError('unattended_native_client_baseline_changed')
    completed_file=args.output/'completion-observation.json'
    completed=json.loads(completed_file.read_text()) if completed_file.exists() else None
    if completion_evidence(manifest,baseline,current):
        completed=current
        write(completed_file,completed)
    events={r['id']:r for r in state.get('actorEvents',[])}
    events.update({r['id']:r for r in current['actorEvents']})
    comparison=json.loads(args.comparison.read_text()) if args.comparison else None
    report=evaluate(manifest,baseline,current,actor_events=events.values(),comparison=comparison,
        prior_failures=state.get('failures',[]),completed=completed)
    write(args.output/'observation.json',current)
    write(args.output/'report.json',report)
    for hour in (24,48):
        path=args.output/f'report-{hour}h.json'
        if report['elapsedSeconds']>=hour*3600 and not path.exists():write(path,report)
    write(state_file,{'manifestSha256':digest(manifest),'auditCursor':current['auditCursor'],
        'actorEvents':list(events.values()),'failures':report['failures']})
    if marker and report['elapsedSeconds']>=manifest['deadlineHours']*3600:
        close_file=args.output/'qualification-closure.json'
        # The first exact 48h report is immutable; later independent quality
        # evidence may be scored but cannot extend or rewrite this window.
        fixed=args.output/'report-48h.json'
        closing={'contract':'rockingest.unattended-qualification-closure.v1','windowId':marker['windowId'],
                 'reportSha256':sha256(fixed.read_bytes()).hexdigest(),
                 'outcome':{'pass':'qualified','fail':'refused','unproven':'elapsed'}[json.loads(fixed.read_text())['status']]}
        if close_file.exists() and json.loads(close_file.read_text())!=closing:
            raise ValueError('unattended_native_client_closure_changed')
        if not close_file.exists():write(close_file,closing)
        client_window.close(manifest['nativeClientFreeze'],sha256(close_file.read_bytes()).hexdigest(),closing['outcome'])
    print(json.dumps({'status':report['status'],'elapsedHours':report['elapsedHours'],'sources':report['sources']}))


if __name__=='__main__':main()
