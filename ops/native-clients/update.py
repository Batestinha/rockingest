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
import work_lane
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


_HEAVY_FD=None

def command(args,timeout=60,*,cwd=None):
    argv=[str(a) for a in args]
    kwargs={}
    if _HEAVY_FD is not None and len(argv)>2 and Path(argv[1]).name=='release.py' and argv[2]=='build':
        kwargs={'pass_fds':(_HEAVY_FD,), 'env':{**os.environ,'ROCKINGEST_HEAVY_WORK_FD':str(_HEAVY_FD)}}
    result=subprocess.run(argv,capture_output=True,timeout=timeout,cwd=cwd,**kwargs)
    if result.returncode==75 and len(result.stdout)<=4096:
        try:value=json.loads(result.stdout)
        except (ValueError,UnicodeError):value=None
        if (isinstance(value,dict) and value.get('contract')=='rockingest.native-client-board-lease.v1' and
                len(argv)>3 and Path(argv[1]).name=='board-relay.py' and argv[2]=='acquire' and
                value.get('state')=='blocked' and value.get('operation')=='acquire' and
                '--attempt' in argv and value.get('attemptId')==argv[argv.index('--attempt')+1] and
                value.get('boardLineSha256') is None and value.get('reason') in ('shared_board_conflict','board_lock_busy')):
            raise work_lane.LaneDeferred('shared_board_busy')
        if isinstance(value,dict) and value.get('contract')==work_lane.CONTRACT and value.get('started') is False:
            raise work_lane.LaneDeferred(receipt=value)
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
            if provider in ('openai','anthropic','google','xai') and role in ('host','engine','auto_patch','source','pipeline'):
                signal={'provider':provider,'role':role,'code':str(row.get('kind','unavailable'))[:80]}
                model=row.get('detail',{}).get('model')
                if isinstance(model,str) and re.fullmatch(r'[A-Za-z0-9._:/-]{1,160}',model):signal['model']=model
                signals.append(signal)
    catalog_status=None
    if (ROOT/'catalog-status.json').is_file():
        try:catalog_status,_=read(ROOT/'catalog-status.json')
        except (OSError,ValueError):pass
    if catalog_status:
        for provider,code in catalog_status.get('hostDispositions',{}).items():
            if code!='observed':signals.append({'provider':provider,'role':'pipeline','code':code})
    value={'contract':'rockingest.native-client-update-status.v1','checkedAt':now(),'state':state,'reason':reason,
           'signals':signals,'windowId':window,'attemptId':attempt,'catalogStatus':catalog_status}
    dump(ROOT/'status.json',value)
    dump(STATUS,value,0o644)

@contextmanager
def board(attempt,seconds=5400):
    # The actual shared board lives on Fedora. The relay retains both
    # durable host request and real acknowledged flock edit; no local text
    # surrogate is an acquisition.
    end=(datetime.now(timezone.utc)+timedelta(seconds=min(47*3600,seconds+660))).isoformat()
    acquired=run('board-relay.py','acquire','--attempt',attempt,'--expected-end',end,timeout=660)
    if acquired.get('contract')=='rockingest.native-client-board-lease.v1' and acquired.get('attemptId')==attempt and acquired.get('state')=='blocked' and acquired.get('reason') in ('shared_board_conflict','board_lock_busy') and not acquired.get('boardLineSha256'):
        raise work_lane.LaneDeferred('shared_board_busy')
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

def validate_model_assignment(routes,benchmark):
    route,route_sha=read(routes);score,_=read(benchmark)
    if score.get('assignmentDecision')=='candidate_eligible':
        import release as verifier
        verifier.validate_benchmark_evidence(score,route_sha,route['planSha256'],route['qualificationSha256'],route)
    return route,score

def apply_settings(commit,approval_sha,routes,benchmark):
    route,score=validate_model_assignment(routes,benchmark)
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

def legacy_model_identity(images,roster,old,new,runner_sha):
    return freeze.digest({'images':images,'assignedRoutes':roster['assignedRoutes'],'enabledAccounts':roster['enabledAccounts'],
                          'old':old,'new':new,'runnerSha256':runner_sha})

def model_identity(images,roster,old,new,runner_sha):
    # A change to an unrelated account/task cannot reset an already measured
    # exact pair. The selected route, its account generations, both exact
    # native images and frozen runner remain identity material.
    refs={old['accountRef'],new['new']['accountRef']}
    accounts=sorted((a for a in roster['enabledAccounts'] if a['accountRef'] in refs),key=lambda a:a['accountRef'])
    scope=[r for r in roster['assignedRoutes'] if r['routeKey']==old['routeKey']]
    need(len(accounts)==len(refs) and len(scope)==1,'native_client_model_pair_scope_changed')
    return freeze.digest({'contract':'rockingest.native-client-model-pair-identity.v2','images':images,
                          'accounts':accounts,'incumbentRoute':scope[0],'old':old,'new':new,'runnerSha256':runner_sha})

def remember_model_attempt(attempt,routes,benchmark):
    if not (attempt/'six-case/selection.json').is_file() or benchmark.get('benchmarkStatus') not in ('qualified','regressed','independent_replay_pending'):
        return
    selection,_=read(attempt/'six-case/selection.json')
    images={r:routes['roles'][r]['imageId'] for r in ('engine','automation')}
    key=model_identity(images,routes,selection['old'],selection['new'],benchmark['runnerManifestSha256'])
    directory=ROOT/'model-studies';directory.mkdir(mode=0o700,exist_ok=True)
    value={'attemptId':key,'root':str(attempt),'benchmarkStatus':benchmark['benchmarkStatus'],
           'benchmarkSha256':sha256((attempt/'benchmark-qualification.json').read_bytes()).hexdigest()}
    dump(directory/(key+'.json'),value,immutable=True)

