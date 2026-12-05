#!/usr/bin/env python3
"""Trusted, offline recheck of one settled native candidate after a gate change.

No broker transport, source grant, work mutation, model dispatch or promotion.
Inputs are independently pinned closed retained snapshots, not a new request.
"""
import argparse
from contextlib import ExitStack,closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys

from rockingest_guide_observer import engineering as state, engineering_consumer as consumer, engineering_native_protocol as wire

CONTRACT='rockingest.reader-engineering-static-recheck.v1'
STATIC='reader_candidate_failed_static_gate_policy'
MAX_DB=128*1024**2
MAX_OUTPUT=1024*1024


class RecheckError(Exception):pass


def need(ok,code):
    if not ok:raise RecheckError(code)


def checked_file(path,pin,limit,*,read=False):
    need(wire.matches(wire.SHA,pin) and path.absolute()==path.resolve(strict=True),'recheck_input_path_or_pin')
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,'rb') as stream:
        info=os.fstat(stream.fileno());need(stat.S_ISREG(info.st_mode) and info.st_uid in (0,os.geteuid()) and
             not info.st_mode&0o022 and 0<info.st_size<=limit,'recheck_input_not_protected')
        hasher=sha256();data=[];total=0
        while block:=stream.read(1024*1024):
            total+=len(block);need(total<=limit,'recheck_input_limit');hasher.update(block)
            if read:data.append(block)
        last=os.fstat(stream.fileno());need(info.st_ino==last.st_ino and info.st_mtime_ns==last.st_mtime_ns and
             total==info.st_size and hasher.hexdigest()==pin,'recheck_input_digest_changed')
    return b''.join(data) if read else pin


def closed_db(path,pin):
    checked_file(path,pin,MAX_DB)
    wal=Path(str(path)+'-wal')
    need(not wal.is_symlink() and (not wal.exists() or wal.is_file() and wal.stat().st_size==0),'recheck_database_not_closed')
    db=sqlite3.connect(path.as_uri()+'?mode=ro&immutable=1',uri=True);db.row_factory=sqlite3.Row
    return db


def original_request(work,ledger,repo,scopes,plan):
    item=work.execute('SELECT * FROM work WHERE id=?',(plan['workId'],)).fetchone()
    need(item and item['state']=='no_code' and item['available'] and item['submission'] and item['offer'],'recheck_work_not_static_terminal')
    previous=wire.strict_json(item['submission']);offer=wire.strict_json(item['offer'])
    need(previous['reason']==STATIC and previous['outcome']=='no_code' and previous['workId']==item['id']==plan['workId'] and
         previous['generation']==item['generation']==offer['generation']==plan['selection']['generation'] and
         offer['offerSha256']==plan['selection']['offerSha256']==state.digest({k:v for k,v in offer.items() if k!='offerSha256'}) and
         item['first_seen']==offer['observation']['firstSeen']==plan['firstSeen'] and
         plan['scope']['candidateRelease']==repo.baseline,'recheck_original_work_or_offer_changed')
    run=work.execute('SELECT * FROM native_runs WHERE key=? AND work_id=?',(plan['requestKey'],item['id'])).fetchone()
    need(run is not None and run['phase'] in ('prepared','static_rejected'),'recheck_original_native_run_missing')
    history=work.execute("SELECT kind,details FROM events WHERE work_id=? AND kind IN ('native_prepared','native_static_rejected','no_code') ORDER BY sequence",
                         (item['id'],)).fetchall()
    prepared=[wire.strict_json(r['details']) for r in history if r['kind']=='native_prepared']
    need(len(prepared)==1 and prepared[0]['requestKey']==run['key'] and prepared[0]['baseline']==repo.baseline and
         wire.strict_json(history[-1]['details'])==previous and history[-1]['kind']=='no_code','recheck_original_event_chain_changed')
    original=prepared[0]
    need(original['routeEpoch']==plan['routeEpoch'] and original.get('policySha256')==plan.get('policySha256') and
         original.get('responseContract')==plan['responseContract'],'recheck_original_route_changed')
    seen=state.current(ledger,item['hold_key'])
    need(state.claimable(seen) and seen['snapshot']==plan['selection']['snapshot'] and
         seen['holdKey']==plan['selection']['holdKey'] and state.digest(state.substantive(seen))==plan['selection']['substantiveSha256'] and
         state.substantive(seen)==state.substantive(offer['observation']),'recheck_original_ledger_changed')
    request=consumer.make_request(repo.gate,ledger,repo,scopes,offer,original.get('routeEpoch'),original.get('engineer'),
         policy_sha256=original.get('policySha256'),response_contract=original.get('responseContract'),previous_invalid=original.get('previousInvalid'))
    need(request['key']==plan['requestKey']==run['key'] and sha256(wire.packed(request).encode()).hexdigest()==plan['requestSha256'],
         'recheck_original_request_bytes_changed')
    need(plan['primary']==next(h for h in request['holds'] if h['workId']==item['id']) and
         all(plan['scope'][k]==plan['primary'][k] for k in ('sourceId','editionId','originalSha256','inventoryId','section')),
         'recheck_original_target_scope_changed')
    return item,previous,offer,run,history,request


