"""Bounded repair-to-review handoff; synthetic isolated queue fixtures only."""
import unittest
from datetime import datetime,timedelta,timezone
from unittest.mock import patch

from psycopg.types.json import Jsonb

import test_engine as fixtures
import test_interpretation_v2 as interpretations
from rockingest_engine import interpretation as engine,interpretation_schedule as scheduler
from rockingest_engine.db import add_unit,connect,uid
from rockingest_engine.review_batches import followup


class ReviewHandoffTests(unittest.TestCase):
    def candidate(self,root,kind='repair_interpretation',**extra):
        return {'version_id':'source','kind':kind,'ordinal':1,
                'input':{'rootId':root,'lane':'recovery'},**extra}

    def test_completed_correction_can_finish_review_before_another_full_rotation(self):
        old=self.candidate('waiting')
        followup=self.candidate('corrected','review_interpretation',review_after_correction=True)
        turns={('source','waiting'):1,('source','corrected'):20}
        self.assertEqual(scheduler.choose([old,followup],{},turns),old)
        self.assertEqual(scheduler.choose([old,followup],{},turns,finish_reviews=True),followup)
        # An already queued/running review restores ordinary rotation.
        self.assertEqual(scheduler.choose([old,followup],{},turns,finish_reviews=False),old)

    def test_a_finishing_review_against_other_sources_and_fresh_work_follows_the_current_rules(self):
        # The rule this test first pinned (a follow-up never overrides another source's share by active seconds) ended
        # with "finish sources one at a time" (#76, 2026-11-03): the finishing review keeps its bounded allowance over
        # another source's repair. Fresh work is guaranteed by the starved-lane floor instead (test_lane_floor), and
        # with root_value on, the one scale decides (2026-11-21).
        closing=self.candidate('corrected','review_interpretation',review_after_correction=True)
        other={**self.candidate('other'),'version_id':'other-source'}
        costs={('source','corrected','recovery'):100}
        self.assertEqual(scheduler.choose([closing,other],costs,finish_reviews=True),closing)
        fresh={**self.candidate('fresh','understand'),'id':'fresh'};fresh['input']['lane']='advance'
        self.assertEqual(scheduler.choose([closing,fresh],costs,finish_reviews=True,starved={'advance'}),fresh)
        now=datetime.now(timezone.utc).timestamp()
        closing['id'],other['id'],fresh['id']='closing','other','fresh'
        more={'held':{('source','corrected'):{'credit':3.0},('other-source','other'):{'credit':10.0}},'now':now}
        self.assertEqual(scheduler.choose([closing,other],costs,finish_reviews=True,ranked=more),other,
                         'ranked: 10 climbs over two calls (5 per call) beats 3 in one')
        fewer={'held':{('source','corrected'):{'credit':6.0},('other-source','other'):{'credit':10.0}},'now':now}
        self.assertEqual(scheduler.choose([closing,other],costs,finish_reviews=True,ranked=fewer),closing)
        self.assertEqual(scheduler.choose([closing,fresh],costs,finish_reviews=True,starved={'advance'},ranked=fewer),fresh,
                         'the floor holds under the ranking too')

    def test_partial_review_uses_the_same_single_finishing_allowance(self):
        old=self.candidate('waiting')
        partial=self.candidate('partial','review_interpretation',review_after_partial=True)
        turns={('source','waiting'):1,('source','partial'):20}
        self.assertEqual(scheduler.choose([old,partial],{},turns,finish_reviews=True),partial)
        self.assertEqual(scheduler.choose([old,partial],{},turns,finish_reviews=False),old)

    def test_rejected_reviews_return_their_next_repairs_to_normal_rotation(self):
        waiting=self.candidate('old')
        retry=self.candidate('corrected',review_after_correction=True)
        turns={('source','old'):1,('source','corrected'):20}
        self.assertEqual(scheduler.choose([retry,waiting],{},turns,finish_reviews=True),waiting)


