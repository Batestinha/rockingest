"""Shared website context must progress alongside its many image readings."""
import json
import unittest
from datetime import datetime,timedelta,timezone

from psycopg.types.json import Jsonb

import test_review_handoff as fixtures
from rockingest_engine import blobs,interpretation as engine,interpretation_schedule as scheduler
from rockingest_engine.db import connect,uid


class ContextAdmissionTests(unittest.TestCase):
    def candidate(self,root,source_key,source='source',**extra):
        return {'version_id':source,'kind':'repair_interpretation','ordinal':1,
            'root_source_key':source_key,'input':{'rootId':root,'lane':'recovery'},**extra}

    def test_recent_image_cost_cannot_hide_the_shared_contexts_turn(self):
        context=self.candidate('text','text:article')
        image=self.candidate('image','image:photo')
        costs={('source','old-image','recovery'):600}
        self.assertEqual(scheduler.choose([image,context],costs,
            {('source','image'):1,('source','text'):20}),context)

    def test_an_occupied_family_lends_the_next_slot_to_the_other_family(self):
        context=self.candidate('text','text:article')
        image=self.candidate('image','image:photo')
        turns={('source','text'):1,('source','image'):20}
        self.assertEqual(scheduler.choose([context,image],{},turns,
            occupied_families={('source','context')}),image)
        self.assertEqual(scheduler.choose([context,image],{},turns,
            occupied_families={('source','evidence')}),context)

    def test_an_empty_family_lends_all_slots_and_keeps_root_rotation(self):
        first=self.candidate('first','text:first');second=self.candidate('second','text:second')
        turns={('source','first'):20,('source','second'):1}
        self.assertEqual(scheduler.choose([first,second],{},turns,
            occupied_families={('source','context')}),second)
        self.assertEqual(scheduler.root_family('page:12'),'evidence')
        self.assertEqual(scheduler.root_family(None),'evidence')

    def test_source_and_new_coverage_shares_still_precede_family_balancing(self):
        context=self.candidate('text','text:article')
        other=self.candidate('other','image:photo',source='other-source')
        costs={('source','old-image','recovery'):100}
        self.assertEqual(scheduler.choose([context,other],costs),other)
        fresh=self.candidate('fresh','image:fresh',kind='understand')
        fresh['input']['lane']='advance'
        self.assertEqual(scheduler.choose([context,fresh],costs),fresh)

    def test_completed_roots_still_count_toward_their_actual_familys_cost(self):
        context=self.candidate('text','text:article');image=self.candidate('image','image:photo')
        groups={('source','text'):'context',('source','image'):'evidence',
                ('source','finished-text'):'context'}
        costs={('source','finished-text','recovery'):100}
        self.assertEqual(scheduler.choose([context,image],costs,groups=groups),image)

    def test_paid_result_replay_keeps_its_existing_priority(self):
        context=self.candidate('text','text:article')
        replay=self.candidate('paid','image:photo',retained_result_retry=True)
        self.assertEqual(scheduler.choose([context,replay],{},
            occupied_families={('source','evidence')}),replay)


class ContextAdmissionPersistenceTests(unittest.TestCase):
    setUpClass=classmethod(lambda cls:fixtures.ReviewHandoffPersistenceTests.setUpClass.__func__(cls))
    tearDownClass=classmethod(lambda cls:fixtures.ReviewHandoffPersistenceTests.tearDownClass.__func__(cls))
    setUp=fixtures.ReviewHandoffPersistenceTests.setUp
    fixture=fixtures.ReviewHandoffPersistenceTests.fixture
    pending=fixtures.ReviewHandoffPersistenceTests.pending
    run_schedule=fixtures.ReviewHandoffPersistenceTests.run_schedule

    def another(self,db,root,source_key,age):
        base=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(root,)).fetchone()
        identifier=uid();packet=json.loads(blobs.read(base['evidence_blob']))
        db.execute('''INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal,activated_at)
            VALUES(%s,%s,%s,%s,%s,%s,%s)''',(identifier,base['version_id'],source_key,
            base['evidence_blob'],Jsonb(base['page_ids']),base['ordinal']+age+1,
            datetime.now(timezone.utc)-timedelta(hours=age)))
        row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
        work=engine.work(db,row,'repair_interpretation',packet)
        return identifier,work

    def test_two_slots_admit_context_and_image_without_changing_their_inputs(self):
        with connect() as db:
            first=self.pending(db,'repair_interpretation',8)
            db.execute("UPDATE interpretation_units SET source_key='text:first' WHERE id=%s",(first[0],))
            second=self.another(db,first[0],'text:second',7)
            image=self.another(db,first[0],'image:photo',1)
            works=[first[1],second[1],image[1]]
            before=db.execute('SELECT id,input FROM units WHERE id=ANY(%s::uuid[]) ORDER BY id',(works,)).fetchall()
            self.run_schedule(db)
            queued=db.execute('SELECT id,input FROM units WHERE id=ANY(%s::uuid[]) AND workflow_id IS NOT NULL ORDER BY id',(works,)).fetchall()
            self.assertEqual({str(u['id']) for u in queued},{first[1],image[1]})
            self.assertEqual(before,db.execute('SELECT id,input FROM units WHERE id=ANY(%s::uuid[]) ORDER BY id',(works,)).fetchall())
            db.rollback()

    def test_actual_running_context_preserves_an_image_admission(self):
        with connect() as db:
            first=self.pending(db,'repair_interpretation',8)
            db.execute("UPDATE interpretation_units SET source_key='text:first' WHERE id=%s",(first[0],))
            self.run_schedule(db)
            context=self.another(db,first[0],'text:second',7)
            image=self.another(db,first[0],'image:photo',1)
            self.run_schedule(db)
            self.assertIsNone(db.execute('SELECT workflow_id FROM units WHERE id=%s',(context[1],)).fetchone()['workflow_id'])
            self.assertIsNotNone(db.execute('SELECT workflow_id FROM units WHERE id=%s',(image[1],)).fetchone()['workflow_id'])
            db.rollback()

    def test_context_only_source_can_use_both_workers(self):
        with connect() as db:
            first=self.pending(db,'repair_interpretation',8)
            db.execute("UPDATE interpretation_units SET source_key='text:first' WHERE id=%s",(first[0],))
            second=self.another(db,first[0],'text:second',7)
            self.run_schedule(db)
            self.assertEqual(db.execute('SELECT count(*) n FROM units WHERE id=ANY(%s::uuid[]) AND workflow_id IS NOT NULL',([first[1],second[1]],)).fetchone()['n'],2)
            db.rollback()
