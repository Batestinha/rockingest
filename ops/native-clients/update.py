#!/usr/bin/env python3
"""Single-flight daily native-client update. Production control, not a reader actor."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone,timedelta
from hashlib import sha256
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time

import freeze
ROOT=Path('/var/lib/topomare/rockingest/native-clients')
STAGING=Path('/srv/topomare-hot/staging')
SIGNATURE=Path('/etc/topomare/enabled-release-set.json')
STATUS=Path('/run/topomare/workload-summary/rockingest-native-clients.json')
CURRENT=Path('/opt/topomare/rockingest/direct-current')
LOCK=Path('/run/lock/rockingest-native-client-update.lock')
CODE=Path(__file__).resolve().parent
CONFIG=Path('/etc/topomare/rockingest/native-clients.json')
BOARD=Path('/home/sidecar/agent-guidelines/agent-board.md')
PUBLISHER=Path('/etc/topomare/rockingest/secrets/native-client-publisher')
PUBLIC_ORIGIN='https://github.com/Batestinha/rockingest.git'
PUSH_ORIGIN='git@github.com:Batestinha/rockingest.git'

def need(ok,code):
    if not ok:raise ValueError(code)

def read(path,*,cap=4*1024*1024,owner=True):
    st=path.stat()
    need(path.resolve()==path.absolute() and stat.S_ISREG(st.st_mode) and st.st_mode&0o022==0 and (not owner or st.st_uid==0) and
         0<st.st_size<=cap,'native_client_update_untrusted_input')
    raw=path.read_bytes()
    return json.loads(raw),sha256(raw).hexdigest()

def dump(path,value,mode=0o600,immutable=False):
    body=json.dumps(value,sort_keys=True,indent=2,allow_nan=False).encode()+b'\n'
    if path.exists() and path.read_bytes()==body:return sha256(body).hexdigest()
    need(not immutable or not path.exists(),'native_client_update_existing_receipt_changed')
    tmp=path.with_name('.'+path.name+'.'+str(os.getpid()))
    fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL,mode)
    try:
        with os.fdopen(fd,'wb') as stream:os.fchmod(stream.fileno(),mode);stream.write(body);stream.flush();os.fsync(stream.fileno())
        os.replace(tmp,path)
        fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(fd)
        finally:os.close(fd)
    finally:
        if tmp.exists():tmp.unlink()
    return sha256(body).hexdigest()

def now():return datetime.now(timezone.utc).isoformat()

class Deferred(ValueError):
    def __init__(self,receipt):
        super().__init__('native_client_update_pressure_deferred');self.receipt=receipt

class PendingBuild(ValueError):
    def __init__(self):super().__init__('native_client_guarded_build_unconfirmed')


def command(args,timeout=60,*,cwd=None):
    result=subprocess.run([str(a) for a in args],capture_output=True,timeout=timeout,cwd=cwd)
    if result.returncode==75 and len(result.stdout)<=4096:
        try:value=json.loads(result.stdout)
        except (ValueError,UnicodeError):value=None
        if isinstance(value,dict) and value.get('contract')=='rockingest.native-client-release-deferred.v1' and           value.get('activated') is False and value.get('nextTrigger')=='fresh_nonstarving_pressure_witness':
            raise Deferred(value)
    if result.returncode and result.stderr.strip()==b'native release refused: guarded_build_cancel_is_pending_leave_lease':
        raise PendingBuild()
    need(result.returncode==0 and len(result.stdout)<=4*1024*1024,'native_client_update_step_failed')
    return result.stdout

def run(script,*args,timeout=60):
    return json.loads(command([sys.executable,CODE/script,*args],timeout))

def git(path,*args):return command(['git','-C',path,*args]).decode().strip()

def checkout(path,main=False):
    need(path.is_absolute() and path.resolve()==path and path.stat().st_uid==0 and
         path.stat().st_mode&0o022==0,'native_client_update_untrusted_checkout')
    commit=git(path,'rev-parse','HEAD');tree=git(path,'rev-parse','HEAD^{tree}')
    need(freeze.OID.fullmatch(commit) and freeze.OID.fullmatch(tree) and not git(path,'status','--porcelain=v1','--untracked-files=normal'),
         'native_client_update_dirty_checkout')
    if main:need(git(path,'rev-parse','refs/remotes/origin/main')==commit,'native_client_update_reviewed_main_required')
    return commit,tree

def publish(state,reason,*,decision=None,window=None,attempt=None):
    signals=[]
    if decision is None and (ROOT/'status.json').exists():
        try:
            former,_=read(ROOT/'status.json');signals=former['signals']
        except (OSError,ValueError,KeyError):pass
    if decision:
        for row in decision.get('nextState',{}).get('alerts',{}).values():
            if not isinstance(row,dict) or row.get('state') not in ('open','held'):continue
            provider=row.get('provider');role=row.get('role')
            if provider in ('openai','anthropic','google','xai') and role in ('host','engine','auto_patch','source'):
                signals.append({'provider':provider,'role':role,'code':str(row.get('kind','unavailable'))[:80]})
    catalog_status=None
    if (ROOT/'catalog-status.json').is_file():
        try:catalog_status,_=read(ROOT/'catalog-status.json')
        except (OSError,ValueError):pass
    value={'contract':'rockingest.native-client-update-status.v1','checkedAt':now(),'state':state,'reason':reason,
           'signals':signals,'windowId':window,'attemptId':attempt,'catalogStatus':catalog_status}
    dump(ROOT/'status.json',value)
    dump(STATUS,value,0o644)

@contextmanager
def board(attempt):
    # The actual shared board lives on Fedora. The relay retains both
    # durable host request and real acknowledged flock edit; no local text
    # surrogate is an acquisition.
    end=(datetime.now(timezone.utc)+timedelta(hours=47)).isoformat()
    acquired=run('board-relay.py','acquire','--attempt',attempt,'--expected-end',end,timeout=660)
    need(acquired['contract']=='rockingest.native-client-board-lease.v1' and acquired['attemptId']==attempt and
         acquired['state']=='acquired' and freeze.SHA.fullmatch(acquired['boardLineSha256']),
         'native_client_board_lease_unavailable')
    outcome='blocked';leave_lease=False
    try:
        yield
        outcome='completed'
    except PendingBuild:
        # Exact stock adapter receipt says a child may still own guarded
        # build capacity. Never claim the board slot released.
        leave_lease=True
        raise
    finally:
        if not leave_lease:
            result=run('board-relay.py','release','--attempt',attempt,'--outcome',outcome,timeout=660)
            need(result['contract']=='rockingest.native-client-board-lease.v1' and result['attemptId']==attempt and
                 result['state']=='released','native_client_board_release_unconfirmed')

def board_heartbeat(attempt):
    result=run('board-relay.py','heartbeat','--attempt',attempt,timeout=660)
    need(result['attemptId']==attempt and result['state']=='acquired','native_client_board_lease_unavailable')

def control_clear(control):
    need(control.is_dir() and control.resolve()==control and not any(
        (control/name).exists() or (control/name).is_symlink() for name in ('pause','freeze-promotions')),
        'native_client_update_control_frozen')

def active_identity(path):
    receipt,_=read(path/'.direct-source.json')
    commit,tree=receipt['commit'],receipt['tree']
    need(freeze.OID.fullmatch(commit) and freeze.OID.fullmatch(tree) and path.name==commit,
         'native_client_update_active_source_invalid')
    return commit,tree

def current_checkout(source,expected):
    # Only the configured dedicated release checkout may be fast-forwarded.
    c,t=checkout(source)
    need(git(source,'branch','--show-current')=='main' and
         git(source,'remote','get-url','origin')==PUBLIC_ORIGIN,
         'native_client_update_untrusted_checkout')
    git(source,'fetch','--no-tags','origin','+refs/heads/main:refs/remotes/origin/main')
    need(git(source,'rev-parse','refs/remotes/origin/main')==expected,'native_client_update_main_ahead_of_release')
    if c!=expected:
        git(source,'merge','--ff-only',expected)
    return checkout(source,main=True)

def apply_settings(commit,approval_sha,routes,benchmark):
    route,_=read(routes);score,_=read(benchmark)
    if score.get('assignmentDecision')=='candidate_eligible':
        commission=benchmark.parent/'six-case/commission/new-route-commissioning.json'
        value,raw=read(commission)
        need(raw==score['candidateCommissioningSha256'] and value==score['candidateCommissioning'],
             'native_client_update_stronger_commissioning_changed')
    payload={'contract':'rockingest.native-client-settings-apply.v1','releaseCommit':commit,
             'approvalSha256':approval_sha,'routeEvidence':route,'benchmarkEvidence':score}
    with freeze.host_lock():
        need(freeze.status()['state']=='clear','native_client_update_settings_frozen')
        result=subprocess.run(['docker','exec','-i','rockingest-engine-1','python3','-m',
             'rockingest_engine.native_client_assignment'],input=freeze.canonical(payload),capture_output=True,timeout=60)
    need(result.returncode==0 and 0<len(result.stdout)<=65536,'native_client_update_settings_unconfirmed')
    value=json.loads(result.stdout)
    need(value['contract']=='rockingest.native-client-settings-applied.v1' and value['approvalSha256']==approval_sha and
         value['automaticAdmissionsChanged'] is False,'native_client_update_settings_unbound')
    return value

def refresh_current_catalogs(commit,path):
    rows,raw=read(path)
    payload={'contract':'rockingest.native-client-catalog-refresh.v1','releaseCommit':commit,
             'observationSha256':raw,'catalogs':rows}
    with freeze.host_lock():
        need(freeze.status()['state']=='clear','native_client_update_settings_frozen')
        result=subprocess.run(['docker','exec','-i','rockingest-engine-1','python3','-m',
             'rockingest_engine.native_client_assignment'],input=freeze.canonical(payload),capture_output=True,timeout=60)
    need(result.returncode==0 and 0<len(result.stdout)<=65536,'native_client_update_catalog_refresh_unconfirmed')
    value=json.loads(result.stdout)
    need(value['contract']=='rockingest.native-client-catalog-refreshed.v1' and value['observationSha256']==raw and
         value['automaticAdmissionsChanged'] is False and value['changedTasks']==[],'native_client_update_catalog_refresh_unbound')
    return value

def model_only(config,active,commit,tree,pins,decision,path):
    """Daily actual metadata discovery even when the client bytes are current."""
    control=Path(config['controlDir']);control_clear(control)
    discovery=run('benchmark-qualify.py','--discover',path/'catalogs.json','--manifest',config['benchmarkManifest'],timeout=360)
    dump(path/'model-discovery.json',discovery,immutable=True)
    if discovery['decision']!='benchmark':
        stage(path,'catalog-refresh',lambda:refresh_current_catalogs(commit,path/'catalogs.json'))
        if discovery['decision']=='runner_unavailable':
            publish('blocked','clients_current_stronger_model_runner_unavailable',decision=decision)
        else:publish('no_change','native_clients_and_assigned_models_current',decision=decision)
        return
    # Durable identity excludes mutable inspection timestamp/revision but
    # includes exact current runtime, benchmark corpus and actual old/new
    # choices. A rejected comparison isn't blindly repeated every morning.
    _,runner_sha=read(Path(config['benchmarkManifest']))
    roster,_=read(path/'catalogs.json')
    identity=freeze.digest({'releaseCommit':commit,'images':decision['liveRuntime'],
                            'assignedRoutes':roster['assignedRoutes'],'enabledAccounts':roster['enabledAccounts'],
                            'old':discovery['old'],'new':discovery['new'],'runnerSha256':runner_sha})
    attempt=STAGING/('rockingest-native-model-'+identity)
    if (attempt/'terminal.json').is_file():
        old,_=read(attempt/'terminal.json')
        stage(path,'catalog-refresh',lambda:refresh_current_catalogs(commit,path/'catalogs.json'))
        publish('blocked' if old['assignmentDecision']=='preserve_current' else 'no_change',
                'prior_exact_model_comparison_retained',decision=decision,attempt=identity);return
    custody=ROOT/'active-attempt.json'
    need(not custody.exists(),'native_client_update_unconfirmed_predecessor')
    attempt.mkdir(mode=0o700)
    dump(custody,{'attemptId':identity,'root':str(attempt),'openedAt':now()},immutable=True)
    selected=attempt/'discovery.json';dump(selected,discovery,immutable=True)
    with board(identity):
        freeze.freeze(live_manifest(decision,pins,commit,tree,identity))
        publish('qualifying','current_client_stronger_model_comparison',decision=decision,window=identity,attempt=identity)
        plan_sha=dump(attempt/'model-plan.json',{'contract':'rockingest.native-client-model-study.v1',
            'commit':commit,'tree':tree,'discoverySha256':sha256(selected.read_bytes()).hexdigest(),
            'signedReleaseSha256':sha256(SIGNATURE.read_bytes()).hexdigest()},immutable=True)
        obs,_=read(path/'observations.json')
        role_values={k:{'imageId':obs['images'][v]['imageId'],'reference':obs['images'][v]['reference']}
                     for k,v in [('engine','engine'),('automation','auto_patch')]}
        # This is an actual current-role witness, NOT a package build or
        # qualification receipt. No image promotion adapter consumes it.
        pack=attempt/'current-role-witness.json'
        pack_sha=dump(pack,{'contract':'rockingest.native-client-current-image-study.v1',
             'planSha256':plan_sha,'roles':role_values,'observationsSha256':sha256((path/'observations.json').read_bytes()).hexdigest()},immutable=True)
        board_heartbeat(identity)
        stage(attempt,'routes',lambda:run('route-qualify.py','host','--root',attempt,'--plan-sha',plan_sha,
            '--qualification',pack,'--qualification-sha',pack_sha,timeout=30000))
        routes=attempt/'route-qualification.json';_,route_sha=read(routes)
        board_heartbeat(identity)
        stage(attempt,'benchmark',lambda:run('benchmark-qualify.py','--root',attempt,'--plan-sha',plan_sha,
            '--qualification-sha',pack_sha,'--route-evidence',routes,'--route-sha',route_sha,
            '--manifest',config['benchmarkManifest'],'--expected-selection',selected,timeout=22*3600))
        benchmark=attempt/'benchmark-qualification.json';bm,bm_sha=read(benchmark)
        control_clear(control);freeze.close(identity,bm_sha,'qualified' if bm.get('assignmentDecision')=='candidate_eligible' else 'refused')
        board_heartbeat(identity)
        stage(attempt,'settings',lambda:apply_settings(commit,bm_sha,routes,benchmark))
        terminal={'assignmentDecision':bm['assignmentDecision'],'benchmarkSha256':bm_sha}
        dump(attempt/'terminal.json',terminal,immutable=True)
        custody.unlink()
        publish('current' if bm['assignmentDecision']=='candidate_eligible' else 'blocked',
                'stronger_model_assignment_verified' if bm['assignmentDecision']=='candidate_eligible' else 'stronger_model_comparison_not_accepted',
                decision=decision,attempt=identity)


def load_config(path):
    value,_=read(path)
    need(set(value)=={'contract','sourceCheckout','controlDir','benchmarkManifest'} and
         value['contract']=='rockingest.native-client-updater.v1','native_client_update_config_invalid')
    for key in ('sourceCheckout','controlDir','benchmarkManifest'):
        need(isinstance(value[key],str) and Path(value[key]).is_absolute(),'native_client_update_config_invalid')
    return value

def live_manifest(decision,pins,prior_commit,prior_tree,window):
    runtime=decision['liveRuntime']
    images={}
    for role in ('engine','auto_patch'):
        row=runtime[role]
        need(freeze.IMAGE.fullmatch(row['imageId']),'native_client_update_live_image_unknown')
        images['automation' if role=='auto_patch' else role]=row['imageId']
    clients={}
    for row in pins['providers']:
        clients[row['command']]={'version':row['version'],'artifactSha256':freeze.digest(
            {'integrity':row['integrity'],'linuxX64':row['linuxX64']})}
    return freeze.validate_manifest({'contract':'rockingest.native-client-freeze.v1','windowId':window,
         'releaseCommit':prior_commit,'releaseTree':prior_tree,'pinsSha256':decision['pinSha256'],
         'roleImages':images,'clients':clients,'durationSeconds':172800,'purpose':'daily_native_client_qualification'})

def stage(attempt,key,fn):
    intent=attempt/(key+'.intent.json');result=attempt/(key+'.result.json')
    if result.exists():
        value,_=read(result)
        need(intent.exists(),'native_client_update_stage_unbound')
        return value
    # All external actions, particularly native calls and release activation,
    # are single-attempt. An unmatched marker requires actual reconciliation,
    # not an automatic second charge or second rollout.
    need(not intent.exists(),'native_client_update_unconfirmed_stage_'+key)
    dump(intent,{'stage':key,'startedAt':now()},immutable=True)
    value=fn()
    dump(result,value,immutable=True)
    return value

def update(config):
    active=CURRENT.resolve(strict=True)
    prior_commit,prior_tree=active_identity(active)
    source=Path(config['sourceCheckout'])
    control=Path(config['controlDir'])
    root=ROOT/'observations';root.mkdir(mode=0o700,exist_ok=True)
    path=root/f'{int(time.time())}-{os.getpid()}';path.mkdir(mode=0o700)
    # Official latest and live probes are fixed trusted scripts, not supplied
    # arbitrary executable arguments or manually added metadata.
    observe=run('observe.py','--root',path,'--current',active,timeout=1500)
    need(observe.get('contract')=='rockingest.native-client-observation-receipt.v1','native_client_update_observation_invalid')
    registered,_=read(path/'registered-catalogs.json')
    dump(ROOT/'catalog-status.json',{'registeredAccounts':len(registered['accounts']),
        'disabledAccounts':sum(not a['enabled'] for a in registered['accounts']),
        'engineObserved':len(registered['catalogs']['engine']),
        'engineAliasesOnly':sum(r.get('source')=='subscription_client_aliases' for r in registered['catalogs']['engine']),
        'engineUnavailable':len(registered['unavailable']['engine']),
        'observedAt':now()})
    pins_path=active/'ops/native-clients/pins.json'
    pins,pins_sha=read(pins_path)
    opts=['plan','--pins',pins_path,'--observations',path/'observations.json',
          '--official-latest',path/'official-latest.json','--official-linux',path/'official-linux.json',
          '--control-dir',control,'--now',now()]
    previous=ROOT/'drift-state.json'
    if previous.exists():opts+=['--previous-state',previous]
    decision=run('native_client_drift.py',*opts)
    need(decision['pinSha256']==pins_sha,'native_client_update_pins_changed')
    dump(path/'decision.json',decision,immutable=True)
    dump(previous,decision['nextState'])
    fence=freeze.status()
    if fence['state']=='frozen':
        publish('frozen','database_freeze_active',decision=decision,window=fence['fence']['manifest']['windowId']);return
    if decision['decision']=='no_change':
        need(not (ROOT/'active-attempt.json').exists(),'native_client_update_unconfirmed_predecessor')
        model_only(config,active,prior_commit,prior_tree,pins,decision,path);return
    if decision['decision']!='candidate_required':
        publish(decision['decision'],';'.join(decision['reasons'])[:240] or 'native_clients_current',decision=decision);return
    # Only the exact currently deployed, normally reviewed main can be
    # advanced. A concurrent unrelated application change requires its own
    # ordinary release, not an implicit extra part of a client update.
    commit,tree=current_checkout(source,prior_commit)
    need(commit==prior_commit and tree==prior_tree,'native_client_update_main_ahead_of_release')
    signed_bytes=SIGNATURE.read_bytes();signed_sha=sha256(signed_bytes).hexdigest()
    if decision['candidatePinsSha256']==decision['pinSha256']:
        publish('blocked','runtime_pin_repair_requires_normal_release',decision=decision);return
    candidate_sha=decision['candidatePinsSha256']
    latest_sha=decision['candidatePins']['officialLatestReceiptSha256']
    identity=freeze.digest({'prior':prior_commit,'priorImages':decision['liveRuntime'],'pinsSha':candidate_sha,'signedRelease':signed_sha})
    attempt=STAGING/('rockingest-native-release-'+identity)
    prior_attempt=ROOT/'active-attempt.json'
    if prior_attempt.exists():
        pending,_=read(prior_attempt)
        need(pending['attemptId']==identity,'native_client_update_unconfirmed_predecessor')
    attempt.mkdir(mode=0o700,exist_ok=True)
    # Save exact unaltered decision and native drift evidence for this attempt.
    dump(attempt/'drift-decision.json',decision,immutable=True)
    candidate=attempt/'source'
    def prepare():
        # A new uniquely named local worktree; no operation on the shared
        # checkout, no force checkout, and only the one eligible pin file.
        command(['git','clone','--shared','--no-tags','--single-branch','--branch','main',source,candidate],timeout=180)
        origin=git(source,'remote','get-url','origin')
        need(origin in (PUBLIC_ORIGIN,PUSH_ORIGIN),
             'native_client_update_origin_invalid')
        git(candidate,'remote','set-url','origin',PUBLIC_ORIGIN)
        need(git(candidate,'rev-parse','HEAD')==prior_commit,'native_client_update_main_advanced')
        target=candidate/'ops/native-clients/pins.json'
        need(dump(target,decision['candidatePins'])==candidate_sha,'native_client_update_candidate_pin_changed')
        if not git(candidate,'status','--porcelain=v1'):
            c,t=checkout(candidate)
            return {'commit':c,'tree':t,'pinsSha256':candidate_sha}
        git(candidate,'add','--','ops/native-clients/pins.json')
        git(candidate,'-c','user.name=Rockingest Native Client Release','-c','user.email=rockingest-release@localhost',
            'commit','-m','chore: refresh pinned official native provider clients')
        c,t=checkout(candidate)
        need(git(candidate,'rev-parse','HEAD^')==prior_commit and
            git(candidate,'diff','--name-status',prior_commit,c)=='M\tops/native-clients/pins.json',
            'native_client_update_non_pin_change')
        return {'commit':c,'tree':t,'pinsSha256':candidate_sha}
    prepared=stage(attempt,'source',prepare)
    commit,tree=checkout(candidate)
    need(prepared=={'commit':commit,'tree':tree,'pinsSha256':candidate_sha},'native_client_update_candidate_changed')
    # Any previous unresolved attempt is a durable fence even after its
    # 48-hour database window expires. A lost native dispatch is not reset by
    # midnight or a changed upstream package version.
    custody=ROOT/'active-attempt.json'
    if custody.exists():
        previous,_=read(custody)
        need(previous['attemptId']==identity,'native_client_update_unconfirmed_predecessor')
    else:dump(custody,{'attemptId':identity,'root':str(attempt),'openedAt':now()},immutable=True)
    manifest=live_manifest(decision,pins,prior_commit,prior_tree,identity)
    freeze.freeze(manifest)
    publish('qualifying','candidate_admitted',decision=decision,window=identity,attempt=identity)
    release_decision={'contract':'rockingest.native-client-release-decision.v1','source':str(candidate),'priorSource':str(source),
                      'root':str(attempt),'releaseCommit':commit,'releaseTree':tree,
                      'currentSignedReleaseSha256':signed_sha,'pinsSha256':candidate_sha,
                      'officialLatestSha256':latest_sha}
    request=attempt/'release-decision.json'
    request_sha=dump(request,release_decision,immutable=True)
    with board(identity):
        def adapter(action,document,document_sha,*rest,timeout=90):
            # Only an explicit stock typed pressure-deferred preflight
            # (no activation) may be retried; preserve each witness and
            # never restart a potentially still-running/canceled build.
            deadline=time.monotonic()+1800
            while True:
                board_heartbeat(identity)
                try:return run('release.py',action,'--plan',document,'--sha256',document_sha,*rest,timeout=timeout)
                except Deferred as error:
                    directory=attempt/'deferrals';directory.mkdir(mode=0o700,exist_ok=True)
                    dump(directory/f'{action}-{time.time_ns()}.json',error.receipt,immutable=True)
                    publish('blocked','waiting_fresh_nonstarving_pressure_witness',decision=decision,window=identity,attempt=identity)
                    if time.monotonic()+120>deadline:raise
                    time.sleep(120)
        stage(attempt,'plan',lambda:adapter('plan',request,request_sha))
        plan=attempt/'plan.json';_,plan_sha=read(plan)
        for role in ('engine','automation'):
            stage(attempt,'build-'+role,lambda role=role:adapter('build',plan,plan_sha,'--role',role,timeout=14400))
        stage(attempt,'packaging',lambda:adapter('qualify',plan,plan_sha,timeout=900))
        packaging=attempt/'qualification.json';_,pack_sha=read(packaging)
        board_heartbeat(identity)
        stage(attempt,'routes',lambda:run('route-qualify.py','host','--root',attempt,'--plan-sha',plan_sha,
                                         '--qualification',packaging,'--qualification-sha',pack_sha,timeout=30000))
        routes=attempt/'route-qualification.json';_,route_sha=read(routes)
        board_heartbeat(identity)
        stage(attempt,'benchmark',lambda:run('benchmark-qualify.py','--root',attempt,'--plan-sha',plan_sha,
                  '--qualification-sha',pack_sha,'--route-evidence',routes,'--route-sha',route_sha,
                  '--manifest',config['benchmarkManifest'],timeout=42*3600))
        benchmark=attempt/'benchmark-qualification.json';bm,bm_sha=read(benchmark)
        need(bm['passed'] is True,'native_client_benchmark_refused')
        approval=attempt/'approval.json';approval_sha=dump(approval,{
            'contract':'rockingest.native-client-release-approval.v1','planSha256':plan_sha,'qualificationSha256':pack_sha,
            'accepted':True,'routeEvidence':{'path':str(routes),'sha256':route_sha},
            'benchmarkEvidence':{'path':str(benchmark),'sha256':bm_sha}},immutable=True)
        # Only after actual capability qualification. Compare-and-swap the
        # normal authenticated origin main, and ensure this is a fast-forward
        # exact one-file change. The force-with-lease syntax provides the CAS;
        # the independently checked parent identity forbids a forced rewrite.
        def publish_source():
            if commit==prior_commit:return {'priorCommit':prior_commit,'commit':commit}
            need(git(candidate,'rev-parse','HEAD^')==prior_commit and
                 git(candidate,'diff','--name-status',prior_commit,commit)=='M\tops/native-clients/pins.json',
                 'native_client_update_non_pin_change')
            remote=git(candidate,'ls-remote','--exit-code','origin','refs/heads/main')
            need(remote==prior_commit+'\trefs/heads/main','native_client_update_main_advanced')
            for name in ('id_ed25519','known_hosts'):
                credential=PUBLISHER/name;st=credential.lstat()
                need(stat.S_ISREG(st.st_mode) and st.st_uid==0 and st.st_mode&0o022==0 and
                     credential.resolve()==credential and (name!='id_ed25519' or st.st_mode&0o077==0),
                     'native_client_publisher_identity_unavailable')
            ssh='ssh -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile='+str(PUBLISHER/'known_hosts')+' -i '+str(PUBLISHER/'id_ed25519')
            git(candidate,'-c','core.sshCommand='+ssh,'push','--force-with-lease=refs/heads/main:'+prior_commit,
                PUSH_ORIGIN,commit+':refs/heads/main')
            git(candidate,'fetch','--no-tags','origin','+refs/heads/main:refs/remotes/origin/main')
            need(git(candidate,'rev-parse','refs/remotes/origin/main')==commit,'native_client_update_main_publication_unconfirmed')
            return {'priorCommit':prior_commit,'commit':commit}
        control_clear(control)
        board_heartbeat(identity)
        stage(attempt,'publish-source',publish_source)
        freeze.close(identity,approval_sha,'qualified')
        publish('activating','independent_candidate_qualification_passed',decision=decision,attempt=identity)
        tail=['--qualification',packaging,'--qualification-sha',pack_sha,'--approval',approval,'--approval-sha',approval_sha]
        stage(attempt,'promotion',lambda:adapter('promote',plan,plan_sha,*tail,timeout=1800))
        try:stage(attempt,'verify',lambda:adapter('verify',plan,plan_sha,*tail,timeout=300))
        except Exception:
            # Promotion has a settled ordinary result; the stock rollback
            # verifies exact prior role descriptors and retirement state.
            # An unmatched promotion intent is never interpreted this way.
            stage(attempt,'rollback',lambda:adapter('rollback',plan,plan_sha,*tail,timeout=1800))
            dump(attempt/'terminal.json',{'state':'rolled_back','approvalSha256':approval_sha},immutable=True)
            custody.unlink()
            raise ValueError('native_client_update_verification_failed_rolled_back') from None
        control_clear(control)
        stage(attempt,'settings',lambda:apply_settings(commit,approval_sha,routes,benchmark))
        if bm.get('benchmarkStatus') not in ('qualified','no_stronger_candidate'):
            publish('blocked','client_release_verified_stronger_assignment_pending',decision=decision,attempt=identity)
        else:publish('current','candidate_release_verified',decision=decision,attempt=identity)
        custody.unlink()

def settle_safe_failure(code):
    custody=ROOT/'active-attempt.json'
    if not custody.is_file() or code=='native_client_guarded_build_unconfirmed':return
    current,_=read(custody);attempt=Path(current['root']);identity=current['attemptId']
    need(attempt.parent==STAGING and attempt.name in ('rockingest-native-release-'+identity,'rockingest-native-model-'+identity),
         'native_client_update_custody_invalid')
    # Don't create a new budget if native dispatch, source publication,
    # promotion or settings mutation may already have occurred.
    uncertain=any((attempt/(key+'.intent.json')).exists() and not (attempt/(key+'.result.json')).exists()
                  for key in ('routes','benchmark','publish-source','promotion','settings'))
    if uncertain:return
    # A known pre-native refusal or fully settled benchmark can close its
    # own window; preserve the exact reason/history. No rollback of a
    # possibly accepted owner/credential/model operation is inferred.
    fence=freeze.status()
    if fence['fence'] and fence['fence']['manifest']['windowId']==identity:
        refusal={'contract':'rockingest.native-client-safe-refusal.v1','attemptId':identity,'code':code,
                 'at':now(),'unconfirmedNativeDispatch':False}
        refusal_sha=dump(attempt/'safe-refusal.json',refusal,immutable=True)
        if not fence['fence']['closure']:freeze.close(identity,refusal_sha,'refused')
    if not (attempt/'promotion.result.json').exists():
        custody.unlink()


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--config',type=Path,default=CONFIG);args=p.parse_args()
    need(os.geteuid()==0,'native_client_update_root_required')
    ROOT.mkdir(mode=0o700,parents=True,exist_ok=True)
    with LOCK.open('ab') as stream:
        try:fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return
        try:update(load_config(args.config))
        except Exception as error:
            # Never expose subprocess output, source evidence, account IDs or
            # credential paths. A nonterminal intent remains durably blocked.
            code=str(error) if isinstance(error,ValueError) and re.fullmatch(r'native_client_[a-z0-9_-]{1,100}',str(error)) else 'native_client_update_unconfirmed_failure'
            try:settle_safe_failure(code)
            except Exception:pass
            publish('blocked',code)
            print(json.dumps({'state':'blocked','reason':code}),file=sys.stderr)
            raise SystemExit(1)
if __name__=='__main__':main()
