"""Offline stock adapter for a *settled* historical broker reply, no native transport."""
import argparse
from contextlib import closing
from pathlib import Path
import json
import sqlite3
import subprocess as sp

import replay as r
import portable_cases as exact


def pinned(p,descriptor):
    raw=r.safe_file(p);r.need(descriptor and r.sha(raw)==descriptor['sha256'] and len(raw)==descriptor['bytes'],'stored_reply_pin_changed')
    return raw

def reopen(a):
    from rockingest_guide_observer import engineering_consumer as consumer,engineering_native_protocol as wire
    collection_raw=r.safe_file(a.collection);r.need(r.sha(collection_raw)==a.collection_sha,'stored_prior_collection_changed')
    collection=json.loads(collection_raw);prior=next((x for x in collection['stages'] if x['stage']==a.recorded_stage),None)
    r.need(prior is not None and prior['closed'] and prior['ownerWrites']==0,'stored_prior_not_closed')
    stage=a.stage.absolute();files=prior['files']
    closure=json.loads(pinned(stage/'closure.json',files['closure.json']))
    r.need(closure['allPeersRemoved'] and closure['created']==closure['removed'],'stored_old_peers_open')
    body=pinned(stage/'client/native-reply.json',files['client/native-reply.json'])
    request=json.loads(pinned(stage/'client/request.json',files['client/request.json']))
    plan=json.loads(pinned(stage/'client/plan.json',files['client/plan.json']))
    prepared=json.loads(pinned(stage/'prepared.json',files['prepared.json']))
    meta=json.loads(pinned(a.runtime_stage/'runtime.json',files['runtime.json']))
    for module,name in ((consumer,'engineering_consumer.py'),(wire,'engineering_native_protocol.py')):
        relative='workers/guide_observer/src/rockingest_guide_observer/'+name
        actual=Path(module.__file__).absolute()
        r.need(actual==a.runtime_stage/'runtime'/relative and r.sha(r.safe_file(actual))==meta['files'][relative],
           'stored_stock_consumer_module_changed')
    gate=wire.gate_module(str(a.runtime_stage/'runtime/workers/guide_observer/engineering_gate.py'),meta['gateSha256'])
    req=wire.parse_request(gate,request);reply=wire.strict_json(body)
    r.need(req['key']==prior['requestKey']==plan['requestKey']==reply['key'] and req['baseline']==prior['baseline']==prepared['baseline'] and
        reply['status']=='candidate' and plan['responseContract']==req['responseContract'],'stored_candidate_identity_changed')
    journal=stage/'journal/history.sqlite';pinned(journal,files['journal/history.sqlite'])
    wal=Path(str(journal)+'-wal')
    r.need(not wal.exists() or wal.stat().st_size==0,'stored_journal_wal_unclosed')
    with closing(sqlite3.connect(journal.as_uri()+'?mode=ro&immutable=1',uri=True)) as db:
        job=db.execute('SELECT status,receipt FROM jobs WHERE key=?',(req['key'],)).fetchone()
        r.need(job and job[0]=='candidate' and job[1] and json.loads(job[1])==reply,'stored_broker_candidate_not_settled')
        call_rows=db.execute('SELECT id,kind,receipt FROM calls WHERE job=? ORDER BY started,id',(req['key'],)).fetchall()
        r.need(call_rows and all(raw and (json.loads(raw).get('nativeResponseSha256') or json.loads(raw).get('dispatch')=='not_dispatched') for _,_,raw in call_rows),
            'stored_native_call_uncertain')
        provider=reply['provider'];paid=next((json.loads(raw) for ident,kind,raw in call_rows if ident==provider['attemptId'] and kind=='reader_engineering'),None)
        r.need(paid and paid['nativeResponseSha256']==provider['nativeResponseSha256'] and paid['route']==provider['route'],'stored_provider_attempt_changed')
        r.need({ident for ident,_,_ in call_rows}=={x['id'] for x in prior['calls']},'stored_journal_call_roster_changed')
    obs_raw=r.safe_file(stage/'client/observation.json');r.need(r.sha(obs_raw)==prepared['clientObservationSha256'],'stored_observation_changed')
    obs=json.loads(obs_raw);base=stage/'baseline-read.git'
    objects=exact.reachable(base,req['baseline'])
    r.need(exact.git(base,'rev-parse',req['baseline']+'^{tree}').decode().strip()==prepared['baselineTree'],'stored_historical_tree_changed')
    identity=r.digest(['stored-native-materialization-v1',req['key'],r.sha(body),req['baseline'],meta['gateSha256'],prior['files']['journal/history.sqlite']['sha256']])
    return consumer,gate,req,reply,plan,obs,base,objects,identity,r.sha(body),prior