def broker_answer(db,run,request,plan,output,receipt_sha):
    job=db.execute('SELECT * FROM jobs WHERE key=?',(request['key'],)).fetchone()
    need(job and job['status']=='candidate' and job['receipt'] and sha256(job['receipt'].encode()).hexdigest()==receipt_sha,
         'recheck_original_broker_candidate_missing')
    reply=wire.strict_json(job['receipt']);need(reply['inputSha256']==job['input_sha'] and reply['output']==output,
         'recheck_original_native_output_changed')
    answer=consumer.confirmed_reply(reply,request,policy_routes=plan['routes'])
    need(answer is not None and (run['result_sha'] is None if run['phase']=='prepared' else run['result_sha']==wire.digest(reply)),
         'recheck_worker_broker_receipt_changed')
    p=reply['provider'];reader=db.execute("SELECT receipt,job FROM calls WHERE id=? AND job=? AND kind='reader_engineering'",
            (p['attemptId'],request['key'])).fetchone();canary=db.execute("SELECT receipt,job FROM calls WHERE id=? AND kind='engineering_canary'",(p['canaryId'],)).fetchone()
    need(reader and canary and reader['receipt'] and canary['receipt'],'recheck_original_native_calls_missing')
    observed=wire.strict_json(reader['receipt']);optical=wire.strict_json(canary['receipt'])
    need(observed.get('attemptId')==p['attemptId'] and observed.get('route')==p['route'] and
         observed.get('nativeResponseSha256')==p['nativeResponseSha256'] and optical.get('attemptId')==p['canaryId'] and
         optical.get('route')==p['route'] and wire.matches(wire.SHA,optical.get('nativeResponseSha256')),
         'recheck_original_native_call_binding_changed')
    # The independent pre-dispatch read receipt named exactly the same source
    # evidence IDs and read bytes; never trust an output-only recovered snippet.
    def refs(rows,key):return {(r['workId'],r[key],r['bytesSha256'],r['sourceSha256']) for r in rows}
    need(0<len(reply['evidence'])==len(refs(reply['evidence'],'evidenceId')) and refs(reply['evidence'],'evidenceId')<=refs(plan['refs'],'id'),
         'recheck_original_evidence_bytes_changed')
    return answer,reply


def evaluate(work,ledger,broker,repo,scopes,old_gate,plan,output,pins):
    need(pins['previousGateSha256']!=pins['gateSha256'],'recheck_gate_version_unchanged')
    item,previous,offer,run,history,request=original_request(work,ledger,repo,scopes,plan)
    answer,reply=broker_answer(broker,run,request,plan,output,pins['brokerReceiptSha256'])
    current_issue=None
    try:candidate=repo.stage(request,answer,offer['observation']['firstSeen'])
    except consumer.StaticGateBlocked as error:
        candidate=error.candidate;current_issue=error.proof
    try:old_gate.git_changes(repo.path,repo.baseline,candidate,[request['format']])
    except old_gate.GateError as error:prior_issue=error.issue
    else:raise RecheckError('recheck_previous_gate_did_not_reject')
    if run['phase']=='static_rejected':
        reported=[wire.strict_json(r['details']) for r in history if r['kind']=='native_static_rejected']
        need(len(reported)==1 and run['candidate']==candidate and reported[0]['candidate']==candidate and
             reported[0]['resultSha256']==wire.digest(reply) and reported[0]['staticGate']=={
                 'gateSha256':pins['previousGateSha256'],'code':prior_issue['code'],**({'path':prior_issue['path']} if 'path' in prior_issue else {})},
             'recheck_original_precise_gate_refusal_changed')
    else:need(run['candidate'] is None,'recheck_legacy_candidate_run_unexpected')
    result={'contract':CONTRACT,'workId':item['id'],'requestKey':request['key'],'baseline':repo.baseline,'candidate':candidate,
            'sourceSnapshot':plan['selection']['snapshot'],'originalSubmissionSha256':previous['submissionSha256'],
            'originalWorkerOutcome':'no_code','originalWorkerReason':STATIC,'originalNativeOutcome':'candidate',
            'originalNativeResultSha256':wire.digest(reply),'nativeResponseSha256':reply['provider']['nativeResponseSha256'],
            'nativeAttemptId':reply['provider']['attemptId'],'canaryAttemptId':reply['provider']['canaryId'],
            'priorGateIssue':prior_issue,'currentGateIssue':current_issue,'pins':pins,'nativeDispatches':0,
            'workStateChanged':False,'promotionAuthorized':False}
    result['decision']='static_rejected' if current_issue else 'unreviewed_candidate'
    if current_issue is None:
        changes,affected=consumer.declaration(request,answer,candidate)
        observed=state.declared_targets(work,ledger,item['id'],changes,affected)
        repo.stage_ref(item['id'],candidate)
        result['handoff']={'contract':state.CONTRACT,'workId':item['id'],'generation':item['generation'],
             'submissionSha256':state.digest(['independent-static-recheck',result,changes,observed]),
             'outcome':'candidate','ownerStatus':previous['ownerStatus'],'reviewStatus':'unreviewed','branch':state.candidate_branch(item['id'],candidate),
             'changes':changes,'affected':observed,'gateRequestSha256':state.digest(changes),
             'recheckProvenance':state.digest(result)}
    return result


