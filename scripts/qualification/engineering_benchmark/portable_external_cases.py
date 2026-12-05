"""Small portable historical-case transfer; reuse exact immutable donor objects, not its refs."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess as sp
import tempfile

HOST=Path('/srv/topomare-hot/staging')
RUNTIME='fe58371c0bc7a56067f71b94dd2b6d0172880bf32f0fc9c103b5bb7da31ac6d7'
GRADE='c91895dc35290d45e48469b694b4c303a904e2aa2a3bf2954f65ebb0c555fb2d'
TARGET_RUNTIME='5208de20cf1ab4ae4873b83fde09907367aa428cbf5d25f89e4043444aa00eee'
CASES={
 'catalog-photo-external-v3':'7839ad5b304f495eb8f8c1a909a6de23bf0b16d51b0bd9464da43cd0bfbb182f',
 'approach-proof-external-v3':'5ff173a5d5050b3851b8f3e2af68d999431c86e5ddbe5995ae5eab10160164bc',
 'shared-route-context-external-v3':'8c8aa9f639581fb5e5c44332c1d0ba0ca36d2665163bce7409ccf8a32aea47ea',
 'side-legend-trace-v3':'0a51da9c7f25e0dd505f58a22c2f12967b9f65d24daa72c8f598b566e9bdb6d4'}
ENV={'PATH':'/usr/bin:/bin','HOME':'/nonexistent','LANG':'C','GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null','GIT_TERMINAL_PROMPT':'0','GIT_NO_LAZY_FETCH':'1','GIT_ALLOW_PROTOCOL':'file'}
def require(v,c):
    if not v:raise ValueError(c)
def sha(p):
    p=Path(p).absolute();s=p.lstat()
    require(p==p.resolve(strict=True) and stat.S_ISREG(s.st_mode) and 0<=s.st_size<=80*1024**2,'portable_file_scope')
    with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def read(p,h=None):
    if h:require(sha(p)==h,'portable_pin_changed')
    return json.loads(p.read_text())
def save(p,v):
    fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o400)
    with os.fdopen(fd,'w') as f:json.dump(v,f,sort_keys=True,separators=(',',':'));f.write('\n');f.flush();os.fsync(f.fileno())
def copy(src,dst):
    require(src.resolve(strict=True)==src and src.is_file() and not dst.exists(),'portable_copy_scope')
    dst.parent.mkdir(parents=True,exist_ok=True)
    sp.run(['cp','-a','--reflink=auto','--',str(src),str(dst)],check=True,timeout=20)
def git(repo,*args,data=None,timeout=45):
    return sp.check_output(['/usr/bin/git','--no-replace-objects','-C',str(repo),'-c','gc.auto=0','-c','core.hooksPath=/dev/null',*args],
        env=ENV,input=data,timeout=timeout,stderr=sp.DEVNULL)
def reachable(repo,base):
    require(git(repo,'for-each-ref','--format=%(refname):%(objectname)').decode().strip()=='refs/heads/baseline:'+base,'portable_baseline_ref')
    require(not (repo/'objects/info/alternates').exists() and not git(repo,'remote').strip(),'portable_baseline_alternate')
    result={line.split()[0] for line in git(repo,'rev-list','--objects',base).decode().splitlines()}
    require(all(re.fullmatch('[a-f0-9]{40}',x) for x in result),'portable_object_identity')
    actual=set(git(repo,'cat-file','--batch-all-objects','--batch-check=%(objectname)').decode().splitlines())
    require(result==actual,'portable_extra_unreachable_git_objects')
    return result
def pack(repo,objects,target):
    require(objects and not target.exists(),'portable_pack_scope')
    with target.open('xb') as out:
        result=sp.run(['/usr/bin/git','--no-replace-objects','-C',str(repo),'-c','gc.auto=0','pack-objects','--stdout',
             '--window=0','--compression=1'],env=ENV,input=('\n'.join(sorted(objects))+'\n').encode(),stdout=out,stderr=sp.DEVNULL,timeout=45)
        require(result.returncode==0,'portable_pack_failed')
def materialize_pack(repo,packfile):
    with packfile.open('rb') as f:
        result=sp.run(['/usr/bin/git','-C',str(repo),'index-pack','--stdin'],env=ENV,stdin=f,stdout=sp.DEVNULL,stderr=sp.DEVNULL,timeout=45)
    require(result.returncode==0,'portable_pack_install_failed')
def objects(repo):return set(git(repo,'cat-file','--batch-all-objects','--batch-check=%(objectname)').decode().splitlines())
def prepare(root,package,repository):
    require(not package.exists(),'portable_package_exists');package.mkdir(mode=0o700)
    grade=root/'prepared-grade-systems-v2b';prepared=read(grade/'prepared.json',GRADE)
    common=reachable(grade/'client/baseline.git',prepared['baseline'])
    donor=read(grade/'source/index.json',prepared['sourceIndexSha256'])
    grade_metadata=root/'runtime-git-bind-cc97e4e1/delta-from-grade-v2b/runtime.json'
    old_runtime=read(grade_metadata,RUNTIME);candidate=root/'prepared-catalog-photo-external-v3'
    target_runtime=read(candidate/'runtime.json',TARGET_RUNTIME)
    changed=sorted(k for k,v in target_runtime['files'].items() if old_runtime['files'].get(k)!=v)
    require(not set(old_runtime['files'])-set(target_runtime['files']),'portable_runtime_delta_removal')
    copy(candidate/'runtime.json',package/'runtime-target.json')
    for k in changed:
        require(sha(candidate/'runtime'/k)==target_runtime['files'][k],'portable_target_runtime_file_changed')
        copy(candidate/'runtime'/k,package/'runtime-delta'/k)
    shared_blobs={e['blobSha256'] for e in donor['entries']}
    missing=set();case_rows=[]
    for name,pin in CASES.items():
        src=root/('prepared-'+name);p=read(src/'prepared.json',pin);index=read(src/'source/index.json',p['sourceIndexSha256'])
        read(src/'client/observation.json',p['clientObservationSha256'])
        case=package/name;case.mkdir(mode=0o700)
        for relative in ('prepared.json','source/index.json','source/signing-key','feed-token','client/observation.json'):
            copy(src/relative,case/relative)
        if index.get('external'):
            copy(src/'source/issuer-key',case/'source/issuer-key')
            for rel,digest in index['storeFiles'].items():
                require(sha(src/'source'/rel)==digest,'portable_external_store_changed')
                copy(src/'source'/rel,case/'source'/rel)
        actual=reachable(src/'client/baseline.git',p['baseline'])
        diff=actual-common;missing.update(diff)
        for e in index['entries']:
            digest=e['blobSha256'];require(sha(src/'source'/digest)==digest,'portable_source_changed')
            if digest not in shared_blobs and not (package/'blobs'/digest).exists():copy(src/'source'/digest,package/'blobs'/digest)
        case_rows.append({'name':name,'preparedSha256':pin,'baseline':p['baseline'],'baselineTree':p['baselineTree'],
             'objects':sorted(actual),'sharedObjects':sorted(actual&common),'missingObjects':sorted(diff)})
    pack(repository,missing,package/'missing-objects.pack')
    with tempfile.TemporaryDirectory(dir=package) as tmp:
        repo=Path(tmp);git(repo,'init','--bare');materialize_pack(repo,package/'missing-objects.pack')
        require(objects(repo)==missing,'portable_extra_pack_objects')
    manifest={'contract':'rockingest.portable-historical-cases.v1','gradePreparedSha256':GRADE,'runtimeSha256':RUNTIME,
         'gradeBaseline':prepared['baseline'],'gradeBaselineTree':prepared['baselineTree'],'gradeObjects':sorted(common),
         'targetRuntimeSha256':TARGET_RUNTIME,'targetRuntimeChanged':changed,'cases':case_rows,'missingObjects':sorted(missing),'missingPackSha256':sha(package/'missing-objects.pack')}
    save(package/'manifest.json',manifest)
    return {'manifestSha256':sha(package/'manifest.json'),'missingObjects':len(missing),'missingPackBytes':(package/'missing-objects.pack').stat().st_size,
            'cases':[{k:v for k,v in row.items() if k not in ('objects','sharedObjects','missingObjects')} for row in case_rows]}
def install(package,donor,manifest_sha):
    require(donor.parent==HOST and donor.resolve(strict=True)==donor and donor.name=='rk-historical-bench-grade-systems-v3','portable_grade_donor')
    m=read(package/'manifest.json',manifest_sha)
    require(m['contract']=='rockingest.portable-historical-cases.v1' and m['gradePreparedSha256']==GRADE and m['runtimeSha256']==RUNTIME and m['targetRuntimeSha256']==TARGET_RUNTIME,
        'portable_manifest_scope')
    p=read(donor/'prepared.json',GRADE);runtime=read(donor/'runtime.json',RUNTIME)
    require(p['baseline']==m['gradeBaseline'] and p['baselineTree']==m['gradeBaselineTree'],'portable_grade_baseline')
    grade=donor/'baseline-read.git'
    common=reachable(grade,p['baseline'])
    require(common==set(m['gradeObjects']),'portable_grade_object_roster')
    for name,h in runtime['files'].items():require(sha(donor/'runtime'/name)==h,'portable_runtime_changed')
    target_runtime=read(package/'runtime-target.json',TARGET_RUNTIME)
    changed=sorted(k for k,v in target_runtime['files'].items() if runtime['files'].get(k)!=v)
    require(changed==m['targetRuntimeChanged'] and not set(runtime['files'])-set(target_runtime['files']),'portable_runtime_delta_roster')
    for k in changed:require(sha(package/'runtime-delta'/k)==target_runtime['files'][k],'portable_target_runtime_file_changed')
    require(sha(package/'missing-objects.pack')==m['missingPackSha256'],'portable_pack_changed')
    require({x['name']:x['preparedSha256'] for x in m['cases']}==CASES,'portable_case_roster')
    # Each reconstructed bare contains exactly that case's shallow tree,
    # never donor refs, unreachable donor objects, distant history, or alternates.
    with tempfile.TemporaryDirectory(prefix='.portable-missing-',dir=package) as temp:
        missing=Path(temp);git(missing,'init','--bare');materialize_pack(missing,package/'missing-objects.pack')
        require(objects(missing)==set(m['missingObjects']),'portable_missing_pack_roster')
        result=[]
        for c in m['cases']:
            name=c['name'];src=package/name;stage=HOST/('rk-historical-bench-'+name);p=read(src/'prepared.json',c['preparedSha256'])
            require(p['baseline']==c['baseline'] and p['baselineTree']==c['baselineTree'] and not stage.exists(),'portable_case_baseline')
            expected=set(c['objects']);shared=set(c['sharedObjects']);diff=set(c['missingObjects'])
            require(shared==expected&common and diff==expected-common and diff<=set(m['missingObjects']),'portable_case_object_scope')
            index=read(src/'source/index.json',p['sourceIndexSha256']);read(src/'client/observation.json',p['clientObservationSha256'])
            stage.mkdir(mode=0o700)
            for relative in ('prepared.json','source/index.json','source/signing-key','feed-token','client/observation.json'):copy(src/relative,stage/relative)
            if index.get('external'):
                copy(src/'source/issuer-key',stage/'source/issuer-key')
                for rel,digest in index['storeFiles'].items():
                    require(sha(src/'source'/rel)==digest,'portable_external_store_changed')
                    copy(src/'source'/rel,stage/'source'/rel)
            for e in index['entries']:
                h=e['blobSha256'];local=package/'blobs'/h;source=local if local.exists() else donor/'source'/h
                require(sha(source)==h,'portable_source_blob_changed');copy(source,stage/'source'/h)
            sp.run(['cp','-a','--reflink=auto','--',str(donor/'runtime'),str(stage/'runtime')],check=True,timeout=30)
            for k in changed:
                path=stage/'runtime'/k
                if path.exists():path.unlink()
                copy(package/'runtime-delta'/k,path)
            copy(package/'runtime-target.json',stage/'runtime.json')
            for k,h in target_runtime['files'].items():require(sha(stage/'runtime'/k)==h,'portable_runtime_reconstructed_file_changed')
            bare=stage/'client/baseline.git';bare.mkdir(mode=0o700);git(bare,'init','--bare')
            with tempfile.TemporaryDirectory(prefix='.portable-pack-',dir=package) as work:
                for nr,(repository,subset) in enumerate(((grade,shared),(missing,diff))):
                    if not subset:continue
                    file=Path(work)/str(nr);pack(repository,subset,file);materialize_pack(bare,file)
            (bare/'shallow').write_text(c['baseline']+'\n')
            git(bare,'update-ref','refs/heads/baseline',c['baseline'])
            require(reachable(bare,c['baseline'])==expected and git(bare,'rev-parse',c['baseline']+'^{tree}').decode().strip()==c['baselineTree'],
                'portable_reconstructed_tree_changed')
            receipt={'contract':'rockingest.portable-historical-stage.v1','stage':str(stage),'preparedSha256':c['preparedSha256'],
                'runtimeSha256':TARGET_RUNTIME,'baseline':c['baseline'],'baselineTree':c['baselineTree'],'objectCount':len(expected),
                'donorSharedObjects':len(shared),'transferredObjects':len(diff),'noFutureObjects':True,'providerCalls':0}
            save(stage/'portable-install.json',receipt);result.append(receipt)
        return result
def main():
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest='mode',required=True)
    q=s.add_parser('prepare')
    for k in ('root','package','repository'):q.add_argument('--'+k,type=Path,required=True)
    q=s.add_parser('install')
    for k in ('package','donor'):q.add_argument('--'+k,type=Path,required=True)
    q.add_argument('--manifest-sha',required=True);a=p.parse_args()
    if a.mode=='prepare':result=prepare(a.root,a.package,a.repository)
    else:
        require(os.geteuid()==0,'private_root_operator_required');result=install(a.package,a.donor,a.manifest_sha)
    print(json.dumps(result,sort_keys=True))
if __name__=='__main__':main()
