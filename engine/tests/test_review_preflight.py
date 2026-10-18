"""Native repair clears mechanical failures before independent semantic review."""
import unittest
from unittest.mock import patch

import test_grade_scope as grades
import test_interpretation_v2 as fixtures
from rockingest_engine import interpretation as engine,knowledge as k,review_preflight
from rockingest_engine.db import connect,uid


class ReviewPreflightTests(unittest.TestCase):
    def test_scoped_plans_and_explicit_feedback_keep_their_requested_review(self):
        unit={'kind':'review_interpretation','input':{}}
        self.assertTrue(review_preflight.eligible(unit))
        for extra in ({'scope':['claim:x']},{'repairPlan':[{'targets':['claim:x']}]},
                      {'instructions':'An explicit requested recheck','cycle':'feedback'}):
            self.assertFalse(review_preflight.eligible({**unit,'input':extra}))
        from rockingest_engine.identity_comparisons import POLICY
        self.assertTrue(review_preflight.eligible({**unit,'input':{'instructions':'Compare originals','cycle':POLICY}}))


class ReviewPreflightPersistenceTests(unittest.TestCase):
    setUpClass=classmethod(lambda cls:fixtures.InterpretationPersistenceTests.setUpClass.__func__(cls))
    tearDownClass=classmethod(lambda cls:fixtures.InterpretationPersistenceTests.tearDownClass.__func__(cls))
    setUp=fixtures.InterpretationPersistenceTests.setUp
    tearDown=fixtures.InterpretationPersistenceTests.tearDown
    fixture=fixtures.InterpretationPersistenceTests.fixture
    execute=fixtures.InterpretationPersistenceTests.execute
    next_work=fixtures.InterpretationPersistenceTests.next_work
    accepted=fixtures.InterpretationPersistenceTests.accepted

    def invalid(self):
        with patch('test_interpretation_v2.sample',side_effect=grades.table_sample):
            root,work,packet,graph=self.fixture()
        self.assertTrue(self.execute(work,graph)['validation'])
        return root,graph

    def admit(self,root):
        old=self.next_work(root)
        with connect() as db:
            replacement=engine.refresh_pending_handoffs(db,old['version_id'],unit_id=old['id'])
            return old,db.execute('SELECT * FROM units WHERE id=%s',
                (replacement.get(str(old['id']),old['id']),)).fetchone()

    def delta(self,work):
        return {'baseRevision':work['input']['revisionId'],
            **{'upsert'+name.title():[] for name in k.COLLECTIONS},
            **{'remove'+name.title():[] for name in k.COLLECTIONS}}

    def test_unattempted_invalid_review_becomes_native_repair_then_requires_independent_review(self):
        root,graph=self.invalid();original=self.next_work(root)
        with connect() as db:
            revisions=db.execute('SELECT * FROM interpretation_revisions ORDER BY id').fetchall()
            checks=db.execute('SELECT * FROM interpretation_checks ORDER BY target').fetchall()
            activated=db.execute('SELECT activated_at FROM interpretation_units WHERE id=%s',(root,)).fetchone()
        old,repair=self.admit(root);self.assertEqual(repair['kind'],'repair_interpretation')
        with connect() as db:
            stored=db.execute('SELECT * FROM units WHERE id=%s',(old['id'],)).fetchone()
            self.assertEqual(stored['input'],original['input']);self.assertFalse(stored['receipt']['acceptedCoverage'])
            self.assertEqual(revisions,db.execute('SELECT * FROM interpretation_revisions ORDER BY id').fetchall())
            self.assertEqual(checks,db.execute('SELECT * FROM interpretation_checks ORDER BY target').fetchall())
            self.assertEqual(activated,db.execute('SELECT activated_at FROM interpretation_units WHERE id=%s',(root,)).fetchone())
            self.assertEqual(engine.refresh_pending_handoffs(db,repair['version_id'],unit_id=repair['id']),{})
        delta=self.delta(repair);delta['upsertClaims']=[{**graph['claims'][0],'field':'source_attribute'}]
        self.assertEqual(self.execute(str(repair['id']),delta)['validation'],[])
        _,review=self.admit(root);self.assertEqual(review['kind'],'review_interpretation')
        with connect() as db:self.assertFalse(db.execute("SELECT 1 FROM facts WHERE version_id=%s AND ready",(review['version_id'],)).fetchone())
        self.execute(str(review['id']),self.accepted(review))
        with connect() as db:
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(root,)).fetchone()['state'],'complete')
            self.assertEqual(db.execute("SELECT value FROM facts WHERE version_id=%s AND field='source_grade' AND ready AND NOT superseded",(review['version_id'],)).fetchone()['value'],graph['claims'][0]['value'])
            self.assertFalse(db.execute("SELECT 1 FROM facts WHERE version_id=%s AND field='grade' AND ready",(review['version_id'],)).fetchone())

    def test_a_failed_paid_review_retains_its_exact_input_and_role(self):
        root,_=self.invalid();original=self.next_work(root)
        with connect() as db:
            db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,
                settings_revision,reasoning_settings,prompt_sha256,state)
                VALUES(%s,%s,1,'topo_verification',%s,'fixture','fixture',1,'{}','fixture','failed')''',
                (uid(),original['id'],uid()))
            self.assertEqual(engine.refresh_pending_handoffs(db,original['version_id'],unit_id=original['id']),{})
            self.assertEqual(db.execute('SELECT * FROM units WHERE id=%s',(original['id'],)).fetchone(),original)

    def test_repeated_invalid_native_patches_use_expanded_context_then_native_diagnosis(self):
        root,_=self.invalid();_,work=self.admit(root)
        with connect() as db:self.assertEqual(db.execute('SELECT stagnant_rounds FROM interpretation_units WHERE id=%s',(root,)).fetchone()['stagnant_rounds'],0)
        for number in range(4):
            self.assertEqual(work['kind'],'repair_interpretation')
            self.assertTrue(self.execute(str(work['id']),self.delta(work))['validation'])
            _,work=self.admit(root)
            with connect() as db:
                row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(root,)).fetchone()
                self.assertEqual(row['stagnant_rounds'],(number+1)%2)
                self.assertFalse(db.execute("SELECT 1 FROM facts WHERE version_id=%s AND field='grade' AND ready",(row['version_id'],)).fetchone())
            if number==1:
                self.assertEqual(row['strategy'],1)
                self.assertIn('expanded original-source context',work['input']['instructions'])
        self.assertEqual(work['kind'],'diagnose_interpretation')
        self.assertEqual(row['state'],'diagnosing')
        with connect() as db:
            charges=db.execute("SELECT count(*) n FROM audit WHERE resource_id=%s AND action='interpretation.mechanical_review_preflight' AND details->>'chargedFailedPatch'='true'",(root,)).fetchone()['n']
            self.assertEqual(charges,4)
            self.assertEqual(engine.refresh_pending_handoffs(db,work['version_id'],unit_id=work['id']),{})

    def test_semantic_findings_on_a_mechanically_valid_candidate_still_reach_review(self):
        root,work,_,graph=self.fixture();self.assertEqual(self.execute(work,graph)['validation'],[])
        original=self.next_work(root)
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(root,)).fetchone()
            engine.save_findings(db,row,row['revision_id'],[k.finding('claim:grade3','value','unsupported_value','Synthetic source ambiguity needs independent review.',['t1'])],'semantic')
        _,review=self.admit(root);self.assertEqual(review['kind'],'review_interpretation')
        with connect() as db:self.assertFalse(db.execute("SELECT 1 FROM audit WHERE resource_id=%s AND action='interpretation.mechanical_review_preflight'",(root,)).fetchone())

    def test_partial_mechanical_progress_does_not_count_as_another_failed_correction(self):
        with patch('test_interpretation_v2.sample',side_effect=grades.table_sample):
            root,initial,_,graph=self.fixture()
        graph['claims'].append({**graph['claims'][0],'id':'other-grade'})
        graph['coverage'][0]['claimIds'].append('other-grade')
        self.assertTrue(self.execute(initial,graph)['validation'])
        _,work=self.admit(root)
        self.assertTrue(self.execute(str(work['id']),self.delta(work))['validation'])
        _,work=self.admit(root)
        with connect() as db:self.assertEqual(db.execute('SELECT stagnant_rounds FROM interpretation_units WHERE id=%s',(root,)).fetchone()['stagnant_rounds'],1)
        delta=self.delta(work);delta['upsertClaims']=[{**graph['claims'][0],'field':'source_attribute'}]
        self.assertTrue(self.execute(str(work['id']),delta)['validation'])
        _,work=self.admit(root)
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(root,)).fetchone()
            self.assertEqual((row['stagnant_rounds'],row['strategy']),(0,0))
            self.assertEqual(work['kind'],'repair_interpretation')
