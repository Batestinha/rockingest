"""Field-definition upgrades retain unaffected checks and native authorship."""
import copy,json,unittest
from unittest.mock import patch

from rockingest_engine import blobs,claim_meanings as meanings,interpretation as engine,knowledge as k
from rockingest_engine.db import audit,connect,uid
from test_interpretation_v2 import sample
from test_identity_comparisons import IdentityComparisonTests as Helpers


class ClaimMeaningTests(unittest.TestCase):
    def test_only_claims_with_a_changed_field_definition_need_new_checks(self):
        packet,graph=sample();graph['claims'][0]['field']='protection'
        before=k.dependencies(graph,packet);pinned=meanings.pin(packet)
        after=k.dependencies(graph,pinned)
        self.assertNotEqual(before['claim:grade3'],after['claim:grade3'])
        for target in before.keys()-{'claim:grade3'}:self.assertEqual(before[target],after[target],target)
        self.assertEqual(meanings.pin(pinned),pinned)
        self.assertNotIn('claimFieldMeanings',packet)
        visible=engine.prompt_packet(pinned,False)
        self.assertEqual(visible['claimFieldMeanings']['fields'],meanings.DEFINITIONS)

    def test_unaffected_fields_do_not_restart_with_category_clarification(self):
        for field in ('rock_type','grade','description','source_attribute'):
            packet,graph=sample();graph['claims'][0]['field']=field
            self.assertEqual(k.dependencies(graph,packet),k.dependencies(graph,meanings.pin(packet)),field)

    def test_legacy_protection_acceptance_survives_added_hazard_definition(self):
        packet,graph=sample();graph['claims'][0]['field']='protection'
        legacy={**packet,'claimFieldMeanings':{'policy':meanings.LEGACY_POLICY,
            'fields':{'protection':meanings.DEFINITIONS['protection']}}}
        self.assertEqual(k.dependencies(graph,legacy),k.dependencies(graph,meanings.pin(legacy)))

    def test_hazard_meaning_changes_only_the_hazard_obligation(self):
        packet,graph=sample();graph['claims'][0].update(field='hazard',value='MORPHO!')
        before=k.dependencies(graph,packet);after=k.dependencies(graph,meanings.pin(packet))
        self.assertNotEqual(before['claim:grade3'],after['claim:grade3'])
        for target in before.keys()-{'claim:grade3'}:self.assertEqual(before[target],after[target],target)


