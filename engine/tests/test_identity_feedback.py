import copy
import json
import unittest
from unittest.mock import patch

from psycopg.types.json import Jsonb

from rockingest_engine import blobs, identity_feedback, semantics, workflows
from rockingest_engine.db import add_unit, canonical, connect, schedule_next, uid
import test_engine
from test_recovery import constructed_page


class IdentityFeedbackTests(unittest.TestCase):
    def fixture(self):
        raw = test_engine.interpretation()
        known = {'key':uid(),'kind':'problem','name':'Moedinhas','label':'',
            'path':['problem:moedinhas'],'citation':{'pageNumber':1,'sourceText':'Moedinhas 7A+'}}
        return raw, known

    def test_only_unambiguous_same_source_entries_can_be_challenged(self):
        raw, known = self.fixture()
        found = identity_feedback.matches(raw,[known])
        self.assertEqual([(f['ref'],f['key']) for f in found], [('climb',known['key'])])
        self.assertEqual(identity_feedback.matches(raw,[{**known,'citation':{'pageNumber':2,'sourceText':'Moedinhas 7A+'}}]), [])
        self.assertEqual(identity_feedback.matches(raw,[known,{**known,'key':uid()}]), [])

    def test_accepted_unknown_and_duplicate_identity_challenges_are_rejected(self):
        raw, known = self.fixture()
        data = {'identityAnchors':identity_feedback.matches(raw,[known])}
        request = {'key':known['key'],'reason':'A source status suffix was included in the name.'}
        for accepted, requests in ((True,[request]), (False,[{**request,'key':uid()}]),
                                   (False,[request,request]), (False,[{**request,'reason':' '}])):
            with self.subTest(requests=requests), self.assertRaisesRegex(ValueError,'invalid_identity_recheck'):
                identity_feedback.validate(data, {'accepted':accepted,'identityRechecks':requests})

    def test_native_review_gets_pinned_identity_context_and_returns_a_structured_challenge(self):
        raw, known = self.fixture()
        data = {'candidateBlob':'a'*64,'identityAnchors':identity_feedback.matches(raw,[known])}
        response = {'output':{'accepted':False,'issues':['The previous name contains a status suffix.'],
            'identityRechecks':[{'key':known['key'],'reason':'The source marks this suffix as project status.'}]}}
        with patch('rockingest_engine.blobs.read',return_value=canonical(raw)), patch(
                'rockingest_engine.provider.invoke',return_value=response) as invoke:
            result = semantics.review({'id':uid(),'attempt':0,'input':data},constructed_page(),{})
        self.assertEqual(result,response)
        self.assertIn(known['key'],invoke.call_args.args[1])
        self.assertIn('identityRechecks',invoke.call_args.args[2]['required'])


