#!/usr/bin/env python3
"""Index exact activated native role receipts for the registered daily checker.

No image build, role startup, provider call, settings/DB access or activation.
The index is a retained immutable receipt, NOT a substitute for live proof.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess

STATE=Path('/var/lib/topomare/rockingest/native-clients')
STAGES=Path('/srv/topomare-hot/staging')
CURRENT=Path('/opt/topomare/rockingest/direct-current')
ENV=Path('/etc/topomare/rockingest/direct-releases/current.env')
STOCK=Path('/var/lib/topomare/rockingest/direct-release')
HEX=re.compile(r'[0-9a-f]{64}\Z')
OID=re.compile(r'[0-9a-f]{40}\Z')
IMAGE=re.compile(r'sha256:[0-9a-f]{64}\Z')
REF=re.compile(r'169\.254\.74\.1:5055/topomare/rockingest-(?:engine|automation)-qualified@sha256:[0-9a-f]{64}\Z')
ROLES=('engine','automation')
FIRST_COMMIT='bba46bfd710fec762443a732e4550e288cc1377d'
FIRST_STAGE=STAGES/'rockingest-native-release-bba46bfd-v10'
V9_CACHE_STAGE=STAGES/'rockingest-native-release-bba46bfd-v9'
API_REF=re.compile(r'169\.254\.74\.1:5055/topomare/rockingest-api-qualified@sha256:[0-9a-f]{64}\Z')

def need(value,reason):
    if not value:raise ValueError(reason)

def digest(raw):return hashlib.sha256(raw).hexdigest()

def native_build_role_matches(role,observed):
    # Real stock native package name is auto_patch. Retain the previously
    # accepted external automation receipt alias, only under its exact
    # immutable image/UID/provider roster verification; never cross roles.
    return (role=='engine' and observed=='engine' or
            role=='automation' and observed in ('auto_patch','automation'))


def direct(path,expected=None,*,uid=0,cap=4*1024*1024):
    path=Path(path);st=path.lstat()
    need(path.is_absolute() and path.resolve()==path and stat.S_ISREG(st.st_mode) and st.st_uid==uid and not st.st_mode&0o022
         and 0<st.st_size<=cap and st.st_nlink==1,'native_role_index_untrusted_file')
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
    with os.fdopen(fd,'rb') as f:
        opened=os.fstat(f.fileno());need((st.st_dev,st.st_ino,st.st_size)==(opened.st_dev,opened.st_ino,opened.st_size),'native_role_index_file_changed')
        raw=f.read(cap+1)
    need(len(raw)==st.st_size and (expected is None or HEX.fullmatch(expected) and digest(raw)==expected),'native_role_index_receipt_changed')
    return raw

def json_file(path,expected=None,*,uid=0):
    raw=direct(path,expected,uid=uid)
    return json.loads(raw),raw

def private_dir(path,uid):
    st=path.lstat()
    need(path.is_absolute() and path.resolve()==path and stat.S_ISDIR(st.st_mode) and st.st_uid==uid and stat.S_IMODE(st.st_mode)==0o700,'native_role_index_directory_untrusted')

def index_directory(manifest,state=STATE,uid=0):
    # The registered bootstrap and common loader require these sibling docs.
    base=manifest.parent.parent
    need(base.parent==state and re.fullmatch(r'registered-daily-v[1-9][0-9]{0,2}',base.name) and manifest==base/'registered/manifest.json','native_role_index_manifest_not_canonical')
    private_dir(state,uid);private_dir(base,uid);private_dir(manifest.parent,uid)
    m,_=json_file(manifest,uid=uid)
    need(m['contract']=='rockingest.native-client-benchmark-runner.v1' and set(m['cases'])=={'catalog-photo','source-number','grade-systems','approach-proof','legend-cliff','historical-sheet'},'native_role_index_manifest_invalid')
    r,_=json_file(manifest.with_name('corpus-registration.json'),m['corpus'],uid=uid)
    # Stable immutable index across separately versioned reviewed corpora.
    root=state/'qualified-images'
    need(r['contract']=='rockingest.registered-engineering-corpus.v1' and r['qualifiedImagesRoot']==str(root) and
         {k:v['caseSha256'] for k,v in r['cases'].items()}==m['cases'],'native_role_index_registration_invalid')
    private_dir(root,uid)
    return root

def read_environment(path,uid):
    env={}
    for line in direct(path,uid=uid).decode().splitlines():
        if not line or line.startswith('#'):continue
        key,sep,value=line.partition('=');need(sep and key not in env,'native_role_index_live_environment_invalid')
        env[key]=value
    return env

def inspect(kind,value):
    # Only exact named active engine or immutable already-cached role.
    argv=['docker',kind,'inspect',value,'--format','{{json .}}']
    result=subprocess.run(argv,capture_output=True,timeout=15)
    need(result.returncode==0 and 0<len(result.stdout)<=1024*1024,'native_role_index_runtime_unavailable')
    return json.loads(result.stdout)

# The first package release alternatively accepts the actual independently
# verified hosted artifact when local cached export was stopped by pressure.
HOSTED_PIN='b9c4a834f717540c96bd94656a5ce17354a976ea315f20181f63df2935363431'
HOSTED_WORKFLOW_REF='Batestinha/rockingest/.github/workflows/native-client-hosted-payload.yml@refs/heads/qualification/native-client-hosted-payload-bba46bfd'
HOSTED_SOURCE='579756f596207b1816e81c950b16b6c37e0f5891'
HOSTED_TREE='2ec86948c6a0d14e98f03abe95f43bc74ab00c02'
HOSTED_INSTALLER='3cd2120c442e46e9675ca5b4f6ce9de6e6f08fe9b5337f2eefed1b39fdf4f9a2'
HOSTED_ORIGIN='bd1e85cfaf6f68da34af3d5b3a5cf208db3f0f5365e8bff936dd1a3a91c00771'
HOSTED_STOCK_STDOUT='8e4cb6fe7992fd03a4d492a1bb89474817a319cbb1fd803f52328998dd94391a'
HOSTED_FAILED={'engine-stream-exit.json':'8b5e046e8579ab4eec2ec78f372d919a9c49b23ef831e88a457c364ef1f43860',
               'engine-stream-progress.jsonl':'6562a6f6f3add4af2bcfeb69fde102efa479cfef9e0aabd977c38a501adb0e23',
               'parent-v10b-stream.log':'b75013ad3bc53f64a4f9068771ae8ce6c8131300cbe18fccc2adba5be8e47301'}
def hosted_publication(stage,roles,*,uid=0,expected=None,engine_image=None,source_commit=FIRST_COMMIT):
    need(stage.name==FIRST_STAGE.name and source_commit==FIRST_COMMIT,'native_role_index_hosted_stage_scope')
    scope=stage/'hosted-native-package';private_dir(scope,uid)
    role=roles['engine'];build=role['buildReceipt']
    pub,praw=json_file(stage/'engine-hosted-publication.json',role['hostedPublicationSha256'],uid=uid)
    manifest,mraw=json_file(scope/'native-client-payload.json',pub['hostedManifestSha256'],uid=uid)
    authority,araw=json_file(scope/'artifact-admission.json',pub['artifactAdmissionSha256'],uid=uid)
    verification,vraw=json_file(scope/'independent-verification.json',pub['independentVerificationSha256'],uid=uid)
    layer=manifest['layer'];r=manifest['runner'];s=manifest['source'];n=manifest['node']
    need(role['provenance']=='hosted_stock_package' and 'cacheVertex' not in role and 'cacheGraphBinding' not in role and
         role['commit']==source_commit and build['pinSha256']==HOSTED_PIN and manifest['contract']=='rockingest.hosted-native-client-payload.v1' and manifest['role']=='engine' and
         s=={'repository':'Batestinha/rockingest','commit':HOSTED_SOURCE,'tree':HOSTED_TREE,'installerSha256':HOSTED_INSTALLER,'pinsSha256':build['pinSha256']} and
         n=={'reference':'docker.io/library/node@sha256:a05717adfe7289e2a0fa36a694dc430a510adab6467c7036e51551198935abef',
             'imageId':'sha256:37d261af2f28c985300159907b3575517a8d9f1f2f59a64d9c35d61dab65d030','platform':'linux/amd64'} and
         set(authority)=={'contract','repository','headSha','runId','runAttempt','workflow','workflowRef','job','artifactId','artifactName','artifactDigest','manifestSha256','status'} and
         authority['contract']=='rockingest.hosted-native-client-artifact-admission.v1' and authority['status']=='success' and
         r['job']=='engine-payload' and r['workflow']=='Native client hosted payload (engine)' and r['workflowRef']==HOSTED_WORKFLOW_REF and
         r['runnerOS']=='Linux' and r['runnerArch']=='X64' and
         all(type(v) is int and v>0 for v in (r['runId'],r['runAttempt'],authority['artifactId'])) and
         authority['repository']==s['repository'] and authority['headSha']==s['commit'] and
         all(authority[k]==r[k] for k in ('runId','runAttempt','job','workflow','workflowRef')) and
         authority['manifestSha256']==digest(mraw) and IMAGE.fullmatch(authority['artifactDigest']) and
         authority['artifactName']==f"native-client-engine-payload-{r['runId']}-{r['runAttempt']}" and
         manifest['stock']['stdoutSha256']==HOSTED_STOCK_STDOUT,'native_role_index_hosted_artifact_changed')
    need(layer['mediaType']=='application/vnd.oci.image.layer.v1.tar+gzip' and
         type(layer['size']) is int and 0<layer['size']<=3*1024**3 and type(layer['uncompressedBytes']) is int and 0<layer['uncompressedBytes']<=7*1024**3 and
         layer['verifiedLayer']['compressedBytes']==layer['size'] and layer['verifiedLayer']['uncompressedBytes']==layer['uncompressedBytes'] and
         type(layer['verifiedLayer']['members']) is int and 0<layer['verifiedLayer']['members']<=75000 and
         HEX.fullmatch(layer['memberSha256']) and HEX.fullmatch(manifest['stock']['receiptFileSha256']) and HEX.fullmatch(manifest['stock']['runtimeSha256']) and
         layer['verifiedLayer']['buildReceiptSha256']==manifest['stock']['receiptFileSha256'],'native_role_index_hosted_layer_shape_changed')
    need(verification['contract']=='rockingest.hosted-native-independent-verification.v1' and verification['provenance']=='hosted_stock_package' and
         verification['manifestSha256']==digest(mraw) and verification['artifactAdmissionSha256']==digest(araw) and
         verification['descriptor']=={k:layer[k] for k in ('mediaType','digest','size')} and verification['diffId']==layer['diffId'] and
         verification['verifiedLayer']==layer['verifiedLayer'] and verification['stockStdoutSha256']==HOSTED_STOCK_STDOUT and
         verification['stockReceiptSha256']==manifest['stock']['receiptFileSha256'] and verification['stockRuntimeSha256']==manifest['stock']['runtimeSha256'] and
         verification['stockVerifierSha256']=='44c6228003e408b4ccda7f3e23cfeb26bedb7bad541707b0a510d1dcfd3412aa' and
         verification['memberRosterSha256']==layer['memberSha256'] and verification['buildKitImageReceiptCreated'] is False and
         verification['priorFailureSha256']==HOSTED_FAILED and verification['priorRecoveryOriginSha256']==HOSTED_ORIGIN,'native_role_index_hosted_verification_changed')
    direct(stage/'recovery-origin.json',HOSTED_ORIGIN,uid=uid)
    for name,pin in HOSTED_FAILED.items():direct(stage/name,pin,uid=uid)
    need(pub['contract']=='rockingest.native-client-hosted-oci-publication.v1' and pub['provenance']=='hosted_stock_package' and
         pub['buildKitImageReceiptCreated'] is False and pub['priorRecoveryOriginSha256']==HOSTED_ORIGIN and pub['priorFailureSha256']==HOSTED_FAILED and
         'cacheVertex' not in pub and 'cacheGraphBinding' not in pub and pub['sourceCommit']==source_commit and
         pub['containerimage.digest']==role['reference'].rsplit('@',1)[1] and pub['runtimeConfigDigest']==role['imageId'] and
         pub['targetTag']=='169.254.74.1:5055/topomare/rockingest-engine-qualified:native-clients-'+source_commit[:16] and
         pub['baseLayerCount']==15 and IMAGE.fullmatch(pub['payloadLayerDigest']) and IMAGE.fullmatch(pub['payloadDiffId']) and
         pub['payloadLayerDigest']==layer['digest'] and pub['payloadDiffId']==layer['diffId'] and pub['verified']==verification['verifiedLayer'] and
         pub['verified']['buildReceiptSha256']==build['buildReceiptSha256'] and
         pub['verified']['executables']=={k:v['sha256'] for k,v in build['providerPackages'].items()} and
         role['hostedManifestSha256']==digest(mraw) and role['artifactAdmissionSha256']==digest(araw) and role['independentVerificationSha256']==digest(vraw),
         'native_role_index_hosted_publication_role_changed')
    if engine_image is not None:
        layers=engine_image['RootFS']['Layers']
        need(engine_image['Id']==role['imageId'] and len(layers)==16 and layers[-1]==pub['payloadDiffId'],'native_role_index_hosted_actual_layer_changed')
    pins={'initialHostedPublicationSha256':digest(praw),'initialHostedManifestSha256':digest(mraw),
          'initialHostedArtifactAdmissionSha256':digest(araw),'initialHostedVerificationSha256':digest(vraw)}
    if expected is not None:need(all(expected.get(k)==v for k,v in pins.items()),'native_role_index_hosted_prior_pin_changed')
    return pins

def v10_publication(stage,roles,*,uid=0,expected=None,engine_image=None,source_commit=FIRST_COMMIT):
    """Bind actual V10 streamed OCI publication to its normal qualified role.

    V9 was a failed export/cache source, never an activated package role.
    Only small retained receipts are reopened; the previously verified large
    gzip checkpoint is not read a second time during role indexing.
    """
    if roles['engine'].get('provenance')=='hosted_stock_package':
        return hosted_publication(stage,roles,uid=uid,expected=expected,engine_image=engine_image,source_commit=source_commit)
    need(stage.name==FIRST_STAGE.name,'native_role_index_not_actual_v10_stage')
    pub,praw=json_file(stage/'engine-stream-publication.json',expected.get('initialStreamPublicationSha256') if expected else None,uid=uid)
    cp,craw=json_file(stage/'native-layer-checkpoint.json',pub['checkpointSha256'],uid=uid)
    receipt,rraw=json_file(stage/'engine-stream-receipt.json',pub['buildStreamReceiptSha256'],uid=uid)
    role=roles['engine'];build=role['buildReceipt']
    need(role['commit']==source_commit and pub['contract']=='rockingest.native-client-streamed-oci-publication.v1' and
         pub['provenance']=='verified_streamed_oci_package' and pub['buildKitImageReceiptCreated'] is False and
         pub['sourceCommit']==source_commit and pub['containerimage.digest']==role['reference'].rsplit('@',1)[1] and
         pub['runtimeConfigDigest']==role['imageId'] and pub['targetTag']=='169.254.74.1:5055/topomare/rockingest-engine-qualified:native-clients-'+source_commit[:16] and
         pub['baseLayerCount']==15 and IMAGE.fullmatch(pub['payloadLayerDigest']) and IMAGE.fullmatch(pub['payloadDiffId']) and
         pub['verified']['buildReceiptSha256']==build['buildReceiptSha256'] and
         pub['verified']['executables']=={k:v['sha256'] for k,v in build['providerPackages'].items()},
         'native_role_index_v10_publication_role_changed')
    need(cp['contract']=='rockingest.streamed-native-layer-checkpoint.v1' and cp['buildStreamReceiptSha256']==digest(rraw) and
         cp['compressedSha256']==pub['payloadLayerDigest'] and cp['diffId']==pub['payloadDiffId'] and
         cp['size']==pub['verified']['compressedBytes'] and
         Path(cp['gzipPath']).parent==stage and receipt['contract']=='rockingest.native-client-cache-stream.v1' and
         receipt['priorStage']==str(V9_CACHE_STAGE) and receipt['cachedRunObserved'] is True and receipt['cacheMiss'] is False and receipt['buildExit']==0 and
         receipt['pinsSha256']==build['pinSha256'] and receipt['filteredLayerSha256']==cp['compressedSha256'] and
         receipt['filteredLayerDiffId']==cp['diffId'] and receipt['filteredLayerBytes']==cp['size'] and receipt['verifiedLayer']==pub['verified'],
         'native_role_index_v10_stream_binding_changed')
    if engine_image is not None:
        layers=engine_image['RootFS']['Layers']
        need(len(layers)==16 and layers[-1]==pub['payloadDiffId'],'native_role_index_v10_actual_layer_changed')
    pins={'initialStreamPublicationSha256':digest(praw),'initialCheckpointSha256':digest(craw),'initialStreamReceiptSha256':digest(rraw)}
    if expected is not None:need(all(expected.get(k)==v for k,v in pins.items()),'native_role_index_v10_prior_stream_pin_changed')
    return pins

def validate_stage(stage,qualification_sha,active_sha,*,stage_root=STAGES,current=CURRENT,envfile=ENV,stock_root=STOCK,uid=0,inspect_runtime=inspect):
    need(stage.parent==stage_root and stage.name.startswith('rockingest-native-release-'),'native_role_index_stage_scope')
    private_dir(stage,uid)
    active,active_raw=json_file(stage/'active.json',active_sha,uid=uid)
    need(active['contract']=='rockingest.native-client-direct-release.v1' and active['qualificationSha256']==qualification_sha and
         active['schemaMigration'] is False and active['automaticImportResumed'] is False and active['automaticUnitsRemainRetired'] is True and
         HEX.fullmatch(active['stockActiveReceiptSha256']),'native_role_index_active_receipt_invalid')
    q,q_raw=json_file(stage/'qualification.json',qualification_sha,uid=uid)
    need(q['contract']=='rockingest.native-client-packaging-qualification.v1' and q['planSha256']==active['planSha256'] and
         q['retiredProcessingRemainOff'] is True and set(q['roles'])==set(ROLES),'native_role_index_qualification_invalid')
    result={};refs={};commits=set();trees=set();ids=set();pinset=set()
    for role in ROLES:
        recorded=q['roles'][role]
        obj,raw=json_file(stage/(role+'-qualified.json'),recorded['receiptSha256'],uid=uid)
        need(obj=={k:v for k,v in recorded.items() if k!='receiptSha256'},'native_role_index_role_receipt_inconsistent')
        img,ref=obj['imageId'],obj['reference']
        need(IMAGE.fullmatch(img) and REF.fullmatch(ref) and ('rockingest-'+role+'-qualified@') in ref and img not in ids and
             OID.fullmatch(obj['commit']) and OID.fullmatch(obj['tree']) and obj['activated'] is False,'native_role_index_role_identity_invalid')
        w=obj['buildReceipt'];names={'codex','claude','gemini','grok'} if role=='engine' else {'codex','claude','gemini'}
        need(native_build_role_matches(role,w['role']) and w['noNetwork'] is True and w['uid']==(62005 if role=='engine' else 62010) and HEX.fullmatch(w['pinSha256']) and
             set(w['providerPackages'])==names and all(HEX.fullmatch(v['sha256']) and type(v['nativePackageProofCount']) is int and v['nativePackageProofCount']>0 for v in w['providerPackages'].values()),'native_role_index_role_build_proof_invalid')
        actual=inspect_runtime('image',ref);labels=actual['Config']['Labels']
        need(actual['Id']==img and ref in actual['RepoDigests'] and labels['org.opencontainers.image.revision']==obj['commit'],'native_role_index_image_provenance_changed')
        if role=='engine':need(labels['de.topomare.rockingest.native-client-pins-sha256']==w['pinSha256'],'native_role_index_engine_pins_changed')
        result[role]=(obj,raw);refs[role]=ref;ids.add(img);commits.add(obj['commit']);trees.add(obj['tree']);pinset.add(w['pinSha256'])
    # Role-specific payload rosters differ, but the parent manifest is common.
    need(len(commits)==len(trees)==len(pinset)==1,'native_role_index_mixed_release')
    commit=next(iter(commits));tree=next(iter(trees))
    true_source=current.resolve();need(true_source.name==commit,'native_role_index_current_source_changed')
    source,_=json_file(true_source/'.direct-source.json',uid=uid)
    need(source=={'commit':commit,'tree':tree},'native_role_index_current_source_changed')
    stock,_=json_file(stock_root/commit/'active.json',active['stockActiveReceiptSha256'],uid=uid)
    need(stock=={'commit':commit,'tree':tree,'images':refs},'native_role_index_stock_active_changed')
    env=read_environment(envfile,uid)
    need((env['ROCKINGEST_RELEASE_COMMIT'],env['ROCKINGEST_RELEASE_TREE'],env['ROCKINGEST_ENGINE_IMAGE'],env['ROCKINGEST_AUTOMATION_IMAGE'])==
         (commit,tree,refs['engine'],refs['automation']),'native_role_index_live_env_changed')
    engine=inspect_runtime('container','rockingest-engine-1');live=active['after']
    need(engine['State']['Running'] is True and engine['Image']==result['engine'][0]['imageId'] and
         live['live']['commit']==commit and live['live']['services']['engine']['imageId']==engine['Image'] and
         live['automationReference']==refs['automation'],'native_role_index_live_engine_changed')
    need(current.resolve()==true_source and read_environment(envfile,uid)==env,'native_role_index_live_env_changed')
    if stage.name==FIRST_STAGE.name:
        v10_publication(stage,q['roles'],uid=uid,engine_image=inspect_runtime('image',result['engine'][0]['reference']))
    return result,{'commit':commit,'tree':tree,'qualificationSha256':digest(q_raw),'activationSha256':digest(active_raw),
                   'stockActiveReceiptSha256':active['stockActiveReceiptSha256']}

def verify_installed_verifier_overlay(manifest,engine):
    # Explicit new owner/installed-verifier overlay, not a runtime label.
    installer=manifest['engineDelta'].get('/app/native-client-install.mjs')
    if installer is not None:
        need(installer['beforeSha256']=='3cd2120c442e46e9675ca5b4f6ce9de6e6f08fe9b5337f2eefed1b39fdf4f9a2' and
             installer['afterSha256']=='0110c001cab515f0601141f001a83cf37ece106c81b98e20b438f2e7ec37c0be' and
             manifest['changedSource']['ops/native-clients/install.mjs']['sha256']==installer['afterSha256'] and
             engine['baseRuntime']['installedVerifierSha256']==installer['beforeSha256'] and
             engine['baseRuntime']['installedVerifierCompatibleWithRetainedNativePackage'] is None and
             engine['candidateRuntime']['installedVerifierSha256']==installer['afterSha256'] and
             engine['candidateRuntime']['installedVerifierCompatibleWithRetainedNativePackage'] is True,
             'native_role_index_followon_installed_verifier_unqualified')

def validate_followon(stage,qualification_sha,active_sha,prior_stage,*,stage_root=STAGES,current=CURRENT,
                      envfile=ENV,stock_root=STOCK,uid=0,inspect_runtime=inspect,prior_commit=FIRST_COMMIT):
    """Verify actual code-only successor, and index old native proof as inherited."""
    need(stage.parent==stage_root and stage.name.startswith('rockingest-native-daily-runtime-') and
         prior_stage.parent==stage_root and prior_stage.name==FIRST_STAGE.name,
         'native_role_index_followon_stage_scope')
    private_dir(stage,uid);private_dir(prior_stage,uid)
    active,araw=json_file(stage/'active.json',active_sha,uid=uid)
    q,qraw=json_file(stage/'qualification.json',qualification_sha,uid=uid)
    need(active['contract']=='rockingest.native-client-daily-runtime-transition.v1' and
         q['contract']=='rockingest.native-client-daily-runtime-qualification.v1' and active['qualificationSha256']==qualification_sha and
         active['planSha256']==q['planSha256'] and active['automaticImportsResumed'] is False and
         active['schemaMigration'] is q['schemaMigration'] is False and q['providerCalls']==0 and set(q['roles'])=={'engine','api'},
         'native_role_index_followon_transition_invalid')
    plan,praw=json_file(stage/'plan.json',q['planSha256'],uid=uid)
    need(plan['contract']=='rockingest.native-client-daily-runtime-plan.v1' and
         plan['manifestSha256']==q['manifestSha256'] and OID.fullmatch(plan['target']) and OID.fullmatch(plan['tree']),
         'native_role_index_followon_plan_invalid')
    manifest,mraw=json_file(Path(plan['capsule'])/'manifest.json',plan['manifestSha256'],uid=uid)
    commit,tree,pins=plan['target'],plan['tree'],plan['nativePinsSha256']
    need(manifest['contract']=='rockingest.native-client-daily-runtime-materialization.v1' and
         (manifest['baseCommit'],manifest['targetCommit'],manifest['targetTree'],manifest['nativePinsSha256'],manifest['schema'])==
         (prior_commit,commit,tree,pins,75) and manifest['automationRoleRuntimeUnchangedAndRetired'] is True,
         'native_role_index_followon_materialization_changed')
    # The follow-on plan itself pins the actual, independently activated V10
    # package release. Reopen its original package proofs and stock receipt,
    # not a guessed package build for the new thin engine.
    old,oldraw=json_file(prior_stage/'active.json',plan['initialActiveSha256'],uid=uid)
    oq,oqraw=json_file(prior_stage/'qualification.json',plan['initialQualificationSha256'],uid=uid)
    need(old['contract']=='rockingest.native-client-direct-release.v1' and
         old['qualificationSha256']==digest(oqraw) and old['automaticImportResumed'] is False and old['schemaMigration'] is False and
         old['automaticUnitsRemainRetired'] is True and oq['contract']=='rockingest.native-client-packaging-qualification.v1' and
         oq['planSha256']==old['planSha256'] and oq['retiredProcessingRemainOff'] is True and set(oq['roles'])==set(ROLES),
         'native_role_index_followon_prior_unqualified')
    parents={};prior_images={}
    for role in ROLES:
        r=oq['roles'][role];obj,raw=json_file(prior_stage/(role+'-qualified.json'),r['receiptSha256'],uid=uid)
        need(obj=={k:v for k,v in r.items() if k!='receiptSha256'} and plan[role]==r and obj['commit']==prior_commit and
             obj['tree']==plan['priorTree'] and obj['activated'] is False and IMAGE.fullmatch(obj['imageId']) and REF.fullmatch(obj['reference']),
             'native_role_index_followon_prior_role_changed')
        w=obj['buildReceipt'];names={'codex','claude','gemini','grok'} if role=='engine' else {'codex','claude','gemini'}
        need(native_build_role_matches(role,w['role']) and w['pinSha256']==pins and w['noNetwork'] is True and w['uid']==(62005 if role=='engine' else 62010) and
             HEX.fullmatch(w['buildReceiptSha256']) and set(w['providerPackages'])==names and
             all(HEX.fullmatch(v['sha256']) and type(v['nativePackageProofCount']) is int and v['nativePackageProofCount']>0 for v in w['providerPackages'].values()),
             'native_role_index_followon_prior_native_proof_invalid')
        actual=inspect_runtime('image',obj['reference'])
        need(actual['Id']==obj['imageId'] and obj['reference'] in actual['RepoDigests'] and
             actual['Config']['Labels']['org.opencontainers.image.revision']==prior_commit,'native_role_index_followon_prior_image_changed')
        if role=='engine':need(actual['Config']['Labels']['de.topomare.rockingest.native-client-pins-sha256']==pins,'native_role_index_followon_prior_pins_changed')
        parents[role]=(obj,raw);prior_images[role]=actual
    publication_pins=v10_publication(prior_stage,oq['roles'],uid=uid,expected=plan,engine_image=prior_images['engine'],source_commit=prior_commit)
    oldstock,_=json_file(stock_root/prior_commit/'active.json',old['stockActiveReceiptSha256'],uid=uid)
    need(oldstock=={'commit':prior_commit,'tree':plan['priorTree'],'images':{r:parents[r][0]['reference'] for r in ROLES}} and
         old['after']['live']['commit']==prior_commit and old['after']['live']['services']['engine']['imageId']==parents['engine'][0]['imageId'] and
         old['after']['automationReference']==parents['automation'][0]['reference'],'native_role_index_followon_prior_activation_changed')

    roles={};images={}
    for role in ('engine','api'):
        r=q['roles'][role];obj,raw=json_file(stage/(role+'-qualified.json'),r['receiptSha256'],uid=uid)
        ref=obj['reference'];img=obj['imageId']
        need(obj=={k:v for k,v in r.items() if k!='receiptSha256'} and obj['contract']=='rockingest.native-client-daily-runtime-role.v1' and
             obj['planSha256']==q['planSha256'] and obj['role']==role and obj['commit']==commit and obj['tree']==tree and obj['activated'] is False and
             IMAGE.fullmatch(img) and (REF.fullmatch(ref) and 'rockingest-engine-qualified@' in ref if role=='engine' else API_REF.fullmatch(ref)),
             'native_role_index_followon_role_changed')
        actual=inspect_runtime('image',ref);labels=actual['Config']['Labels']
        need(actual['Id']==img and ref in actual['RepoDigests'] and labels['org.opencontainers.image.revision']==commit and
             labels['de.topomare.source.tree']==tree and labels['de.topomare.daily-runtime.materialization-sha256']==plan['manifestSha256'] and
             labels['de.topomare.daily-runtime.base']==obj['baseReference'],'native_role_index_followon_image_changed')
        roles[role]=(obj,raw);images[role]=actual
    engine=roles['engine'][0];base=parents['engine'][0];build=base['buildReceipt'];new=images['engine'];oldimg=prior_images['engine']
    need(engine['baseReference']==base['reference'] and engine['baseImageId']==base['imageId'] and
         new['RootFS']['Layers'][:-1]==oldimg['RootFS']['Layers'] and len(new['RootFS']['Layers'])==len(oldimg['RootFS']['Layers'])+1,
         'native_role_index_followon_native_layer_lineage_changed')
    patch={'org.opencontainers.image.revision':commit,'de.topomare.source.tree':tree,
           'de.topomare.daily-runtime.base':base['reference'],'de.topomare.daily-runtime.materialization-sha256':plan['manifestSha256'],
           'de.topomare.rockingest.native-client-pins-sha256':pins}
    before=dict(oldimg['Config']);after=dict(new['Config'])
    need(after.pop('Labels')==(before.pop('Labels') or {})|patch,'native_role_index_followon_engine_labels_changed')
    key='ROCKINGEST_ENGINE_REVISION=';before_env=before.pop('Env');after_env=after.pop('Env')
    need(before==after and [x for x in before_env if not x.startswith(key)]==[x for x in after_env if not x.startswith(key)] and
         after_env.count(key+commit)==1,'native_role_index_followon_engine_config_changed')
    for field,candidate in [('baseRuntime',False),('candidateRuntime',True)]:
        proof=engine[field]
        need(proof['verifiedInheritedNativeClientBytesByLayerLineage'] is True and proof['candidateImports'] is candidate and
             proof['nativePinsSha256']==pins and proof['nativeBuildReceiptSha256']==build['buildReceiptSha256'] and
             proof['schema']==75 and proof['uid']==62005 and proof['verifiedEngineDelta']==len(manifest['engineDelta']),
             'native_role_index_followon_engine_probe_changed')
    verify_installed_verifier_overlay(manifest,engine)
    api=roles['api'][0];need(api['candidateRuntime']['verifiedExactRuntime'] is True and
                            api['candidateRuntime']['mountedStatusFixture'] is True and api['candidateRuntime']['uid']==62005,
                            'native_role_index_followon_api_probe_changed')
    auto=parents['automation'][0]
    need(q['automation']['reference']==auto['reference'] and q['automation']['imageId']==auto['imageId'] and
         q['automation']['sourceRevision']==prior_commit and active['after']['automationReference']==auto['reference'] and
         active['after']['automationImageId']==auto['imageId'],'native_role_index_followon_retained_automation_changed')
    # Actual follow-on stock receipt selects engine+API; automation remains
    # dormant from the first package release, not a newly built third role.
    roles_refs={r:roles[r][0]['reference'] for r in ('engine','api')}
    need(q['promotion']=={'commit':commit,'tree':tree,'build':[],'reuse':roles_refs,'runtimeBases':{},'migrate':False},'native_role_index_followon_promotion_changed')
    stock,_=json_file(stock_root/commit/'active.json',active['stockActiveReceiptSha256'],uid=uid)
    need(stock=={'commit':commit,'tree':tree,'images':roles_refs},'native_role_index_followon_stock_active_changed')
    source=current.resolve();actual_source,_=json_file(source/'.direct-source.json',uid=uid)
    need(source.name==commit and actual_source=={'commit':commit,'tree':tree} and
         digest(direct(source/'ops/native-clients/pins.json',uid=uid))==pins,'native_role_index_followon_current_source_changed')
    env=read_environment(envfile,uid)
    need((env['ROCKINGEST_RELEASE_COMMIT'],env['ROCKINGEST_RELEASE_TREE'],env['ROCKINGEST_ENGINE_IMAGE'],env['ROCKINGEST_API_IMAGE'],env['ROCKINGEST_AUTOMATION_IMAGE'])==
         (commit,tree,roles_refs['engine'],roles_refs['api'],auto['reference']),'native_role_index_followon_live_env_changed')
    live=active['after']['live'];retired=old['after']['live']['retired']
    need(live['commit']==commit and live['retired']==active['retiredAutomaticUnits']==retired and
         live['schema']==old['after']['live']['schema'] and active['after']['apiReference']==roles_refs['api'],
         'native_role_index_followon_live_receipt_changed')
    for role in ('engine','api'):
        container=inspect_runtime('container','rockingest-'+role+'-1')
        need(container['State']['Running'] is True and container['Image']==roles[role][0]['imageId']==live['services'][role]['imageId'],
             'native_role_index_followon_live_role_changed')
    need(current.resolve()==source and read_environment(envfile,uid)==env,'native_role_index_followon_live_env_changed')
    # Compatibility index for the registered native runner. The package
    # object is copied byte-for-byte semantically from V10. Explicit lineage
    # receipts say it is inherited, not a new package build or canary.
    converted={'contract':'rockingest.native-client-inherited-role-index.v1','imageId':engine['imageId'],'reference':engine['reference'],
               'commit':commit,'tree':tree,'activated':True,'buildReceipt':build,
               'inheritedProof':{'priorImageId':base['imageId'],'priorRoleReceiptSha256':digest(parents['engine'][1]),
                   'priorQualificationSha256':digest(oqraw),'priorActivationSha256':digest(oldraw),**publication_pins,
                   'followOnRoleReceiptSha256':digest(roles['engine'][1]),'followOnQualificationSha256':digest(qraw),
                   'followOnActivationSha256':digest(araw),'followOnPlanSha256':digest(praw),'materializationSha256':digest(mraw),
                   'candidateRuntime':engine['candidateRuntime'],'stockActiveReceiptSha256':active['stockActiveReceiptSha256']}}
    raw=json.dumps(converted,sort_keys=True,indent=2,allow_nan=False).encode()+b'\n'
    return {'engine':(converted,raw),'automation':parents['automation']},{
        'commit':commit,'tree':tree,'qualificationSha256':digest(qraw),'activationSha256':digest(araw),
        'stockActiveReceiptSha256':active['stockActiveReceiptSha256'],'inheritedNativeRoleProof':True}

def preserve(root,roles,*,uid=0):
    for role,(obj,raw) in roles.items():
        path=root/(obj['imageId'].removeprefix('sha256:')+'.json')
        # Exact original role receipt bytes, not a rewritten proof or a live
        # fixture. Read back the immutable destination after atomic creation.
        if path.exists() or path.is_symlink():
            need(direct(path,uid=uid)==raw,'native_role_index_existing_receipt_conflict')
            continue
        temporary=root/('.'+path.name+'.'+str(os.getpid()))
        fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o400)
        try:
            with os.fdopen(fd,'wb') as f:f.write(raw);f.flush();os.fsync(f.fileno())
            try:os.link(temporary,path,follow_symlinks=False)
            except FileExistsError:pass
        finally:temporary.unlink()
        need(direct(path,uid=uid)==raw,'native_role_index_existing_receipt_conflict')
        dfd=os.open(root,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(dfd)
        finally:os.close(dfd)
    return {role:{'imageId':obj['imageId'],'reference':obj['reference'],'receiptSha256':digest(raw)} for role,(obj,raw) in roles.items()}

def register(stage,manifest,qualification_sha,activation_sha,prior_stage=None):
    need(os.geteuid()==0,'native_role_index_root_required')
    root=index_directory(manifest)
    q,_=json_file(stage/'qualification.json',qualification_sha)
    if q['contract']=='rockingest.native-client-daily-runtime-qualification.v1':
        need(prior_stage is not None and prior_stage==FIRST_STAGE,'native_role_index_actual_prior_stage_required')
        rows,meta=validate_followon(stage,qualification_sha,activation_sha,prior_stage)
    else:
        need(prior_stage is None,'native_role_index_unexpected_prior_stage')
        rows,meta=validate_stage(stage,qualification_sha,activation_sha)
    saved=preserve(root,rows)
    return {'contract':'rockingest.native-client-qualified-role-index.v1','registered':True,**meta,'roles':saved,'ownerWrites':0,'providerCalls':0}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--stage',type=Path,required=True);p.add_argument('--manifest',type=Path,required=True)
    p.add_argument('--qualification-sha',required=True);p.add_argument('--activation-sha',required=True)
    p.add_argument('--prior-stage',type=Path)
    a=p.parse_args();os.umask(0o077)
    print(json.dumps(register(a.stage,a.manifest,a.qualification_sha,a.activation_sha,a.prior_stage),sort_keys=True))
if __name__=='__main__':main()
