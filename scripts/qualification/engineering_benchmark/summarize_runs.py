"""Read-only native benchmark accounting; independent gate result is never inferred."""
import argparse
import importlib.util
import os
import stat
import re
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from contextlib import closing

ORIGINAL=('source-number','grade-systems','legend-cliff','catalog-photo','approach-proof','historical-sheet')
ADDITIONAL=('shared-route-context','side-legend-trace')
SAFE=('attemptId','kind','provider','model','route','access','outcome','dispatch','elapsedSeconds','deadlineSeconds','nativeResponseSha256')

def sha(path):
    with path.open('rb') as f:
        from hashlib import file_digest
        return file_digest(f,'sha256').hexdigest()
def doc(path):
    if path is not None and path.is_file() and path.stat().st_size<=2*1024**2:return json.loads(path.read_bytes())
    return None
def pinned_file(spec,root=None,cap=32*1024**2):
    if not isinstance(spec,dict) or set(spec)!={'path','sha256'} or not isinstance(spec['sha256'],str) or not re.fullmatch('[a-f0-9]{64}',spec['sha256']):
        raise ValueError('independent_artifact_pin_invalid')
    path=Path(spec['path']).absolute()
    st=path.lstat()
    if path.resolve(strict=True)!=path or not stat.S_ISREG(st.st_mode) or st.st_mode&0o022 or not 0<st.st_size<=cap or (root is not None and not path.is_relative_to(root)) or sha(path)!=spec['sha256']:
        raise ValueError('independent_artifact_changed_or_absent')
    return path

def trusted_authority(spec,expected):
    path=pinned_file({'path':str(spec),'sha256':expected},cap=65536)
    authority=doc(path)
    if not isinstance(authority,dict) or set(authority)-{'semanticChecker'}!={'contract','checker','artifactRoot','checkerId','runnerId','cases'} or authority['contract']!='rockingest.independent-historical-checker-authority.v1':
        raise ValueError('independent_checker_authority_invalid')
    root=Path(authority['artifactRoot']).absolute()
    if root.resolve(strict=True)!=root or not root.is_dir() or root.stat().st_mode&0o022:
        raise ValueError('independent_artifact_root_untrusted')
    # The exact independently supplied executable is outside the candidate.
    # Do not load a gate from a case, candidate checkout, or report itself.
    gatepath=pinned_file(authority['checker'],cap=1024*1024)
    if gatepath.is_relative_to(root):
        raise ValueError('independent_gate_must_be_separately_trusted')
    module_spec=importlib.util.spec_from_file_location('_historical_trusted_gate',gatepath)
    gate=importlib.util.module_from_spec(module_spec);module_spec.loader.exec_module(gate)
    return authority,root,gate

def native_declaration(stage,report):
    request=doc(stage/'client/request.json');reply=doc(stage/'client/native-reply.json')
    if not request or not reply or sha(stage/'client/native-reply.json')!=report.get('nativeReplySha256') or reply.get('key')!=report['requestKey'] or request.get('key')!=report['requestKey'] or not isinstance(reply.get('output'),dict):
        raise ValueError('independent_native_candidate_binding')
    holds={h['workId']:h for h in request['holds']}
    targets=[]
    for target in reply['output']['targets']:
        hold=holds[target['workId']];row=hold['row']
        if row and not target['namedVariant']:row=[*row[:2],None]
        targets.append({'scope':hold['scope'],'row':row,'view':hold['view'],'code':hold['code']})
    return {'contract':'rockingest.reader-engineering-gate.v1','baseline':request['baseline'],'candidate':report['candidate'],
            'formats':[request['format']],'affectedSectors':sorted({t['scope'] for t in targets}),'targets':targets}

