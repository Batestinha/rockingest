#!/usr/bin/env python3
"""Single normal daily timer during the first native-client release transition."""
import argparse
from datetime import datetime, timezone
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time

import update as u
import freeze
import native_client_drift as drift
import native_comparison as comparison
import observe
import bootstrap_followon

OLD='88e7c2626162325cb54651e9f67ca7193c29cdd4'
OLD_TREE='87e96adaa5692e143d3d4efd5e887f052698f971'
BBA='bba46bfd710fec762443a732e4550e288cc1377d'
TREE='2c9d9a049d522ac54d87cd9205d418c654905161'
PINS='b9c4a834f717540c96bd94656a5ce17354a976ea315f20181f63df2935363431'
BASE='169.254.74.1:5055/topomare/rockingest-engine-qualified@sha256:9bf6e0fefd6f2d9121f252963e8a61e83a408e9968a954173c3fbe697a5d8495'
BASE_ID='sha256:cda66893c64d3ebc457a286aae5a53fb6345a367577f9e4c0b6b13afc5e9cf94'
AUTO='rockingest-direct/automation:c01f8394f1bb74c52865c8868b36a23a0cfa9c52'
STAGE=u.STAGING/'rockingest-native-release-bba46bfd-v10'
PLAN='94ef767833985cf7bdb4ecc8b779e20aa81d013cc6c8e16c6ba4cfdd95cdc566'
RELEASE_OPERATOR=Path('/srv/topomare-hot/staging/rk-native-registry-lookup-4c3448d81713/bootstrap-trusted-registry.py')
RELEASE_OPERATOR_SHA='ccb478d09a469554c305403c1184c12e2ee5a73d8252aaae436b87b71e972155'
RELEASE_LOOKUP_SHA='2e2b125e626503ab6468c554f5c9527d1c7db7bf6680c63c7c9e0470d05a87b5'
CONTROLLER=Path('/opt/topomare/rockingest/native-client-controller')
SERVICE='topomare-rockingest-native-client-update.service'
TIMER='topomare-rockingest-native-client-update.timer'
NEED=u.need

def file_pin(p,expected,cap=4*1024*1024):
    s=p.lstat()
    NEED(p.is_absolute() and p.resolve()==p and stat.S_ISREG(s.st_mode) and s.st_uid==0 and
         s.st_mode&0o022==0 and s.st_nlink==1 and 0<s.st_size<=cap,'native_client_bootstrap_untrusted_file')
    data=p.read_bytes()
    NEED(sha256(data).hexdigest()==expected,'native_client_bootstrap_file_changed')
    return data

def manifest(path,pin):
    value=json.loads(file_pin(path,pin))
    allowed={'contract','controllerCommit','controllerTree','stockConfigSha256','engineRoleSha256',
             'engineIsolationSha256','probe','releaseOperator'}
    NEED(set(value) in (allowed,allowed|{'followOn'}) and
         value['contract']=='rockingest.native-client-bootstrap.v1','native_client_bootstrap_manifest_invalid')
    NEED(u.CODE.parents[1]==CONTROLLER and u.checkout(CONTROLLER)==(value['controllerCommit'],value['controllerTree']),'native_client_bootstrap_controller_changed')
    for k in ('stockConfigSha256','engineRoleSha256','engineIsolationSha256'):
        NEED(freeze.SHA.fullmatch(value[k]),'native_client_bootstrap_manifest_invalid')
    for k,name in (('probe','d50-metadata-probe.py'),('releaseOperator','bootstrap-trusted-registry.py')):
        d=value[k]
        NEED(set(d)=={'path','sha256'} and Path(d['path']).name==name,'native_client_bootstrap_tool_invalid')
        file_pin(Path(d['path']),d['sha256'])
    NEED(value['releaseOperator']=={'path':str(RELEASE_OPERATOR),'sha256':RELEASE_OPERATOR_SHA},'native_client_bootstrap_registry_operator_changed')
    file_pin(RELEASE_OPERATOR.with_name('registry-lookup.py'),RELEASE_LOOKUP_SHA)
    file_pin(u.CONFIG,value['stockConfigSha256'])
    if 'followOn' in value:bootstrap_followon.validate_grant(value['followOn'],value,u.load_config(u.CONFIG))
    return value

