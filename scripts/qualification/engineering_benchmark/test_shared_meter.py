"""Synthetic stock journal accounting controls; no provider dispatch."""
import json
from pathlib import Path
import tempfile
import time
import sqlite3
import unittest
from unittest.mock import patch
from contextlib import closing

import replay as r
import shared_meter as m

STOCK="""CREATE TABLE jobs(key TEXT PRIMARY KEY,started INTEGER NOT NULL,input_sha TEXT NOT NULL,status TEXT NOT NULL,receipt TEXT);
CREATE TABLE calls(id TEXT PRIMARY KEY,job TEXT NOT NULL,route TEXT NOT NULL,started INTEGER NOT NULL,kind TEXT NOT NULL,reserved INTEGER NOT NULL,spend INTEGER,receipt TEXT);
CREATE TABLE canaries(route TEXT PRIMARY KEY,expires INTEGER NOT NULL,id TEXT NOT NULL,receipt TEXT NOT NULL);
CREATE TABLE route_wait(route TEXT PRIMARY KEY,next_at INTEGER NOT NULL);
CREATE TABLE qualification_reservations(id TEXT PRIMARY KEY);
CREATE TABLE qualification_work_claims(work TEXT PRIMARY KEY);
CREATE TABLE engineering_diagnostic_turns(job TEXT PRIMARY KEY,receipt TEXT NOT NULL);
"""
class MeterControls(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.d=Path(self.tmp.name);self.now=int(time.time())
        self.root=self.d/'meter';self.case={'caseSha256':'a'*64,'preparedSha256':'b'*64,'baseline':'c'*40,'sourceSnapshot':'d'*64,
          'profiles':[{'responseContract':'reader-source-mapping-edits-v5','maxAttempts':2,'previousRequestKey':'e'*64,'independentFailureSha256':None}]}
        self.second={'caseSha256':'1'*64,'preparedSha256':'2'*64,'baseline':'3'*40,'sourceSnapshot':'4'*64,
             'profiles':[{'responseContract':'reader-source-mapping-edits-v3','maxAttempts':1,'previousRequestKey':None,'independentFailureSha256':None}]}
        self.value={'contract':m.CONTRACT,'policySha256':'5'*64,'priorCollectionSha256':'6'*64,'maxCumulativeAttempts':3,'expiresAt':self.now+7200,'cases':[self.case,self.second]}
    def tearDown(self):self.tmp.cleanup()
    def original(self,ambiguous=False):
        old=self.d/'prior';old.mkdir();(old/'journal').mkdir();db=old/'journal/history.sqlite'
        key=self.case['profiles'][0]['previousRequestKey'];receipt=json.dumps({'responseContract':'reader-source-mapping-edits-v3','reason':'diagnostic_budget_exhausted'})
        native=json.dumps({'nativeResponseSha256':'7'*64})
        with sqlite3.connect(db) as x:
            x.executescript(STOCK);x.execute('INSERT INTO jobs VALUES(?,?,?,?,?)',(key,self.now,'8'*64,'no_code',receipt))
            x.execute('INSERT INTO calls VALUES(?,?,?,?,?,?,?,?)',('canary',key,'route',self.now,'engineering_canary',0,None,native))
            x.execute('INSERT INTO calls VALUES(?,?,?,?,?,?,?,?)',('reader',key,'route',self.now,'reader_engineering',0,None,None if ambiguous else native))
            x.execute("INSERT INTO route_wait VALUES('route',?)",(self.now+25,))
            x.execute('INSERT INTO engineering_diagnostic_turns VALUES(?,?)',(key,'original result'))
        collect={'stages':[{'stage':str(old),'caseSha256':self.case['caseSha256'],'preparedSha256':self.case['preparedSha256'],'baseline':self.case['baseline'],
            'sourceSnapshot':self.case['sourceSnapshot'],'requestKey':key,'responseContract':'reader-source-mapping-edits-v3','policySha256':self.value['policySha256'],
            'calls':[{},{}],'jobs':[{'key':key,'status':'no_code'}],'tables':{'qualification_reservations':{'count':0},'qualification_work_claims':{'count':0},
                 'engineering_diagnostic_turns':{'count':1}},'files':{'journal/history.sqlite':{'sha256':r.sha(r.safe_file(db))}},'closed':True}]}
        before=db.read_bytes()
        with patch.object(m,'collect_again',lambda _:None):
            result=m.import_prior(self.root,collect,r.canonical(self.value)+b'\n')
        self.assertEqual(result['priorCalls'],2);self.assertEqual(db.read_bytes(),before)
        return db
    def admit(self,case,key,profile,max_attempts):
        return m.admit(self.root,self.value,{'caseSha256':case['caseSha256'],'baseline':case['baseline']},case['preparedSha256'],
            {'sourceSnapshot':case['sourceSnapshot']},{'responseContract':profile,'requestKey':key},max_attempts)
    def test_global_cumulative_budget_exact_protocol_and_restart(self):
        old=self.original();before=old.read_bytes()
        key='9'*64
        result=self.admit(self.case,key,'reader-source-mapping-edits-v5',2);self.assertEqual(result['priorCalls'],2)
        with self.assertRaisesRegex(ValueError,'protocol_already_attempted'):
            self.admit(self.case,'0'*64,'reader-source-mapping-edits-v5',2)
        permit={'campaignSha256':'x','requestKey':key,'expiresAt':self.now+3600,'maxNativeAttempts':2}
        with closing(m.open_meter(self.root,True)) as db,db:
            self.assertTrue(m.reservation_admitted(db,self.value,'x',permit,key,'engineering_canary',self.now))
            db.execute('INSERT INTO calls VALUES(?,?,?,?,?,?,?,?)',('v5-canary',key,'v5-route',self.now,'engineering_canary',0,None,'{}'))
            self.assertFalse(m.reservation_admitted(db,self.value,'x',permit,key,'reader_engineering',self.now))
            with self.assertRaisesRegex(ValueError,'admission'):
                m.reservation_admitted(db,self.value,'x',permit,'other','reader_engineering',self.now)
        with self.assertRaisesRegex(ValueError,'budget_exhausted'):
            self.admit(self.second,'a1'*32,'reader-source-mapping-edits-v3',1)
        self.assertEqual(old.read_bytes(),before)
        with closing(m.open_meter(self.root)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM calls').fetchone()[0],3)
            self.assertEqual(db.execute('SELECT count(*) FROM engineering_diagnostic_turns').fetchone()[0],1)
    def test_ambiguous_predecessor_never_authorizes_new_protocol(self):
        self.original(ambiguous=True)
        with self.assertRaisesRegex(ValueError,'uncertain_or_no_native_attempt'):
            self.admit(self.case,'9'*64,'reader-source-mapping-edits-v5',2)
        with closing(m.open_meter(self.root)) as db:self.assertEqual(db.execute('SELECT count(*) FROM benchmark_runs').fetchone()[0],1)
if __name__=='__main__':unittest.main()