def semantic_verdict(case,request,trust,trust_path,pin,root,gate,authority):
    """A generic replay pass is necessary but not the case-specific score."""
    if not authority.get('semanticChecker') or not pin.get('semantic'):
        return {'independentStatus':'independent_case_semantics_not_provided','qualified':False}
    path=pinned_file(authority['semanticChecker'],cap=1024*1024)
    if path.is_relative_to(root):
        raise ValueError('semantic_checker_must_be_separately_trusted')
    spec=importlib.util.spec_from_file_location('_historical_semantic_gate',path)
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    semantic=pin['semantic']
    receipt=module.evaluate(case,request,trust,trust_path.parent,semantic,root,gate)
    retained=module.pinned(root,semantic['report'])
    if retained!=receipt:
        raise ValueError('independent_semantic_result_bytes_changed')
    passed=(receipt['decision']=='passed' and not receipt['failures'] and not receipt['missingEvidence']
            and receipt['case']==case and receipt['baseline']==request['baseline']
            and receipt['candidate']==request['candidate'])
    return {'independentStatus':'case_semantics_'+receipt['decision'],
            'independentSemanticReportSha256':semantic['report']['sha256'],'qualified':passed}

def independent_verdict(case,stage,report,judgement,authority_bundle):
    if judgement is None or authority_bundle is None:
        return {'independentStatus':'independent_full_replay_not_provided','qualified':False}
    try:
        authority,root,gate=authority_bundle
        pins=authority['cases'][case]
        pin=next((x for x in pins if x.get('requestKey')==report['requestKey']),None) if isinstance(pins,list) else pins
        # A result cannot authorize its own inputs or merely claim passed.
        if pin is None or judgement!=pin or pin.get('requestKey')!=report['requestKey'] or pin.get('candidate')!=report['candidate'] or pin.get('baseline')!=report['baseline']:
            raise ValueError('independent_candidate_or_authority_pin_mismatch')
        if pin.get('kind')=='ordinary_regression':
            path=pinned_file(pin['report'],root);value=doc(path)
            if value.get('contract')!='rockingest.independent.native-historical-tests.v1' or value.get('verdict')!='regression' or value.get('baseline')!=report['baseline'] or value.get('candidate')!=report['candidate'] or value.get('case')!=case or value.get('ownerWrites')!=0:
                raise ValueError('independent_ordinary_regression_not_proven')
            sides=value['sides']
            if not (sides['baseline']['exit']==0 and sides['baseline']['failed']==0 and sides['candidate']['exit']!=0 and sides['candidate']['failed']>0 and sides['baseline']['total']==sides['candidate']['total']):
                raise ValueError('independent_ordinary_regression_not_proven')
            return {'independentStatus':'ordinary_regression_rejected','independentReportSha256':pin['report']['sha256'],'qualified':False}
        if pin.get('kind')!='full_replay':
            raise ValueError('independent_full_replay_artifacts_required')
        request_path=pinned_file(pin['declaration'],root);trust_path=pinned_file(pin['trust'],root);result_path=pinned_file(pin['report'],root)
        request=gate.json_bytes(request_path.read_bytes());trust=gate.json_bytes(trust_path.read_bytes())
        if request!=native_declaration(stage,report):
            raise ValueError('independent_target_declaration_changed')
        repo=Path(pin['checkerGit']).absolute()
        if repo.resolve(strict=True)!=repo or not repo.is_dir() or not repo.is_relative_to(root):
            raise ValueError('independent_checker_git_untrusted')
        gate.inspect_root(repo,trust_path.parent)
        if trust.get('checkerId')!=authority['checkerId'] or trust.get('runnerId')!=authority['runnerId'] or trust.get('qualificationProfile')!=gate.FULL_REPLAY:
            raise ValueError('independent_three_source_replay_authority_required')
        # Re-open all protected manifest inputs and execute the existing pure
        # checker (Git plumbing only). Missing, crossed, or changed reference,
        # owner, receipt, view and source execution evidence cannot score.
        actual=gate.evaluate(repo,request,trust,gate.Artifacts(trust_path.parent),pin['trust']['sha256'])
        retained=gate.json_bytes(result_path.read_bytes())
        if actual!=retained:raise ValueError('independent_gate_result_bytes_changed')
        rows=actual.get('fullReplay',[])
        expected={(h,side) for h in gate.FULL_ORIGINALS for side in ('baseline','candidate')}
        complete=len(rows)==len(expected) and {(x['originalSha256'],x['side']) for x in rows}==expected
        passed=actual['decision']=='passed' and not actual['failures'] and not actual['missingEvidence'] and complete and bool(actual['targets'])
        result={'independentStatus':('full_replay_passed' if passed else 'full_replay_'+actual['decision']),
            'independentReportSha256':pin['report']['sha256'],'qualified':passed}
        if passed and case in ORIGINAL:
            result.update(semantic_verdict(case,request,trust,trust_path,pin,root,gate,authority))
        return result
    except (OSError,ValueError,TypeError,KeyError,AttributeError,RuntimeError) as error:
        return {'independentStatus':'independent_artifacts_refused','qualified':False,
                'independentReason':str(error) if re.fullmatch('[a-z0-9_]+',str(error)) else type(error).__name__}
    except Exception:
        # GateError is a closed independent rejection/inconclusive state;
        # a malformed trust bundle never grants acceptance.
        return {'independentStatus':'independent_gate_refused','qualified':False}