def prior_model_attempt(identity):
    pointer=ROOT/'model-studies'/(identity+'.json')
    if pointer.is_file():
        known,_=read(pointer);root=Path(known['root'])
        need(root.parent==STAGING and root.name.startswith(('rockingest-native-release-','rockingest-native-model-')) and
             known.get('attemptId')==identity and sha256((root/'benchmark-qualification.json').read_bytes()).hexdigest()==known['benchmarkSha256'],
             'native_client_prior_model_attempt_changed')
        status=known['benchmarkStatus']
        need(status in ('qualified','regressed','independent_replay_pending'),'native_client_prior_model_attempt_changed')
        return {'attemptId':identity,'root':str(root),'state':'waiting' if status=='independent_replay_pending' else 'settled','benchmarkStatus':status}
    attempt=STAGING/('rockingest-native-model-'+identity)
    if (attempt/'terminal.json').is_file():
        old,_=read(attempt/'terminal.json')
        return {'attemptId':identity,'root':str(attempt),'state':'waiting' if old.get('benchmarkStatus') in ('candidate_pending','route_refused') else 'settled',
                'benchmarkStatus':old.get('benchmarkStatus','terminal')}
    if attempt.exists():
        # No new attempt is allowed on an orphaned/incomplete native study.
        # Global active custody / stage receipts must settle independently.
        return {'attemptId':identity,'root':str(attempt),'state':'unconfirmed','benchmarkStatus':'native_dispatch_unconfirmed'}
    return None

def walk_model_candidates(discovery,roster,images,runner_sha,*,lookup=prior_model_attempt):
    pairs=discovery.get('candidates',[{'old':discovery['old'],'new':discovery['new']}])
    need(isinstance(pairs,list) and 0<len(pairs)<=4096 and
         all(isinstance(x,dict) and set(x)=={'old','new'} and isinstance(x['old'],dict) and isinstance(x['new'],dict) for x in pairs) and
         len({freeze.digest(x) for x in pairs})==len(pairs) and {'old':discovery['old'],'new':discovery['new']} in pairs,
         'native_client_model_candidate_roster_invalid')
    skipped=[];fresh=[];seen=set()
    for pair in pairs:
        key=model_identity(images,roster,pair['old'],pair['new'],runner_sha)
        need(key not in seen,'native_client_model_candidate_roster_ambiguous');seen.add(key)
        prior=lookup(key)
        # Read exact previous identity as well; an already observed legacy
        # attempt on this still-current roster is not a new reservation.
        if prior is None:
            legacy=legacy_model_identity(images,roster,pair['old'],pair['new'],runner_sha)
            if legacy!=key:prior=lookup(legacy)
        if prior is None:fresh.append((key,pair))
        else:skipped.append(prior)
    # If a native attempt could still be unresolved, do not open another
    # global campaign. Waiting independent checks are settled native work
    # and can be skipped without blocking unrelated eligible pairs.
    unknown=any(x['state']=='unconfirmed' for x in skipped)
    return (fresh[0] if fresh and not unknown else None),{'candidateCount':len(pairs),'freshCount':len(fresh),
        'candidateRosterComplete':'candidates' in discovery,'prior':skipped,'unconfirmed':unknown}

def release_generation(decision,catalogs):
    # Same immutable package generation despite new metadata receipt time.
    # Changed account generation/routing is a genuinely new proposal scope.
    providers=[]
    for p in decision['candidatePins']['providers']:
        providers.append({'command':p['command'],'version':p['version'],'integrity':p['integrity'],
                          'linux':[{'package':x['package'],'version':x['version'],'integrity':x['integrity']} for x in p['linuxX64']]})
    return freeze.digest({'providers':providers,'liveRuntime':decision['liveRuntime'],
                          'assignedRoutes':catalogs['assignedRoutes'],'enabledAccounts':catalogs['enabledAccounts']})


def model_only(config,active,commit,tree,pins,decision,path):
    """Daily actual metadata discovery even when the client bytes are current."""
    control=Path(config['controlDir']);control_clear(control)
    discovery=run('benchmark-qualify.py','--discover',path/'catalogs.json','--manifest',config['benchmarkManifest'],timeout=360)
    dump(path/'model-discovery.json',discovery,immutable=True)
    if discovery['decision']!='benchmark':
        stage(path,'catalog-refresh',lambda:refresh_current_catalogs(commit,path/'catalogs.json'))
        if discovery['decision']=='runner_unavailable':
            publish('blocked','clients_current_stronger_model_runner_unavailable',decision=decision)
        elif discovery['decision']=='candidate_pending':
            publish('blocked','clients_current_observed_model_comparison_pending',decision=decision)
        else:publish('no_change','native_clients_and_assigned_models_current',decision=decision)
        return
    # Durable identity excludes mutable inspection timestamp/revision but
    # includes exact current runtime, benchmark corpus and actual old/new
    # choices. A rejected comparison isn't blindly repeated every morning.
    _,runner_sha=read(Path(config['benchmarkManifest']))
    roster,_=read(path/'catalogs.json')
    images={'engine':decision['liveRuntime']['engine']['imageId'],'automation':decision['liveRuntime']['auto_patch']['imageId']}
    custody=ROOT/'active-attempt.json'
    need(not custody.exists(),'native_client_update_unconfirmed_predecessor')
    chosen,walk=walk_model_candidates(discovery,roster,images,runner_sha)
    dump(path/'model-candidate-walk.json',walk,immutable=True)
    if chosen is None:
        if walk['unconfirmed']:
            publish('blocked','native_client_update_unconfirmed_predecessor',decision=decision);return
        # At most one independent no-native recheck per daily scan; earlier
        # waiting pairs cannot starve another fresh pair.
        waiting=next((x for x in walk['prior'] if x['benchmarkStatus']=='independent_replay_pending'),None)
        reason='other_candidate_comparisons_pending' if any(x['state']=='waiting' for x in walk['prior']) else 'prior_exact_model_comparisons_retained'
        if not walk['candidateRosterComplete']:reason='registered_model_candidate_roster_incomplete'
        if waiting:
            root=Path(waiting['root'])
            recheck=run('benchmark-qualify.py','--recheck-only',root,'--manifest',config['benchmarkManifest'],timeout=14400)
            dump(path/'prior-model-recheck.json',recheck,immutable=True)
            if recheck['eligibleForFreshCommissioning']:reason='prior_model_comparison_ready_for_fresh_commissioning'
        stage(path,'catalog-refresh',lambda:refresh_current_catalogs(commit,path/'catalogs.json'))
        publish('blocked',reason,decision=decision);return
    identity,pair=chosen
    discovery={**discovery,**pair,'walkSha256':sha256((path/'model-candidate-walk.json').read_bytes()).hexdigest(),
               'walkStatus':{'freshCount':walk['freshCount'],'waitingCount':sum(x['state']=='waiting' for x in walk['prior']),
                             'candidateRosterComplete':walk['candidateRosterComplete']}}
    attempt=STAGING/('rockingest-native-model-'+identity)
    need(not attempt.exists(),'native_client_update_unconfirmed_predecessor')
    attempt.mkdir(mode=0o700)
    selected=attempt/'discovery.json';dump(selected,discovery,immutable=True)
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

    context={'kind':'model','attemptId':identity,'commit':commit,'tree':tree,'priorCommit':commit,'priorTree':tree,
             'signedReleaseSha256':sha256(SIGNATURE.read_bytes()).hexdigest(),'activePath':str(active),'decision':decision,
             'planSha256':plan_sha,'packSha256':pack_sha,'config':config}
    ctx_sha=dump(attempt/'resume-context.json',context,immutable=True)
    dump(custody,{'attemptId':identity,'root':str(attempt),'openedAt':now(),'contextSha256':ctx_sha},immutable=True)
    freeze.freeze(live_manifest(decision,pins,commit,tree,identity))
    publish('qualifying','current_client_stronger_model_comparison',decision=decision,window=identity,attempt=identity)
    continue_model(config,attempt,context)


