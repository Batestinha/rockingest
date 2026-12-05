"""One cumulative subscription meter for independently closed historical cases/rounds.

Original journals remain immutable. Stock job and call rows are copied with
exact values into one separate aggregate broker ledger; no synthetic attempts.
"""
import argparse
from contextlib import closing,contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import time

import collect_closed_broker as collector
import replay as r

CONTRACT='rockingest.shared-historical-meter.v1'
SCHEMA="""
CREATE TABLE IF NOT EXISTS benchmark_runs(
 case_sha TEXT NOT NULL,profile TEXT NOT NULL,request_key TEXT NOT NULL UNIQUE,
 prepared_sha TEXT NOT NULL,baseline TEXT NOT NULL,source_snapshot TEXT NOT NULL,
 predecessor TEXT,origin TEXT NOT NULL,status TEXT NOT NULL,max_attempts INTEGER,
 admitted_at INTEGER NOT NULL,closure TEXT,PRIMARY KEY(case_sha,profile));
CREATE TABLE IF NOT EXISTS benchmark_prior_journals(
 stage TEXT PRIMARY KEY,journal_sha TEXT NOT NULL UNIQUE,observation TEXT NOT NULL);
"""
SHA=re.compile(r'[a-f0-9]{64}\Z')

def valid_campaign(value,collection):
    r.need(set(value)=={'contract','policySha256','priorCollectionSha256','maxCumulativeAttempts','expiresAt','cases'} and
       value['contract']==CONTRACT and SHA.fullmatch(value['policySha256']) and SHA.fullmatch(value['priorCollectionSha256']) and
       type(value['maxCumulativeAttempts']) is int and 1<=value['maxCumulativeAttempts']<=200 and
       type(value['expiresAt']) is int and int(time.time())<value['expiresAt']<=int(time.time())+48*3600 and
       isinstance(value['cases'],list) and 1<=len(value['cases'])<=8,'shared_campaign_authorization_invalid')
    identities=set()
    for case in value['cases']:
        r.need(set(case)=={'caseSha256','preparedSha256','baseline','sourceSnapshot','profiles'} and
           all(SHA.fullmatch(case[k]) for k in ('caseSha256','preparedSha256','sourceSnapshot')) and r.OID.fullmatch(case['baseline']) and
           case['caseSha256'] not in identities and isinstance(case['profiles'],list) and 0<=len(case['profiles'])<=3,
           'shared_campaign_case_invalid')
        identities.add(case['caseSha256'])
        versions=set()
        for plan in case['profiles']:
            r.need(set(plan)=={'responseContract','maxAttempts','previousRequestKey','independentFailureSha256'} and
                plan['responseContract'] in ('reader-source-mapping-edits-v3','reader-source-mapping-edits-v4','reader-source-mapping-edits-v5') and
                plan['responseContract'] not in versions and type(plan['maxAttempts']) is int and 1<=plan['maxAttempts']<=5 and
                (plan['previousRequestKey'] is None or SHA.fullmatch(plan['previousRequestKey'])) and
                (plan['independentFailureSha256'] is None or SHA.fullmatch(plan['independentFailureSha256'])),
                'shared_campaign_round_invalid')
            versions.add(plan['responseContract'])
    prior=collection['stages']
    r.need(all(x['caseSha256'] in identities and x['closed'] for x in prior),
           'shared_campaign_prior_scope_changed')
    r.need(sum(len(x['calls']) for x in prior)<=value['maxCumulativeAttempts'],'shared_campaign_budget_already_spent')
    return value

def open_meter(root,write=False):
    path=root/'history.sqlite';r.need(path.is_file() and path.resolve()==path,'shared_meter_missing')
    db=sqlite3.connect(path if write else path.as_uri()+'?mode=ro',uri=not write,timeout=10)
    db.row_factory=sqlite3.Row
    return db