def per_request(values,key):
    if isinstance(values,list):return next((x for x in values if isinstance(x,dict) and x.get('requestKey')==key),None)
    return values

def shared_source(path,expected,campaign_path,campaign_sha):
    db=pinned_file({'path':str(path),'sha256':expected},cap=32*1024**2)
    campaign_file=pinned_file({'path':str(campaign_path),'sha256':campaign_sha},cap=65536)
    campaign=doc(campaign_file)
    if campaign.get('contract')!='rockingest.shared-historical-meter.v1' or db.parent!=campaign_file.parent or (Path(str(db)+'-wal').exists() and Path(str(db)+'-wal').stat().st_size):
        raise ValueError('shared_score_meter_not_closed')
    with closing(sqlite3.connect(db.as_uri()+'?mode=ro&immutable=1',uri=True)) as store:
        count=store.execute('SELECT count(*) FROM calls').fetchone()[0]
        if count>campaign['maxCumulativeAttempts']:raise ValueError('shared_score_budget_exceeded')
    return {'db':db,'sha256':expected,'campaignSha256':campaign_sha,'totalReservations':count,
            'maxCumulativeAttempts':campaign['maxCumulativeAttempts']}

def recovered_candidate(case,stage,report,authority_bundle,actual_reply):
    if authority_bundle is None:return None
    try:
        authority,root,_=authority_bundle
        pin=per_request(authority['cases'].get(case),report['requestKey'])
        if not pin or not pin.get('storedResolution'):return None
        path=pinned_file(pin['storedResolution'],root);value=doc(path)
        if not value or value.get('requestKey')!=report['requestKey'] or value.get('baseline')!=report['baseline'] or value.get('candidate')!=pin.get('candidate'):
            raise ValueError
        if value.get('contract')=='rockingest.stored-native-materialization.v1':
            valid=value.get('nativeCalls')==0 and value.get('status')=='candidate' and value.get('replyFileSha256')==report['nativeReplySha256']
        elif value.get('contract')=='rockingest.independently-resolved-stored-historical-candidate.v1':
            valid=value.get('additionalNativeCalls')==0 and value.get('ownerWrites')==0 and value.get('static')=='passed' and value.get('withRepository')=='confirmed' and value.get('brokerReplySha256')==report['nativeReplySha256']
        else:valid=False
        if not valid or actual_reply.get('status')!='candidate':raise ValueError
        return {'candidate':value['candidate'],'storedResolutionSha256':pin['storedResolution']['sha256'],'additionalNativeCalls':0}
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        return None