class IdentityFeedbackPersistenceTests(unittest.TestCase):
    setUpClass = classmethod(test_engine.PersistenceTests.setUpClass.__func__)
    tearDownClass = classmethod(test_engine.PersistenceTests.tearDownClass.__func__)
    source = test_engine.PersistenceTests.source
    ready_fact = test_engine.PersistenceTests.ready_fact

    def challenge(self, db, fact):
        original = db.execute('SELECT * FROM units WHERE id=%s',(fact['unit_id'],)).fetchone()
        data = identity_feedback.attach(db,fact['version_id'],{
            **original['input'],'visualBounds':dict(x=0,y=0,width=1,height=1)})
        identifier = add_unit(db,fact['version_id'],'verify',uid(),data)
        unit = db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone()
        assessment = {'accepted':False,'issues':['Reassess the original entry name.'],
            'identityRechecks':[{'key':str(fact['subject_key']),'reason':'Reassess the original entry name.'}]}
        return original, unit, assessment

    def test_native_challenge_queues_one_immutable_candidate_recheck_and_withholds_unreviewed_facts(self):
        source, fact = self.ready_fact()
        with connect() as db:
            original, unit, assessment = self.challenge(db,fact)
            before = copy.deepcopy(original)
            result = {'assessment':assessment,'responseBlob':'a'*64}
            version = db.execute('SELECT * FROM versions WHERE id=%s',(fact['version_id'],)).fetchone()
            workflows.commit_result(db,unit,source,version,result)
            self.assertEqual(len(result['identityAnchorRechecks']),1)
            self.assertEqual(identity_feedback.schedule(db,unit,assessment),[])
            child = db.execute('SELECT * FROM units WHERE id=%s',(result['identityAnchorRechecks'][0]['childUnit'],)).fetchone()
            self.assertEqual(child['input']['candidateBlob'],original['input']['candidateBlob'])
            self.assertEqual(child['input']['reviewObligations'][0]['issue'],assessment['identityRechecks'][0]['reason'])
            self.assertIsNone(child['receipt'])
            self.assertFalse(db.execute('SELECT ready FROM facts WHERE id=%s',(fact['id'],)).fetchone()['ready'])
            self.assertFalse(db.execute('SELECT superseded FROM facts WHERE id=%s',(fact['id'],)).fetchone()['superseded'])
            self.assertEqual(db.execute('SELECT * FROM units WHERE id=%s',(original['id'],)).fetchone(),before)
            schedule_next(db,fact['version_id'])
            self.assertIsNone(db.execute('SELECT complete_at FROM versions WHERE id=%s',(fact['version_id'],)).fetchone()['complete_at'])

    def test_human_payload_survives_and_fresh_acceptance_is_needed_for_other_facts(self):
        source, fact = self.ready_fact()
        with connect() as db:
            name = db.execute("SELECT * FROM facts WHERE unit_id=%s AND field='name'",(fact['unit_id'],)).fetchone()
            db.execute('''INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value)
                VALUES(%s,%s,%s,%s,'approved',%s,%s,%s)''',
                (uid(),uid(),name['id'],test_engine.ACTOR,name['fact_sha256'],name['evidence_sha256'],Jsonb(name['value'])))
            original, unit, assessment = self.challenge(db,fact)
            checks = identity_feedback.schedule(db,unit,assessment)
            child = db.execute('SELECT * FROM units WHERE id=%s',(checks[0]['childUnit'],)).fetchone()
            self.assertNotIn(str(name['id']),child['input']['targetIds'])
            self.assertEqual(db.execute('SELECT * FROM facts WHERE id=%s',(name['id'],)).fetchone(),name)
            self.assertIsNone(db.execute('SELECT id FROM facts WHERE unit_id=%s',(child['id'],)).fetchone())
        output = {'accepted':True,'issues':[],'reviewedIssues':[{
            'id':child['input']['reviewObligations'][0]['id'],'status':'resolved',
            'reason':'The source supports the original literal name.'}]}
        with patch('rockingest_engine.provider.invoke',return_value={'output':output,'provider':{'fixture':True}}):
            workflows.attempt_unit(str(child['id']),0)
        with connect() as db:
            self.assertTrue(db.execute('SELECT superseded FROM facts WHERE id=%s',(fact['id'],)).fetchone()['superseded'])
            self.assertIsNotNone(db.execute('SELECT id FROM facts WHERE unit_id=%s AND ready',(child['id'],)).fetchone())
            self.assertEqual(db.execute('SELECT * FROM facts WHERE id=%s',(name['id'],)).fetchone(),name)
            self.assertEqual(identity_feedback.schedule(db,unit,assessment),[])

    def test_identity_recheck_cannot_be_trapped_by_the_identity_it_is_rechecking(self):
        source, fact = self.ready_fact()
        with connect() as db:
            original, _, _ = self.challenge(db,fact)
            data = {**original['input'],'visualBounds':dict(x=0,y=0,width=1,height=1),
                'identityAnchorCheck':identity_feedback.RECIPE}
            self.assertNotIn('identityAnchors',identity_feedback.attach(db,fact['version_id'],data))
            identifier = add_unit(db,fact['version_id'],'verify',uid(),data)
        with patch('rockingest_engine.workflows.established_text_identities',side_effect=AssertionError('Old anchor is under review')), patch(
                'rockingest_engine.semantics.review',return_value={'output':{'accepted':False,'issues':['Missing original source context']},'provider':{'fixture':True}}):
            workflows.attempt_unit(identifier,0)
        with connect() as db:
            receipt = db.execute('SELECT receipt FROM units WHERE id=%s',(identifier,)).fetchone()['receipt']
            self.assertFalse(receipt['assessment']['accepted'])

    def test_conflicting_candidate_reaches_native_arbitration_instead_of_copying_old_identity(self):
        source, fact = self.ready_fact()
        with connect() as db:
            original, _, _ = self.challenge(db,fact)
            data = {**original['input'],'visualBounds':dict(x=0,y=0,width=1,height=1)}
            identifier = add_unit(db,fact['version_id'],'extract',uid(),data)
            unit = db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone()
            version = db.execute('SELECT * FROM versions WHERE id=%s',(fact['version_id'],)).fetchone()
        response = {'output':json.loads(blobs.read(data['candidateBlob'])),'provider':{'fixture':True}}
        with patch('rockingest_engine.semantics.request',return_value=response), patch(
                'rockingest_engine.semantics.identity_conflicts',return_value=['source_identity_conflict: fixture']):
            result = workflows.perform(unit,source,version)
        self.assertNotIn('issues',result)
        with connect() as db:
            workflows.commit_result(db,unit,source,version,result)
            reviewer = db.execute("SELECT * FROM units WHERE version_id=%s AND kind='verify' AND input_key=%s",
                (fact['version_id'],identifier)).fetchone()
        self.assertTrue(reviewer['input']['identityAnchors'])
        self.assertEqual(reviewer['input']['identityConflicts'],['source_identity_conflict: fixture'])
        assessment = {'accepted':False,'issues':['Recheck earlier interpretation.'],
            'identityRechecks':[{'key':str(fact['subject_key']),'reason':'The earlier source identity is wrong.'}]}
        with patch('rockingest_engine.semantics.identity_conflicts',return_value=['source_identity_conflict: fixture']), patch(
                'rockingest_engine.semantics.review',return_value={'output':assessment,'provider':{'fixture':True}}) as review:
            result = workflows.perform(reviewer,source,version)
        review.assert_called_once()
        self.assertEqual(result['assessment'],assessment)

    def test_prepared_human_payload_is_excluded_from_technical_recheck_targets(self):
        source, fact = self.ready_fact()
        with connect() as db:
            db.execute('''INSERT INTO decision_requests(id,source_id,actor_id,input_sha256,input)
                VALUES(%s,%s,%s,%s,%s)''',(uid(),source['id'],test_engine.ACTOR,'a'*64,
                    Jsonb({'body':{'runId':str(fact['version_id']),'decisions':[{'factSha256':fact['fact_sha256']}]}})))
            _, unit, assessment = self.challenge(db,fact)
            checks = identity_feedback.schedule(db,unit,assessment)
            child = db.execute('SELECT input FROM units WHERE id=%s',(checks[0]['childUnit'],)).fetchone()['input']
            self.assertNotIn(str(fact['id']),child['targetIds'])
            self.assertEqual(db.execute('SELECT * FROM facts WHERE id=%s',(fact['id'],)).fetchone(),fact)
