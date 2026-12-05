"""Finite real broker reservations; never a provider call outside the fixture."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import UUID
import json,time,threading
from concurrent.futures import ThreadPoolExecutor
from rockingest_engine import guide_proposal_broker as broker, guide_qualification_fence as fence
from rockingest_guide_observer import proposal_protocol as p,anonymous_face,grade_conflict

def uid(n):return str(UUID(int=n))
def route(n,provider):
    return {'connectionId':uid(n),'provider':provider,'model':'fixture-model','settings':{'effort':'low'},'route':str(n)*64,
            'access':'subscription','commissionedAt':'fixture'}
class FiniteWindow(TestCase):
    def setUp(self):
        root=Path(self.enterContext(TemporaryDirectory()))
        self.config={'state':str(root/'journal.sqlite'),'dailyAttempts':20,'callSeconds':20}
        self.now=int(time.time())
        self.routes=[route(1,'openai'),route(2,'anthropic')]
        with closing(broker.db_state(self.config)) as db:
            with db:db.execute('INSERT INTO calls VALUES(?,?,?,?,?,?,?,?)',
                (uid(99),'old','f'*64,self.now-100,'proposal',0,None,'{"authenticPriorFixture":true}'))
            prior=fence.calls_digest(db)
        self.scope={'sourceId':uid(3),'editionId':uid(4),'editionSha256':'a'*64}
        self.window={'contract':fence.CONTRACT,'id':'b'*64,'notBefore':self.now-1,'expires':self.now+200,
                     'maxAttempts':2,'maxCanaries':1,'scope':self.scope,'fields':[anonymous_face.FIELD,grade_conflict.FIELD],'routes':[fence.identity(r) for r in self.routes],
                     'priorCallsSha256':prior}
        self.config['qualificationWindow']=self.window

    def test_cap_cross_profiles_restart_and_no_config_escape(self):
        fixture=patch.object(broker,'native',return_value=('{}',{}))
        with fixture as model:
            with closing(broker.db_state(self.config)) as db:
                active=broker.profile_route(self.routes[0],website_field=anonymous_face.FIELD)
                broker.call(db,self.config,'commissioning',active,'fixture',{},[],'website_assessment_canary')
            with closing(broker.db_state(self.config)) as db:
                other=broker.profile_route(self.routes[1],website_field=grade_conflict.FIELD)
                broker.call(db,self.config,'fixture2',other,'fixture',{},[],'proposal')
                with self.assertRaises(broker.Refusal) as stop:
                    broker.call(db,self.config,'fixture3',other,'fixture',{},[],'proposal')
                self.assertEqual(stop.exception.reason,fence.EXHAUSTED)
                self.assertEqual(db.execute('SELECT count(*) FROM calls').fetchone()[0],3)
                self.assertEqual(db.execute('SELECT count(*) FROM qualification_reservations').fetchone()[0],2)
            self.assertEqual(model.call_count,2)
        for changed in ({k:v for k,v in self.config.items() if k!='qualificationWindow'},
                        {**self.config,'qualificationWindow':{**self.window,'maxAttempts':20}}):
            with self.assertRaises(broker.Refusal) as err:broker.db_state(changed)
            self.assertEqual(err.exception.reason,fence.MISMATCH)

    def test_expiry_scope_route_and_known_cooldown(self):
        with closing(broker.db_state(self.config)) as db:
            self.assertEqual(fence.reason(db,self.window,self.window['expires']),fence.EXPIRED)
            with self.assertRaises(fence.FenceError) as wrong:fence.scope_check(self.window,{**self.scope,'sourceId':uid(21),'field':anonymous_face.FIELD})
            self.assertEqual(wrong.exception.reason,fence.SCOPE)
            with self.assertRaises(broker.Refusal) as wrong:
                broker.call(db,self.config,'other',route(3,'openai'),'fixture',{},[],'proposal')
            self.assertEqual(wrong.exception.reason,fence.ROUTE)
            with db:db.execute('INSERT INTO route_wait VALUES(?,?)',(self.routes[0]['route'],self.now+90))
            self.assertEqual(broker.qualification_cooldown(db,self.config,self.routes,self.now,website_field=grade_conflict.FIELD),self.now+90)
            self.assertEqual(db.execute('SELECT count(*) FROM qualification_reservations').fetchone()[0],0)
        with self.assertRaises(broker.Refusal) as wrong:
            with closing(broker.db_state(self.config)) as db:
                with db:db.execute('UPDATE calls SET receipt=? WHERE id=?',('{"edited":true}',uid(99)))
            broker.db_state(self.config)
        self.assertEqual(wrong.exception.reason,fence.MISMATCH)

    def concurrent_last_slot(self,kind,*,total,canaries,daily,refusal):
        self.window.update(maxAttempts=total,maxCanaries=canaries)
        self.config['dailyAttempts']=daily
        barrier=threading.Barrier(2)
        before=threading.Barrier(2)
        def attempt(n):
            before.wait(timeout=5)
            # Separate connections and start barrier; both independently
            # initialize/reopen the same durable immutable window.
            with closing(broker.db_state(self.config)) as db:
                barrier.wait(timeout=5)
                try:
                    broker.call(db,self.config,'job-'+str(n),self.routes[n],'fixture',{},[],kind)
                    return 'reserved'
                except broker.Refusal as error:return error.reason
        with patch.object(broker,'native',return_value=('{}',{})) as model:
            with ThreadPoolExecutor(max_workers=2) as pool:
                outcomes=list(pool.map(attempt,(0,1)))
            self.assertCountEqual(outcomes,['reserved',refusal])
            self.assertEqual(model.call_count,1)
        with closing(broker.db_state(self.config)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM qualification_windows').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM qualification_reservations').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM calls').fetchone()[0],2)

    def test_concurrent_last_total_slot_is_atomic(self):
        self.concurrent_last_slot('proposal',total=1,canaries=1,daily=20,refusal=fence.EXHAUSTED)

    def test_concurrent_last_canary_slot_is_atomic(self):
        self.concurrent_last_slot('website_assessment_canary',total=2,canaries=1,daily=20,refusal=fence.CANARIES)

    def test_concurrent_daily_slot_is_atomic(self):
        self.concurrent_last_slot('proposal',total=2,canaries=1,daily=2,refusal=p.BUDGET_REASON)

    def test_open_caller_transaction_refuses_without_committing_its_work(self):
        with closing(broker.db_state(self.config)) as db, patch.object(broker,'native') as model:
            db.execute('BEGIN')
            db.execute("INSERT INTO route_wait VALUES('test-open-transaction',1)")
            with self.assertRaises(broker.Refusal) as error:
                broker.call(db,self.config,'call',self.routes[0],'fixture',{},[],'proposal')
            self.assertEqual(error.exception.reason,'proposal_native_reservation_transaction_open')
            self.assertTrue(db.in_transaction)
            with closing(broker.sqlite3.connect(self.config['state'])) as other:
                self.assertIsNone(other.execute("SELECT 1 FROM route_wait WHERE route='test-open-transaction'").fetchone())
            db.rollback()
            self.assertEqual(db.execute('SELECT count(*) FROM qualification_reservations').fetchone()[0],0)
            model.assert_not_called()

    def test_two_different_job_aliases_cannot_claim_same_current_group(self):
        barrier=threading.Barrier(2)
        def claim(n):
            with closing(broker.db_state(self.config)) as db:
                barrier.wait(timeout=5)
                try:
                    with fence.write_transaction(db):
                        fence.claim_work(db,self.window,'e'*64,str(n+1)*64)
                    return 'claimed'
                except fence.FenceError as error:return error.reason
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(list(pool.map(claim,(0,1))),['claimed','anonymous_face_equivalent_scope_inflight'])
        with closing(broker.db_state(self.config)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM qualification_work_claims').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM qualification_reservations').fetchone()[0],0)