def resolve(a):
    consumer,gate,req,reply,plan,obs,base,objects,identity,reply_sha,prior=reopen(a)
    output=a.output.absolute();r.need(output.parent.resolve()==output.parent and not output.is_symlink(),'stored_resolution_output_scope')
    bare=output/'candidate.git';receipt=output/'resolution.json'
    if receipt.is_file():
        old=r.json_read(receipt)
        r.need(old['identity']==identity and old['requestKey']==req['key'] and old['replyFileSha256']==reply_sha and old['nativeCalls']==0,'stored_resolution_identity_changed')
        if old['status']=='candidate':
            gate.git_changes(bare,req['baseline'],old['candidate'],[req['format']])
            ref=consumer.state.candidate_branch(req['primaryWorkId'],old['candidate'])
            r.need(exact.git(bare,'show-ref','--verify','--hash','refs/heads/'+ref).decode().strip()==old['candidate'],'stored_candidate_ref_changed')
        return {**old,'unchanged':True}
    r.need(not output.exists(),'stored_resolution_incomplete_requires_independent_reconciliation')
    output.mkdir(mode=0o700)
    r.save(output/'started.json',{'identity':identity,'requestKey':req['key'],'replyFileSha256':reply_sha,'nativeCalls':0})
    sp.run(['cp','-a','--reflink=auto','--',str(base),str(bare)],check=True,timeout=40)
    r.need(exact.reachable(bare,req['baseline'])==objects,'stored_resolution_baseline_copy_changed')
    repo=consumer.CandidateRepo(bare,req['baseline'],gate,output,access_profile=req.get('accessProfile'))
    answer=r.confirm_native_reply(consumer,reply,req,plan['routes'],repo)
    r.need(answer is not None,'stored_broker_candidate_output_missing')
    result={'contract':'rockingest.stored-native-materialization.v1','identity':identity,'requestKey':req['key'],'baseline':req['baseline'],
       'replyFileSha256':reply_sha,'originalJournalSha256':prior['files']['journal/history.sqlite']['sha256'],
       'historicalReplay':True,'nativeCalls':0,'staticGateSha256':r.sha(Path(gate.__file__).read_bytes()),'status':'candidate'}
    try:
        candidate=repo.stage(req,answer,obs['firstSeen']);repo.stage_ref(req['primaryWorkId'],candidate)
        changes,affected=consumer.declaration(req,answer,candidate)
        result.update(candidate=candidate,readerDeclaration=changes,affected=affected)
    except consumer.StaticGateBlocked as error:
        result.update(status='static_rejected',candidate=error.candidate,staticReason=error.proof)
    r.save(receipt,result)
    return {**result,'unchanged':False}
def main():
    p=argparse.ArgumentParser(description=__doc__)
    for k in ('stage','runtime-stage','collection','output'):p.add_argument('--'+k,type=Path,required=True)
    p.add_argument('--recorded-stage',required=True);p.add_argument('--collection-sha',required=True);a=p.parse_args()
    print(json.dumps(resolve(a),sort_keys=True))
if __name__=='__main__':main()
