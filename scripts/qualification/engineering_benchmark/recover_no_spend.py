"""Additive same-source historical benchmark recovery *only* after demonstrated zero reservations."""
import argparse
import hashlib
import json
from pathlib import Path
import os
import shutil
import sqlite3
import stat
import subprocess as sp

HOST=Path('/srv/topomare-hot/staging')
def require(v,c):
    if not v:raise ValueError(c)
def sha(p):
    p=Path(p).absolute();s=p.lstat()
    require(p==p.resolve(strict=True) and stat.S_ISREG(s.st_mode) and s.st_size<=80*1024**2,'recovery_file_scope')
    with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def read(p,h):
    require(sha(p)==h,'recovery_pin_changed')
    return json.loads(p.read_bytes())
def save(p,v):
    fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o400)
    with os.fdopen(fd,'w') as f:json.dump(v,f,sort_keys=True,separators=(',',':'));f.write('\n');f.flush();os.fsync(f.fileno())
def clone(src,dst):
    require(not dst.exists() and src.resolve(strict=True)==src and src.is_dir(),'recovery_clone_scope')
    # Copy-on-write where available; no shared writable inode or changing the
    # original journal/candidate repo. Only this exact task-owned subtree.
    sp.run(['cp','-a','--reflink=auto','--',str(src),str(dst)],check=True,timeout=40)
def file_copy(src,dst):
    require(not dst.exists() and src.resolve(strict=True)==src and src.is_file(),'recovery_copy_scope')
    dst.parent.mkdir(parents=True,exist_ok=True)
    sp.run(['cp','-a','--reflink=auto','--',str(src),str(dst)],check=True,timeout=15)
def git(repo,*args):
    return sp.check_output(['/usr/bin/git','--no-replace-objects','-C',str(repo),'-c','gc.auto=0','-c','core.hooksPath=/dev/null',*args],
        env={'PATH':'/usr/bin:/bin','HOME':'/nonexistent','GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null','GIT_ALLOW_PROTOCOL':'file'},
        timeout=20,stderr=sp.DEVNULL).decode().strip()
def reconcile(old,pins):
    closure=read(old/'closure.json',pins['closureSha256'])
    require(closure['allPeersRemoved'] is True and closure['created']==closure['removed'] and set(closure['created'])=={'source','broker','client'} and closure['ownerWrites']==0,
        'prior_peer_closure_incomplete')
    for cid in closure['created'].values():
        require(isinstance(cid,str) and len(cid)==64 and all(c in '0123456789abcdef' for c in cid),'prior_peer_id_invalid')
        res=sp.run(['docker','inspect','--type','container',cid],capture_output=True,timeout=8)
        require(res.returncode==1 and cid.encode() in res.stderr and b'no such' in res.stderr.lower(),'prior_peer_still_exists')
    jj=old/'journal/history.sqlite'
    for p,h,n in [(jj,pins['journalSha256'],pins['journalBytes']),(Path(str(jj)+'-wal'),pins['walSha256'],0),(Path(str(jj)+'-shm'),pins['shmSha256'],32768)]:
        require(sha(p)==h and p.stat().st_size==n,'prior_journal_changed')
    with sqlite3.connect(jj.as_uri()+'?mode=ro&immutable=1',uri=True) as db:
        counts={name:db.execute('SELECT count(*) FROM '+name).fetchone()[0] for name in ('jobs','calls','qualification_reservations','qualification_work_claims')}
    require(counts=={'jobs':0,'calls':0,'qualification_reservations':0,'qualification_work_claims':0},'prior_dispatch_or_reservation_exists')
    dispatch=read(old/'client/dispatch.json',pins['dispatchSha256']);uncertain=read(old/'client/native-uncertain.json',pins['uncertainSha256'])
    require(dispatch['requestKey']==uncertain['requestKey'] and dispatch['mayHaveDispatched'] is True and uncertain['replayForbiddenWithoutJournalResolution'] is True,
        'prior_native_dispatch_identity_changed')
    return {'priorStage':str(old),'closureSha256':pins['closureSha256'],'journalSha256':pins['journalSha256'],'dispatchSha256':pins['dispatchSha256'],
        'uncertainSha256':pins['uncertainSha256'],'requestKey':dispatch['requestKey'],'reservationCounts':counts,
        'originalUncertaintyRetained':True,'nativeCalls':0,'ownerWrites':0}
