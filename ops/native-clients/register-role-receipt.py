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

def need(value,reason):
    if not value:raise ValueError(reason)

def digest(raw):return hashlib.sha256(raw).hexdigest()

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
        need(w['role']==role and w['noNetwork'] is True and w['uid']==(62005 if role=='engine' else 62010) and HEX.fullmatch(w['pinSha256']) and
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
    return result,{'commit':commit,'tree':tree,'qualificationSha256':digest(q_raw),'activationSha256':digest(active_raw),
                   'stockActiveReceiptSha256':active['stockActiveReceiptSha256']}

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

def register(stage,manifest,qualification_sha,activation_sha):
    need(os.geteuid()==0,'native_role_index_root_required')
    root=index_directory(manifest)
    rows,meta=validate_stage(stage,qualification_sha,activation_sha)
    saved=preserve(root,rows)
    return {'contract':'rockingest.native-client-qualified-role-index.v1','registered':True,**meta,'roles':saved,'ownerWrites':0,'providerCalls':0}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--stage',type=Path,required=True);p.add_argument('--manifest',type=Path,required=True)
    p.add_argument('--qualification-sha',required=True);p.add_argument('--activation-sha',required=True)
    a=p.parse_args();os.umask(0o077)
    print(json.dumps(register(a.stage,a.manifest,a.qualification_sha,a.activation_sha),sort_keys=True))
if __name__=='__main__':main()