def sub(script,*args,timeout=300):
    return json.loads(u.command([sys.executable,'-B',script,*args],timeout=timeout))

def directory(p):
    p.mkdir(mode=0o700,parents=True,exist_ok=True)
    s=p.lstat()
    NEED(p.resolve()==p and stat.S_ISDIR(s.st_mode) and s.st_uid==0 and
         s.st_mode&0o077==0,'native_client_bootstrap_directory_untrusted')

def state(root,reason,*,live=None,scan=None,quota=None,held=False):
    detail={'contract':'rockingest.native-client-bootstrap-status.v1','checkedAt':u.now(),
            'reason':reason,'active':live,'candidateCommit':BBA,'candidatePlanSha256':PLAN,
            'scan':str(scan) if scan else None,'quota':quota,'automationPackagingPresent':(STAGE/'automation-qualified.json').is_file(),'nextTrigger':'next_daily_tick_or_normal_service_start'}
    u.dump(root/'status.json',detail)
    alerts={'quota':{'state':'held','provider':'openai','role':'pipeline',
                     'kind':'native_subscription_quota_reserve'}} if held else {}
    visibility=(quota or {}).get('visibility',{})
    if visibility.get('activeCatalogStatus')=='observed_authenticated_same_registered_generation':
        for model in visibility['missingCandidateModels']:
            alerts['model:'+model]={'state':'open','provider':'openai','role':'engine','kind':'native_model_missing_from_deployed_client',
                                   'detail':{'model':model}}
    elif visibility:alerts['catalogue']={'state':'held','provider':'openai','role':'engine','kind':'native_deployed_catalogue_unavailable'}
    decision={'nextState':{'alerts':alerts}}
    u.publish('blocked',reason,decision=decision)
    print(json.dumps({'state':'blocked','reason':reason},sort_keys=True))

def live_identity():
    active=u.CURRENT.resolve();commit,tree=u.active_identity(active)
    env=observe.env_current()
    NEED((commit,tree)==(env['ROCKINGEST_RELEASE_COMMIT'],env['ROCKINGEST_RELEASE_TREE']),
         'native_client_bootstrap_active_source_mismatch')
    image=u.command(['docker','inspect','--format','{{.Image}}','rockingest-engine-1']).decode().strip()
    NEED(freeze.IMAGE.fullmatch(image),'native_client_bootstrap_live_engine_unknown')
    result={'commit':commit,'tree':tree,'engineReference':env['ROCKINGEST_ENGINE_IMAGE'],
            'engineImageId':image,'automationReference':env['ROCKINGEST_AUTOMATION_IMAGE']}
    if commit==OLD:
        NEED((tree,result['engineReference'],image,result['automationReference'])==(OLD_TREE,BASE,BASE_ID,AUTO),
             'native_client_bootstrap_prior_live_changed')
    return active,result

def fresh_official(source,scan):
    original,ps=u.read(source/'ops/native-clients/pins.json')
    NEED(ps==PINS,'native_client_bootstrap_candidate_pins_changed')
    latest=scan/'official-latest.json';linux=scan/'official-linux.json';stamp=u.now()
    result=sub(u.CODE/'native_client_drift.py','resolve','--pins',source/'ops/native-clients/pins.json',
               '--latest-out',latest,'--linux-out',linux,'--now',stamp,timeout=300)
    a,ah=u.read(latest);b,bh=u.read(linux)
    NEED((ah,bh)==(result['latestSha256'],result['linuxSha256']),'native_client_bootstrap_official_receipts_changed')
    new=drift.propose_pins(original,a,b,ah,bh,drift.stamp(stamp))
    old=drift.provider_pins(original);next_=drift.provider_pins(new)
    changed=[p for p in sorted(old) if drift.immutable_provider(old[p])!=drift.immutable_provider(next_[p])]
    u.dump(scan/'official-disposition.json',{'currentCandidatePinsSha256':ps,'latestSha256':ah,
        'linuxSha256':bh,'changedProviders':changed,'candidateVersions':{p:x['version'] for p,x in old.items()},
        'officialVersions':{p:x['version'] for p,x in next_.items()}},immutable=True)
    return changed

