"""Create a new private exact historical stage for a preauthorized meter protocol."""
import argparse
from pathlib import Path
import shutil
import subprocess as sp
from contextlib import closing
import json
import os

import replay as r
import shared_meter as meter
import portable_cases as objects

HOST=Path('/srv/topomare-hot/staging')
GRADE_RUNTIME='fe58371c0bc7a56067f71b94dd2b6d0172880bf32f0fc9c103b5bb7da31ac6d7'
def read(path,expected):
    raw=r.safe_file(path);r.need(r.sha(raw)==expected,'round_pin_changed');return json.loads(raw)
def clone(src,dst):
    r.need(src.resolve(strict=True)==src and not dst.exists(),'round_clone_scope')
    sp.run(['cp','-a','--reflink=auto','--',str(src),str(dst)],check=True,timeout=40)
def file(src,dst):
    r.need(src.resolve(strict=True)==src and src.is_file() and not dst.exists(),'round_file_scope')
    dst.parent.mkdir(parents=True,exist_ok=True);clone(src,dst)
def prepare(a):
    source,new,donor,delta,root=a.source_stage,a.new_stage,a.runtime_donor,a.delta,a.meter
    r.need(all(p.parent==HOST and p.resolve(strict=True)==p for p in (source,donor,root)) and new.parent==HOST and
        new.name.startswith('rk-historical-bench-') and not new.exists(),'new_shared_round_scope')
    value=meter.campaign(root,a.campaign_sha)
    prep=read(source/'prepared.json',a.prepared_sha);obs=read(source/'client/observation.json',prep['clientObservationSha256'])
    case,entry=meter.case_plan(value,prep,a.prepared_sha,obs,a.response_contract)
    with closing(meter.open_meter(root)) as db:
        r.need(not db.execute('SELECT 1 FROM benchmark_runs WHERE case_sha=? AND profile=?',(case['caseSha256'],a.response_contract)).fetchone(),
               'shared_round_already_attempted')
        meter.exact_predecessor(db,root,case,entry)
    if entry['previousRequestKey']:
        prior=r.json_read(source/'client/plan.json');closed=r.json_read(source/'closure.json')
        r.need(prior['requestKey']==entry['previousRequestKey'] and closed['allPeersRemoved'] and closed['created']==closed['removed'],'shared_round_source_predecessor_not_closed')
        base=source/'baseline-read.git'
    else:
        r.need(not (source/'started.json').exists() and not (source/'journal').exists(),'shared_first_round_already_started')
        base=source/'client/baseline.git'
    exact_objects=objects.reachable(base,prep['baseline'])
    r.need(objects.git(base,'rev-parse',prep['baseline']+'^{tree}').decode().strip()==prep['baselineTree'],'shared_round_baseline_changed')
    index=read(source/'source/index.json',prep['sourceIndexSha256'])
    for e in index['entries']:r.need(r.sha(r.safe_file(source/'source'/e['blobSha256']))==e['blobSha256'],'shared_round_evidence_changed')
    if index.get('external'):
        for rel,digest in index['storeFiles'].items():r.need(r.sha(r.safe_file(source/'source'/rel))==digest,'shared_round_external_store_changed')
    old=read(donor/'runtime.json',GRADE_RUNTIME);amend=read(delta/'delta.json',a.delta_sha)
    target=read(delta/'runtime.json',amend['candidateRuntimeSha256'])
    r.need(amend['previousRuntimeSha256']==GRADE_RUNTIME and amend['contract']=='rockingest.historical-benchmark-runtime-delta.v1' and
          not amend['removed'] and set(amend['changed'])=={k for k,v in target['files'].items() if old['files'].get(k)!=v} and not set(old['files'])-set(target['files']),
          'shared_round_runtime_delta_changed')
    for k,v in old['files'].items():r.need(r.sha(r.safe_file(donor/'runtime'/k))==v,'shared_round_runtime_donor_changed')
    for k in amend['changed']:r.need(r.sha(r.safe_file(delta/'runtime'/k))==target['files'][k],'shared_round_runtime_delta_file_changed')
    new.mkdir(mode=0o700)
    clone(source/'source',new/'source');clone(donor/'runtime',new/'runtime')
    (new/'client').mkdir(mode=0o700);clone(base,new/'client/baseline.git')
    for rel in ('prepared.json','feed-token','client/observation.json'):file(source/rel,new/rel)
    for k in amend['changed']:
        dest=new/'runtime'/k
        if dest.exists():dest.unlink()
        file(delta/'runtime'/k,dest)
    file(delta/'runtime.json',new/'runtime.json')
    for k,v in target['files'].items():r.need(r.sha(r.safe_file(new/'runtime'/k))==v,'shared_round_installed_runtime_changed')
    r.need(objects.reachable(new/'client/baseline.git',prep['baseline'])==exact_objects,'shared_round_baseline_copy_changed')
    result={'contract':'rockingest.shared-historical-stage.v1','stage':str(new),'sourceStage':str(source),'caseSha256':prep['caseSha256'],
        'preparedSha256':a.prepared_sha,'runtimeSha256':amend['candidateRuntimeSha256'],'responseContract':a.response_contract,
        'previousRequestKey':entry['previousRequestKey'],'campaignSha256':a.campaign_sha,'sourceSnapshot':obs['sourceSnapshot'],
        'baseline':prep['baseline'],'independentHistoricalObjectCount':len(exact_objects),'providerCalls':0}
    r.save(new/'shared-stage-prepared.json',result);return result
def main():
    p=argparse.ArgumentParser(description=__doc__)
    for k in ('source-stage','new-stage','runtime-donor','delta','meter'):p.add_argument('--'+k,type=Path,required=True)
    for k in ('prepared-sha','delta-sha','campaign-sha','response-contract'):p.add_argument('--'+k,required=True)
    a=p.parse_args();r.need(os.geteuid()==0,'private_root_required');print(json.dumps(prepare(a),sort_keys=True))
if __name__=='__main__':main()