def continue_model(config,attempt,context):
    identity=context['attemptId'];decision=context['decision'];commit=context['commit'];active=Path(context['activePath'])
    control=Path(config['controlDir']);custody=ROOT/'active-attempt.json'
    selected=attempt/'discovery.json';pack=attempt/'current-role-witness.json'
    _,plan_sha=read(attempt/'model-plan.json');_,pack_sha=read(pack)
    need((plan_sha,pack_sha)==(context['planSha256'],context['packSha256']),'native_client_update_resume_model_witness_changed')
    stage(attempt,'isolation',lambda:run('isolate.py','host','--root',attempt,'--plan-sha',plan_sha,
        '--qualification',pack,'--qualification-sha',pack_sha,'--source',active,timeout=600),identity=identity,lane='heavy',seconds=600)
    stage(attempt,'routes',lambda:run('route-qualify.py','host','--root',attempt,'--plan-sha',plan_sha,
        '--qualification',pack,'--qualification-sha',pack_sha,timeout=30000),identity=identity,lane='light')
    routes=attempt/'route-qualification.json';_,route_sha=read(routes)
    stage(attempt,'benchmark',lambda:run('benchmark-qualify.py','--root',attempt,'--plan-sha',plan_sha,
        '--qualification-sha',pack_sha,'--route-evidence',routes,'--route-sha',route_sha,
        '--manifest',config['benchmarkManifest'],'--expected-selection',selected,timeout=22*3600),identity=identity,lane='light')
    benchmark=attempt/'benchmark-qualification.json';bm,bm_sha=read(benchmark)
    validate_model_assignment(routes,benchmark)
    control_clear(control);freeze.close(identity,bm_sha,'qualified' if bm.get('assignmentDecision')=='candidate_eligible' else 'refused')
    stage(attempt,'settings',lambda:apply_settings(commit,bm_sha,routes,benchmark))
    remember_model_attempt(attempt,read(routes)[0],bm)
    terminal={'assignmentDecision':bm['assignmentDecision'],'benchmarkSha256':bm_sha,'benchmarkStatus':bm['benchmarkStatus']}
    dump(attempt/'terminal.json',terminal,immutable=True)
    custody.unlink()
    selected_value,_=read(selected);walk_status=selected_value.get('walkStatus',{})
    others=bool(walk_status.get('freshCount',1)>1 or walk_status.get('waitingCount',0)>0 or
                walk_status.get('candidateRosterComplete') is False or bm.get('pendingOpportunityCount',0)>0)
    if bm['assignmentDecision']!='candidate_eligible' and others:
        publish('blocked','model_comparison_settled_other_candidates_pending',decision=decision,attempt=identity)
    elif bm['assignmentDecision']=='candidate_eligible' and others:
        publish('blocked','stronger_model_assignment_verified_other_comparisons_pending',decision=decision,attempt=identity)
    else:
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

@contextmanager
def stage_lane(identity,key,lane,seconds):
    global _HEAVY_FD
    if lane is None:
        yield
    elif lane=='heavy':
        lease=freeze.digest([identity,key])
        with board(lease,seconds),work_lane.heavy_slot() as fd:
            need(_HEAVY_FD is None,'native_client_update_nested_heavy_slot')
            _HEAVY_FD=fd
            try:yield
            finally:_HEAVY_FD=None
    elif lane=='activation':
        # Stock release.py acquires this same lock inside activate(). Do
        # not hold it across that invocation; reject known busy admission
        # before the updater writes its intent.
        lease=freeze.digest([identity,key])
        with board(lease,seconds):
            work_lane.preflight()
            yield
    elif lane=='light':
        # Active paid provider turns and the registered broker/physical
        # checker own their precise inner lifecycle. Never retain global
        # heavy or board capacity throughout paid inference or its wait.
        work_lane.preflight()
        yield
    else:raise ValueError('native_client_update_unknown_stage_lane')