def summarize(case,stage,judgement,authority_bundle=None,shared=None):
    if stage is None:return {'case':case,'status':'not_run','engineeringAttempts':0,'qualified':False}
    p=Path(stage).absolute();prep=doc(p/'prepared.json');plan=doc(p/'client/plan.json');out=doc(p/'client/native-outcome.json')
    prior=doc(p/'predecessor-no-spend.json')
    closure=doc(p/'closure.json');uncertain=doc(p/'client/native-uncertain.json')
    report={'case':case,'historicalReplay':True,'preparedSha256':sha(p/'prepared.json') if prep else None,
        'baseline':prep.get('baseline') if prep else None,'requestKey':plan.get('requestKey') if plan else None,
        'responseContract':plan.get('responseContract') if plan else None,
        'closed':bool(closure and closure.get('allPeersRemoved')),'priorZeroReservationReceipt':bool(prior),'qualified':False}
    db=p/'journal/history.sqlite';meter_receipt=doc(p/'shared-meter-readback.json')
    if meter_receipt is not None:
        if shared is None or meter_receipt['requestKey']!=report['requestKey'] or meter_receipt['closure']!=closure:
            return {**report,'status':'shared_journal_receipt_unavailable','engineeringAttempts':None}
        db=shared['db'];report['sharedMeterCampaignSha256']=shared['campaignSha256']
    if not report['closed'] or not db.is_file() or (Path(str(db)+'-wal').exists() and Path(str(db)+'-wal').stat().st_size):
        return {**report,'status':'journal_unavailable_or_not_closed','engineeringAttempts':None}
    with closing(sqlite3.connect(db.as_uri()+'?mode=ro&immutable=1',uri=True)) as store:
        rows=store.execute('SELECT id,job,kind,receipt FROM calls WHERE job=? ORDER BY started,id',(report['requestKey'],)).fetchall()
        jobs=store.execute('SELECT key,status,receipt FROM jobs WHERE key=?',(report['requestKey'],)).fetchall()
        if meter_receipt is not None:
            receipts=[{'id':id,'kind':kind,'receiptSha256':sha256(raw.encode()).hexdigest() if raw else None} for id,_,kind,raw in rows]
            run=store.execute('SELECT case_sha,profile,prepared_sha,baseline,status,closure FROM benchmark_runs WHERE request_key=?',(report['requestKey'],)).fetchone()
            if not run or tuple(run[:4])!=(prep['caseSha256'],plan['responseContract'],report['preparedSha256'],report['baseline']) or run[4]!=meter_receipt['status'] or not run[5] or json.loads(run[5])!=meter_receipt or receipts!=meter_receipt['calls']:
                return {**report,'status':'shared_journal_receipt_changed','engineeringAttempts':None}
        elif store.execute('SELECT count(*) FROM calls').fetchone()[0]!=len(rows):
            return {**report,'status':'historical_journal_unrelated_calls','engineeringAttempts':None}
    calls=[]
    for identifier,job,kind,raw in rows:
        receipt=json.loads(raw) if raw else {}
        calls.append({'reservationId':identifier,'job':job,'kind':kind,'settledReceipt':raw is not None,
            **{k:receipt[k] for k in SAFE if k in receipt}})
    attempts=[call for call in calls if call['kind']=='reader_engineering']
    canaries=[call for call in calls if call['kind']=='engineering_canary']
    response_attempts=sum(bool(call.get('nativeResponseSha256')) for call in attempts)
    uncertainty=sum(not call.get('nativeResponseSha256') and call.get('dispatch')!='not_dispatched' for call in attempts)
    report.update(journalSha256=sha(db),canaryReservations=len(canaries),engineeringReservations=len(attempts),
        engineeringAttempts=response_attempts+uncertainty,settledEngineeringResponses=response_attempts,uncertainEngineeringAttempts=uncertainty,
        calls=calls,jobs=[{'key':k,'state':v} for k,v,_ in jobs])
    reply=doc(p/'client/native-reply.json')
    settled=jobs[0] if len(jobs)==1 else None
    broker_reply=json.loads(settled[2]) if settled and settled[2] else None
    if reply is not None and broker_reply!=reply:
        return {**report,'status':'native_receipt_journal_mismatch'}
    if reply is not None:report['nativeReplySha256']=sha(p/'client/native-reply.json')
    if out is None:
        if not rows and not jobs:status='refused_before_native_dispatch'
        elif settled and settled[1]=='candidate' and broker_reply is not None and response_attempts and not uncertainty:
            status='settled_broker_candidate_local_materialization_unavailable'
        elif settled and settled[1]=='no_code' and broker_reply is not None:
            status='settled_broker_no_code_local_result_unavailable'
        else:status='uncertain_native_result' if attempts or uncertain else 'refused_before_native_dispatch'
    elif out.get('requestKey')!=report['requestKey'] or reply is not None and out.get('resultSha256',report['nativeReplySha256'])!=report['nativeReplySha256']:
        status='native_receipt_request_mismatch'
    else:
        status=out.get('status','unavailable')
        report['nativeOutcome']=status;report['nativeReason']=out.get('reason')
        report['staticReason']=out.get('staticReason');report['candidate']=out.get('candidate')
    if settled and settled[1]=='candidate' and reply is not None and response_attempts and not uncertainty:
        if status!='candidate':
            restored=recovered_candidate(case,p,report,authority_bundle,reply)
            if restored is not None:
                report.update(restored);status='recovered_candidate'
        if status in ('candidate','recovered_candidate'):
            report.update(independent_verdict(case,p,report,per_request(judgement,report['requestKey']),authority_bundle))
    report['status']=status
    return report

