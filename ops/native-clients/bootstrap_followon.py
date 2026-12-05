"""Durable first qualified BBA -> approved runtime controller release."""
from contextlib import nullcontext
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time

import freeze
import update as u

BBA='bba46bfd710fec762443a732e4550e288cc1377d'
FIRST=u.STAGING/'rockingest-native-release-bba46bfd-v10'
NEED=u.need

def checked_file(path,pin):
    return freeze.read_pin(path,pin,cap=4*1024*1024)

def validate_grant(g,manifest,config):
    NEED(set(g)=={'targetCommit','targetTree','source','operatorDir','capsule','manifestSha256','benchmarkManifestSha256'} and
         (g['targetCommit'],g['targetTree'])==(manifest['controllerCommit'],manifest['controllerTree']) and
         freeze.OID.fullmatch(g['targetCommit']) and freeze.OID.fullmatch(g['targetTree']) and
         freeze.SHA.fullmatch(g['manifestSha256']) and freeze.SHA.fullmatch(g['benchmarkManifestSha256']),
         'native_client_followon_grant_invalid')
    source=Path(g['source']);operator=Path(g['operatorDir']);capsule=Path(g['capsule'])
    NEED(source==Path(config['sourceCheckout']) and operator.is_absolute() and operator.resolve()==operator and
         operator.stat().st_uid==0 and operator.stat().st_mode&0o022==0 and capsule.parent==operator and
         capsule.name=='release-'+g['targetCommit'][:12],'native_client_followon_grant_scope_changed')
    NEED(u.checkout(source)==(g['targetCommit'],g['targetTree']) and u.git(source,'branch','--show-current')=='main' and
         u.git(source,'remote','get-url','origin')==u.PUBLIC_ORIGIN and
         u.git(source,'merge-base','--is-ancestor',BBA,g['targetCommit'])=='',
         'native_client_followon_approved_checkout_changed')
    m=checked_file(capsule/'manifest.json',g['manifestSha256'])
    NEED((m['targetCommit'],m['targetTree'])==(g['targetCommit'],g['targetTree']),
         'native_client_followon_capsule_changed')
    benchmark=Path(config['benchmarkManifest'])
    NEED(benchmark==u.ROOT/'registered-daily-v4/registered/manifest.json','native_client_followon_benchmark_scope_changed')
    checked_file(benchmark,g['benchmarkManifestSha256'])
    return g

def stage_path(g):
    return u.STAGING/('rockingest-native-daily-runtime-'+g['targetCommit'][:12])

def actual_main(source):
    v=u.git(source,'ls-remote','--exit-code','origin','refs/heads/main')
    NEED(re.fullmatch(r'[0-9a-f]{40}\trefs/heads/main',v),'native_client_followon_main_unavailable')
    return v.split()[0]

def trusted_publish(source,target,receipt):
    # Same repo-specific credential boundary and fast-forward CAS as the
    # maintained updater. A project-wide git credential is never inherited.
    NEED(u.git(source,'merge-base','--is-ancestor',BBA,target)=='','native_client_followon_not_fast_forward')
    actual=actual_main(source)
    if actual==target:
        NEED(receipt.is_file(),'native_client_followon_unattributed_main_publication')
    else:
        NEED(actual==BBA,'native_client_followon_main_changed')
        if receipt.exists():
            old,_=u.read(receipt)
            NEED(old=={'contract':'rockingest.native-client-bootstrap-source-publish-intent.v1','before':BBA,'target':target},
                 'native_client_followon_publish_intent_changed')
        for name in ('id_ed25519','known_hosts'):
            credential=u.PUBLISHER/name;s=credential.lstat()
            NEED(stat.S_ISREG(s.st_mode) and s.st_uid==0 and s.st_mode&0o022==0 and credential.resolve()==credential and
                 (name!='id_ed25519' or s.st_mode&0o077==0),'native_client_publisher_identity_unavailable')
        u.dump(receipt,{'contract':'rockingest.native-client-bootstrap-source-publish-intent.v1','before':BBA,'target':target},immutable=True)
        ssh='ssh -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile='+str(u.PUBLISHER/'known_hosts')+' -i '+str(u.PUBLISHER/'id_ed25519')
        u.git(source,'-c','core.sshCommand='+ssh,'push','--force-with-lease=refs/heads/main:'+BBA,u.PUSH_ORIGIN,target+':refs/heads/main')
        NEED(actual_main(source)==target,'native_client_followon_main_publication_unconfirmed')
    previous,_=u.read(receipt)
    NEED(previous=={'contract':'rockingest.native-client-bootstrap-source-publish-intent.v1','before':BBA,'target':target},
         'native_client_followon_publish_intent_changed')
    u.git(source,'fetch','--no-tags','origin','+refs/heads/main:refs/remotes/origin/main')
    NEED(u.git(source,'rev-parse','refs/remotes/origin/main')==target,'native_client_followon_main_publication_unconfirmed')