def quota_projection(witness,manifest_,now):
    NEED(witness['contract']=='rockingest.parent.authenticated-model-and-quota-witness.v1' and
         witness['planSha256']==PLAN and witness['nativePinsSha256']==PINS and
         witness['engineRoleReceiptSha256']==manifest_['engineRoleSha256'] and
         witness['engineIsolationSha256']==manifest_['engineIsolationSha256'] and
         witness['modelCalls']==witness['usageResets']==0 and witness['removed'] is True and
         len(witness['accounts'])==1,'native_client_bootstrap_quota_scope_changed')
    account=witness['accounts'][0]
    NEED(account['provider']=='openai' and account['access']=='subscription','native_client_bootstrap_quota_scope_changed')
    ended=datetime.fromisoformat(account['endedAt']).timestamp()
    NEED(0<=now-ended<=120,'native_client_bootstrap_quota_stale')
    q=account['quota']
    windows=comparison.normalize_openai({'rateLimits':q['primaryLimit'] or None,'rateLimitsByLimitId':q['byLimit']},now)
    reserve=all(w['usedPercent']<70 and w['resetsAt']>now for w in windows)
    NEED(account['quotaReserveAvailable'] is reserve and
         witness['comparisonEligibility']['quotaReserveAvailable'] is reserve,
         'native_client_bootstrap_quota_disagrees')
    return {'reserveAvailable':reserve,'pressure':witness['comparisonEligibility']['pressureAdmissionPassed'],
            'windows':windows,'modelCalls':0,'usageResets':0,
            'candidateNativeCliVersion':witness.get('nativeCliVersion'),
            'candidateAccountRef':account.get('accountRef'),'candidateObservedAt':account['endedAt'],
            'candidateCredentialGenerationSha256':witness.get('credentialGenerationSha256'),
            'candidateCatalogSha256':account.get('catalogSha256'),
            'candidateModelIds':sorted({x['model'] for x in account.get('models',[])})}

from route_retry import no_calls_refusal

def observe_quota(root,m,scan):
    custody=root/'metadata-intent.json'
    if custody.exists():
        former,_=u.read(custody);p=Path(former['output'])
        NEED(p.parent==STAGE and p.name.startswith('d50-metadata-bootstrap-'),'native_client_bootstrap_metadata_custody_changed')
        closure,_=u.read(p/'closure.json')
        NEED(closure['contract']=='rockingest.native-metadata-probe-closure.v1' and closure['removed'] is True and
             closure['modelCalls']==closure['usageResets']==0,'native_client_bootstrap_metadata_unsettled')
        custody.unlink()
    target=STAGE/('d50-metadata-bootstrap-'+scan.name)
    u.dump(custody,{'output':str(target)},immutable=True)
    try:
        result=sub(Path(m['probe']['path']),'host','--self-sha',m['probe']['sha256'],
                   '--engine-role-sha',m['engineRoleSha256'],'--engine-isolation-sha',m['engineIsolationSha256'],
                   '--output',target,timeout=300)
    except ValueError:
        # A returned no-output dispatch is provably pre-peer in this exact
        # probe; a timeout/unknown process is not.
        if not target.exists():custody.unlink()
        raise
    p=Path(result['witnessPath'])
    NEED(p.parent==target and p.name in ('witness.json','observed-not-admitted.json'),'native_client_bootstrap_witness_scope_changed')
    witness=json.loads(file_pin(p,result['witnessSha256']))
    closure=json.loads(file_pin(target/'closure.json',witness['closureSha256']))
    NEED(closure['removed'] is True and closure['modelCalls']==closure['usageResets']==0,'native_client_bootstrap_metadata_unsettled')
    q=quota_projection(witness,m,time.time())
    u.dump(scan/'metadata.json',{'witnessPath':str(p),'witnessSha256':result['witnessSha256'],'quota':q},immutable=True)
    custody.unlink()
    return q