def checked_engine_deferral(attempt,receipt,stage='build-engine'):
    marker=receipt.get('engineCheckpoint')
    if marker is None:return False
    need(isinstance(marker,dict) and set(marker)=={'path','sha256'},'native_client_engine_checkpoint_unbound')
    p=Path(marker['path'])
    need(p.parent==attempt and p.name in ('engine-cache-seed.json','native-layer-checkpoint.json','engine-stream-publication.json','daily-package-checkpoint.json','automation-cold-checkpoint.json') and
         freeze.SHA.fullmatch(marker['sha256']),'native_client_engine_checkpoint_scope')
    value,sha=read(p)
    contracts={'engine-cache-seed.json':'rockingest.native-client-daily-cache-seed.v1',
               'native-layer-checkpoint.json':'rockingest.streamed-native-layer-checkpoint.v1',
               'engine-stream-publication.json':'rockingest.native-client-streamed-oci-publication.v1',
               'daily-package-checkpoint.json':'rockingest.native-client-daily-package-checkpoint.v1',
               'automation-cold-checkpoint.json':'rockingest.native-client-automation-cold-checkpoint.v1'}
    need(sha==marker['sha256'] and value.get('contract')==contracts[p.name],'native_client_engine_checkpoint_changed')
    if p.name=='automation-cold-checkpoint.json':
        plan,plan_sha=read(attempt/'plan.json');source=plan['source']
        need(stage=='build-automation' and value['planSha256']==plan_sha and value['sourceCommit']==source['commit'] and value['sourceTree']==source['tree'] and value['pinsSha256']==source['nativePinsSha256'] and freeze.SHA.fullmatch(value['recipeSha256']) and
             not any((attempt/n).exists() for n in ('automation-build.log','automation-build-exit.json','automation-publish-intent.json')),'native_client_automation_cold_checkpoint_changed')
    elif p.name=='daily-package-checkpoint.json':
        spec,_=read(attempt/'daily-package-spec.json');_,plan_sha=read(attempt/'plan.json')
        need(stage in ('build-engine','build-automation') and spec['planSha256']==plan_sha and
             all(value[k]==spec[k] for k in ('planSha256','pinsSha256','installerSha256','unitInstallerSha256','sourceCommit')),
             'native_client_daily_package_checkpoint_changed')
        if stage=='build-engine':need(not (attempt/'engine-buildkit.json').exists(),'native_client_engine_checkpoint_changed')
    else:need(stage=='build-engine' and not (attempt/'engine-buildkit.json').exists(),'native_client_engine_checkpoint_changed')
    return True


def packaging_checkpoint(attempt,key):
    if key=='build-automation' and (attempt/'automation-cold-checkpoint.json').exists():return attempt/'automation-cold-checkpoint.json'
    return attempt/'daily-package-checkpoint.json'

def packaging_restart_key(attempt):
    pending=[p.name.removesuffix('.intent.json') for p in attempt.glob('*.intent.json') if not p.with_name(p.name.replace('.intent.json','.result.json')).exists()]
    if len(pending)!=1 or pending[0] not in ('build-engine','build-automation'):return None
    key=pending[0];marker=packaging_checkpoint(attempt,key)
    if not marker.exists():return None
    need(not (attempt/'packaging-recovery-held.json').exists(),'native_client_daily_package_recovery_held')
    _,pin=read(marker)
    need(checked_engine_deferral(attempt,{'engineCheckpoint':{'path':str(marker),'sha256':pin}},key),'native_client_daily_package_checkpoint_changed')
    # Old opaque stock full-build intents are never silently upgraded.
    if key=='build-automation' and marker.name!='automation-cold-checkpoint.json':
        need(not any((attempt/n).exists() for n in ('automation-build.log','automation-build-exit.json','automation-publish-intent.json')),'native_client_daily_package_legacy_build_held')
        # Engine's prior checkpoint alone cannot authorize a fallback
        # full automation build. Exact compatible marker/plan required.
        admission,_=read(attempt/'automation-compatible-admission.json')
        _,plan_sha=read(attempt/'plan.json')
        need(admission['contract']=='rockingest.native-client-compatible-automation-admission.v1' and admission['planSha256']==plan_sha,
             'native_client_daily_package_automation_unconfirmed')
    return key

def stage(attempt,key,fn,*,identity=None,lane=None,seconds=5400):
    intent=attempt/(key+'.intent.json');result=attempt/(key+'.result.json')
    if result.exists():
        value,_=read(result)
        need(intent.exists(),'native_client_update_stage_unbound')
        return value
    reopening=intent.exists()
    if reopening:
        need(lane=='heavy' and packaging_restart_key(attempt)==key,'native_client_update_unconfirmed_stage_'+key)
    entered=False
    try:
        with stage_lane(identity,key,lane,seconds):
            if reopening:
                # Preserve original intent and exact checkpoint. Actual
                # heavy lane is now ours; individual child/UUID recovery
                # must still prove its own terminal/confirmed state.
                _,ipin=read(intent);_,cpin=read(packaging_checkpoint(attempt,key))
                dump(attempt/(key+'-reentry-'+str(time.time_ns())+'.json'),
                     {'contract':'rockingest.native-client-package-stage-reentry.v1','stage':key,'priorIntentSha256':ipin,'checkpointSha256':cpin,'at':now()},immutable=True)
            else:dump(intent,{'stage':key,'startedAt':now()},immutable=True)
            entered=True
            value=fn()
            dump(result,value,immutable=True)
            return value
    except (work_lane.LaneDeferred,Deferred) as error:
        # A genuine collision before intent is safe to resume later. An
        # inner broker/activation failure AFTER intent is not automatically
        # relabelled as never dispatched.
        checkpointed=False
        if reopening and not entered:
            raise work_lane.LaneDeferred(receipt=error.receipt) from None
        if entered:
            # Only stock explicit pressure deferral before any effect marker
            # is known not to have dispatched. Never infer this for a native
            # or arbitrary subprocess failure.
            markers={'promotion':('active-intent.json','active-stock.log'),
                     'rollback':('rollback-intent.json','rollback-stock.log'),
                     'plan':('plan.json',),'packaging':('qualification.json',),
                     'build-engine':('engine-build.log','engine-buildkit.json','engine-build-exit.json','engine-qualified.json'),
                     'build-automation':('automation-build.log','automation-registry-publish.json','automation-build-exit.json','automation-qualified.json')}
            if isinstance(error,Deferred) and key in ('build-engine','build-automation'):
                checkpointed=checked_engine_deferral(attempt,error.receipt,key)
            if not checkpointed and (not isinstance(error,Deferred) or key not in markers or any((attempt/n).exists() for n in markers[key])):
                raise ValueError('native_client_update_unconfirmed_stage_'+key) from None
            directory=attempt/'deferrals';directory.mkdir(mode=0o700,exist_ok=True)
            os.replace(intent,directory/(key+'-'+str(time.time_ns())+'-intent.json'))
        record={'contract':'rockingest.native-client-stage-deferral.v2' if checkpointed else 'rockingest.native-client-stage-deferral.v1',
                'stage':key,'at':now(),'receipt':error.receipt,'started':checkpointed}
        if checkpointed:record['checkpointed']=True
        directory=attempt/'deferrals';directory.mkdir(mode=0o700,exist_ok=True)
        dpath=directory/(key+'-'+str(time.time_ns())+'.json')
        digest=dump(dpath,record,immutable=True)
        dump(attempt/'lane-deferral.json',{'stage':key,'receipt':str(dpath),'sha256':digest})
        raise work_lane.LaneDeferred(receipt=error.receipt) from None


