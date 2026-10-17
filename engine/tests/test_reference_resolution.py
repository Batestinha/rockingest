"""Native semantic agreement cannot hide an unresolved technical reference."""
import copy,unittest
from unittest.mock import patch

from rockingest_engine import identity_comparisons as comparisons,interpretation as engine,knowledge as k,native_validate
from rockingest_engine.db import connect
from test_interpretation_v2 import sample
from test_reference_identities import ReferenceIdentityTests as Helpers


class ReferenceResolutionTests(unittest.TestCase):
    def payload(self):
        packet,graph=sample();graph['entities'][1]['existingKey']='reference-key'
        packet['identityComparisons']={'questions':[{'target':'entity:3','candidates':[{
            'key':'definition-key','sourceRole':'definition','bindingPolicy':comparisons.REFERENCE_BINDING_POLICY,
            'sourceAnchors':['t1']}]}]}
        finding={'id':'question','target':'entity:3'}
        output={'checks':[{'target':'entity:3','status':'accepted','reason':'Both originals describe the same climb.'}],
            'findings':[],'dispositions':[{'id':'question','status':'resolved',
                'reason':'Keep this reference key and reconcile the other interpretation instead.'}]}
        return {'validationContract':native_validate.CONTRACT,'responseKind':'review_interpretation',
            'requiredChecks':['entity:3'],'source':packet,'candidate':graph,'findings':[finding]},output

    def test_resolved_requires_the_actual_reference_binding_in_native_validation(self):
        payload,output=self.payload()
        issues=native_validate.validate(payload,output,k.REVIEW_SCHEMA)
        self.assertEqual([(f['target'],f['code']) for f in issues],[('entity:3','identity')])
        self.assertIn('definition-key',issues[0]['resolution']+issues[0]['reason'])
        payload['candidate']['entities'][1]['existingKey']='definition-key'
        self.assertEqual(native_validate.validate(payload,output,k.REVIEW_SCHEMA),[])

    def test_native_distinct_or_unresolved_decisions_do_not_force_an_identity_merge(self):
        payload,output=self.payload()
        for status in ('not_applicable','unresolved'):
            output['dispositions'][0].update(status=status,reason='The supplied originals establish distinct subjects, or leave a real source ambiguity.')
            self.assertEqual(native_validate.validate(payload,output,k.REVIEW_SCHEMA),[])
            self.assertEqual(payload['candidate']['entities'][1]['existingKey'],'reference-key')

    def test_matching_projected_binding_does_not_require_a_redundant_existing_key(self):
        payload,output=self.payload();payload['candidate']['entities'][1]['existingKey']=None
        payload['subjectProjections']={'entities':{'3':{'key':'definition-key'}}}
        self.assertEqual(native_validate.validate(payload,output,k.REVIEW_SCHEMA),[])

    def test_removed_unsupported_record_can_resolve_without_forcing_a_merge(self):
        payload,output=self.payload()
        payload['candidate']['entities']=payload['candidate']['entities'][:1]
        payload['candidate']['claims']=[]
        self.assertEqual(native_validate.validate(payload,output,k.REVIEW_SCHEMA),[])


class ReferenceResolutionPersistenceTests(unittest.TestCase):
    setUpClass=classmethod(lambda cls:Helpers.setUpClass.__func__(cls))
    tearDownClass=classmethod(lambda cls:Helpers.tearDownClass.__func__(cls))
    setUp=Helpers.setUp
    tearDown=Helpers.tearDown
    fixture=Helpers.fixture
    execute=Helpers.execute
    next_work=Helpers.next_work
    accepted=Helpers.accepted
    pair=Helpers.pair
    reference=Helpers.reference
    finish_reviews=Helpers.finish_reviews

    def test_prior_source_proven_distinction_is_not_reopened_for_binding_contract_upgrade(self):
        first,second,version,canonical,graph=self.pair()
        with connect() as db:
            legacy=copy.deepcopy(comparisons.candidates(db,version))
            for targets in legacy.values():
                for candidates in targets.values():
                    for candidate in candidates:candidate.pop('bindingPolicy',None)
            with patch('rockingest_engine.identity_comparisons.candidates',return_value=legacy):
                self.assertEqual(comparisons.refresh(db,version),1)
        review=self.next_work(second)
        dispositions=[{'id':f['id'],'status':'not_applicable',
            'reason':'The synthetic originals establish separate physical subjects despite the repeated label.'}
            for f in review['input']['findings']]
        self.execute(str(review['id']),self.accepted(review,dispositions));self.finish_reviews(second)
        with connect() as db:
            self.assertEqual(comparisons.refresh(db,version),0)
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(second,)).fetchone()['state'],'complete')

    def test_controller_withholds_unchanged_resolved_reference_and_runs_native_correction(self):
        first,second,version,canonical,old_key,graph=self.reference()
        with connect() as db:
            original=db.execute('SELECT f.* FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id WHERE p.interpretation_id=%s ORDER BY f.id',(first,)).fetchall()
            geometry=db.execute('SELECT geometry FROM topo_features WHERE interpretation_id=%s AND ready AND NOT superseded',(second,)).fetchone()['geometry']
            self.assertEqual(comparisons.refresh(db,version),1)
        review=self.next_work(second)
        dispositions=[{'id':f['id'],'status':'resolved','reason':'The originals show the same climb, but keep this reference key and change the other graph.'} for f in review['input']['findings']]
        result=self.execute(str(review['id']),self.accepted(review,dispositions))
        self.assertEqual(len(result['referenceResolutionIssues']),1)
        with connect() as db:
            self.assertEqual(engine.graph_for(db,db.execute('SELECT * FROM interpretation_units WHERE id=%s',(second,)).fetchone())['entities'][1]['existingKey'],old_key)
            self.assertFalse(db.execute('SELECT 1 FROM topo_features WHERE interpretation_id=%s AND ready AND NOT superseded',(second,)).fetchone())
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(second,)).fetchone()['state'],'repairing')
        repair=self.next_work(second);self.assertEqual(repair['kind'],'repair_interpretation')
        delta={'baseRevision':repair['input']['revisionId'],
            **{'upsert'+name.title():[] for name in k.COLLECTIONS},
            **{'remove'+name.title():[] for name in k.COLLECTIONS}}
        delta['upsertEntities']=[{**graph['entities'][1],'existingKey':canonical}]
        self.assertEqual(self.execute(str(repair['id']),delta)['validation'],[])
        self.finish_reviews(second)
        with connect() as db:
            marker=db.execute('SELECT * FROM topo_features WHERE interpretation_id=%s AND ready AND NOT superseded',(second,)).fetchone()
            self.assertEqual(marker['geometry'],geometry)
            self.assertIn(canonical,marker['relationships']['subjectKeys'])
            self.assertNotIn(old_key,marker['relationships']['subjectKeys'])
            self.assertEqual(original,db.execute('SELECT f.* FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id WHERE p.interpretation_id=%s ORDER BY f.id',(first,)).fetchall())
            self.assertEqual(comparisons.refresh(db,version),0)