def read_prior_catalogue(scan,live,quota):
    """Normal stock metadata-only role on exact actual prior live engine."""
    import importlib.util
    spec=importlib.util.spec_from_file_location('bootstrap_prior_catalogue',u.CODE/'route-qualify.py')
    route=importlib.util.module_from_spec(spec);spec.loader.exec_module(route)
    NEED(live['commit']==OLD and live['engineImageId']==BASE_ID and
         quota['candidateAccountRef']=='d50de3f75a7f','native_client_bootstrap_prior_catalogue_scope_changed')
    public,private=route.assigned(route.registry())
    account=next(a for a in public['enabledAccounts'] if a['accountRef']==quota['candidateAccountRef'])
    NEED(account['provider']=='openai' and account['accessType']=='subscription' and
         account['credentialGenerationSha256']==quota['candidateCredentialGenerationSha256'],
         'native_client_bootstrap_catalogue_generation_changed')
    selected=[a for a in private['registeredAccounts'] if a['accountRef']==account['accountRef']]
    NEED(len(selected)==1 and selected[0]['enabled'] is True,'native_client_bootstrap_prior_catalogue_scope_changed')
    scope={**public,'accounts':[],'registeredAccounts':selected,'assignedRoutes':[]}
    scope_path=scan/'prior-catalogue-private.json';route.save(scope_path,scope)
    observed=route.run_role(scan,'engine',live['engineImageId'],scope_path,scope,metadata_only=True)
    NEED(observed['providerCalls']==0 and not observed['routes'] and not observed['unavailableRoutes'],
         'native_client_bootstrap_prior_catalogue_dispatch_changed')
    latest,_=route.assigned(route.registry())
    NEED(latest['assignmentSha256']==public['assignmentSha256'],'native_client_bootstrap_catalogue_generation_changed')
    NEED(len(observed['catalogs'])==1,'native_client_bootstrap_prior_catalogue_unavailable')
    cat=observed['catalogs'][0]
    NEED(cat['accountRef']==account['accountRef'] and cat['source']=='subscription_client' and
         cat['credentialGenerationSha256']==account['credentialGenerationSha256'] and cat['complete'] is True and
         cat['accountBinding']=='registered_credential_login_confirmed' and
         freeze.digest(cat['models'])==cat['catalogSha256'],'native_client_bootstrap_prior_catalogue_unproven')
    checked=datetime.fromisoformat(cat['checkedAt']).timestamp()
    candidate_checked=datetime.fromisoformat(quota['candidateObservedAt']).timestamp()
    NEED(0<=time.time()-checked<=120 and 0<=time.time()-candidate_checked<=300,
         'native_client_bootstrap_prior_catalogue_stale')
    u.dump(scan/'prior-catalogue.json',cat,immutable=True)
    return {'activeCatalogStatus':'observed_authenticated_same_registered_generation','activeCatalogSha256':cat['catalogSha256'],
            'activeModelIds':sorted({m['model'] for m in cat['models']}),
            'missingCandidateModels':sorted(set(quota['candidateModelIds'])-{m['model'] for m in cat['models']})}

