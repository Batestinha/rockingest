#!/usr/bin/env python3
"""Hosted-only package preparation for the pinned initial engine clients.

Official packages only, no application/source data or provider accounts.
No BuildKit or registry publication. The consumer must independently
authenticate the Actions run and verify all bytes before ordinary release.
"""
import argparse,hashlib,importlib.util,json,os,re,stat,subprocess as sp,tarfile
from pathlib import Path

HERE=Path(__file__).resolve().parent
ROOT=HERE.parent.parent
BRANCH='refs/heads/qualification/native-client-hosted-payload-bba46bfd'
WORKFLOW='Native client hosted payload (engine)'
WORKFLOW_FILE='.github/workflows/native-client-hosted-payload.yml'
NODE='docker.io/library/node@sha256:a05717adfe7289e2a0fa36a694dc430a510adab6467c7036e51551198935abef'
NODE_CONFIG='sha256:37d261af2f28c985300159907b3575517a8d9f1f2f59a64d9c35d61dab65d030'
PINS='b9c4a834f717540c96bd94656a5ce17354a976ea315f20181f63df2935363431'
INSTALLER='3cd2120c442e46e9675ca5b4f6ce9de6e6f08fe9b5337f2eefed1b39fdf4f9a2'
STOCK_STDOUT='8e4cb6fe7992fd03a4d492a1bb89474817a319cbb1fd803f52328998dd94391a'
CHUNK=8*1024**2
HEX=re.compile(r'[a-f0-9]{64}\Z');OID=re.compile(r'[a-f0-9]{40}\Z')
def require(ok,reason):
    if not ok:raise ValueError(reason)