def formal_window_frozen():
    """Authoritative read before any updater observation or recovery.

    The daily updater's own temporary preparation window is not this
    formal unattended/manual 48h qualification. Its exact interrupted
    transition still needs the established recovery path.
    """
    fence=freeze.status()
    if fence['state']=='frozen' and fence['fence']['manifest']['purpose'] in ('unattended_48h_qualification','manual_48h'):
        publish('frozen','formal_48h_qualification_active',window=fence['fence']['manifest']['windowId'])
        return True
    return False


def resume_lane_deferral(config,pending,attempt):
    identity=pending['attemptId']
    ctx,pin=read(attempt/'resume-context.json')
    need(pin==pending.get('contextSha256') and ctx['config']==config and ctx['attemptId']==identity and
         ctx['kind'] in ('model','release') and attempt.name=='rockingest-native-'+ctx['kind']+'-'+identity,
         'native_client_update_resume_context_changed')
    pointer,_=read(attempt/'lane-deferral.json')
    path=Path(pointer['receipt'])
    need(path.parent==attempt/'deferrals','native_client_update_resume_deferral_path_changed')
    evidence,sha=read(path)
    need(sha==pointer['sha256'] and evidence['stage']==pointer['stage'],'native_client_update_resume_deferral_changed')
    if evidence['contract']=='rockingest.native-client-stage-deferral.v2':
        need(evidence['stage'] in ('build-engine','build-automation') and evidence['started'] is True and evidence.get('checkpointed') is True and
             checked_engine_deferral(attempt,evidence['receipt'],evidence['stage']),'native_client_update_resume_engine_checkpoint_changed')
    else:
        need(evidence['contract']=='rockingest.native-client-stage-deferral.v1' and evidence['started'] is False,
             'native_client_update_resume_deferral_changed')
    # A durable earlier no-start pointer never licenses replay of a later
    # interrupted native/owner/source operation.
    need(not any(not p.with_name(p.name.replace('.intent.json','.result.json')).exists()
                 for p in attempt.glob('*.intent.json')),
         'native_client_update_unconfirmed_predecessor')
    need(active_identity(CURRENT.resolve(strict=True))==(ctx['priorCommit'],ctx['priorTree']) and
         sha256(SIGNATURE.read_bytes()).hexdigest()==ctx['signedReleaseSha256'],
         'native_client_update_resume_live_changed')
    fence=freeze.status()
    f=fence.get('fence')
    need(f and f['manifest']['purpose']=='daily_native_client_qualification' and f['manifest']['windowId']==identity,
         'native_client_update_resume_window_changed')
    if fence['state']!='frozen':
        # The only ordinary early closure before activation is a verified
        # approval after source publication. No new calls after expiry.
        need(ctx['kind']=='release' and f.get('closure') and f['closure']['outcome']=='qualified' and
             (attempt/'publish-source.result.json').is_file() and
             f['closure']['qualificationReceiptSha256']==read(attempt/'approval.json')[1],
             'native_client_update_resume_window_expired')
    control_clear(Path(config['controlDir']))
    if ctx['kind']=='release':
        need(checkout(Path(ctx['candidate']))==(ctx['commit'],ctx['tree']),
             'native_client_update_resume_candidate_changed')
        continue_release(config,attempt,ctx)
    else:
        need(Path(ctx['activePath'])==CURRENT.resolve(strict=True),'native_client_update_resume_active_path_changed')
        continue_model(config,attempt,ctx)
    return True


def restart_packaging(config,pending,attempt):
    key=packaging_restart_key(attempt)
    if key is None:return False
    identity=pending['attemptId'];ctx,pin=read(attempt/'resume-context.json')
    need(pin==pending.get('contextSha256') and ctx['kind']=='release' and ctx['attemptId']==identity and ctx['config']==config and attempt.name=='rockingest-native-release-'+identity,'native_client_daily_package_resume_context_changed')
    need(active_identity(CURRENT.resolve(strict=True))==(ctx['priorCommit'],ctx['priorTree']) and
         sha256(SIGNATURE.read_bytes()).hexdigest()==ctx['signedReleaseSha256'],'native_client_daily_package_resume_live_changed')
    f=freeze.status();need(f['state']=='frozen' and f['fence']['manifest']['purpose']=='daily_native_client_qualification' and f['fence']['manifest']['windowId']==identity,'native_client_daily_package_resume_window_changed')
    control_clear(Path(config['controlDir']))
    need(checkout(Path(ctx['candidate']))==(ctx['commit'],ctx['tree']),'native_client_daily_package_resume_candidate_changed')
    continue_release(config,attempt,ctx)
    return True