def persist(root,value,gate):
    # Deterministic content-addressed immutable receipt. Idempotent repeat
    # verifies identical bytes; it cannot overwrite an earlier conclusion.
    import tempfile
    root=root.absolute();need(root==root.resolve(strict=True) and root.is_dir() and root.stat().st_uid==os.geteuid() and not root.stat().st_mode&0o022,
                              'recheck_output_not_private')
    def save(name,body):
        raw=gate.canonical(body);path=root/name
        need(len(raw)<=MAX_OUTPUT,'recheck_output_limit')
        with tempfile.NamedTemporaryFile(dir=root,prefix='.static-recheck-',delete=False) as f:
            p=Path(f.name)
            try:
                os.fchmod(f.fileno(),0o600);f.write(raw);f.flush();os.fsync(f.fileno())
                try:os.link(p,path)
                except FileExistsError:need(gate.file_bytes(path,MAX_OUTPUT)==raw,'recheck_receipt_conflict')
            finally:p.unlink()
        return path
    key=gate.digest(value);report=save(key+'.json',value)
    handoff=save(key+'-candidate.json',value['handoff']) if value.get('handoff') else None
    fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY)
    try:os.fsync(fd)
    finally:os.close(fd)
    return {'decision':value['decision'],'report':str(report),'reportSha256':gate.digest(value),'candidateFile':str(handoff) if handoff else None,
            'candidate':value['candidate'],'nativeDispatches':0}


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    for name in ('work','ledger','broker','plan','scope','native-output','previous-gate','gate'):
        ap.add_argument('--'+name,type=Path,required=True);ap.add_argument('--'+name+'-sha',required=True)
    ap.add_argument('--broker-receipt-sha',required=True);ap.add_argument('--baseline',required=True);ap.add_argument('--git-dir',type=Path,required=True);ap.add_argument('--output-directory',type=Path,required=True)
    a=ap.parse_args()
    try:
        def json_pin(name,cap=MAX_OUTPUT):return wire.strict_json(checked_file(getattr(a,name).absolute(),getattr(a,name+'_sha'),cap,read=True))
        old=wire.gate_module(a.previous_gate.absolute(),a.previous_gate_sha);gate=wire.gate_module(a.gate.absolute(),a.gate_sha)
        need(a.baseline and old.valid_oid(a.baseline) and a.previous_gate_sha!=a.gate_sha,'recheck_gate_or_baseline_invalid')
        raw=json_pin('plan');plan=raw.get('result',raw)
        need(plan['status']=='ordinary_no_spend_worker_plan_ready' and plan['nativeCalls']==0,'recheck_plan_not_original_preflight')
        json_pin('scope');output=json_pin('native_output')
        scopes=consumer.scope_registry(a.scope.absolute(),gate)
        out=a.output_directory.absolute();need(out==out.resolve(strict=True) and out.is_dir() and out.stat().st_uid==os.geteuid() and not out.stat().st_mode&0o022,'recheck_output_not_private')
        repo=consumer.CandidateRepo(a.git_dir.absolute(),a.baseline,gate,out)
        pins={'workSha256':a.work_sha,'ledgerSha256':a.ledger_sha,'brokerSha256':a.broker_sha,'planSha256':a.plan_sha,
              'scopeSha256':a.scope_sha,'nativeOutputSha256':a.native_output_sha,'brokerReceiptSha256':a.broker_receipt_sha,
              'previousGateSha256':a.previous_gate_sha,'gateSha256':a.gate_sha}
        with ExitStack() as stack:
            db=[stack.enter_context(closing(closed_db(getattr(a,n).absolute(),getattr(a,n+'_sha')))) for n in ('work','ledger','broker')]
            result=evaluate(*db,repo,scopes,old,plan,output,pins)
        for name in ('work','ledger','broker'):checked_file(getattr(a,name).absolute(),getattr(a,name+'_sha'),MAX_DB)
        print(gate.canonical(persist(a.output_directory,result,gate)).decode())
    except (RecheckError,consumer.WorkBlocked,state.EngineeringError,ValueError,TypeError,KeyError,AttributeError,OSError,sqlite3.Error) as error:
        # Never print retained capability, request or provider strings.
        code=str(error) if isinstance(error,(RecheckError,consumer.WorkBlocked,state.EngineeringError)) and wire.matches(wire.SHORT_CODE,str(error)) else 'recheck_input_or_candidate_unavailable'
        print(json.dumps({'error':code}),file=sys.stderr);raise SystemExit(2) from None
if __name__=='__main__':main()