class StockHold(ValueError):
    def __init__(self,reason):super().__init__(reason)

def invoke(g,phase,*args,fd=None,timeout=3600):
    kwargs={}
    if fd is not None:kwargs={'pass_fds':(fd,),'env':{**os.environ,'ROCKINGEST_HEAVY_WORK_FD':str(fd)}}
    result=subprocess.run([sys.executable,'-B',str(u.CODE/'bootstrap-successor.py'),'--operator-dir',g['operatorDir'],phase,*map(str,args)],
                          capture_output=True,timeout=timeout,**kwargs)
    if result.returncode:
        if result.returncode==75 and len(result.stderr)<=1024:
            try:v=json.loads(result.stderr)
            except ValueError:v={}
            if v.get('contract')=='rockingest.native-client-bootstrap-followon-refusal.v1':
                reason=v.get('reason')
                if reason=='guarded_build_cancel_pending_leave_lease':raise u.PendingBuild()
                if reason in ('kernel_io_pressure_refused','pressure_witness_stale','io_pressure_refused','wabp_refused'):
                    raise StockHold(reason)
        raise ValueError('native_client_followon_stock_unconfirmed')
    NEED(0<len(result.stdout)<=8*1024*1024,'native_client_followon_stock_unconfirmed')
    return json.loads(result.stdout)

def phase_guard(config,identity,key,*,inner_lock=False):
    # R5 activation/install owns the kernel heavy lock. Only other phases
    # inherit it, and the actual guarded build child retains the same FD.
    return u.board(freeze.digest([identity,key,str(time.time_ns())]),3600)

def phase(root,config,g,name,receipt,fn,*,inner_lock=False,markers=()):
    """Run once with a real durable intent. Reentry only at a proved no-start hold."""
    state=root/('followon-'+g['targetCommit'][:12]);state.mkdir(mode=0o700,exist_ok=True)
    intent=state/(name+'-intent.json')
    if receipt.is_file():
        value,pin=u.read(receipt)
        return value,pin
    NEED(not intent.exists(),'native_client_followon_unconfirmed_phase_'+name)
    identity=freeze.digest([g['targetCommit'],g['manifestSha256']])
    # Stock activation takes its own PostgreSQL/file freeze fence. For
    # staging/build/publication, retain ordinary freeze lease across mutation.
    with phase_guard(config,identity,name,inner_lock=inner_lock):
        u.work_lane.preflight()
        context=nullcontext() if inner_lock else freeze.host_lock()
        with context:
            lease=nullcontext() if inner_lock else freeze.database_lease()
            with lease:
                NEED(freeze.status()['state']=='clear','native_client_followon_frozen')
                u.control_clear(Path(config['controlDir']))
                heavylane=nullcontext(None) if inner_lock else u.work_lane.heavy_slot()
                with heavylane as fd:
                    u.dump(intent,{'phase':name,'target':g['targetCommit'],'at':u.now()},immutable=True)
                    try:fn(fd)
                    except StockHold as error:
                        # Exact stock pressure deferral with NO possible
                        # mutation markers; preserve original intent bytes.
                        if not any(p.exists() for p in markers) and not receipt.exists():
                            prior,pin=u.read(intent);q=state/(name+'-deferred-'+str(time.time_ns())+'.json')
                            u.dump(q,{'intentSha256':pin,'intent':prior,'reason':str(error),'modelCalls':0},immutable=True)
                            intent.unlink()
                        raise
    NEED(receipt.is_file(),'native_client_followon_phase_receipt_missing')
    return u.read(receipt)