def sha(b):return hashlib.sha256(b).hexdigest()
def file_hash(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        while b:=f.read(1024**2):h.update(b)
    return h.hexdigest()
def git(*args):
    return sp.check_output(['git','-C',str(ROOT),*args],timeout=30).decode().strip()
def metadata(env,commit,tree):
    require(env.get('GITHUB_ACTIONS')=='true' and env.get('GITHUB_REPOSITORY')=='Batestinha/rockingest' and env.get('GITHUB_REF')==BRANCH and
            env.get('GITHUB_SHA')==commit==env.get('GITHUB_WORKFLOW_SHA') and OID.fullmatch(commit) and OID.fullmatch(tree),'hosted_payload_source_scope')
    require(env.get('GITHUB_JOB')=='engine-payload' and env.get('GITHUB_WORKFLOW')==WORKFLOW and
            env.get('GITHUB_WORKFLOW_REF')=='Batestinha/rockingest/'+WORKFLOW_FILE+'@'+BRANCH and env.get('RUNNER_OS')=='Linux' and env.get('RUNNER_ARCH')=='X64','hosted_payload_workflow_identity')
    run=int(env['GITHUB_RUN_ID']);attempt=int(env['GITHUB_RUN_ATTEMPT']);require(run>0 and attempt>0,'hosted_payload_run_identity')
    return {'runId':run,'runAttempt':attempt,'job':env['GITHUB_JOB'],'workflow':WORKFLOW,'workflowRef':env['GITHUB_WORKFLOW_REF'],'runnerOS':'Linux','runnerArch':'X64'}

def load(name):
    p=HERE/(name+'.py');s=importlib.util.spec_from_file_location(name,p);m=importlib.util.module_from_spec(s);s.loader.exec_module(m);return m

INSTALL_SCRIPT=r'''set -eu
umask 022
mkdir -p /opt /app /usr/local/lib/node_modules
TMPDIR=/opt/rockingest-native-clients NODE_OPTIONS=--max-old-space-size=1024 node /native-install/install.mjs engine /opt/rockingest-native-clients /native-install/pins.json > /out/installer-stdout.json
cp /native-install/install.mjs /app/native-client-install.mjs
cp /native-install/pins.json /app/native-client-pins.json
chmod 0644 /app/native-client-install.mjs /app/native-client-pins.json
for name in codex claude gemini grok; do
    ln -s "/opt/rockingest-native-clients/bin/$name" "/usr/local/bin/$name"
done
for name in @openai @anthropic-ai @google @xai-official; do
    ln -s "/opt/rockingest-native-clients/lib/node_modules/$name" "/usr/local/lib/node_modules/$name"
done
cp /opt/rockingest-native-clients/share/rockingest/native-client-build.json /out/stock-installer-receipt.json
NODE_OPTIONS=--max-old-space-size=1024 node /native-install/install.mjs verify engine /opt/rockingest-native-clients /native-install/pins.json > /out/stock-runtime-receipt.json
# Exact selected payload only; no base OS files, full rootfs, home or cache.
tar --sort=name --numeric-owner --owner=0 --group=0 --mtime=@0 --format=posix \
    --pax-option=delete=atime,delete=ctime -C / -cf /out/native-rootfs.tar \
    opt/rockingest-native-clients app/native-client-install.mjs app/native-client-pins.json \
    usr/local/bin/codex usr/local/bin/claude usr/local/bin/gemini usr/local/bin/grok \
    usr/local/lib/node_modules/@openai usr/local/lib/node_modules/@anthropic-ai \
    usr/local/lib/node_modules/@google usr/local/lib/node_modules/@xai-official
'''
def read_small(path,cap=128*1024):
    st=path.lstat();require(stat.S_ISREG(st.st_mode) and 0<st.st_size<=cap,'hosted_payload_receipt_size')
    return path.read_bytes()
def receipts(work):
    raw=read_small(work/'installer-stdout.json');require(raw.endswith(b'\n') and raw.count(b'\n')==1 and sha(raw[:-1])==STOCK_STDOUT,'hosted_stock_installer_stdout_changed')
    v=json.loads(raw);pretty=read_small(work/'stock-installer-receipt.json')
    require(json.loads(pretty)==v and v['contract']=='rockingest.native-client-build.v1' and v['role']=='engine' and v['pinSha256']==PINS,'hosted_stock_installer_receipt_changed')
    runtime=read_small(work/'stock-runtime-receipt.json');r=json.loads(runtime)
    require(r=={'contract':'rockingest.native-client-runtime.v1','role':'engine','pinSha256':PINS,'buildReceiptSha256':sha(pretty),
                'providers':[{k:p[k] for k in ('provider','version','executableSha256')} for p in v['providers']]},'hosted_stock_runtime_receipt_changed')
    return v,{'stdoutSha256':STOCK_STDOUT,'stdoutFile':'installer-stdout.json','receiptFileSha256':sha(pretty),'receiptFile':'stock-installer-receipt.json',
              'runtimeFile':'stock-runtime-receipt.json','runtimeSha256':sha(runtime)}
def node_identity(item):
    require(item['Id']==NODE_CONFIG and item['Os']=='linux' and item['Architecture']=='amd64' and
            any(ref in item['RepoDigests'] for ref in (NODE,NODE.removeprefix('docker.io/library/'))),'hosted_node_manifest_or_config_changed')
    return {'reference':NODE,'imageId':NODE_CONFIG,'platform':'linux/amd64'}
def member_rows(layer,N):
    rows=[]
    with tarfile.open(layer,'r|gz') as tf:
        for e in tf:
            name=N.clean(e.name)
            row={'name':name,'mode':e.mode,'uid':e.uid,'gid':e.gid,'bytes':e.size,'type':'file' if e.isfile() else 'directory' if e.isdir() else 'symlink' if e.issym() else 'hardlink'}
            require(len(rows)<N.MAX_MEMBERS and (e.isfile() or e.isdir() or e.issym() or e.islnk()),'hosted_native_member_shape')
            if e.isfile():
                h=hashlib.sha256()
                with tf.extractfile(e) as f:
                    while b:=f.read(1024**2):h.update(b)
                row['sha256']=h.hexdigest()
            elif e.issym() or e.islnk():row['target']=e.linkname
            rows.append(row)
    require(len(rows)==len({r['name'] for r in rows}),'hosted_native_member_duplicate')
    return rows
def chunks(layer,out):
    result=[];offset=0;full=hashlib.sha256()
    with layer.open('rb') as f:
        while data:=f.read(CHUNK):
            name=f'chunk-{len(result):05d}.bin';digest=sha(data)
            with (out/name).open('xb') as cell:cell.write(data)
            result.append({'name':name,'offset':offset,'size':len(data),'sha256':digest})
            offset+=len(data);full.update(data)
    require(result and offset==layer.stat().st_size and offset<=3*1024**3,'hosted_native_chunk_size')
    return result,'sha256:'+full.hexdigest(),offset
def json_write(path,value):
    b=(json.dumps(value,sort_keys=True,separators=(',',':'))+'\n').encode()
    with path.open('xb') as f:f.write(b)
    return sha(b)
def payload(work,out,commit,tree,runner,node,pinraw,installraw):
    require(sha(pinraw)==PINS and sha(installraw)==INSTALLER,'hosted_native_git_inputs_changed')
    pins=json.loads(pinraw)
    stock,stock_proof=receipts(work)
    filt=load('stream-export');N=filt.N
    files={'app/native-client-install.mjs':INSTALLER,'app/native-client-pins.json':PINS}
    layer=work/'native-layer.tar.gz'
    with (work/'native-rootfs.tar').open('rb') as src,layer.open('xb') as dest:
        data=filt.filter_rootfs(src,dest,files,pins,stock,pace=False)
    desc={'mediaType':'application/vnd.oci.image.layer.v1.tar+gzip','digest':data['filteredLayerSha256'],'size':data['filteredLayerBytes']}
    with layer.open('rb') as f:
        measured=N.verify_layer(f,desc,data['filteredLayerDiffId'],files,pins,pace=False)
    require(measured==data['verifiedLayer'] and measured['buildReceiptSha256']==stock_proof['receiptFileSha256'],'hosted_native_independent_layer_changed')
    rows=member_rows(layer,N);require(len(rows)==measured['members'],'hosted_native_member_roster_changed')
    member_sha=json_write(out/'native-members.json',{'contract':'rockingest.hosted-native-layer-members.v1','members':rows})
    roster,digest,size=chunks(layer,out)
    require(digest==desc['digest'] and size==desc['size'],'hosted_native_chunk_readback_changed')
    for name in ('installer-stdout.json','stock-installer-receipt.json','stock-runtime-receipt.json'):
        with (out/name).open('xb') as f:f.write(read_small(work/name))
    result={'contract':'rockingest.hosted-native-client-payload.v1','role':'engine','source':{'repository':'Batestinha/rockingest','commit':commit,'tree':tree,'installerSha256':INSTALLER,'pinsSha256':PINS},
            'runner':runner,'node':node,'stock':stock_proof,'layer':{**desc,'diffId':data['filteredLayerDiffId'],'uncompressedBytes':measured['uncompressedBytes'],
               'verifiedLayer':measured,'memberFile':'native-members.json','memberSha256':member_sha,'chunks':roster}}
    manifest_sha=json_write(out/'native-client-payload.json',result)
    print(json.dumps({'contract':result['contract'],'manifestSha256':manifest_sha,'layerDigest':digest,'size':size,'chunks':len(roster),'source':result['source'],'runner':runner},sort_keys=True))
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--scratch',type=Path,required=True);p.add_argument('--out',type=Path,required=True);a=p.parse_args()
    commit=git('rev-parse','HEAD');tree=git('rev-parse','HEAD^{tree}');runner=metadata(os.environ,commit,tree)
    require(not git('status','--porcelain','--untracked-files=all'),'hosted_payload_checkout_dirty')
    pinraw=(HERE/'pins.json').read_bytes();installraw=(HERE/'install.mjs').read_bytes()
    require(sha(pinraw)==PINS and sha(installraw)==INSTALLER,'hosted_payload_git_pins_changed')
    root=Path(os.environ['RUNNER_TEMP']).resolve()
    for target in (a.scratch,a.out):
        require(target.parent==root and not target.exists(),'hosted_payload_output_scope')
        target.mkdir(mode=0o700)
    sp.run(['/usr/bin/docker','pull','--platform','linux/amd64',NODE],check=True,timeout=600)
    [item]=json.loads(sp.check_output(['/usr/bin/docker','image','inspect',NODE],timeout=30));node=node_identity(item)
    # Only the two exact official installer inputs and the task-owned output
    # directory enter the disposable official Node runtime. No Git, auth,
    # Actions env, home, host socket, provider secret or source data mount.
    sp.run(['/usr/bin/docker','run','--rm','--pull=never','--platform','linux/amd64','--user','0:0','--entrypoint','/bin/sh',
        '--mount',f'type=bind,src={HERE/"install.mjs"},dst=/native-install/install.mjs,readonly',
        '--mount',f'type=bind,src={HERE/"pins.json"},dst=/native-install/pins.json,readonly',
        '--mount',f'type=bind,src={a.scratch},dst=/out',NODE,'-c',INSTALL_SCRIPT],check=True,timeout=2500)
    payload(a.scratch,a.out,commit,tree,runner,node,pinraw,installraw)
if __name__=='__main__':main()
