"""Lost interest and proof-before-attachment races use the normal planner."""
import unittest
from unittest.mock import patch
from rockingest_engine import recovery_intents as intents, climb_recovery, climb_requirements as requirements
from rockingest_engine.db import add_unit, connect, uid


class ContinuationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from test_engine import PersistenceTests
        PersistenceTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        from test_engine import PersistenceTests
        PersistenceTests.tearDownClass.__func__(cls)

    def setUp(self):
        self.db=self.enterContext(connect());self.enterContext(self.db.transaction(force_rollback=True))
        self.db.execute("INSERT INTO settings(id,revision,configuration,paused) VALUES(1,1,'{}',false) ON CONFLICT(id) DO UPDATE SET paused=false")
        self.source,self.version,self.root,self.work=uid(),uid(),uid(),uid()
        self.db.execute("INSERT INTO sources(id,identity,kind,display_name,climb_workflow) VALUES(%s,%s,'file','Fixture','requirements-v1')",(self.source,self.source))
        self.db.execute('INSERT INTO versions(id,source_id,number) VALUES(%s,%s,1)',(self.version,self.source))
        self.db.execute("INSERT INTO interpretation_runs(version_id,recipe,state) VALUES(%s,'fixture','active')",(self.version,))
        self.db.execute("""INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal,state)
            VALUES(%s,%s,'fixture','fixture','[]',1,'repairing')""",(self.root,self.version))
        self.db.execute("""INSERT INTO climb_work(id,source_id,version_id,subject_id,climb_id,state,generation,queued_generation,completed_generation)
            VALUES(%s,%s,%s,%s,'fixture-climb','waiting',1,1,1)""",(self.work,self.source,self.version,uid()))

    def test_busy_non_omission_recheck_is_not_lost(self):
        request=uid()
        with patch('rockingest_engine.interpretation.request_claim_recheck',side_effect=ValueError('recheck_work_in_progress')):
            climb_recovery.recheck(self.db,self.root,['claim:one'],'Recheck evidence',request,climb_id='fixture-climb')
        row=self.db.execute('SELECT * FROM recovery_intents WHERE request_id=%s',(request,)).fetchone()
        self.assertEqual(row['state'],'waiting')
        native=add_unit(self.db,self.version,'review_interpretation','continuation',{'interpretationId':self.root})
        self.db.execute("UPDATE units SET receipt='{}' WHERE id=%s",(native,))
        self.db.execute('UPDATE recovery_intents SET next_at=now() WHERE id=%s',(row['id'],))
        with patch('rockingest_engine.interpretation.request_claim_recheck',return_value=native) as planner:
            intents.maintain(self.db)
            planner.assert_called_once()
            self.assertTrue(planner.call_args.kwargs['technical'])
        self.assertEqual(self.db.execute('SELECT native_work_id FROM recovery_intents WHERE id=%s',(row['id'],)).fetchone()['native_work_id'],__import__('uuid').UUID(native))
        intents.maintain(self.db)
        completed=self.db.execute('SELECT * FROM recovery_intents WHERE id=%s',(row['id'],)).fetchone()
        self.assertEqual(completed['state'],'completed')
        self.assertEqual(self.db.execute('SELECT generation FROM climb_work WHERE id=%s',(self.work,)).fetchone()['generation'],2)

    def test_finished_prerequisite_before_attachment_is_reassessed_without_invented_proof(self):
        unit=add_unit(self.db,self.version,'climb_assess','already-finished',{})
        self.db.execute("UPDATE units SET receipt='{}' WHERE id=%s",(unit,))
        req=requirements.require(self.db,self.version,'fixture-climb','omission:line',{},work_ids=[unit])
        requirements.attach(self.db,self.work,1,[req])
        intents.requirements(self.db)
        self.assertEqual(self.db.execute('SELECT generation FROM climb_work WHERE id=%s',(self.work,)).fetchone()['generation'],2)
        kept=self.db.execute('SELECT state,receipt FROM climb_requirements WHERE id=%s',(req['id'],)).fetchone()
        self.assertEqual(kept,{'state':'pending','receipt':None})

    def test_administrative_pause_preserves_pending_intent(self):
        identifier=intents.remember(self.db,self.root,['claim:one'],'Recheck evidence',uid())
        self.db.execute('UPDATE settings SET paused=true WHERE id=1')
        with patch('rockingest_engine.interpretation.request_claim_recheck') as planner:
            self.assertEqual(intents.maintain(self.db),0)
            planner.assert_not_called()
        self.assertEqual(self.db.execute('SELECT state FROM recovery_intents WHERE id=%s',(identifier,)).fetchone()['state'],'waiting')

    def test_native_requirement_tracks_busy_job_and_completion_event(self):
        native=add_unit(self.db,self.version,'review_interpretation','busy-native',{'interpretationId':self.root})
        req=requirements.require(self.db,self.version,'native:'+self.root,'native',{'rootId':self.root,'target':'claim:one'})
        requirements.attach(self.db,self.work,1,[req])
        intents.requirements(self.db)
        stored=self.db.execute('SELECT work_ids FROM climb_requirements WHERE id=%s',(req['id'],)).fetchone()
        self.assertIn(native,[str(i) for i in stored['work_ids']])
        self.assertEqual(self.db.execute('SELECT generation FROM climb_work WHERE id=%s',(self.work,)).fetchone()['generation'],1)
        self.db.execute("UPDATE units SET receipt='{}' WHERE id=%s",(native,))
        intents.event(self.db,self.version,unit_id=native,root=self.root)
        intents.requirements(self.db)
        self.assertEqual(self.db.execute('SELECT generation FROM climb_work WHERE id=%s',(self.work,)).fetchone()['generation'],2)
        self.assertIsNone(self.db.execute('SELECT receipt FROM climb_requirements WHERE id=%s',(req['id'],)).fetchone()['receipt'])

    def test_no_change_parks_and_new_native_work_rearms_without_resetting_budget(self):
        req=requirements.require(self.db,self.version,'native:'+self.root,'native',{'rootId':self.root,'target':'claim:one'})
        requirements.attach(self.db,self.work,1,[req])
        for _ in range(4):
            self.db.execute('UPDATE requirement_continuations SET next_at=now() WHERE requirement_id=%s',(req['id'],))
            intents.requirements(self.db)
        row=self.db.execute('SELECT * FROM requirement_continuations WHERE requirement_id=%s',(req['id'],)).fetchone()
        self.assertEqual((row['state'],row['detail']),('dormant','recovery_no_independent_progress'))
        native=add_unit(self.db,self.version,'review_interpretation','changed',{'interpretationId':self.root})
        intents.event(self.db,self.version,unit_id=native,root=self.root)
        intents.requirements(self.db)
        row=self.db.execute('SELECT * FROM requirement_continuations WHERE requirement_id=%s',(req['id'],)).fetchone()
        self.assertEqual((row['state'],row['next_action']),('waiting','wait_native_work'))

    def test_unknown_requirement_is_visible_and_never_treated_as_proof(self):
        req=requirements.require(self.db,self.version,'new-contract','unknown-native-contract',{})
        requirements.attach(self.db,self.work,1,[req])
        intents.requirements(self.db)
        row=self.db.execute('SELECT * FROM requirement_continuations WHERE requirement_id=%s',(req['id'],)).fetchone()
        self.assertEqual(row['next_action'],'handler_required')
        self.assertIsNone(self.db.execute('SELECT receipt FROM climb_requirements WHERE id=%s',(req['id'],)).fetchone()['receipt'])


class NativeContinuationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from test_engine import PersistenceTests
        PersistenceTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        from test_engine import PersistenceTests
        PersistenceTests.tearDownClass.__func__(cls)

    def test_native_busy_review_resumes_from_persisted_intent_without_new_budget(self):
        from test_interpretation_v2 import InterpretationPersistenceTests as Fixture
        self.fixture=Fixture.fixture.__get__(self)
        self.execute=Fixture.execute.__get__(self)
        self.next_work=Fixture.next_work.__get__(self)
        self.accepted=Fixture.accepted.__get__(self)
        Fixture.setUp(self)
        self.addCleanup(Fixture.tearDown,self)
        root,first,packet,graph=self.fixture()
        from rockingest_engine.completion_policy import POLICY
        with connect() as db:
            db.execute('UPDATE interpretation_runs SET behavior_revision=%s WHERE version_id=(SELECT version_id FROM interpretation_units WHERE id=%s)',
                (POLICY,root))
        self.execute(first,graph)
        review=self.next_work(root);request=uid()
        with connect() as db:
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            db.execute("UPDATE interpretation_units SET budget_from=now()-interval '1 hour' WHERE id=%s",(root,))
            before=db.execute('SELECT budget_from FROM interpretation_units WHERE id=%s',(root,)).fetchone()
            self.assertIsNone(climb_recovery.recheck(db,root,['claim:grade3'],'Check the original grade again',request))
            self.assertEqual(db.execute('SELECT state FROM recovery_intents WHERE request_id=%s',(request,)).fetchone()['state'],'waiting')
        self.execute(str(review['id']),self.accepted(review))
        # A new transaction reads only persisted state after the dependency's
        # commit. Neither the planner nor its native checks are replaced.
        with connect() as db:
            db.execute('UPDATE recovery_intents SET next_at=now() WHERE request_id=%s',(request,))
            intents.maintain(db)
            intent=db.execute('SELECT * FROM recovery_intents WHERE request_id=%s',(request,)).fetchone()
            self.assertEqual(intent['state'],'dispatched')
            self.assertNotEqual(str(intent['native_work_id']),str(review['id']))
            self.assertEqual(db.execute('SELECT budget_from FROM interpretation_units WHERE id=%s',(root,)).fetchone(),before)
            self.assertIsNone(db.execute('SELECT receipt FROM units WHERE id=%s',(intent['native_work_id'],)).fetchone()['receipt'])