class ClaimMeaningPersistenceTests(unittest.TestCase):
    setUpClass=classmethod(lambda cls:Helpers.setUpClass.__func__(cls))
    tearDownClass=classmethod(lambda cls:Helpers.tearDownClass.__func__(cls))
    setUp=Helpers.setUp
    tearDown=Helpers.tearDown
    fixture=Helpers.fixture
    execute=Helpers.execute
    next_work=Helpers.next_work
    accepted=Helpers.accepted
    finish_reviews=Helpers.finish_reviews

    def legacy(self,field='protection'):
        with patch('rockingest_engine.claim_meanings.pin',side_effect=lambda packet:packet):
            identifier,work,packet,graph=self.fixture(with_topo=True,definition_policy=True)
            # The old native reviewer accepted a movement description under
            # protection. The source wording itself is unchanged and present.
            graph['claims'][0].update(field=field,value='Sit start from pinch and undercling and exit a bit to the left.')
            self.assertEqual(self.execute(work,graph)['validation'],[])
            review=self.next_work(identifier);self.execute(str(review['id']),self.accepted(review))
        return identifier,packet,graph

    def test_hazard_upgrade_reopens_only_native_category_check_after_legacy_audit(self):
        identifier,packet,graph=self.legacy(field='hazard')
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            original_graph=engine.graph_for(db,row)
            checks=db.execute('SELECT * FROM interpretation_checks ORDER BY interpretation_id,target,dependency_sha256').fetchall()
            audit(db,None,'interpretation.claim_meanings_reviewed',row['id'],{
                'policy':meanings.LEGACY_POLICY,'revisionId':str(row['revision_id']),'targets':[]})
            self.assertEqual(meanings.refresh(db,row['version_id']),1)
            self.assertEqual(engine.graph_for(db,row),original_graph)
            self.assertEqual(checks,db.execute('SELECT * FROM interpretation_checks ORDER BY interpretation_id,target,dependency_sha256').fetchall())
            work=db.execute("SELECT * FROM units WHERE input->>'rootId'=%s AND receipt IS NULL",(identifier,)).fetchone()
            self.assertEqual(work['kind'],'review_interpretation')
            self.assertEqual(work['input']['targets'],['claim:grade3'])
            self.assertFalse(db.execute("SELECT 1 FROM facts WHERE version_id=%s AND field='hazard' AND ready AND NOT superseded",(row['version_id'],)).fetchone())
            self.assertTrue(db.execute("SELECT 1 FROM facts WHERE version_id=%s AND field='topo_line' AND ready AND NOT superseded",(row['version_id'],)).fetchone())
            self.assertEqual(meanings.refresh(db,row['version_id']),0)

    def test_upgrade_queues_native_category_review_without_rewriting_graph_or_checks(self):
        identifier,packet,graph=self.legacy()
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            original_graph=engine.graph_for(db,row)
            checks=db.execute('SELECT * FROM interpretation_checks ORDER BY interpretation_id,target,dependency_sha256').fetchall()
            revisions=db.execute('SELECT * FROM interpretation_revisions ORDER BY id').fetchall()
            self.assertEqual(meanings.refresh(db,row['version_id']),1)
            self.assertEqual(engine.graph_for(db,row),original_graph)
            self.assertEqual(checks,db.execute('SELECT * FROM interpretation_checks ORDER BY interpretation_id,target,dependency_sha256').fetchall())
            self.assertEqual(revisions,db.execute('SELECT * FROM interpretation_revisions ORDER BY id').fetchall())
            work=db.execute("SELECT * FROM units WHERE input->>'rootId'=%s AND receipt IS NULL",(identifier,)).fetchone()
            self.assertEqual(work['kind'],'review_interpretation')
            self.assertEqual(work['input']['targets'],['claim:grade3'])
            self.assertFalse(db.execute("SELECT 1 FROM facts WHERE version_id=%s AND field='protection' AND ready AND NOT superseded",(row['version_id'],)).fetchone())
            self.assertTrue(db.execute("SELECT 1 FROM facts WHERE version_id=%s AND field='topo_line' AND ready AND NOT superseded",(row['version_id'],)).fetchone())
            self.assertEqual(meanings.refresh(db,row['version_id']),0)

    def test_native_correction_changes_category_and_independent_review_retains_source_value(self):
        identifier,packet,graph=self.legacy()
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            self.assertEqual(meanings.refresh(db,row['version_id']),1)
        review=self.next_work(identifier);assessment=self.accepted(review)
        assessment['checks'][0]['status']='rejected'
        assessment['findings']=[k.finding('claim:grade3','field','identity',
            'The original text describes movement, not climbing protection.',['t1','i1'],
            resolution='Retain the source wording as a description.')]
        self.execute(str(review['id']),assessment)
        repair=self.next_work(identifier)
        delta={'baseRevision':repair['input']['revisionId'],
            **{'upsert'+name.title():[] for name in k.COLLECTIONS},
            **{'remove'+name.title():[] for name in k.COLLECTIONS}}
        delta['upsertClaims']=[{**graph['claims'][0],'field':'description'}]
        self.assertEqual(self.execute(str(repair['id']),delta)['validation'],[])
        review=self.next_work(identifier)
        dispositions=[{'id':f['id'],'status':'resolved','reason':'The category now matches the source meaning.'} for f in review['input']['findings']]
        self.execute(str(review['id']),self.accepted(review,dispositions));self.finish_reviews(identifier)
        with connect() as db:
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()['state'],'complete')
            self.assertEqual(meanings.refresh(db,row['version_id']),0)
            fact=db.execute("SELECT value FROM facts WHERE version_id=%s AND field='description' AND ready AND NOT superseded",(row['version_id'],)).fetchone()
            self.assertEqual(fact['value'],graph['claims'][0]['value'])
