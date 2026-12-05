"""Read-only native benchmark accounting; independent gate result is never inferred."""
import argparse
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
def summarize(case,stage,judgement):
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
        if status=='candidate' and response_attempts and judgement is not None:
            # A trusted independent checker result must bind the exact case,
            # native request and actual staged candidate; bare assertions or
            # static-gate results alone never count as a pass.
            j=judgement
            if j.get('case')==case and j.get('requestKey')==report['requestKey'] and j.get('candidate')==report['candidate'] and j.get('reviewedQualification')=='independent_full_replay' and j.get('passed') is True and isinstance(j.get('reportSha256'),str) and len(j['reportSha256'])==64:
                report['qualified']=True;report['independentReportSha256']=j['reportSha256']
    report['status']=status
    return report

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--runs',type=Path,required=True,help='Parent-owned JSON map case ID -> retained closed stage')
    p.add_argument('--independent-results',type=Path,help='Parent-reviewed exact independently scored result map; otherwise qualified=0')
    a=p.parse_args();runs=doc(a.runs) or {};scores=doc(a.independent_results) or {}
    original=[summarize(c,runs.get(c),scores.get(c)) for c in ORIGINAL]
    additional=[summarize(c,runs.get(c),scores.get(c)) for c in ADDITIONAL]
    print(json.dumps({'contract':'rockingest.historical-native-benchmark-accounting.v1','historicalSix':original,
     'additionalCases':additional,'historicalSixAttempts':sum(bool(x.get('engineeringAttempts')) for x in original),
     'historicalSixQualified':sum(x['qualified'] for x in original),'historicalSixDenominator':len(ORIGINAL),
     'additionalQualified':sum(x['qualified'] for x in additional),'nativeCandidateIsNotIndependentPass':True},sort_keys=True))
if __name__=='__main__':main()