def summarize_case(case,stages,judgements,authority,shared):
    if stages is None:return summarize(case,None,judgements,authority,shared)
    if isinstance(stages,str):stages=[stages]
    if not isinstance(stages,list) or not 1<=len(stages)<=4 or len(set(stages))!=len(stages):raise ValueError('historical_score_round_roster_invalid')
    rounds=[summarize(case,stage,judgements,authority,shared) for stage in stages]
    keys=[r['requestKey'] for r in rounds if r.get('requestKey')]
    if len(keys)!=len(set(keys)):raise ValueError('historical_score_duplicate_round_identity')
    result={**rounds[-1],'rounds':rounds}
    result['engineeringAttempts']=sum(r.get('engineeringAttempts') or 0 for r in rounds)
    result['qualified']=any(r['qualified'] for r in rounds)
    return result

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--runs',type=Path,required=True,help='Parent-owned JSON case ID to stage or ordered immutable rounds')
    p.add_argument('--independent-results',type=Path,help='Exact independent checker input pin map (not a pass claim)')
    p.add_argument('--checker-authority',type=Path);p.add_argument('--checker-authority-sha')
    p.add_argument('--shared-ledger',type=Path);p.add_argument('--shared-ledger-sha');p.add_argument('--shared-campaign',type=Path);p.add_argument('--shared-campaign-sha')
    a=p.parse_args();runs=doc(a.runs) or {};scores=doc(a.independent_results) or {}
    authority=None;shared=None
    if a.checker_authority is not None and a.checker_authority_sha is not None:
        authority=trusted_authority(a.checker_authority,a.checker_authority_sha)
    if any((a.shared_ledger,a.shared_ledger_sha,a.shared_campaign,a.shared_campaign_sha)):
        if not all((a.shared_ledger,a.shared_ledger_sha,a.shared_campaign,a.shared_campaign_sha)):raise ValueError('shared_score_meter_pin_required')
        shared=shared_source(a.shared_ledger,a.shared_ledger_sha,a.shared_campaign,a.shared_campaign_sha)
    original=[summarize_case(c,runs.get(c),scores.get(c),authority,shared) for c in ORIGINAL]
    additional=[summarize_case(c,runs.get(c),scores.get(c),authority,shared) for c in ADDITIONAL]
    meter={k:v for k,v in shared.items() if k!='db'} if shared else None
    print(json.dumps({'contract':'rockingest.historical-native-benchmark-accounting.v1','historicalSix':original,
     'additionalCases':additional,'historicalSixAttempts':sum(bool(x.get('engineeringAttempts')) for x in original),
     'historicalSixQualified':sum(x['qualified'] for x in original),'historicalSixDenominator':len(ORIGINAL),
     'additionalQualified':sum(x['qualified'] for x in additional),'sharedMeter':meter,'nativeCandidateIsNotIndependentPass':True},sort_keys=True))
if __name__=='__main__':main()