def recover(old,new,delta,pins,delta_sha):
    require(old.parent==new.parent==HOST and old.resolve(strict=True)==old and new.name.startswith('rk-historical-bench-') and not new.exists() and
        delta.resolve(strict=True)==delta,'new_private_recovery_stage_required')
    continuity=reconcile(old,pins)
    prepared=read(old/'prepared.json',pins['preparedSha256']);runtime=read(old/'runtime.json',pins['runtimeSha256'])
    amendment=read(delta/'delta.json',delta_sha);target=read(delta/'runtime.json',amendment['candidateRuntimeSha256'])
    require(amendment['contract']=='rockingest.historical-benchmark-runtime-delta.v1' and amendment['previousRuntimeSha256']==pins['runtimeSha256'] and
        sorted(amendment['changed'])==sorted(k for k,v in target['files'].items() if runtime['files'].get(k)!=v) and
        amendment['removed']==sorted(set(runtime['files'])-set(target['files'])) and not amendment['removed'],'runtime_delta_roster')
    for k,h in runtime['files'].items():require(sha(old/'runtime'/k)==h,'prior_runtime_file_changed')
    for k in amendment['changed']:require(sha(delta/'runtime'/k)==target['files'][k],'new_runtime_delta_changed')
    source=read(old/'source/index.json',prepared['sourceIndexSha256']);obs=read(old/'client/observation.json',prepared['clientObservationSha256'])
    for e in source['entries']:require(sha(old/'source'/e['blobSha256'])==e['blobSha256'],'prior_source_blob_changed')
    base=old/'client/baseline.git';require(git(base,'for-each-ref','--format=%(refname):%(objectname)')=='refs/heads/baseline:'+prepared['baseline'] and
        git(base,'rev-parse',prepared['baseline']+'^{tree}')==prepared['baselineTree'] and not (base/'objects/info/alternates').exists() and not git(base,'remote'),
        'prior_baseline_changed')
    # Write a new owned stage only; no predecessor file is modified.
    new.mkdir(mode=0o700)
    save(new/'predecessor-no-spend.json',continuity)
    clone(old/'source',new/'source');clone(old/'runtime',new/'runtime');(new/'client').mkdir(mode=0o700)
    clone(base,new/'client/baseline.git')
    file_copy(old/'client/observation.json',new/'client/observation.json');file_copy(old/'feed-token',new/'feed-token');file_copy(old/'prepared.json',new/'prepared.json')
    for k in amendment['changed']:
        p=new/'runtime'/k
        if p.exists():p.unlink()
        file_copy(delta/'runtime'/k,p)
    file_copy(delta/'runtime.json',new/'runtime.json')
    for k,h in target['files'].items():require(sha(new/'runtime'/k)==h,'recovered_runtime_file_changed')
    result={**continuity,'newStage':str(new),'preparedSha256':pins['preparedSha256'],'runtimeSha256':amendment['candidateRuntimeSha256'],'deltaSha256':delta_sha}
    save(new/'recovery-created.json',result);return result
def main():
    p=argparse.ArgumentParser(description=__doc__)
    for k in ('old','new','delta','pins'):p.add_argument('--'+k,type=Path,required=True)
    p.add_argument('--pins-sha',required=True);p.add_argument('--delta-sha',required=True);a=p.parse_args()
    require(os.geteuid()==0,'root_private_operator_required')
    print(json.dumps(recover(a.old,a.new,a.delta,read(a.pins,a.pins_sha),a.delta_sha),sort_keys=True))
if __name__=='__main__':main()
