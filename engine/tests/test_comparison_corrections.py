"""Comparison entry uses native patches and retains independent review authority."""
import copy,json,unittest
from unittest.mock import patch

from rockingest_engine import blobs,comparison_corrections as entry,identity_comparisons as comparisons,interpretation as engine
from rockingest_engine.db import connect,uid
import test_named_identity_comparisons as fixtures


class ComparisonEntryTests(unittest.TestCase):
    def example(self):
        packet={'identityComparisons':{'questions':[{'target':'entity:place','candidates':[{'comparisonKind':'named_place','key':'known'}]}]}}
        graph={'entities':[{'id':'place'}]}
        issues=[{'id':'issue','target':'entity:place','code':'identity','origin':'source_identity_comparison'}]
        unit={'kind':'review_interpretation','input':{'cycle':comparisons.POLICY,'targets':['entity:place','coverage:photo']}}
        return unit,packet,graph,issues

    def test_only_a_new_named_place_comparison_can_change_its_entry_stage(self):
        unit,packet,graph,issues=self.example();self.assertTrue(entry.eligible(unit,packet,graph,issues))
        for field,value in [('cycle','correction-result-work'),('scope',['entity:place']),('repairPlan',[{'targets':['entity:place']}]),('targets',['claim:grade'])]:
            changed=copy.deepcopy(unit);changed['input'][field]=value
            with self.subTest(field=field):self.assertFalse(entry.eligible(changed,packet,graph,issues))
        self.assertFalse(entry.eligible(unit,packet,{'entities':[]},issues))

    def test_native_findings_and_printed_number_comparisons_keep_the_review_route(self):
        unit,packet,graph,issues=self.example()
        self.assertFalse(entry.eligible(unit,packet,graph,[{**issues[0],'origin':'semantic'}]))
        packet['identityComparisons']['questions'][0]['candidates'][0].pop('comparisonKind')
        self.assertFalse(entry.eligible(unit,packet,graph,issues))


class ComparisonEntryPersistenceTests(unittest.TestCase):
    setUpClass=classmethod(lambda cls:fixtures.NamedPlaceComparisonTests.setUpClass.__func__(cls))
    tearDownClass=classmethod(lambda cls:fixtures.NamedPlaceComparisonTests.tearDownClass.__func__(cls))
    setUp=fixtures.NamedPlaceComparisonTests.setUp
    tearDown=fixtures.NamedPlaceComparisonTests.tearDown
    fixture=fixtures.NamedPlaceComparisonTests.fixture
    execute=fixtures.NamedPlaceComparisonTests.execute
    next_work=fixtures.NamedPlaceComparisonTests.next_work
    accepted=fixtures.NamedPlaceComparisonTests.accepted
    finish_reviews=fixtures.NamedPlaceComparisonTests.finish_reviews
    pair=fixtures.NamedPlaceComparisonTests.pair

    def legacy_start(self,db,version):
        with patch.object(entry,'start',return_value=None):self.assertEqual(comparisons.refresh(db,version),1)

    def test_unattempted_legacy_comparison_changes_role_even_if_its_packet_is_unchanged(self):
        _,second,version,_,_=self.pair()
        with connect() as db:self.legacy_start(db,version)
        original=self.next_work(second);self.assertEqual(original['kind'],'review_interpretation')
        with connect() as db:
            activated=db.execute('SELECT activated_at FROM interpretation_units WHERE id=%s',(second,)).fetchone()
            revisions=db.execute('SELECT * FROM interpretation_revisions ORDER BY id').fetchall()
            checks=db.execute('SELECT * FROM interpretation_checks ORDER BY interpretation_id,target,dependency_sha256').fetchall()
            replacement=engine.refresh_pending_handoffs(db,version,unit_id=original['id'])[str(original['id'])]
            fresh=db.execute('SELECT * FROM units WHERE id=%s',(replacement,)).fetchone()
            self.assertEqual(fresh['kind'],'repair_interpretation')
            self.assertEqual(fresh['input']['comparisonCorrectionPolicy'],entry.POLICY)
            self.assertEqual(fresh['input']['handoffFrom'],str(original['id']))
            self.assertEqual(db.execute('SELECT input FROM units WHERE id=%s',(original['id'],)).fetchone()['input'],original['input'])
            self.assertFalse(db.execute('SELECT receipt FROM units WHERE id=%s',(original['id'],)).fetchone()['receipt']['acceptedCoverage'])
            self.assertEqual(activated,db.execute('SELECT activated_at FROM interpretation_units WHERE id=%s',(second,)).fetchone())
            self.assertEqual(revisions,db.execute('SELECT * FROM interpretation_revisions ORDER BY id').fetchall())
            self.assertEqual(checks,db.execute('SELECT * FROM interpretation_checks ORDER BY interpretation_id,target,dependency_sha256').fetchall())
            self.assertEqual(engine.refresh_pending_handoffs(db,version,unit_id=fresh['id']),{})

    def test_any_retained_paid_attempt_keeps_its_exact_review_request(self):
        _,second,version,_,_=self.pair()
        with connect() as db:self.legacy_start(db,version)
        original=self.next_work(second)
        with connect() as db:
            db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,
                settings_revision,reasoning_settings,prompt_sha256,state)
                VALUES(%s,%s,1,'topo_verification',%s,'fixture','fixture',1,'{}','fixture','failed')''',(uid(),original['id'],uid()))
            self.assertEqual(engine.refresh_pending_handoffs(db,version,unit_id=original['id']),{})
            self.assertEqual(db.execute('SELECT * FROM units WHERE id=%s',(original['id'],)).fetchone(),original)

    def test_a_native_key_patch_is_still_withheld_until_independent_review(self):
        _,second,version,key,graph=self.pair()
        with connect() as db:self.assertEqual(comparisons.refresh(db,version),1)
        correction=self.next_work(second);self.assertEqual(correction['kind'],'repair_interpretation')
        delta={'baseRevision':correction['input']['revisionId'],**{'upsert'+k.title():[] for k in engine.k.COLLECTIONS},**{'remove'+k.title():[] for k in engine.k.COLLECTIONS}}
        delta['upsertEntities']=[{**graph['entities'][0],'existingKey':key}]
        self.assertEqual(self.execute(str(correction['id']),delta)['validation'],[])
        review=self.next_work(second);self.assertEqual(review['kind'],'review_interpretation')
        self.assertNotEqual(review['input'].get('cycle'),comparisons.POLICY)
        with connect() as db:
            self.assertFalse(db.execute('SELECT 1 FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id WHERE p.interpretation_id=%s AND f.ready AND NOT f.superseded',(second,)).fetchone())
            refreshed=engine.refresh_pending_handoffs(db,version,unit_id=review['id'])
            actual=db.execute('SELECT * FROM units WHERE id=%s',(refreshed.get(str(review['id']),review['id']),)).fetchone()
            self.assertEqual(actual['kind'],'review_interpretation')
        dispositions=[{'id':f['id'],'status':'resolved','reason':'The independent review verifies the supplied originals and the actual corrected key.'} for f in actual['input']['findings']]
        self.execute(str(actual['id']),self.accepted(actual,dispositions));self.finish_reviews(second)
        with connect() as db:self.assertTrue(db.execute('SELECT 1 FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id WHERE p.interpretation_id=%s AND f.ready AND NOT f.superseded',(second,)).fetchone())
