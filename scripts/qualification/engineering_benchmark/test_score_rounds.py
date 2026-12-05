"""Stock SQLite accounting and retained local receipt distinctions (synthetic)."""
import json
from pathlib import Path
import tempfile
import sqlite3
from contextlib import closing
import unittest

import summarize_runs as s

STOCK="""CREATE TABLE calls(id TEXT PRIMARY KEY,job TEXT,kind TEXT,receipt TEXT,started INTEGER);
CREATE TABLE jobs(key TEXT PRIMARY KEY,status TEXT,receipt TEXT);"""
class ScoreRounds(unittest.TestCase):
    def setUp(self):self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
    def tearDown(self):self.tmp.cleanup()
    def write(self,p,v):p.parent.mkdir(parents=True,exist_ok=True);p.write_text(json.dumps(v,sort_keys=True)+'\n')
    def stage(self,name,key,profile,status,calls,db=None,local=True):
        p=self.root/name;p.mkdir();self.write(p/'prepared.json',{'baseline':'a'*40,'caseSha256':'b'*64})
        self.write(p/'client/plan.json',{'requestKey':key,'responseContract':profile})
        self.write(p/'closure.json',{'allPeersRemoved':True})
        reply={'key':key,'status':status,'reason':'diagnostic_budget_exhausted' if status=='no_code' else None,'output':{'synthetic':True}}
        self.write(p/'client/native-reply.json',reply)
        if local:self.write(p/'client/native-outcome.json',{'requestKey':key,'status':status,'candidate':'c'*40 if status=='candidate' else None,'resultSha256':s.sha(p/'client/native-reply.json')})
        else:self.write(p/'client/native-uncertain.json',{'requestKey':key,'type':'WorkBlocked'})
        if db is None:
            db=p/'journal/history.sqlite';db.parent.mkdir()
            with closing(sqlite3.connect(db)) as x,x:x.executescript(STOCK)
        with closing(sqlite3.connect(db)) as x,x:
            x.execute('INSERT INTO jobs VALUES(?,?,?)',(key,status,json.dumps(reply)))
            for i,kind in enumerate(calls):
                x.execute('INSERT INTO calls VALUES(?,?,?,?,?)',(key+'-'+str(i),key,kind,json.dumps({'nativeResponseSha256':'f'*64}),i))
        return p,db
    def test_two_rounds_shared_actual_debits_and_no_bare_score(self):
        old,_=self.stage('old','1'*64,'reader-source-mapping-edits-v3','no_code',['engineering_canary','reader_engineering'])
        meter=self.root/'meter';meter.mkdir();db=meter/'history.sqlite'
        with closing(sqlite3.connect(db)) as x,x:
            x.executescript(STOCK+'''CREATE TABLE benchmark_runs(case_sha TEXT,profile TEXT,prepared_sha TEXT,baseline TEXT,status TEXT,closure TEXT,request_key TEXT);''')
        newer,_=self.stage('new','2'*64,'reader-source-mapping-edits-v5','candidate',['engineering_canary','reader_engineering'],db)
        with closing(sqlite3.connect(db)) as x,x:
            rows=x.execute('SELECT id,kind,receipt FROM calls ORDER BY started,id').fetchall()
            import hashlib
            receipt={'requestKey':'2'*64,'closure':{'allPeersRemoved':True},'status':'candidate','calls':[{'id':i,'kind':k,'receiptSha256':hashlib.sha256(raw.encode()).hexdigest()} for i,k,raw in rows]}
            x.execute('INSERT INTO benchmark_runs VALUES(?,?,?,?,?,?,?)',('b'*64,'reader-source-mapping-edits-v5',s.sha(newer/'prepared.json'),'a'*40,'candidate',json.dumps(receipt),'2'*64))
        self.write(newer/'shared-meter-readback.json',receipt);campaign=meter/'campaign.json';self.write(campaign,{'contract':'rockingest.shared-historical-meter.v1','maxCumulativeAttempts':53})
        shared=s.shared_source(db,s.sha(db),campaign,s.sha(campaign))
        report=s.summarize_case('source-number',[str(old),str(newer)],{'passed':True},None,shared)
        self.assertEqual([v['status'] for v in report['rounds']],['no_code','candidate'])
        self.assertEqual(report['engineeringAttempts'],2);self.assertFalse(report['qualified'])
        self.assertEqual(shared['totalReservations'],2)
        report=s.summarize('source-number',str(newer),None,None,None)
        self.assertEqual(report['status'],'shared_journal_receipt_unavailable')
    def test_settled_stock_candidate_not_local_transport_uncertainty(self):
        p,db=self.stage('old','1'*64,'reader-source-mapping-edits-v3','candidate',['engineering_canary','reader_engineering'],local=False)
        report=s.summarize('historical-sheet',str(p),None)
        self.assertEqual(report['status'],'settled_broker_candidate_local_materialization_unavailable')
        self.assertEqual(report['uncertainEngineeringAttempts'],0);self.assertFalse(report['qualified'])
        proof=self.root/'resolution.json'
        self.write(proof,{'contract':'rockingest.independently-resolved-stored-historical-candidate.v1','requestKey':'1'*64,
           'baseline':'a'*40,'candidate':'d'*40,'additionalNativeCalls':0,'ownerWrites':0,'static':'passed','withRepository':'confirmed',
           'brokerReplySha256':s.sha(p/'client/native-reply.json')})
        pin={'kind':'stored_resolution_only','requestKey':'1'*64,'baseline':'a'*40,'candidate':'d'*40,
             'storedResolution':{'path':str(proof),'sha256':s.sha(proof)}}
        authority=({'cases':{'historical-sheet':pin}},self.root,None)
        report=s.summarize('historical-sheet',str(p),pin,authority)
        self.assertEqual(report['status'],'recovered_candidate');self.assertFalse(report['qualified']);self.assertEqual(report['additionalNativeCalls'],0)
if __name__=='__main__':unittest.main()