def recover_transition(config):
    """Reconcile an exact previously approved activation, never redo native calls."""
    # A formal interval can have opened since update's first admission.
    # Do not reconcile or touch an existing pending activation in that case.
    with freeze.host_lock():
        if formal_window_frozen():return True
    custody=ROOT/'active-attempt.json'
    if not custody.is_file():return False
    pending,_=read(custody);identity=pending['attemptId'];attempt=Path(pending['root'])
    need(attempt.parent==STAGING and attempt.name in ('rockingest-native-release-'+identity,'rockingest-native-model-'+identity),
         'native_client_update_unconfirmed_predecessor')
    if not (attempt/'promotion.intent.json').is_file() and restart_packaging(config,pending,attempt):return True
    if (attempt/'lane-deferral.json').is_file() and not (attempt/'promotion.intent.json').is_file():
        return resume_lane_deferral(config,pending,attempt)
    if not (attempt/'promotion.intent.json').is_file():
        raise ValueError('native_client_update_unconfirmed_predecessor')
    # Do not transform a previous verification failure into acceptance
    # when the protective rollback lane could not be acquired.
    if (attempt/'lane-deferral.json').is_file() and read(attempt/'lane-deferral.json')[0]['stage']=='rollback':
        raise ValueError('native_client_update_rollback_deferred_requires_reconciliation')
    plan=attempt/'plan.json';q=attempt/'qualification.json';approval=attempt/'approval.json'
    plan_doc,plan_sha=read(plan);_,q_sha=read(q);a,a_sha=read(approval)
    need(a['planSha256']==plan_sha and a['qualificationSha256']==q_sha and a['accepted'] is True,
         'native_client_update_recovery_approval_changed')
    tail=['--qualification',q,'--qualification-sha',q_sha,'--approval',approval,'--approval-sha',a_sha]
    def adapter(action):
        return run('release.py',action,'--plan',plan,'--sha256',plan_sha,*tail,timeout=300)
    # The actual ordinary read-only verify classifies the current stock
    # transition before any mutating command or another model dispatch.
    observed=adapter('verify')
    stamp=attempt/f'recovery-readback-{time.time_ns()}.json';dump(stamp,observed,immutable=True)
    state=observed.get('activationState');stock=observed.get('stockActiveReceiptSha256')
    with freeze.host_lock():
        if formal_window_frozen():return True
    if state=='rollback_active' and freeze.SHA.fullmatch(stock or ''):
        freeze.reconcile_activation(stock)
        dump(attempt/'terminal.json',{'state':'rolled_back','approvalSha256':a_sha},immutable=True)
        custody.unlink();publish('blocked','previous_candidate_verified_rolled_back',attempt=identity);return True
    need(state=='candidate_active' and freeze.SHA.fullmatch(stock or ''),'native_client_update_promotion_unconfirmed')
    with board(identity):
        freeze.reconcile_activation(stock)
        # Exact same stock active intent can only reopen the already-active
        # candidate; release.py independently refuses a new activation.
        result=attempt/'promotion.result.json'
        if not result.exists():
            reconciled=adapter('promote')
            need(reconciled['stockActiveReceiptSha256']==stock and reconciled['reconciledAfterInterruptedAcknowledgment'] is True,
                 'native_client_update_recovered_activation_changed')
            dump(result,reconciled,immutable=True)
        else:need(read(result)[0]['stockActiveReceiptSha256']==stock,'native_client_update_recovered_activation_changed')
        verify=attempt/'verify.result.json'
        if not verify.exists():
            intent=attempt/'verify.intent.json'
            if not intent.exists():dump(intent,{'stage':'verify','startedAt':now()},immutable=True)
            dump(verify,observed,immutable=True)
        control_clear(Path(config['controlDir']))
        routes=Path(a['routeEvidence']['path']);benchmark=Path(a['benchmarkEvidence']['path'])
        need(routes==attempt/'route-qualification.json' and benchmark==attempt/'benchmark-qualification.json' and
             read(routes)[1]==a['routeEvidence']['sha256'] and read(benchmark)[1]==a['benchmarkEvidence']['sha256'],
             'native_client_update_recovery_evidence_changed')
        # This owner operation is a single transaction keyed by exact
        # approval SHA and settings revision; ordinary command returns the
        # retained same approval receipt or refuses a changed revision.
        receipt=attempt/'settings.result.json';intent=attempt/'settings.intent.json'
        if not receipt.exists():
            if not intent.exists():dump(intent,{'stage':'settings','startedAt':now()},immutable=True)
            value=apply_settings(plan_doc['source']['commit'],a_sha,routes,benchmark)
            dump(receipt,value,immutable=True)
        custody.unlink()
        publish('current','previous_candidate_activation_reconciled',attempt=identity);return True


def update(config):
    # Earliest possible admission: no active identity/source checkout,
    # recovery operation, native executable, or credential catalogue access
    # during an actual formal frozen interval.
    with freeze.host_lock():
        if formal_window_frozen():return
    if recover_transition(config):return
    active=CURRENT.resolve(strict=True)
    prior_commit,prior_tree=active_identity(active)
    source=Path(config['sourceCheckout'])
    control=Path(config['controlDir'])
    # Formal unattended admission also runs inside the engine and uses the
    # ordinary PostgreSQL advisory lease, not only the host file lock. A new formal DB window starts only
    # after already-admitted bounded observation settles. No heavy/board
    # slot is held while waiting to acquire the fence.
    with freeze.host_lock(),freeze.database_lease():
        if formal_window_frozen():return
        root=ROOT/'observations';root.mkdir(mode=0o700,exist_ok=True)
        path=root/f'{int(time.time())}-{os.getpid()}';path.mkdir(mode=0o700)
        # Fixed trusted scripts only, no raw provider/account data.
        observe=run('observe.py','--root',path,'--current',active,timeout=1500)
        need(observe.get('contract')=='rockingest.native-client-observation-receipt.v1','native_client_update_observation_invalid')
    registered,_=read(path/'registered-catalogs.json')
    workstation,_=read(path/'workstation.json')
    dispositions={}
    for provider,row in workstation['providers'].items():
        enabled=any(a['provider']==provider and a['accessType']=='subscription' and a['enabled'] for a in registered['accounts'])
        if not enabled:dispositions[provider]='no_enabled_subscription'
        elif not row.get('models'):dispositions[provider]='host_catalog_unavailable'
        elif provider=='anthropic' and not all(m.get('concrete') for m in row['models']):dispositions[provider]='host_catalog_aliases_or_partial'
        else:dispositions[provider]='observed'
    dump(ROOT/'catalog-status.json',{'registeredAccounts':len(registered['accounts']),
        'disabledAccounts':sum(not a['enabled'] for a in registered['accounts']),
        'engineObserved':len(registered['catalogs']['engine']),
        'engineAliasesOnly':sum(r.get('source')=='claude_control_initialize' and not r.get('complete') for r in registered['catalogs']['engine']),
        'engineUnavailable':len(registered['unavailable']['engine']),
        'hostDispositions':dispositions,'observedAt':now()})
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
    generation=release_generation(decision,read(path/'catalogs.json')[0])
    if (ROOT/'refused-client-generations'/(generation+'.json')).is_file():
        publish('blocked','prior_exact_client_generation_refused',decision=decision);return
    # A strictly proven zero-dispatch quota refusal is a wait, not a settled
    # negative package verdict. Do not repeat expensive preparation or any
    # native turn while the current actual account budget is still held.
    waiting=ROOT/'quota-deferred-client-generations'/generation
    if waiting.is_dir():
        roster,_=read(path/'catalogs.json')
        with freeze.host_lock(),freeze.database_lease():
            if formal_window_frozen():return
            control_clear(control)
            target=path/'quota-preflight';target.mkdir(mode=0o700)
            observed=run('route-qualify.py','quota-preflight','--root',target,
                '--image',decision['liveRuntime']['engine']['imageId'],'--assignment-sha',roster['assignmentSha256'],timeout=1800)
        need(observed['contract']=='rockingest.native-client-quota-preflight.v1' and
             observed['assignmentSha256']==roster['assignmentSha256'] and
             observed['imageId']==decision['liveRuntime']['engine']['imageId'] and
             observed['providerCalls']==observed['paidApiModelCalls']==0 and
             type(observed['reserveSatisfied']) is bool,'native_client_quota_preflight_unbound')
        if not observed['reserveSatisfied']:
            publish('blocked','native_client_subscription_quota_reserve_held',decision=decision);return
        dump(path/'quota-reentry.json',{'generation':generation,
             'quotaPreflightSha256':read(target/'quota-preflight.json')[1],
             'priorZeroDispatchRefusalsRetained':True},immutable=True)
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
    dump(attempt/'release-generation.json',{'generation':generation},immutable=True)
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
    need(not custody.exists(),'native_client_update_unconfirmed_predecessor')
    release_decision={'contract':'rockingest.native-client-release-decision.v1','source':str(candidate),'priorSource':str(source),
                      'root':str(attempt),'releaseCommit':commit,'releaseTree':tree,
                      'currentSignedReleaseSha256':signed_sha,'pinsSha256':candidate_sha,
                      'officialLatestSha256':latest_sha}
    request=attempt/'release-decision.json'
    request_sha=dump(request,release_decision,immutable=True)

    context={'kind':'release','attemptId':identity,'commit':commit,'tree':tree,'priorCommit':prior_commit,'priorTree':prior_tree,
             'signedReleaseSha256':signed_sha,'candidate':str(candidate),'decision':decision,'requestSha256':request_sha,'config':config}
    ctx_sha=dump(attempt/'resume-context.json',context,immutable=True)
    dump(custody,{'attemptId':identity,'root':str(attempt),'openedAt':now(),'contextSha256':ctx_sha},immutable=True)
    freeze.freeze(live_manifest(decision,pins,prior_commit,prior_tree,identity))
    publish('qualifying','candidate_admitted',decision=decision,window=identity,attempt=identity)
    continue_release(config,attempt,context)


