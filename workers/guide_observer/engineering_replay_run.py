"""Actual stock run of one restored ordinary private replay."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
from uuid import UUID

import engineering_replay_physical as physical
import engineering_replay_cold as cold
import engineering_full_replay as replay
import engineering_gate as gate

need=physical.need
run=physical.run


def pg_json(pg,query,*,readonly=True):
    env='PGOPTIONS=-c statement_timeout=8000'+(' -c default_transaction_read_only=on' if readonly else '')
    return json.loads(run('docker','exec',pg,'env',env,'psql','-XqAt','-v','ON_ERROR_STOP=1',
                          '-U','postgres','-d','engine','-c',query,timeout=20))


def work_status(pg,edition):
    version=str(UUID(edition))
    return pg_json(pg,f"""
      SELECT json_build_object('runs',coalesce((SELECT json_object_agg(state,n) FROM
       (SELECT state,count(*) n FROM source_import_runs WHERE version_id='{version}' GROUP BY state) q),'{{}}'::json),
       'sections',coalesce((SELECT json_object_agg(section,inventory_id::text)
        FROM source_import_sections WHERE version_id='{version}'),'{{}}'::json),
       'paused',(SELECT paused FROM settings WHERE id=1))
    """)


def set_private_pause(pg,paused,edition):
    version=str(UUID(edition)); value='true' if paused else 'false'; old='false' if paused else 'true'
    # Qualification lifecycle only: no facts, assemblies, outbox, owner
    # records, source job selectors or source revisions are written.
    q=f"""WITH changed AS (UPDATE settings SET paused={value} WHERE id=1 AND paused={old}
      AND operation_mode='automatic' AND proposal_review=false
      AND current_setting('rockingest.qualification',true)='foreground'
      AND (SELECT count(*) FROM versions)=1 AND EXISTS(SELECT 1 FROM versions WHERE id='{version}' AND current)
      RETURNING paused) SELECT json_build_object('count',(SELECT count(*) FROM changed),
       'paused',(SELECT paused FROM changed LIMIT 1))"""
    result=pg_json(pg,q,readonly=False)
    need(result=={'count':1,'paused':paused},'cold_private_pause_transition_refused')


def observer_summary(state,active,sections,after):
    need(state.is_file(),'cold_pure_observer_state_not_ready')
    from contextlib import closing
    with closing(sqlite3.connect(state.resolve().as_uri()+'?mode=ro',uri=True)) as db:
        db.row_factory=sqlite3.Row
        observed=db.execute('SELECT source,edition,original_sha256 FROM observed_editions').fetchall()
        rows=[dict(r) for r in db.execute("""SELECT source,edition,section,inventory,last_complete,item_count,status,error
             FROM sections ORDER BY section LIMIT 514""")]
        holds=[dict(r) for r in db.execute("""SELECT key,source,edition,section,state,first_seen,last_progress,
              json_extract(observation,'$.hold.code') AS code FROM holds ORDER BY key LIMIT 10001""")]
    scope=active['sourceId'],active['editionId']
    need(len(rows)<=512 and len(holds)<=10000 and all((r['source'],r['edition'])==scope for r in rows+holds)
         and all((r['source'],r['edition'],r['original_sha256'])==(*scope,active['originalSha256']) for r in observed),
         'cold_pure_observer_foreign_scope')
    complete=(len(observed)==1 and {r['section']:r['inventory'] for r in rows}==sections and
              all(r['status']=='active' and r['error'] is None and r['last_complete'] is not None and
                  r['last_complete']>=after for r in rows))
    return {'complete':complete,'sections':rows,'holds':holds,'sourceId':scope[0],'editionId':scope[1],
            'originalSha256':active['originalSha256'],'providerDispatch':0,'ownerWritesByObserver':0}


def retired_observer(artifacts,ident,observer_net,observer_id,engine):
    # Exact local pure observer is the only additional process. No provider
    # or owner write can be in flight here.
    run('docker','stop','--time','20',observer_id,timeout=30)
    need(physical.stopped(observer_id),'cold_pure_observer_stop_not_verified')
    run('docker','network','disconnect',observer_net,engine,timeout=20)
    need(not physical.get_network(observer_net).get('Containers'),'cold_pure_observer_network_not_empty')
    run('docker','network','rm',observer_net,timeout=20)
    physical.write_once(artifacts/('cold-observer-retired-'+ident+'.json'),
                       {'id':observer_id,'network':observer_net,'retiredAt':physical.now()})


def run_fork(args):
    artifacts=physical.artifact_root(args.root)
    with physical.serial(artifacts):
        active=physical.pinned(artifacts/'physical-active.json',args.active_sha)
        stage=physical.private_stage(Path(active['stage']))
        roster=physical.pinned(args.roster,args.roster_sha)
        need(roster['stage']==str(stage),'cold_run_fork_roster_changed')
        fork_path=artifacts/('physical-fork-'+active['runId']+'.json')
        fork_spec=replay.descriptor(artifacts,fork_path)
        need(fork_spec['sha256']==args.fork_sha,'cold_fork_verification_digest_changed')
        fork=replay.load_checked(artifacts,fork_spec)
        need(fork['runId']==active['runId'] and fork['processId']==roster['roles']['engine']['id'] and
             fork['receiverId']==roster['roles']['owner']['id'],'cold_run_fork_identity_differs')
        plan=physical.pinned(args.plan,args.plan_sha)
        need(args.plan_sha==active['planSha256'],'cold_run_plan_changed')
        case,=[c for c in plan['cases'] if c['caseId']==active['caseId']]
        trust=physical.pinned(args.trust,args.trust_sha)
        need(gate.digest(trust)==plan['independentRosterSha256'],'cold_independent_roster_changed')
        sections={v['section'] for v in trust['sectors'] if v['id'] in case['scopes']}
        need(len(sections)==len(case['scopes']) and all(isinstance(x,str) and 0<len(x)<=2048 for x in sections),
             'cold_scope_roster_invalid')
        need(120<=args.timeout_seconds<=14400,'cold_source_run_deadline_invalid')
        physical.guard(stage,roster);physical.inspect_roster(roster)
        bind={k:active[k] for k in ('sourceId','editionId','originalSha256')}
        physical.database_zero(roster['roles']['pg']['id'],bind)
        started=physical.now();ident=active['runId']
        physical.write_once(artifacts/('cold-run-intent-'+ident+'.json'),
                           {'at':started,'caseId':active['caseId'],'fork':fork_spec,'rosterSha256':args.roster_sha,
                            'sections':sorted(sections),'timeoutSeconds':args.timeout_seconds})
        cold.start_auxiliary(roster['roles'],stage,fork=True)
        engine=roster['roles']['engine']['id'];pg=roster['roles']['pg']['id']
        # Normal service entry starts its ordinary deterministic worker,
        # keeping settings paused until actual independent readiness.
        run('docker','exec','-d',engine,'python','-B','-m','rockingest_engine.main',timeout=20)
        ready_code="""import urllib.request;from pathlib import Path