class ReviewHandoffPersistenceTests(unittest.TestCase):
    setUpClass=classmethod(lambda cls:fixtures.PersistenceTests.setUpClass.__func__(cls))
    tearDownClass=classmethod(lambda cls:fixtures.PersistenceTests.tearDownClass.__func__(cls))
    fixture=interpretations.InterpretationPersistenceTests.fixture

    def setUp(self):
        with connect() as db:
            db.execute('UPDATE sources SET retired_at=now()')
            db.execute("UPDATE dbos.workflow_status SET status='SUCCESS' WHERE status IN ('ENQUEUED','PENDING')")
            db.execute("INSERT INTO settings(id,configuration,paused) VALUES(1,'{}',false) ON CONFLICT(id) DO UPDATE SET paused=false,interpretation_recipe=NULL")

    def pending(self,db,kind,age,previous=None,outcome='completed'):
        identifier,work,_,_=self.fixture()
        unit=db.execute('SELECT * FROM units WHERE id=%s',(work,)).fetchone()
        data={**unit['input'],'lane':'recovery'}
        db.execute('UPDATE units SET kind=%s,input=%s WHERE id=%s',(kind,Jsonb(data),work))
        start=datetime.now(timezone.utc)-timedelta(hours=age)
        db.execute('UPDATE interpretation_units SET activated_at=%s WHERE id=%s',(start,identifier))
        if previous:
            prior=add_unit(db,unit['version_id'],previous,uid(),data)
            db.execute("UPDATE units SET receipt='{}',completed_at=%s WHERE id=%s",(start,prior))
            db.execute("""INSERT INTO execution_spans(id,unit_id,version_id,attempt,stage,
                started_at,heartbeat_at,finished_at,outcome) VALUES(%s,%s,%s,0,'correction',%s,%s,%s,%s)""",
                (uid(),prior,unit['version_id'],start,start,start,outcome))
        return identifier,work

    def run_schedule(self,db,*,refresh=None):
        # Each fixture is its own source; these tests are about turns between
        # roots, which is how work is ordered inside the source being finished.
        with patch.object(engine,'refresh_pending_handoffs',side_effect=refresh,return_value={}),patch.object(scheduler,'admission_reason',return_value=None),\
             patch.object(scheduler,'first_in_queue',side_effect=lambda candidates:candidates):
            scheduler.schedule(db)

    def test_a_declined_handoff_leaves_the_seat_for_another_root(self):
        tried = []
        def refresh(db, version, work):
            tried.append(str(work))
            return {str(work): None} if len(tried) == 1 else {}

        with connect() as db, patch.object(scheduler, 'CAPACITY', 1):
            first = self.pending(db, 'repair_interpretation', 8)
            second = self.pending(db, 'repair_interpretation', 4)
            self.run_schedule(db, refresh=refresh)
            self.assertCountEqual(tried, [first[1], second[1]])
            queued = db.execute('SELECT id FROM units WHERE id=ANY(%s::uuid[]) AND workflow_id IS NOT NULL',
                                (tried,)).fetchall()
            self.assertEqual([str(r['id']) for r in queued], [tried[1]])
            db.rollback()

    def test_one_preferred_followup_keeps_the_other_slot_in_fair_rotation(self):
        with connect() as db:
            first=self.pending(db,'review_interpretation',3,'repair_interpretation')
            second=self.pending(db,'review_interpretation',2,'repair_interpretation')
            waiting=self.pending(db,'repair_interpretation',8)
            self.run_schedule(db)
            admitted={str(r['id']) for r in db.execute('SELECT id FROM units WHERE workflow_id IS NOT NULL AND id=ANY(%s::uuid[])',([first[1],second[1],waiting[1]],)).fetchall()}
            self.assertEqual(admitted,{first[1],waiting[1]})
            db.rollback()

    def test_an_existing_queued_review_preserves_the_next_normal_turn(self):
        with connect() as db:
            first=self.pending(db,'review_interpretation',3,'repair_interpretation')
            with patch.object(scheduler,'CAPACITY',1):self.run_schedule(db)
            second=self.pending(db,'review_interpretation',2,'repair_interpretation')
            waiting=self.pending(db,'repair_interpretation',8)
            self.run_schedule(db)
            self.assertIsNotNone(db.execute('SELECT workflow_id FROM units WHERE id=%s',(waiting[1],)).fetchone()['workflow_id'])
            self.assertIsNone(db.execute('SELECT workflow_id FROM units WHERE id=%s',(second[1],)).fetchone()['workflow_id'])
            db.rollback()

    def test_first_pass_review_does_not_consume_the_finishing_allowance(self):
        with connect() as db:
            first=self.pending(db,'review_interpretation',3,'understand')
            with patch.object(scheduler,'CAPACITY',1):self.run_schedule(db)
            followup=self.pending(db,'review_interpretation',2,'repair_interpretation')
            waiting=self.pending(db,'repair_interpretation',8)
            self.run_schedule(db)
            self.assertIsNotNone(db.execute('SELECT workflow_id FROM units WHERE id=%s',(followup[1],)).fetchone()['workflow_id'])
            self.assertIsNone(db.execute('SELECT workflow_id FROM units WHERE id=%s',(waiting[1],)).fetchone()['workflow_id'])
            db.rollback()

    def test_running_finishing_review_keeps_its_allowance_after_its_span_starts(self):
        with connect() as db:
            first=self.pending(db,'review_interpretation',3,'repair_interpretation')
            with patch.object(scheduler,'CAPACITY',1):self.run_schedule(db)
            unit=db.execute('SELECT * FROM units WHERE id=%s',(first[1],)).fetchone()
            db.execute("""INSERT INTO execution_spans(id,unit_id,version_id,attempt,stage)
                VALUES(%s,%s,%s,0,'verification')""",(uid(),first[1],unit['version_id']))
            prior=scheduler.served_history(db,[unit],exclude_units=[unit['id']])
            self.assertEqual(prior[(str(unit['version_id']),first[0])]['kind'],'repair_interpretation')
            followup=self.pending(db,'review_interpretation',2,'repair_interpretation')
            waiting=self.pending(db,'repair_interpretation',8)
            self.run_schedule(db)
            self.assertIsNotNone(db.execute('SELECT workflow_id FROM units WHERE id=%s',(waiting[1],)).fetchone()['workflow_id'])
            self.assertIsNone(db.execute('SELECT workflow_id FROM units WHERE id=%s',(followup[1],)).fetchone()['workflow_id'])
            db.rollback()

    def test_failed_corrections_do_not_acquire_followup_preference(self):
        with connect() as db:
            failed=self.pending(db,'review_interpretation',2,'repair_interpretation','failed')
            waiting=self.pending(db,'repair_interpretation',8)
            with patch.object(scheduler,'CAPACITY',1):self.run_schedule(db)
            self.assertIsNotNone(db.execute('SELECT workflow_id FROM units WHERE id=%s',(waiting[1],)).fetchone()['workflow_id'])
            self.assertIsNone(db.execute('SELECT workflow_id FROM units WHERE id=%s',(failed[1],)).fetchone()['workflow_id'])
            db.rollback()

    def test_native_partial_followup_reserves_only_one_slot(self):
        with connect() as db:
            partial=self.pending(db,'review_interpretation',3,'review_interpretation')
            unit=db.execute('SELECT * FROM units WHERE id=%s',(partial[1],)).fetchone()
            history=scheduler.served_history(db,[unit])[(str(unit['version_id']),partial[0])]
            data={**unit['input'],'reviewFollowup':followup({},history['unit_id'],True,4)}
            db.execute('UPDATE units SET input=%s WHERE id=%s',(Jsonb(data),unit['id']))
            corrected=self.pending(db,'review_interpretation',2,'repair_interpretation')
            waiting=self.pending(db,'repair_interpretation',8)
            self.run_schedule(db)
            admitted={str(r['id']) for r in db.execute('SELECT id FROM units WHERE workflow_id IS NOT NULL AND id=ANY(%s::uuid[])',
                        ([partial[1],corrected[1],waiting[1]],)).fetchall()}
            self.assertEqual(admitted,{partial[1],waiting[1]})
            db.rollback()

    def test_running_partial_followup_preserves_the_other_roots_turn(self):
        with connect() as db:
            partial=self.pending(db,'review_interpretation',3,'review_interpretation')
            unit=db.execute('SELECT * FROM units WHERE id=%s',(partial[1],)).fetchone()
            history=scheduler.served_history(db,[unit])[(str(unit['version_id']),partial[0])]
            db.execute('UPDATE units SET input=%s WHERE id=%s',
                       (Jsonb({**unit['input'],'reviewFollowup':followup({},history['unit_id'],True,4)}),unit['id']))
            with patch.object(scheduler,'CAPACITY',1):self.run_schedule(db)
            db.execute("INSERT INTO execution_spans(id,unit_id,version_id,attempt,stage) VALUES(%s,%s,%s,0,'verification')",
                       (uid(),unit['id'],unit['version_id']))
            corrected=self.pending(db,'review_interpretation',2,'repair_interpretation')
            waiting=self.pending(db,'repair_interpretation',8)
            self.run_schedule(db)
            self.assertIsNotNone(db.execute('SELECT workflow_id FROM units WHERE id=%s',(waiting[1],)).fetchone()['workflow_id'])
            self.assertIsNone(db.execute('SELECT workflow_id FROM units WHERE id=%s',(corrected[1],)).fetchone()['workflow_id'])
            db.rollback()

    def test_later_independent_review_ends_the_correction_preference(self):
        with connect() as db:
            reviewed=self.pending(db,'review_interpretation',3,'repair_interpretation')
            unit=db.execute('SELECT * FROM units WHERE id=%s',(reviewed[1],)).fetchone()
            previous=add_unit(db,unit['version_id'],'review_interpretation',uid(),unit['input'])
            start=datetime.now(timezone.utc)-timedelta(hours=2)
            db.execute("UPDATE units SET receipt='{}',completed_at=%s WHERE id=%s",(start,previous))
            db.execute("""INSERT INTO execution_spans(id,unit_id,version_id,attempt,stage,
                started_at,heartbeat_at,finished_at,outcome) VALUES(%s,%s,%s,0,'verification',%s,%s,%s,'completed')""",
                (uid(),previous,unit['version_id'],start,start,start))
            history=scheduler.served_history(db,[unit])
            self.assertEqual(history[(str(unit['version_id']),reviewed[0])]['kind'],'review_interpretation')
            self.assertEqual(scheduler.served_turns(db,[unit]),{(str(unit['version_id']),reviewed[0]):start.timestamp()})
            self.assertEqual(scheduler.served_history(db,[]),{})
            waiting=self.pending(db,'repair_interpretation',8)
            with patch.object(scheduler,'CAPACITY',1):self.run_schedule(db)
            self.assertIsNotNone(db.execute('SELECT workflow_id FROM units WHERE id=%s',(waiting[1],)).fetchone()['workflow_id'])
            self.assertIsNone(db.execute('SELECT workflow_id FROM units WHERE id=%s',(reviewed[1],)).fetchone()['workflow_id'])
            db.rollback()