def campaign(root,expected):
    path=root/'campaign.json';data=r.safe_file(path)
    r.need(r.sha(data)==expected,'shared_campaign_pin_changed')
    value=r.json_read(path)
    r.need(value['contract']==CONTRACT and value['expiresAt']>time.time(),'shared_campaign_expired')
    return value

def collect_again(collection):
    for stage in collection['stages']:
        reopened=collector.collect(Path(stage['stage']))
        r.need(reopened==stage,'shared_prior_closed_journal_changed')

def table_columns(db,table):
    return [x[1] for x in db.execute('PRAGMA table_info('+table+')')]
def copy_exact(source,target,table):
    cols=table_columns(source,table)
    if not cols:return
    current=table_columns(target,table)
    r.need(cols==current,'shared_stock_schema_changed')
    names=','.join(cols);places=','.join('?' for _ in cols)
    for row in source.execute('SELECT '+names+' FROM '+table):
        values=tuple(row)
        before=target.total_changes
        target.execute('INSERT OR IGNORE INTO '+table+'('+names+') VALUES('+places+')',values)
        if target.total_changes==before:
            matched=target.execute('SELECT 1 FROM '+table+' WHERE '+ ' AND '.join(c+' IS ?' for c in cols)+' LIMIT 1',values).fetchone()
            r.need(matched is not None,'shared_stock_row_collision')
def import_prior(root,collection,authorization,failure_directory=None):
    r.need(not root.exists() and root.parent.resolve()==root.parent and collection['stages'],'new_shared_meter_required')
    collect_again(collection)
    root.mkdir(mode=0o700)
    r.save(root/'campaign.json',authorization)
    value=json.loads(authorization)
    needed={p['independentFailureSha256'] for c in value['cases'] for p in c['profiles'] if p['independentFailureSha256']}
    if needed:
        r.need(failure_directory is not None,'shared_independent_failure_directory_required')
        (root/'independent-failures').mkdir(mode=0o700)
        for digest in needed:
            raw=r.safe_file(failure_directory/digest,65536);r.need(r.sha(raw)==digest,'shared_failure_authority_changed')
            proof=json.loads(raw);report_sha=proof['independentReportSha256']
            r.need(SHA.fullmatch(report_sha),'shared_failure_report_pin')
            report=r.safe_file(failure_directory/report_sha);r.need(r.sha(report)==report_sha,'shared_failure_report_changed')
            r.save(root/'independent-failures'/digest,raw);target=root/'independent-failures'/report_sha
            if not target.exists():r.save(target,report)
    first=collection['stages'][0];dbfile=Path(first['stage'])/'journal/history.sqlite'
    # Exact stock schema and original first-round rows. The original read
    # connection is immutable; backup writes only the new aggregate ledger.
    with closing(sqlite3.connect(dbfile.as_uri()+'?mode=ro&immutable=1',uri=True)) as old,closing(sqlite3.connect(root/'history.sqlite')) as new:
        old.backup(new)
    with closing(open_meter(root,True)) as db:
        db.executescript(SCHEMA)
        with db:
            for index,stage in enumerate(collection['stages']):
                source_path=Path(stage['stage'])/'journal/history.sqlite'
                r.need(all(stage['tables'][name]['count']==0 for name in ('qualification_reservations','qualification_work_claims')),'shared_prior_qualification_claims_present')
                with closing(sqlite3.connect(source_path.as_uri()+'?mode=ro&immutable=1',uri=True)) as source:
                    if index:
                        for table in ('jobs','calls'):
                            copy_exact(source,db,table)
                        # All prior actual diagnostic turns and stock usage
                        # records are retained; conflicting identities refuse.
                        for table in stage['tables']:
                            if 'diagnostic' in table:
                                copy_exact(source,db,table)
                        # A shared current cooldown never becomes shorter.
                        for route,deadline in source.execute('SELECT route,next_at FROM route_wait'):
                            db.execute('INSERT INTO route_wait VALUES(?,?) ON CONFLICT(route) DO UPDATE SET next_at=max(route_wait.next_at,excluded.next_at)',(route,deadline))
                        # A valid same-profile canary may be reused per normal
                        # stock policy; a new version changes the canary route
                        # and must commission afresh. Retain newest actual row.
                        for route,expires,identifier,receipt in source.execute('SELECT route,expires,id,receipt FROM canaries'):
                            db.execute('''INSERT INTO canaries VALUES(?,?,?,?) ON CONFLICT(route) DO UPDATE SET
                                 expires=excluded.expires,id=excluded.id,receipt=excluded.receipt WHERE excluded.expires>canaries.expires''',(route,expires,identifier,receipt))
                    raw=r.canonical(stage).decode()
                    db.execute('INSERT INTO benchmark_prior_journals VALUES(?,?,?)',(stage['stage'],stage['files']['journal/history.sqlite']['sha256'],raw))
                    job=next((x for x in stage['jobs'] if x['key']==stage['requestKey']),None)
                    status=job['status'] if job else 'no_native_job'
                    db.execute('INSERT INTO benchmark_runs VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                         (stage['caseSha256'],stage['responseContract'],stage['requestKey'],stage['preparedSha256'],stage['baseline'],stage['sourceSnapshot'],
                          None,'imported_closed',status,None,int(time.time()),raw))
            calls=db.execute('SELECT count(*) FROM calls').fetchone()[0]
            r.need(calls==sum(len(x['calls']) for x in collection['stages']),'shared_prior_call_roster_changed')
    return {'contract':CONTRACT,'priorCalls':calls,'maxCumulativeAttempts':value['maxCumulativeAttempts'],'campaignSha256':r.sha(r.safe_file(root/'campaign.json'))}

