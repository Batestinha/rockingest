"""Materialize only actual immutable service sources to newly prepared case."""
import argparse,hashlib,io,json,os,subprocess,tarfile
from pathlib import Path,PurePosixPath
import replay
HERE=Path(__file__).resolve().parent
def main():
 p=argparse.ArgumentParser();p.add_argument('--repo',type=Path,required=True);p.add_argument('--commit',required=True);p.add_argument('--stage',type=Path,required=True);a=p.parse_args()
 replay.need(replay.OID.fullmatch(a.commit) and replay.git(a.repo,'rev-parse',a.commit+'^{commit}').decode()==a.commit,'runtime_commit')
 root=a.stage/'runtime';replay.need(not root.exists(),'new_runtime_root_required');root.mkdir(mode=0o700)
 paths=('engine/rockingest_engine','workers/guide_observer/src','workers/guide_observer/engineering_gate.py','workers/ingestion/src','workers/web_capture/src','scripts/qualification')
 raw=subprocess.check_output(['git','-C',str(a.repo),'archive',a.commit,*paths],timeout=30)
 replay.need(len(raw)<=48*1024**2,'runtime_archive_bound')
 files={}
 with tarfile.open(fileobj=io.BytesIO(raw)) as t:
  for m in t:
   n=PurePosixPath(m.name)
   if not m.isfile() or n.suffix not in ('.py','.json','.sql') or set(n.parts)&{'gold','baselines','tests','checks','engineering_benchmark'}:continue
   replay.need(not n.is_absolute() and '..' not in n.parts and m.size<=4*1024**2,'runtime_member')
   data=t.extractfile(m).read();target=root/str(n);target.parent.mkdir(parents=True,exist_ok=True);replay.save(target,data,0o444);files[str(n)]=replay.sha(data)
 for name in ('replay.py','peer.py','host.py','broker_git_probe.py','external_replay.py','shared_meter.py','collect_closed_broker.py'):
  data=(HERE/name).read_bytes();target=root/'operator'/name;target.parent.mkdir(exist_ok=True);replay.save(target,data,0o444);files['operator/'+name]=replay.sha(data)
 meta={'contract':'rockingest.historical-benchmark-runtime.v1','commit':a.commit,'tree':replay.git(a.repo,'rev-parse',a.commit+'^{tree}').decode(),'gateSha256':files['workers/guide_observer/engineering_gate.py'],'files':files}
 replay.save(a.stage/'runtime.json',meta);print(json.dumps({'runtimeSha256':replay.sha((a.stage/'runtime.json').read_bytes()),'files':len(files),'gateSha256':meta['gateSha256'],'commit':a.commit},sort_keys=True))
if __name__=='__main__':main()