def run(root,m,config,live):
    """Admitted BBA is the explicit predecessor; no requalification fiction."""
    g=validate_grant(m['followOn'],m,config);source=Path(g['source']);target=g['targetCommit'];stage=stage_path(g)
    NEED(live['commit'] in (BBA,target),'native_client_followon_intervening_active_source')
    NEED(not (stage/'rollback.json').exists(),'native_client_followon_previously_rolled_back')
    first,first_sha=u.read(FIRST/'active.json');q,qsha=u.read(FIRST/'qualification.json')
    NEED(first['after']['live']['commit']==BBA and first['qualificationSha256']==qsha and
         first['automaticImportResumed'] is False and first['automaticUnitsRemainRetired'] is True and
         set(q['roles'])=={'engine','automation'},'native_client_followon_first_activation_unproven')
    stock_args=['--root',stage]
    def call(name,*args,fd=None,timeout=3600):
        return invoke(g,name,*stock_args,*args,fd=fd,timeout=timeout)
    # Existing published main is either the still-live admitted predecessor
    # or the exact target whose publication intent this controller retains.
    custody=root/('followon-'+target[:12]);custody.mkdir(mode=0o700,exist_ok=True)
    publish_intent=custody/'source-publication-intent.json'
    current=actual_main(source)
    NEED(current==BBA or current==target and publish_intent.is_file(),'native_client_followon_main_changed')
    if live['commit']==BBA:
        plan,pin=phase(root,config,g,'plan',stage/'plan.json',lambda fd:call('plan',
            '--capsule',g['capsule'],'--manifest-sha',g['manifestSha256'],'--source',source,
            '--prior-source',_prior_source(),'--initial-active',FIRST/'active.json','--initial-active-sha',first_sha,
            '--initial-qualification',FIRST/'qualification.json','--initial-qualification-sha',qsha,
            '--readers-sha',sha256(u.SIGNATURE.read_bytes()).hexdigest(),fd=fd,timeout=180),
            markers=(stage,))
        NEED((plan['target'],plan['tree'],plan['initialActiveSha256'],plan['initialQualificationSha256'],plan['manifestSha256'])==
             (target,g['targetTree'],first_sha,qsha,g['manifestSha256']),'native_client_followon_plan_binding_changed')
        tail=['--plan-sha',pin]
        phase(root,config,g,'prior-api',stage/'prior-api-publication.json',lambda fd:call('publish-prior-api',*tail,fd=fd),
              markers=(stage/'prior-api-publication-intent.json',))
        for role in ('engine','api'):
            phase(root,config,g,'build-'+role,stage/(role+'-qualified.json'),lambda fd,role=role:call('build',*tail,'--role',role,fd=fd),
                  markers=tuple(stage/(role+s) for s in ('-context','-build.log','-buildkit.json','-build-exit.json')))
        qual,qpin=phase(root,config,g,'qualify',stage/'qualification.json',lambda fd:call('qualify',*tail,fd=fd,timeout=900))
        NEED(qual['contract']=='rockingest.native-client-daily-runtime-qualification.v1' and qual['planSha256']==pin and
             qual['manifestSha256']==g['manifestSha256'] and set(qual['roles'])=={'engine','api'} and
             qual['providerCalls']==0 and qual['schemaMigration'] is False,'native_client_followon_qualification_changed')
        # Publication is one exact fast-forward CAS, only AFTER independent
        # stock immutable packaging and actual BBA live checks.
        with u.board(freeze.digest([target,'publish',str(time.time_ns())]),300),freeze.host_lock(),freeze.database_lease():
            NEED(freeze.status()['state']=='clear','native_client_followon_frozen')
            u.control_clear(Path(config['controlDir']))
            before=call('status',*tail,'--qualify-sha',qpin,timeout=300)
            NEED(before['live']['live']['commit']==BBA,'native_client_followon_prepublication_live_changed')
            trusted_publish(source,target,publish_intent)
        u.dump(custody/'source-publication.json',{'prior':BBA,'commit':target,'qualificationSha256':qpin},immutable=True)
        tail+=['--qualify-sha',qpin]
        active,apin=phase(root,config,g,'activate',stage/'active.json',lambda fd:call('activate',*tail,timeout=1800),inner_lock=True,
                          markers=(stage/'active-intent.json',stage/'active-stock.log'))
    else:
        plan,pin=u.read(stage/'plan.json');qual,qpin=u.read(stage/'qualification.json');active,apin=u.read(stage/'active.json')
        tail=['--plan-sha',pin,'--qualify-sha',qpin]
        NEED((plan['target'],plan['tree'],plan['initialActiveSha256'],plan['initialQualificationSha256'],plan['manifestSha256'])==
             (target,g['targetTree'],first_sha,qsha,g['manifestSha256']),'native_client_followon_plan_binding_changed')
        NEED(current==target,'native_client_followon_unattributed_activation')
    NEED(active['contract']=='rockingest.native-client-daily-runtime-transition.v1' and active['qualificationSha256']==qpin and
         active['after']['live']['commit']==target and active['automaticImportsResumed'] is False and active['schemaMigration'] is False,
         'native_client_followon_actual_activation_unproven')
    try:
        observed=call('status',*tail,timeout=300)
        NEED(observed['live']['live']['commit']==target and isinstance(observed['monitor'],dict),'native_client_followon_status_unconfirmed')
    except (ValueError,OSError,KeyError,subprocess.TimeoutExpired):
        # Only after a settled actual activation receipt. Exact stock
        # rollback proves current candidate + intact prior and same timer.
        restored,_=phase(root,config,g,'rollback',stage/'rollback.json',lambda fd:call('rollback',*tail,timeout=1800),
                         inner_lock=True,markers=(stage/'rollback-intent.json',stage/'rollback-stock.log'))
        NEED(restored['after']['live']['commit']==BBA and restored['automaticImportsResumed'] is False,
             'native_client_followon_rollback_unconfirmed')
        raise ValueError('native_client_followon_verified_activation_rolled_back') from None
    # Normal stock index + actual mounted status, actual relay and replacement
    # of the SAME timer unit. May run inside the current canonical oneshot.
    installed,ipin=phase(root,config,g,'install-timer',stage/'daily-installed.json',
        lambda fd:call('install-timer',*tail,'--active-sha',apin,'--config-sha',m['stockConfigSha256'],
           '--benchmark-manifest-sha',g['benchmarkManifestSha256'],timeout=900),inner_lock=True)
    NEED(installed['contract']=='rockingest.native-client-daily-installed.v1' and installed['activeSha256']==apin and
         installed['automaticImportsResumed'] is False and freeze.SHA.fullmatch(installed['qualifiedRoleIndexSha256']),
         'native_client_followon_timer_installation_unproven')
    u.dump(custody/'complete.json',{'target':target,'actualActivationSha256':apin,'dailyInstalledSha256':ipin,
        'nativePackagesRemainBbaUntilOrdinaryNextUpdate':True,'providerCalls':0},immutable=True)
    return True

def _prior_source():
    plan,_=u.read(FIRST/'plan.json');return Path(plan['sourcePath'])