def continue_release(config,attempt,context):
    identity=context['attemptId'];decision=context['decision'];commit=context['commit'];prior_commit=context['priorCommit']
    control=Path(config['controlDir']);custody=ROOT/'active-attempt.json';candidate=Path(context['candidate'])
    request=attempt/'release-decision.json';_,request_sha=read(request)
    need(request_sha==context['requestSha256'],'native_client_update_resume_release_request_changed')
    def adapter(action,document,document_sha,*rest,timeout=90):
        return run('release.py',action,'--plan',document,'--sha256',document_sha,*rest,timeout=timeout)
    stage(attempt,'plan',lambda:adapter('plan',request,request_sha),identity=identity,lane='heavy',seconds=180)
    plan=attempt/'plan.json';_,plan_sha=read(plan)
    for role in ('engine','automation'):
        stage(attempt,'build-'+role,lambda role=role:adapter('build',plan,plan_sha,'--role',role,timeout=14400),identity=identity,lane='heavy',seconds=14400)
    stage(attempt,'packaging',lambda:adapter('qualify',plan,plan_sha,timeout=900),identity=identity,lane='heavy',seconds=900)
    packaging=attempt/'qualification.json';_,pack_sha=read(packaging)
    stage(attempt,'isolation',lambda:run('isolate.py','host','--root',attempt,'--plan-sha',plan_sha,
        '--qualification',packaging,'--qualification-sha',pack_sha,'--source',candidate,timeout=600),identity=identity,lane='heavy',seconds=600)
    stage(attempt,'routes',lambda:run('route-qualify.py','host','--root',attempt,'--plan-sha',plan_sha,
                                     '--qualification',packaging,'--qualification-sha',pack_sha,timeout=30000),identity=identity,lane='light')
    routes=attempt/'route-qualification.json';_,route_sha=read(routes)
    stage(attempt,'benchmark',lambda:run('benchmark-qualify.py','--root',attempt,'--plan-sha',plan_sha,
              '--qualification-sha',pack_sha,'--route-evidence',routes,'--route-sha',route_sha,
              '--manifest',config['benchmarkManifest'],timeout=42*3600),identity=identity,lane='light')
    benchmark=attempt/'benchmark-qualification.json';bm,bm_sha=read(benchmark)
    need(bm['passed'] is True,'native_client_benchmark_refused')
    remember_model_attempt(attempt,read(routes)[0],bm)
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
    stage(attempt,'publish-source',publish_source,identity=identity,lane='activation',seconds=300)
    freeze.close(identity,approval_sha,'qualified')
    publish('activating','independent_candidate_qualification_passed',decision=decision,attempt=identity)
    tail=['--qualification',packaging,'--qualification-sha',pack_sha,'--approval',approval,'--approval-sha',approval_sha]
    def promotion():
        try:return adapter('promote',plan,plan_sha,*tail,timeout=1800)
        except (Deferred,PendingBuild,work_lane.LaneDeferred):raise
        except Exception:
            # Reconcile only an independently proven actual candidate
            # activation. Prior_active with an unknown intent is not a
            # license to execute a second deploy.
            observed=adapter('verify',plan,plan_sha,*tail,timeout=300)
            dump(attempt/'promotion-readback-after-error.json',observed,immutable=True)
            if observed.get('activationState')!='candidate_active' or not freeze.SHA.fullmatch(observed.get('stockActiveReceiptSha256','')):
                raise ValueError('native_client_update_promotion_unconfirmed') from None
            freeze.reconcile_activation(observed['stockActiveReceiptSha256'])
            return adapter('promote',plan,plan_sha,*tail,timeout=300)
    promoted=stage(attempt,'promotion',promotion,identity=identity,lane='activation',seconds=1800)
    def verify_candidate():
        value=adapter('verify',plan,plan_sha,*tail,timeout=300)
        need(value.get('activationState')=='candidate_active' and
             freeze.SHA.fullmatch(value.get('stockActiveReceiptSha256','')) and
             value['stockActiveReceiptSha256']==promoted['stockActiveReceiptSha256'],
             'native_client_update_verified_candidate_identity_changed')
        return value
    try:stage(attempt,'verify',verify_candidate)
    except work_lane.LaneDeferred:raise
    except Exception:
        # Promotion has a settled ordinary result; the stock rollback
        # verifies exact prior role descriptors and retirement state.
        # An unmatched promotion intent is never interpreted this way.
        stage(attempt,'rollback',lambda:adapter('rollback',plan,plan_sha,*tail,timeout=1800),identity=identity,lane='activation',seconds=1800)
        dump(attempt/'terminal.json',{'state':'rolled_back','approvalSha256':approval_sha},immutable=True)
        custody.unlink()
        raise ValueError('native_client_update_verification_failed_rolled_back') from None
    # Record the exact ordinary qualified-role receipts for any subsequent
    # model-only study. A benchmark registration may be intentionally absent,
    # but no manually supplied image->receipt mapping is needed when present.
    if Path(config['benchmarkManifest']).is_file():
        stage(attempt,'qualified-role-index',lambda:run('register-role-receipt.py','--stage',attempt,
              '--manifest',config['benchmarkManifest'],'--qualification-sha',pack_sha,
              '--activation-sha',sha256((attempt/'active.json').read_bytes()).hexdigest(),timeout=90))
    control_clear(control)
    stage(attempt,'settings',lambda:apply_settings(commit,approval_sha,routes,benchmark))
    if bm.get('benchmarkStatus') not in ('qualified','no_stronger_candidate') or bm.get('pendingOpportunityCount',0)>0:
        publish('blocked','client_release_verified_stronger_assignment_pending',decision=decision,attempt=identity)
    else:publish('current','candidate_release_verified',decision=decision,attempt=identity)
    custody.unlink()