def registry_public():
    import importlib.util
    spec=importlib.util.spec_from_file_location('bootstrap_route_registry',u.CODE/'route-qualify.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    public,_=module.assigned(module.registry())
    return public

def advance(root,m,source,scan,config,identity):
    """Use the exact normal two-role gates and no model assignment change."""
    operator=Path(m['releaseOperator']['path'])
    def stock(phase,*args,timeout=600):
        return sub(operator,phase,'--root',STAGE,'--plan-sha',PLAN,*args,timeout=timeout)
    if not (STAGE/'automation-qualified.json').is_file():return 'bootstrap_automation_packaging_pending'
    packaging=STAGE/'qualification.json'
    if not packaging.exists():
        with u.board(freeze.digest([identity,'packaging']),900),u.work_lane.heavy_slot():stock('qualify')
    qual,qsha=u.read(packaging)
    NEED(qual['planSha256']==PLAN and qual['retiredProcessingRemainOff'] is True and
         set(qual['roles'])=={'engine','automation'},'native_client_bootstrap_packaging_unbound')
    isolation=STAGE/'isolation-qualification.json'
    if not isolation.exists():
        with u.board(freeze.digest([identity,'isolation']),900),u.work_lane.heavy_slot():
            sub(u.CODE/'isolate.py','host','--root',STAGE,'--plan-sha',PLAN,'--qualification',packaging,
                '--qualification-sha',qsha,'--source',source,timeout=900)
    proof,psha=u.read(isolation)
    NEED(proof['passed'] is True and proof['providerCalls']==0 and proof['qualificationSha256']==qsha,
         'native_client_bootstrap_isolation_unbound')
    custody=root/'route-intent.json'
    if custody.exists():
        c,_=u.read(custody);attempt=Path(c['path'])
        NEED(attempt.parent==STAGE and attempt.name.startswith('bootstrap-route-') and c['qualificationSha256']==qsha,
             'native_client_bootstrap_route_custody_changed')
        if not (attempt/'route-qualification.json').is_file():
            if no_calls_refusal(attempt,PLAN,qsha):custody.unlink()
            else:return 'bootstrap_route_dispatch_unsettled_or_partially_spent'
    if not custody.exists():
        attempt=STAGE/('bootstrap-route-'+scan.name)
        directory(attempt)
        u.dump(attempt/'isolation-qualification.json',proof,immutable=True)
        NEED(sha256((attempt/'isolation-qualification.json').read_bytes()).hexdigest()==psha,
             'native_client_bootstrap_isolation_bytes_changed')
        u.work_lane.preflight()
        u.dump(custody,{'path':str(attempt),'qualificationSha256':qsha},immutable=True)
        try:
            sub(u.CODE/'route-qualify.py','host','--root',attempt,'--plan-sha',PLAN,'--qualification',packaging,
                '--qualification-sha',qsha,timeout=30000)
        except ValueError:
            if no_calls_refusal(attempt,PLAN,qsha):custody.unlink();return 'bootstrap_route_quota_deferred_zero_dispatch'
            raise
    route_path=attempt/'route-qualification.json';route,rsha=u.read(route_path)
    NEED(route['contract']=='rockingest.native-client-route-qualification.v1' and route['passed'] is True and
         (route['planSha256'],route['qualificationSha256'],route['isolationSha256'])==(PLAN,qsha,psha),
         'native_client_bootstrap_route_unbound')
    bench=attempt/'benchmark-qualification.json'
    sub(u.CODE/'benchmark-qualify.py','--root',attempt,'--plan-sha',PLAN,
        '--qualification-sha',qsha,'--route-evidence',route_path,'--route-sha',rsha,
        '--client-only-initial-release',timeout=120)
    _,bsha=u.read(bench)
    approval=STAGE/'approval.json'
    asha=u.dump(approval,{'contract':'rockingest.native-client-release-approval.v1','planSha256':PLAN,
        'qualificationSha256':qsha,'accepted':True,'routeEvidence':{'path':str(route_path),'sha256':rsha},
        'benchmarkEvidence':{'path':str(bench),'sha256':bsha}},immutable=True)
    import release as validator
    validator.validate_route_evidence(route,PLAN,qsha,qual)
    public=registry_public()
    NEED(public['assignmentSha256']==route['assignmentSha256'] and public['settingsRevision']==route['settingsRevision'] and
         public['assignedRoutes']==route['assignedRoutes'],'native_client_bootstrap_assignment_changed')
    validator.validate_benchmark_evidence(u.read(bench)[0],rsha,PLAN,qsha,route)
    u.control_clear(Path(config['controlDir']))
    NEED(u.git(source,'ls-remote','--exit-code','origin','refs/heads/main')==BBA+'\trefs/heads/main',
         'native_client_bootstrap_authenticated_main_changed')
    if (STAGE/'active-intent.json').exists():
        return 'bootstrap_promotion_intent_unsettled'
    with u.board(freeze.digest([identity,'activation']),2400):
        u.work_lane.preflight()
        u.control_clear(Path(config['controlDir']))
        NEED(registry_public()['assignmentSha256']==route['assignmentSha256'],
             'native_client_bootstrap_assignment_changed')
        NEED(freeze.status()['state']=='clear','native_client_bootstrap_formal_qualification_active')
        promoted=stock('promote','--qualify-sha',qsha,'--approval',approval,'--approval-sha',asha,timeout=1800)
        NEED(promoted['contract']=='rockingest.native-client-direct-release.v1' and
             promoted['automaticUnitsRemainRetired'] is True and promoted['schemaMigration'] is False and
             promoted['approvalSha256']==asha and freeze.SHA.fullmatch(promoted['stockActiveReceiptSha256']),
             'native_client_bootstrap_promotion_unconfirmed')
        try:
            after=stock('verify','--qualify-sha',qsha)
            NEED(after['activationState']=='candidate_active' and
                 after['stockActiveReceiptSha256']==promoted['stockActiveReceiptSha256'],
                 'native_client_bootstrap_promotion_unconfirmed')
        except (ValueError,OSError,KeyError,subprocess.TimeoutExpired):
            # Only after a SETTLED promotion response. The stock rollback
            # independently requires actual candidate active + prior receipt.
            restored=stock('rollback','--qualify-sha',qsha,'--approval',approval,'--approval-sha',asha,timeout=1800)
            after=stock('verify','--qualify-sha',qsha)
            NEED(after['activationState']=='rollback_active' and
                 restored['stockActiveReceiptSha256']==after['stockActiveReceiptSha256'],
                 'native_client_bootstrap_rollback_unconfirmed')
            u.dump(root/'rollback.json',after,immutable=True)
            return 'bootstrap_candidate_verification_failed_rolled_back'
    u.dump(root/'activation.json',after,immutable=True)
    return 'bootstrap_clients_active_followon_controller_pending'

def tick(root,m,config):
    if freeze.status()['state']!='clear':
        return state(root,'bootstrap_formal_qualification_active')
    active,live=live_identity()
    plan=json.loads(file_pin(STAGE/'plan.json',PLAN))
    source=Path(plan['sourcePath'])
    NEED(u.checkout(source)==(BBA,TREE) and u.git(source,'remote','get-url','origin')==u.PUBLIC_ORIGIN,
         'native_client_bootstrap_candidate_source_changed')
    scan=root/('scan-'+str(time.time_ns()));directory(scan)
    changed=fresh_official(source,scan)
    main=u.git(source,'ls-remote','--exit-code','origin','refs/heads/main')
    NEED(re.fullmatch(r'[a-f0-9]{40}\trefs/heads/main',main),'native_client_bootstrap_remote_main_unknown')
    u.dump(scan/'source-disposition.json',{'active':live,'publishedMain':main.split()[0],
        'candidateCommit':BBA,'changedOfficialProviders':changed},immutable=True)
    def report(reason,quota=None,held=False):state(root,reason,live=live,scan=scan,quota=quota,held=held)
    follow=m.get('followOn')
    if live['commit']==BBA or follow and live['commit']==follow['targetCommit']:
        if follow and live['commit']==follow['targetCommit']:
            if bootstrap_followon.run(root,m,config,live):
                report('bootstrap_successor_active_latest_pin_refresh_pending')
                return True
        # A normal stock verification, never proof-by-configured-tag.
        q,qs=u.read(STAGE/'qualification.json')
        value=sub(Path(m['releaseOperator']['path']),'verify','--root',STAGE,'--plan-sha',PLAN,'--qualify-sha',qs)
        NEED(value['activationState']=='candidate_active','native_client_bootstrap_candidate_activation_unconfirmed')
        if follow:
            if bootstrap_followon.run(root,m,config,live):
                report('bootstrap_successor_active_latest_pin_refresh_pending')
                return True
        return report('bootstrap_clients_active_followon_controller_pending')
    if live['commit']!=OLD:return report('bootstrap_active_source_changed_waiting_normal_controller')
    if main!=BBA+'\trefs/heads/main':return report('bootstrap_authenticated_main_changed')
    u.control_clear(Path(config['controlDir']))
    if freeze.status()['state']!='clear':return report('bootstrap_formal_qualification_active')
    # Stock host freeze fence guards the legacy deploy (old deploy.py predates
    # the new activation fence). Do not take the heavy lock around stock probe
    # or promote; they acquire that lane themselves. The real board is shared.
    identity=sha256(str(scan).encode()).hexdigest()
    with freeze.host_lock(),freeze.database_lease():
        NEED(freeze.status()['state']=='clear','native_client_bootstrap_formal_qualification_active')
        host=u.run('board-relay.py','observe','--attempt',freeze.digest([identity,'workstation']),timeout=660)
        NEED(host['state']=='observed' and host['observation']['host']=='fedora' and
             host['observation']['accountIdentityBinding']=='not_proven','native_client_bootstrap_workstation_unknown')
        u.dump(scan/'workstation.json',host['observation'],immutable=True)
        with u.board(freeze.digest([identity,'metadata']),600):quota=observe_quota(root,m,scan)
        # The active role's image is independently witnessed. Candidate and
        # workstation catalogues are separate observations, not evidence of
        # an active upgrade or same-account workstation entitlements.
        try:prior=read_prior_catalogue(scan,live,quota)
        except (ValueError,OSError,RuntimeError,KeyError,StopIteration,subprocess.TimeoutExpired):
            prior={'activeCatalogStatus':'fresh_authenticated_catalogue_unavailable','missingCandidateModels':[]}
        visibility={**prior,'activeEngineImageId':live['engineImageId'],
            'candidateEngineRoleSha256':m['engineRoleSha256'],'candidateCatalogSha256':quota['candidateCatalogSha256'],
            'candidateNativeCliVersion':quota['candidateNativeCliVersion'],'candidateModelIds':quota['candidateModelIds'],
            'workstationAccountIdentityBinding':'not_proven','workstationHost':'fedora'}
        u.dump(scan/'visibility.json',visibility,immutable=True)
        quota['visibility']=visibility
        if changed:
            quota['newerOfficialProviders']=changed
            quota['firstCandidateDisposition']='approved_staged_predecessor' if follow else 'latest_successor_not_approved'
        if not quota['reserveAvailable']:return report('bootstrap_candidate_quota_reserve_held',quota,True)
        if changed and not follow:return report('bootstrap_official_pin_drift_requires_successor',quota)
        if quota['pressure'] is not True:return report('bootstrap_candidate_pressure_deferred',quota)
        result=advance(root,m,source,scan,config,identity)
        if result=='bootstrap_clients_active_followon_controller_pending':live=live_identity()[1]
        report(result,quota,result=='bootstrap_route_quota_deferred_zero_dispatch')
    # BBA is now actual, and the old adapter/freeze lease is CLOSED. R5
    # activation acquires its own normal activation fence, never recursively.
    if result=='bootstrap_clients_active_followon_controller_pending' and follow:
        if bootstrap_followon.run(root,m,config,live):
            live=live_identity()[1]
            report('bootstrap_successor_active_latest_pin_refresh_pending',quota)
            return True

def normal_handoff():
    active,live=live_identity()
    script=active/'ops/native-clients/update.py'
    # The transition is based on actual deployed source and exact executable,
    # not an expected future source version or current Git branch.
    if live['commit'] in (OLD,BBA) or not script.is_file():return None
    if script.read_bytes()!=(u.CODE/'update.py').read_bytes():return None
    for path in u.CODE.iterdir():
        if not path.is_file() or path.suffix not in ('.py','.mjs'):continue
        if path.name.startswith('test_') or path.name=='bootstrap-update.py':continue
        target=script.parent/path.name
        if not target.is_file() or target.read_bytes()!=path.read_bytes():return None
    try:
        NEED(u.git(active,'ls-remote','--exit-code',u.PUBLIC_ORIGIN,'refs/heads/main')==live['commit']+'\trefs/heads/main',
             'native_client_bootstrap_handoff_main_changed')
    except ValueError:return None
    return script

def run(m):
    u.ROOT.mkdir(mode=0o700,parents=True,exist_ok=True)
    root=u.ROOT/'bootstrap';directory(root)
    config=u.load_config(u.CONFIG)
    try:
        handoff_ready='followOn' not in m or (bootstrap_followon.stage_path(m['followOn'])/'daily-installed.json').is_file()
        script=normal_handoff() if handoff_ready else None
    except (ValueError,OSError,KeyError):script=None
    if script:
        os.execv(sys.executable,[sys.executable,'-B',str(script),'--config',str(u.CONFIG)])
    with u.LOCK.open('ab') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return
        try:handoff=tick(root,m,config)
        except Exception as e:
            code=str(e) if isinstance(e,ValueError) and re.fullmatch(r'native_client_[a-z0-9_-]{1,100}',str(e)) else 'native_client_bootstrap_unconfirmed_failure'
            state(root,code)
            raise SystemExit(1) from None
    if handoff:
        script=normal_handoff()
        NEED(script is not None,'native_client_followon_handoff_source_unconfirmed')
        os.execv(sys.executable,[sys.executable,'-B',str(script),'--config',str(u.CONFIG)])

def install(path,pin,enable,previous_pin=None):
    destdir=Path('/etc/systemd/system')
    normal=(u.CODE/SERVICE).read_text()
    args=[str(Path(__file__).resolve()),'run','--manifest',str(path),'--manifest-sha',pin]
    NEED(all(re.fullmatch(r'[A-Za-z0-9_./-]+',x) for x in args),'native_client_bootstrap_unsafe_unit_arg')
    service=normal.replace('ExecStart=', '# Original ExecStart=',1)
    service=service.replace('[Service]\n','[Service]\nExecStart=/usr/bin/python3 -B '+' '.join(args)+'\n',1)
    allowed={normal.encode(),service.encode()}
    if previous_pin:
        NEED(freeze.SHA.fullmatch(previous_pin),'native_client_bootstrap_previous_manifest_pin_invalid')
        active=u.command(['systemctl','show',SERVICE,'--property=ActiveState','--value']).decode().strip()
        NEED(active in ('inactive','failed'),'native_client_bootstrap_previous_service_in_flight')
        allowed.add(service.replace('--manifest-sha '+pin,'--manifest-sha '+previous_pin).encode())
    units=((SERVICE,service.encode(),allowed),
           (TIMER,(u.CODE/TIMER).read_bytes(),{(u.CODE/TIMER).read_bytes()}))
    for name,body,allowed in units:
        target=destdir/name
        if target.exists() or target.is_symlink():
            NEED(not target.is_symlink() and target.stat().st_uid==0 and target.read_bytes() in allowed,
                 'native_client_bootstrap_foreign_systemd_unit')
    for name,body,_ in units:
        target=destdir/name
        if target.is_file() and target.read_bytes()==body:continue
        fd,tmp=tempfile.mkstemp(prefix='.rockingest-native-bootstrap-',dir=destdir)
        try:
            with os.fdopen(fd,'wb') as f:f.write(body);f.flush();os.fsync(f.fileno());os.fchmod(f.fileno(),0o644)
            os.replace(tmp,target)
        finally:
            if os.path.exists(tmp):os.unlink(tmp)
    u.command(['systemctl','daemon-reload'])
    if enable:u.command(['systemctl','enable','--now',TIMER])

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('action',choices=('install','run','board-check'))
    p.add_argument('--manifest',type=Path,required=True);p.add_argument('--manifest-sha',required=True);p.add_argument('--enable',action='store_true');p.add_argument('--previous-manifest-sha')
    a=p.parse_args();NEED(os.geteuid()==0,'native_client_bootstrap_root_required');os.umask(0o077)
    m=manifest(a.manifest,a.manifest_sha)
    if a.action=='install':install(a.manifest,a.manifest_sha,a.enable,a.previous_manifest_sha)
    elif a.action=='board-check':
        root=u.ROOT/'bootstrap';directory(root)
        ident=freeze.digest(['bootstrap-board-check',u.now()])
        end=(datetime.now(timezone.utc)+__import__('datetime').timedelta(minutes=3)).isoformat()
        acquire=u.run('board-relay.py','acquire','--attempt',ident,'--expected-end',end,timeout=660)
        NEED(acquire['contract']=='rockingest.native-client-board-lease.v1' and acquire['state']=='acquired' and acquire['attemptId']==ident and freeze.SHA.fullmatch(acquire['boardLineSha256']),'native_client_bootstrap_board_acquire_unconfirmed')
        receipt=root/('board-check-'+ident);directory(receipt)
        u.dump(receipt/'acquired.json',acquire,immutable=True)
        release=u.run('board-relay.py','release','--attempt',ident,'--outcome','completed',timeout=660)
        NEED(release['contract']=='rockingest.native-client-board-lease.v1' and release['state']=='released' and release['attemptId']==ident and freeze.SHA.fullmatch(release['boardLineSha256']),
             'native_client_bootstrap_board_release_unconfirmed')
        u.dump(receipt/'released.json',release,immutable=True)
        print(json.dumps({'receiptDirectory':str(receipt),'attemptId':ident,'acquiredAndReleased':True}))
    else:run(m)
if __name__=='__main__':main()
