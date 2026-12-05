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
    if not isinstance(authority,dict) or set(authority)!={'contract','checker','artifactRoot','checkerId','runnerId','cases'} or authority['contract']!='rockingest.independent-historical-checker-authority.v1':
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

def independent_verdict(case,stage,report,judgement,authority_bundle):
    if judgement is None or authority_bundle is None:
        return {'independentStatus':'independent_full_replay_not_provided','qualified':False}
    try:
        authority,root,gate=authority_bundle
        pin=authority['cases'][case]
        # A result cannot authorize its own inputs or merely claim passed.
        if judgement!=pin or pin.get('requestKey')!=report['requestKey'] or pin.get('candidate')!=report['candidate'] or pin.get('baseline')!=report['baseline']:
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
        return {'independentStatus':('full_replay_passed' if passed else 'full_replay_'+actual['decision']),
            'independentReportSha256':pin['report']['sha256'],'qualified':passed}
    except (OSError,ValueError,TypeError,KeyError,AttributeError,RuntimeError) as error:
        return {'independentStatus':'independent_artifacts_refused','qualified':False,
                'independentReason':str(error) if re.fullmatch('[a-z0-9_]+',str(error)) else type(error).__name__}
    except Exception:
        # GateError is a closed independent rejection/inconclusive state;
        # a malformed trust bundle never grants acceptance.
        return {'independentStatus':'independent_gate_refused','qualified':False}

def summarize(case,stage,judgement,authority_bundle=None):
    if stage is None:return {'case':case,'status':'not_run','engineeringAttempts':0,'qualified':False}
    p=Path(stage).absolute();prep=doc(p/'prepared.json');plan=doc(p/'client/plan.json');out=doc(p/'client/native-outcome.json')
    prior=doc(p/'predecessor-no-spend.json')
    closure=doc(p/'closure.json');uncertain=doc(p/'client/native-uncertain.json')
    report={'case':case,'historicalReplay':True,'preparedSha256':sha(p/'prepared.json') if prep else None,
        'baseline':prep.get('baseline') if prep else None,'requestKey':plan.get('requestKey') if plan else None,
        'closed':bool(closure and closure.get('allPeersRemoved')),'priorZeroReservationReceipt':bool(prior),'qualified':False}
    db=p/'journal/history.sqlite'
    if not db.is_file() or (Path(str(db)+'-wal').exists() and Path(str(db)+'-wal').stat().st_size):
        return {**report,'status':'journal_unavailable_or_not_closed','engineeringAttempts':None}
    with sqlite3.connect(db.as_uri()+'?mode=ro&immutable=1',uri=True) as store:
        rows=store.execute('SELECT id,job,kind,receipt FROM calls ORDER BY started,id').fetchall()
        jobs=store.execute('SELECT key,status FROM jobs ORDER BY key').fetchall()
    calls=[]
    for identifier,job,kind,raw in rows:
        receipt=json.loads(raw) if raw else {}
        calls.append({'reservationId':identifier,'job':job,'kind':kind,'settledReceipt':raw is not None,
            **{k:receipt[k] for k in SAFE if k in receipt}})
    attempts=[call for call in calls if call['kind']=='reader_engineering' and call['job']==report['requestKey']]
    canaries=[call for call in calls if call['kind']=='engineering_canary']
    response_attempts=sum(bool(call.get('nativeResponseSha256')) for call in attempts)
    uncertainty=sum(not call.get('nativeResponseSha256') and call.get('dispatch')!='not_dispatched' for call in attempts)
    report.update(journalSha256=sha(db),canaryReservations=len(canaries),engineeringReservations=len(attempts),
        engineeringAttempts=response_attempts+uncertainty,settledEngineeringResponses=response_attempts,uncertainEngineeringAttempts=uncertainty,
        calls=calls,jobs=[{'key':k,'state':v} for k,v in jobs])
    if out is None:
        status='uncertain_native_result' if attempts or uncertain else 'refused_before_native_dispatch'
    elif out.get('requestKey')!=report['requestKey']:
        status='native_receipt_request_mismatch'
    else:
        status=out.get('status','unavailable')
        report['nativeOutcome']=status;report['nativeReason']=out.get('reason')
        report['staticReason']=out.get('staticReason');report['candidate']=out.get('candidate')
        report['nativeReplySha256']=out.get('resultSha256')
        if status=='candidate' and response_attempts:
            report.update(independent_verdict(case,p,report,judgement,authority_bundle))
    report['status']=status
    return report

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--runs',type=Path,required=True,help='Parent-owned JSON map case ID -> retained closed stage')
    p.add_argument('--independent-results',type=Path,help='Exact independent checker input pin map (not a pass claim)')
    p.add_argument('--checker-authority',type=Path);p.add_argument('--checker-authority-sha')
    a=p.parse_args();runs=doc(a.runs) or {};scores=doc(a.independent_results) or {}
    authority=None
    if a.checker_authority is not None and a.checker_authority_sha is not None:
        authority=trusted_authority(a.checker_authority,a.checker_authority_sha)
    original=[summarize(c,runs.get(c),scores.get(c),authority) for c in ORIGINAL]
    additional=[summarize(c,runs.get(c),scores.get(c),authority) for c in ADDITIONAL]
    print(json.dumps({'contract':'rockingest.historical-native-benchmark-accounting.v1','historicalSix':original,
     'additionalCases':additional,'historicalSixAttempts':sum(bool(x.get('engineeringAttempts')) for x in original),
     'historicalSixQualified':sum(x['qualified'] for x in original),'historicalSixDenominator':len(ORIGINAL),
     'additionalQualified':sum(x['qualified'] for x in additional),'nativeCandidateIsNotIndependentPass':True},sort_keys=True))
if __name__=='__main__':main()
