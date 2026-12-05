"""Parent's bounded read-only exact closed historical broker accounting evidence."""
import argparse
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess as sp
import stat

HOST=Path('/srv/topomare-hot/staging')
SAFE=('attemptId','kind','provider','model','route','access','outcome','dispatch','elapsedSeconds','deadlineSeconds','nativeResponseSha256')
TABLES=('jobs','calls','canaries','route_wait','qualification_reservations','qualification_work_claims','reader_engineering_diagnostics','engineering_diagnostics')
def need(v,c):
    if not v:raise ValueError(c)
def canonical(v):return json.dumps(v,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()
def digest(v):return hashlib.sha256(canonical(v)).hexdigest()
def fingerprint(p):
    if not p.exists():return None
    st=p.lstat();need(p.resolve()==p and stat.S_ISREG(st.st_mode) and st.st_size<=32*1024**2,'closed_journal_file_bound')
    with p.open('rb') as f:return {'sha256':hashlib.file_digest(f,'sha256').hexdigest(),'bytes':st.st_size}
def doc(p):return json.loads(p.read_bytes())
def collect(stage):
    need(stage.parent==HOST and stage.resolve(strict=True)==stage and stage.name.startswith('rk-historical-bench-'),'private_stage_required')
    closure=doc(stage/'closure.json')
    need(closure['allPeersRemoved'] and closure['created']==closure['removed'] and closure['ownerWrites']==0,'prior_stage_not_closed')
    for cid in closure['created'].values():
        probe=sp.run(['docker','inspect','--type','container',cid],capture_output=True,timeout=8)
        need(probe.returncode==1 and cid.encode() in probe.stderr and b'no such' in probe.stderr.lower(),'prior_peer_not_removed')
    prepared=doc(stage/'prepared.json');plan=doc(stage/'client/plan.json');req=doc(stage/'client/request.json')
    need(plan['requestKey']==req['key'] and req['baseline']==prepared['baseline'],'prior_request_changed')
    journal=stage/'journal/history.sqlite';files={name:fingerprint(stage/name) for name in ('closure.json','prepared.json','runtime.json','client/plan.json','client/request.json','client/native-outcome.json','client/native-reply.json','client/native-uncertain.json','journal/history.sqlite','journal/history.sqlite-wal','journal/history.sqlite-shm')}
    need(files['journal/history.sqlite'] and (not files['journal/history.sqlite-wal'] or files['journal/history.sqlite-wal']['bytes']==0),'prior_journal_wal_not_closed')
    table_pins={};calls=[];jobs=[]
    with sqlite3.connect(journal.as_uri()+'?mode=ro&immutable=1',uri=True) as db:
        db.execute('PRAGMA query_only=ON')
        present={r[0]:r[1] for r in db.execute("SELECT name,sql FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
        # Enumerate additional actual diagnostic tables rather than guessing names.
        names=set(TABLES)&present.keys()
        names|={n for n in present if 'diagnostic' in n and n.replace('_','').isalnum()}
        for table in sorted(names):
            need(table.replace('_','').isalnum(),'prior_table_scope')
            columns=[r[1] for r in db.execute('PRAGMA table_info('+table+')')]
            rows=db.execute('SELECT * FROM '+table+' LIMIT 10001').fetchall();need(len(rows)<=10000,'prior_journal_row_bound')
            # Digest complete exact SQL values, including stock native receipt
            # strings, without printing their text or structured model output.
            row_digests=sorted(digest(list(r)) for r in rows)
            table_pins[table]={'columns':columns,'schemaSha256':hashlib.sha256(present[table].encode()).hexdigest(),'count':len(rows),'rowsSha256':digest(row_digests)}
        for cid,job,kind,route,started,rsv,spend,raw in db.execute('SELECT id,job,kind,route,started,reserved,spend,receipt FROM calls ORDER BY started,id'):
            value=json.loads(raw) if raw else {}
            calls.append({'id':cid,'job':job,'kind':kind,'route':route,'started':started,'reserved':rsv,'spend':spend,
                 'receiptSha256':hashlib.sha256(raw.encode()).hexdigest() if raw else None,'outcome':{k:value[k] for k in SAFE if k in value}})
        for key,status,raw in db.execute('SELECT key,status,receipt FROM jobs ORDER BY key'):
            value=json.loads(raw) if raw else {}
            jobs.append({'key':key,'status':status,'receiptSha256':hashlib.sha256(raw.encode()).hexdigest() if raw else None,
                 'reason':value.get('reason'),'responseContract':value.get('responseContract')})
    need(all(x['job']==req['key'] for x in calls) and all(x['key']==req['key'] for x in jobs),'prior_journal_unrelated_job')
    return {'contract':'rockingest.closed-historical-broker-ledger.v1','stage':str(stage),'caseSha256':prepared['caseSha256'],
        'preparedSha256':files['prepared.json']['sha256'],'baseline':prepared['baseline'],'sourceSnapshot':doc(stage/'client/observation.json')['sourceSnapshot'],
        'requestKey':req['key'],'responseContract':req['responseContract'],'policySha256':req['policySha256'],'files':files,
        'tables':table_pins,'calls':calls,'jobs':jobs,'closed':True,'ownerWrites':0}
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--stage',type=Path,action='append',required=True);a=p.parse_args()
    need(1<=len(a.stage)<=8,'closed_stage_count')
    print(json.dumps({'contract':'rockingest.closed-historical-broker-collection.v1','stages':[collect(s) for s in a.stage]},sort_keys=True))
if __name__=='__main__':main()
