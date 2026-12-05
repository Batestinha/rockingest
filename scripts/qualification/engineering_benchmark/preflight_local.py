"""Verify an existing prepared stage against its *packaged* stock API, without provider calls.

Run in a fresh process with the packaged engine/workers PYTHONPATH. A route
fixture exercises request parsing only; it is not commissioning evidence.
"""
import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

import replay


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--stage',type=Path,required=True)
    p.add_argument('--port',type=int,default=27117)
    p.add_argument('--context-mode');p.add_argument('--runtime-stage',type=Path)
    a=p.parse_args()
    stage=a.stage.absolute()
    from rockingest_engine import guide_engineering_broker as stock
    from rockingest_guide_observer import engineering_consumer as c, engineering_native_protocol as wire
    from rockingest_guide_observer.__main__ import Feed,FeedError
    runtime_stage=a.runtime_stage.absolute() if a.runtime_stage else stage
    meta=replay.json_read(runtime_stage/'runtime.json')
    for path,digest in meta['files'].items():
        replay.need(replay.sha(replay.safe_file(runtime_stage/'runtime'/path))==digest,'runtime_file_changed')
    options=argparse.Namespace(client=stage/'client',gate=runtime_stage/'runtime/workers/guide_observer/engineering_gate.py',
        gate_sha=meta['gateSha256'],access_profile=wire.EXTENDED_PROFILE,broker_origin='http://127.0.0.1:1',
        broker_token=stage/'feed-token',policy_sha='2'*64,timeout=20,context_mode=a.context_mode)
    before=c.Broker.routes
    c.Broker.routes=lambda self:{'routeCount':1,'routeEpoch':'1'*64,'routes':[]}
    try:
        request,_,_,_,repo,_,row=replay.prepare_request(options)
    finally:
        c.Broker.routes=before
    original_index=repo.source_index()
    replay.need(not any('/gold/' in r['path'] or '/checks/' in r['path'] for r in original_index),'checker_path_offered')
    cfg={'feedOrigin':f'http://127.0.0.1:{a.port}','feedTokenFile':str(stage/'feed-token'),'callSeconds':30,
         'readRepository':str(stage/'client/baseline.git'),'readBaseline':request['baseline']}
    if hasattr(stock,'initial_baseline'):
        # This is the native gate before reservation, including exact Git bytes.
        stock.initial_baseline(repo.gate,cfg,request)
    child=subprocess.Popen([sys.executable,'-B',str(runtime_stage/'runtime/operator/replay.py'),'serve','--source',
        str(stage/'source'),'--token',str(stage/'feed-token'),'--port',str(a.port)])
    try:
        time.sleep(.7)
        replay.need(child.poll() is None,'private_scoped_feed_unavailable')
        evidence,images,transient=stock.evidence_rows(cfg,request)
        replay.need(evidence and len(evidence)==len(request['refs']) and not transient,'historical_native_evidence_unavailable')
        page=stock.scoped_page(cfg,request,{'kind':'source_projection','key':request['primaryWorkId'],'page':0},evidence)
        replay.need('historicalReplay' in page['content'],'missing_historical_projection_label')
        hold=row['hold'];ref=row['refs'][0]
        feed=Feed(cfg['feedOrigin'],stage/'feed-token',8)
        negatives=[]
        for snapshot,cap in [(ref['snapshot'],'f'*64),('e'*64,ref['capability'])]:
            try:
                if m:=row.get('externalFinding'):
                    feed.request('/editions/'+m['sourceId']+'/'+m['editionId']+'/external-findings/'+m['findingId']+'/evidence/'+ref['evidenceId'],{'item':ref['itemKey'],'snapshot':snapshot},1024*1024,capability=cap)
                else:feed.evidence(hold['sourceId'],hold['editionId'],hold['inventoryId'],ref['itemKey'],ref['evidenceId'],snapshot,cap)
            except FeedError as error:
                negatives.append(str(error))
            else:
                raise ValueError('historical_scope_negative_passed')
        print(replay.canonical({'contract':'rockingest.historical-benchmark-local-preflight.v1','historicalReplay':True,
            'routeFixtureOnly':True,'providerCalls':0,'ownerWrites':0,'responseContract':request['responseContract'],
            'inlineReaders':len(request['readers']),'editableReaders':len(request.get('editableIndex',request['readers'])),
            'sourceIndex':len(request['sourceIndex']),'requestBytes':len(wire.packed(request).encode()),
            'reopenedEvidence':[{'kind':e['kind'],'sourceSha256':e['sourceSha256'],'bytesSha256':e['bytesSha256']} for e in evidence],
            'nativeImages':len(images),'sourceProjectionBytes':page['byteSize'],'sourceProjectionNextPage':page['nextPage'],
            'negativeRefusals':negatives}).decode())
    finally:
        child.terminate();child.wait(timeout=5)


if __name__=='__main__':
    main()