def case_plan(value,prepared,prepared_sha,observation,profile):
    case=next((c for c in value['cases'] if c['caseSha256']==prepared['caseSha256']),None)
    r.need(case and (case['preparedSha256'],case['baseline'],case['sourceSnapshot'])==
        (prepared_sha,prepared['baseline'],observation['sourceSnapshot']),'shared_case_source_changed')
    entry=next((p for p in case['profiles'] if p['responseContract']==profile),None)
    r.need(entry is not None,'shared_case_profile_not_authorized')
    return case,entry

def exact_predecessor(db,root,case,entry):
    previous=entry['previousRequestKey']
    prior=db.execute('SELECT * FROM benchmark_runs WHERE request_key=?',(previous,)).fetchone() if previous else None
    if not previous:
        r.need(not db.execute('SELECT 1 FROM benchmark_runs WHERE case_sha=?',(case['caseSha256'],)).fetchone(),'shared_case_already_attempted')
        return
    r.need(prior is not None and prior['case_sha']==case['caseSha256'] and prior['profile']!=entry['responseContract'] and
        (prior['prepared_sha'],prior['baseline'],prior['source_snapshot'])==(case['preparedSha256'],case['baseline'],case['sourceSnapshot']),
        'shared_predecessor_changed')
    closure=json.loads(prior['closure']) if prior['closure'] else {}
    r.need(closure.get('closed') is True if prior['origin']=='imported_closed' else closure.get('closure',{}).get('allPeersRemoved') is True,
        'shared_predecessor_not_closed')
    rows=db.execute('SELECT kind,receipt FROM calls WHERE job=?',(previous,)).fetchall()
    receipts=[(x['kind'],json.loads(x['receipt']) if x['receipt'] else {}) for x in rows]
    r.need(receipts and all(v.get('nativeResponseSha256') or v.get('dispatch')=='not_dispatched' for _,v in receipts) and
        any(k=='reader_engineering' and v.get('nativeResponseSha256') for k,v in receipts),'shared_predecessor_uncertain_or_no_native_attempt')
    job=db.execute('SELECT status,receipt FROM jobs WHERE key=?',(previous,)).fetchone();r.need(job and job['receipt'],'shared_predecessor_not_settled')
    value=json.loads(job['receipt'])
    r.need(value.get('reason')!='native_attempt_unconfirmed' and value.get('responseContract')==prior['profile'],'shared_predecessor_not_settled')
    if job['status']=='no_code':
        r.need(entry['independentFailureSha256'] is None,'shared_no_code_failure_overstated')
        return
    r.need(job['status']=='candidate' and entry['independentFailureSha256'] is not None,'shared_candidate_independent_failure_required')
    proof=root/'independent-failures'/entry['independentFailureSha256'];raw=r.safe_file(proof,65536)
    r.need(r.sha(raw)==entry['independentFailureSha256'],'shared_independent_failure_changed')
    failure=json.loads(raw)
    r.need(set(failure)=={'contract','caseSha256','requestKey','candidate','independentReportSha256','passed'} and
        failure['contract']=='rockingest.independent-historical-failure.v1' and failure['caseSha256']==case['caseSha256'] and
        failure['requestKey']==previous and failure['passed'] is False and r.OID.fullmatch(failure['candidate']) and
        SHA.fullmatch(failure['independentReportSha256']),'shared_independent_failure_invalid')
    # Exact staged commit is independently recorded in original closure
    # report; never treat a model candidate string as verification.
    original=Path(prior['origin']) if prior['origin'].startswith('/') else None
    if original is None:
        imported=json.loads(prior['closure']);original=Path(imported['stage'])
    detail=root/'independent-failures'/failure['independentReportSha256'];raw_detail=r.safe_file(detail)
    r.need(r.sha(raw_detail)==failure['independentReportSha256'],'shared_independent_report_changed')
    measured=json.loads(raw_detail)
    r.need(measured.get('contract')=='rockingest.independent.native-historical-tests.v1' and measured.get('verdict')=='regression' and
        measured.get('baseline')==case['baseline'] and measured.get('candidate')==failure['candidate'] and measured.get('ownerWrites')==0 and
        measured['sides']['baseline']['exit']==0 and measured['sides']['baseline']['failed']==0 and measured['sides']['candidate']['failed']>0 and
        measured['sides']['candidate']['exit']!=0,'shared_independent_report_not_regression')
    actual=r.json_read(original/'client/native-outcome.json')
    r.need(actual.get('candidate')==failure['candidate'] and actual.get('requestKey')==previous,'shared_independent_candidate_changed')