def settle_safe_failure(code):
    custody=ROOT/'active-attempt.json'
    if not custody.is_file() or code=='native_client_guarded_build_unconfirmed':return
    current,_=read(custody);attempt=Path(current['root']);identity=current['attemptId']
    need(attempt.parent==STAGING and attempt.name in ('rockingest-native-release-'+identity,'rockingest-native-model-'+identity),
         'native_client_update_custody_invalid')
    if any(packaging_checkpoint(attempt,k).exists() for k in ('build-engine','build-automation')) and any((attempt/(k+'.intent.json')).exists() and not (attempt/(k+'.result.json')).exists() for k in ('build-engine','build-automation')):
        hold=attempt/'packaging-recovery-held.json'
        if not hold.exists():dump(hold,{'contract':'rockingest.native-client-package-recovery-held.v1','reason':code,'at':now()},immutable=True)
        return
    # Don't create a new budget if native dispatch, source publication,
    # promotion or settings mutation may already have occurred.
    refusal=attempt/'route-refusal.json';settled=None
    if refusal.is_file():
        settled,refusal_sha=read(refusal)
        need(settled['contract']=='rockingest.native-client-route-refusal.v1' and settled['allNativeDispatchSettled'] is True and
             settled['passed'] is False and type(settled['providerCalls']) is int and
             settled['providerCalls']==len(settled['receipts']),'native_client_update_route_refusal_unbound')
        planfile=attempt/'plan.json';planfile=planfile if planfile.is_file() else attempt/'model-plan.json'
        qfile=attempt/'qualification.json';qfile=qfile if qfile.is_file() else attempt/'current-role-witness.json'
        need(settled['planSha256']==sha256(planfile.read_bytes()).hexdigest() and
             settled['qualificationSha256']==sha256(qfile.read_bytes()).hexdigest(),'native_client_update_route_refusal_changed')
    uncertain=any((attempt/(key+'.intent.json')).exists() and not (attempt/(key+'.result.json')).exists() and
                  not (key=='routes' and settled is not None)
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
        if settled is not None:
            if (attempt/'release-generation.json').is_file():
                generation=read(attempt/'release-generation.json')[0]['generation']
                from route_retry import no_calls_refusal
                if no_calls_refusal(attempt,settled['planSha256'],settled['qualificationSha256']):
                    # A new actual quota observation may continue on a fresh
                    # daily package receipt. The old generation and fence are
                    # closed with original immutable evidence; no debit resets.
                    directory=ROOT/'quota-deferred-client-generations'/generation
                    directory.mkdir(mode=0o700,parents=True,exist_ok=True)
                    dump(directory/(identity+'.json'),{'attemptId':identity,'generation':generation,
                         'routeRefusalSha256':refusal_sha,'nextTrigger':'new_authenticated_quota_reserve_observation',
                         'providerCalls':0},immutable=True)
                    custody.unlink()
                    return 'native_client_subscription_quota_reserve_held'
                directory=ROOT/'refused-client-generations';directory.mkdir(mode=0o700,exist_ok=True)
                dump(directory/(generation+'.json'),{'attemptId':identity,'routeRefusalSha256':refusal_sha},
                     immutable=True)
            else:
                dump(attempt/'terminal.json',{'assignmentDecision':'preserve_current','benchmarkStatus':'route_refused',
                     'routeRefusalSha256':refusal_sha},immutable=True)
        custody.unlink()


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--config',type=Path,default=CONFIG);args=p.parse_args()
    need(os.geteuid()==0,'native_client_update_root_required')
    ROOT.mkdir(mode=0o700,parents=True,exist_ok=True)
    with LOCK.open('ab') as stream:
        try:fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return
        try:update(load_config(args.config))
        except work_lane.LaneDeferred:
            publish('blocked','native_client_update_lane_deferred')
            return
        except Exception as error:
            # Never expose subprocess output, source evidence, account IDs or
            # credential paths. A nonterminal intent remains durably blocked.
            code=str(error) if isinstance(error,ValueError) and re.fullmatch(r'native_client_[a-z0-9_-]{1,100}',str(error)) else 'native_client_update_unconfirmed_failure'
            try:code=settle_safe_failure(code) or code
            except Exception:pass
            publish('blocked',code)
            print(json.dumps({'state':'blocked','reason':code}),file=sys.stderr)
            raise SystemExit(1)
if __name__=='__main__':main()