u=urllib.request.Request('http://127.0.0.1:4105/health',headers={'x-engine-token':Path('/run/qa/intake-token').read_text().strip()})
with urllib.request.urlopen(u,timeout=4) as r:
 import json; x=json.load(r); assert x['scheduler']=='deterministic' and x['ok'] is True
"""
        for _ in range(30):
            p=subprocess.run(['docker','exec',engine,'python','-B','-c',ready_code],capture_output=True,timeout=8)
            if p.returncode==0:break
            time.sleep(2)
        else: raise physical.PhysicalError('cold_ordinary_worker_service_not_ready')
        physical.database_zero(pg,bind)
        observer_net_name=stage.name+'-observer-net'
        observer_net=run('docker','network','create','--internal','--label','de.topomare.task='+stage.name,
                         observer_net_name,timeout=20).decode().strip()
        physical.write_once(artifacts/('cold-observer-network-'+ident+'.json'),{'id':observer_net})
        run('docker','network','connect','--alias','producer-read',observer_net,engine,timeout=15)
        state=artifacts/('physical-observer-'+ident)
        state.mkdir(mode=0o700);os.chown(state,62005,62005)
        control=artifacts/('physical-observer-control-'+ident);control.mkdir(mode=0o755)
        for name in ('activity.lock','operator.lock'):
            f=control/name;f.touch(mode=0o444)
        trusted_lib=Path(__file__).resolve().parent/'src'
        need((trusted_lib/'rockingest_guide_observer/__main__.py').is_file(),'cold_independent_observer_runtime_missing')
        token=cold.private_credentials(stage)['observer-token'];image=roster['roles']['engine']['image']
        cmd=['docker','run','--rm','-d','--pull','never','--network',observer_net,'--name',stage.name+'-observer',
             '--label','de.topomare.task='+stage.name,'--cgroup-parent','topomare-work-heavy.slice',
             '--cpu-shares','40','--cpus','.18','--memory','320m','--memory-swap','320m','--pids-limit','48',
             '--user','62005:62005','--read-only','--cap-drop','ALL','--security-opt','no-new-privileges',
             '--tmpfs','/tmp:rw,nosuid,nodev,size=32m','--log-driver','local','--log-opt','max-size=1m','--log-opt','max-file=2']
        cmd+=cold.mount(trusted_lib,'/observer/lib')+cold.mount(token,'/observer/token')+cold.mount(state,'/observer/state',False)+cold.mount(control,'/observer/control')
        cmd+=['-e','PYTHONPATH=/observer/lib','--entrypoint','python',image,'-B','-m','rockingest_guide_observer',
              '--state','/observer/state/holds.sqlite','--control','/observer/control','--origin','http://producer-read:4105',
              '--token-file','/observer/token','--batch','16','--poll-seconds','30','--timeout-seconds','45']
        observer_id=run(*cmd,timeout=30).decode().strip()
        physical.write_once(artifacts/('cold-observer-process-'+ident+'.json'),{'id':observer_id})
        # These are distinct ordinary runtime processes; observer can
        # observe every hold but cannot propose a provider call.
        set_private_pause(pg,False,active['editionId'])
        deadline=time.monotonic()+args.timeout_seconds;reason=None;sample=None
        try:
            while time.monotonic()<deadline:
                try:physical.guard(stage,roster)
                except physical.PhysicalError as exc:reason=str(exc);break
                sample=work_status(pg,active['editionId']);runs=sample['runs']
                if runs and not any(runs.get(k,0) for k in ('ready','running','waiting')):break
                time.sleep(15)
            else:reason='cold_ordinary_worker_deadline'
        finally:
            # Pause future technical work even if polling fails. Never
            # terminate an active owner transaction merely to finish.
            set_private_pause(pg,True,active['editionId'])
        frozen_at=int(time.time())
        final=work_status(pg,active['editionId'])
        if reason or any(final['runs'].get(k,0) for k in ('ready','running','waiting')) or set(final['sections'])!=sections:
            retired_observer(artifacts,ident,observer_net,observer_id,engine)
            physical.write_once(artifacts/('cold-run-held-'+ident+'.json'),
                {'caseId':active['caseId'],'contract':'rockingest.independent-physical-held-run.v1',
                 'reason':reason or 'cold_source_not_settled_or_complete_sections','status':final,
                 'finishedAt':physical.now()})
            raise physical.PhysicalError('cold_run_held_no_readback_claim')
        # Pure observer separately reaches complete current inventory IDs
        # after freeze. It never receives owner/engine DB credentials.
        summary=None
        try:
            for _ in range(18):
                try:physical.guard(stage,roster)
                except physical.PhysicalError:break
                try:summary=observer_summary(state/'holds.sqlite',active,final['sections'],frozen_at)
                except (OSError,sqlite3.Error,physical.PhysicalError):summary=None
                if summary and summary['complete']:break
                time.sleep(15)
        finally:
            retired_observer(artifacts,ident,observer_net,observer_id,engine)
        need(summary and summary['complete'],'cold_pure_observer_full_current_scan_not_verified')
        observation=replay.put(artifacts,'physical-observer-summary-'+ident,summary)
        creds=cold.private_credentials(stage);tools=Path(__file__).resolve().parent
        c=cold.controller_base(stage,roster,image,'readback')
        c+=cold.mount(tools,'/checker')+cold.mount(artifacts,'/artifacts',False)
        for k in ('engine-db','engine-token','owner-token','ca'):
            c+=cold.mount(creds[k],'/credentials/'+k)
        c+=['-e','ENGINE_DATABASE_URL_FILE=/credentials/engine-db','-e','PYTHONPATH=/app/engine:/app/adapters',
            '--entrypoint','python',image,'-B','/checker/engineering_replay_read.py','--root','/artifacts',
            '--case','/artifacts/physical-active.json','--engine-token','/credentials/engine-token',
            '--owner-token','/credentials/owner-token','--ca','/credentials/ca','--actor',args.actor,'--sections',*sorted(sections)]
        p=subprocess.run(c,capture_output=True,timeout=1800)
        need(p.returncode==0,'cold_authenticated_ordinary_readback_refused')
        readback=json.loads(p.stdout)
        original=replay.load_checked(artifacts,case['admission'])
        runtime_bind={k:active[k] for k in ('runId','sourceId','editionId','originalSha256','commit','tree')}
        intake={'contract':'rockingest.independent-intake-http.v1','bind':runtime_bind,'method':'ordinary_upload',
                'originalAdmission':case['admission'],'originalAdmissionHttpSha256':case['admission']['sha256'],
                'status':original['status'],'bodySha256':original['bodySha256']}
        result={'caseId':case['caseId'],'runnerId':plan['runnerId'],'startedAt':started,'finishedAt':physical.now(),
                'fork':fork_spec,'intake':replay.put(artifacts,'physical-case-intake-'+ident,intake),
                **{k:readback[k] for k in ('ledger','owner','receipts','readback')},
                'pureObserver':observation,'independentChecksRequired':True}
        physical.write_once(artifacts/('cold-run-unscored-'+ident+'.json'),result)
        print(physical.canonical(result).decode())


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for arg in ('root','plan','trust','roster'):p.add_argument('--'+arg,type=Path,required=True)
    for arg in ('active-sha','fork-sha','plan-sha','trust-sha','roster-sha','actor'):p.add_argument('--'+arg,required=True)
    p.add_argument('--timeout-seconds',type=int,default=3600)
    args=p.parse_args()
    try:
        need(os.geteuid()==0,'cold_root_operator_required')
        with physical.host_lane():run_fork(args)
        return 0
    except physical.PhysicalError as exc:
        print(physical.canonical({'error':str(exc)}).decode(),file=sys.stderr)
    except Exception:
        print(physical.canonical({'error':'cold_ordinary_run_unavailable'}).decode(),file=sys.stderr)
    return 2


if __name__=='__main__':
    raise SystemExit(main())