def preview(root,value,prepared,prepared_sha,obs,report,max_attempts):
    case,entry=case_plan(value,prepared,prepared_sha,obs,report['responseContract'])
    r.need(max_attempts==entry['maxAttempts'],'shared_case_attempt_authority_changed')
    with closing(open_meter(root)) as db:
        r.need(not db.execute('SELECT 1 FROM benchmark_runs WHERE case_sha=? AND profile=?',(case['caseSha256'],entry['responseContract'])).fetchone(),
          'shared_case_protocol_already_attempted')
        exact_predecessor(db,root,case,entry)
        count=db.execute('SELECT count(*) FROM calls').fetchone()[0]
        r.need(count<value['maxCumulativeAttempts'],'shared_campaign_budget_exhausted')
    return {'caseSha256':case['caseSha256'],'requestKey':report['requestKey'],'responseContract':entry['responseContract'],
       'priorCalls':count,'maxCumulativeAttempts':value['maxCumulativeAttempts'],'maxNativeAttempts':max_attempts,'nativeCalls':0}

def admit(root,value,prepared,prepared_sha,obs,report,max_attempts):
    case,entry=case_plan(value,prepared,prepared_sha,obs,report['responseContract'])
    r.need(max_attempts==entry['maxAttempts'],'shared_case_attempt_authority_changed')
    with closing(open_meter(root,True)) as db,db:
        db.execute('BEGIN IMMEDIATE')
        r.need(not db.execute('SELECT 1 FROM benchmark_runs WHERE case_sha=? AND profile=?',(case['caseSha256'],entry['responseContract'])).fetchone(),
            'shared_case_protocol_already_attempted')
        exact_predecessor(db,root,case,entry)
        count=db.execute('SELECT count(*) FROM calls').fetchone()[0]
        r.need(count<value['maxCumulativeAttempts'],'shared_campaign_budget_exhausted')
        db.execute('INSERT INTO benchmark_runs VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
            (case['caseSha256'],entry['responseContract'],report['requestKey'],prepared_sha,prepared['baseline'],obs['sourceSnapshot'],entry['previousRequestKey'],
             'current_authorized','authorized',max_attempts,int(time.time()),None))
    return {'caseSha256':case['caseSha256'],'requestKey':report['requestKey'],'responseContract':entry['responseContract'],'priorCalls':count,
            'maxCumulativeAttempts':value['maxCumulativeAttempts'],'maxNativeAttempts':max_attempts}

def reservation_admitted(db,value,campaign_sha,permit,job,kind,now):
    run=db.execute('SELECT max_attempts,status FROM benchmark_runs WHERE request_key=?',(permit['requestKey'],)).fetchone()
    r.need(permit.get('campaignSha256')==campaign_sha and permit['expiresAt']<=value['expiresAt'] and permit['expiresAt']>now and
       run is not None and run['max_attempts']==permit['maxNativeAttempts'] and run['status']=='authorized' and job==permit['requestKey'] and
       kind in ('engineering_canary','reader_engineering'),'historical_shared_meter_admission')
    total=db.execute('SELECT count(*) FROM calls').fetchone()[0]
    case_count=db.execute('SELECT count(*) FROM calls WHERE job=?',(job,)).fetchone()[0]
    return total<value['maxCumulativeAttempts'] and case_count<permit['maxNativeAttempts']

def settle(root,request_key,stage,closure):
    with closing(open_meter(root,True)) as db,db:
        db.execute('BEGIN IMMEDIATE')
        item=db.execute('SELECT * FROM benchmark_runs WHERE request_key=?',(request_key,)).fetchone()
        if item is None:return None
        rows=db.execute('SELECT id,kind,receipt FROM calls WHERE job=? ORDER BY started,id',(request_key,)).fetchall()
        job=db.execute('SELECT status,receipt FROM jobs WHERE key=?',(request_key,)).fetchone()
        result={'stage':str(stage),'closure':closure,'requestKey':request_key,'status':job['status'] if job else 'no_native_job',
           'callCount':len(rows),'globalCalls':db.execute('SELECT count(*) FROM calls').fetchone()[0],
           'calls':[{'id':x['id'],'kind':x['kind'],'receiptSha256':r.sha(x['receipt'].encode()) if x['receipt'] else None} for x in rows]}
        db.execute('UPDATE benchmark_runs SET status=?,origin=?,closure=? WHERE request_key=?',(result['status'],str(stage),r.canonical(result).decode(),request_key))
    return result

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--root',type=Path,required=True);p.add_argument('--collection',type=Path,required=True);p.add_argument('--collection-sha',required=True)
    p.add_argument('--failure-directory',type=Path);p.add_argument('--campaign',type=Path,required=True);p.add_argument('--campaign-sha',required=True);a=p.parse_args()
    r.need(os.geteuid()==0 and a.root.parent==collector.HOST and a.root.name.startswith('rk-historical-bench-meter-'),'private_shared_meter_root_required')
    raw=r.safe_file(a.collection);authorization=r.safe_file(a.campaign)
    r.need(r.sha(raw)==a.collection_sha and r.sha(authorization)==a.campaign_sha,'shared_input_pin_changed')
    c=json.loads(raw);v=json.loads(authorization)
    r.need(c['contract']=='rockingest.closed-historical-broker-collection.v1' and v['priorCollectionSha256']==a.collection_sha,'shared_prior_collection_changed')
    valid_campaign(v,c);print(json.dumps(import_prior(a.root,c,authorization,a.failure_directory),sort_keys=True))
if __name__=='__main__':main()
