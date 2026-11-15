import copy
import unittest
from unittest.mock import patch
import test_interpretation_v2 as fixtures
from rockingest_engine import interpretation as engine, knowledge as k, review_preflight, spatial
from rockingest_engine.climb_context_work import targets, POLICY
from rockingest_engine.db import connect


def broken(packet,graph):
    packet['definitionPolicy']=k.DEFINITION_POLICY
    for entity in graph['entities']:entity['definitionEvidence']=entity['evidence'][:]
    graph['entities'][0].update(name='',label='',definitionEvidence=[])
    graph['claims'].append({**graph['claims'][0],'id':'where','subjectId':'c',
        'field':'location_description','value':'Beside the western stream',
        'spatial':{**dict.fromkeys(spatial.RAW_PROPERTIES),'basis':'relative_description',
                   'role':'subject_position','relativeLocation':'Beside the western stream'}})
    graph['coverage'][0]['claimIds'].append('where')
    return {'policy':POLICY,'climbId':'fixture-climb','rootId':'root','targets':['entity:3'],'evidence':['t1']}


class ClimbValidationTests(unittest.TestCase):
    def test_climb_review_gets_preflight_but_explicit_native_plans_keep_their_order(self):
        context={'policy':POLICY,'targets':['entity:3']}
        data={'climbContext':context,'scope':['entity:3']}
        self.assertTrue(review_preflight.eligible({'kind':'review_interpretation','input':data}))
        for extra in ({'repairPlan':[]},{'repairPlan':[{'targets':['entity:3']}]},
                      {'imageInspectionStage':{'step':1}},{'feedbackId':'human'}):
            self.assertFalse(review_preflight.eligible({'kind':'review_interpretation','input':{**data,**extra}}))

    def test_broken_whereabouts_dependency_stays_visible_without_becoming_valid(self):
        packet,graph=fixtures.sample();context=broken(packet,graph)
        graph['claims'].append({**graph['claims'][0],'id':'optional','field':'description'})
        scope=targets(graph,packet,context)
        self.assertIn('claim:where',scope)
        self.assertIn('coverage:t1',scope)
        self.assertNotIn('claim:optional',scope)
        self.assertEqual(k.anonymous_identity_claims(graph['entities'][0],graph,packet),[])
        self.assertIn('location_on_wrong_field',{f['code'] for f in k.validate(graph,packet)})


class ClimbValidationPersistence(unittest.TestCase):
    setUpClass=classmethod(lambda cls:fixtures.InterpretationPersistenceTests.setUpClass.__func__(cls))
    tearDownClass=classmethod(lambda cls:fixtures.InterpretationPersistenceTests.tearDownClass.__func__(cls))
    setUp=fixtures.InterpretationPersistenceTests.setUp
    tearDown=fixtures.InterpretationPersistenceTests.tearDown

    def test_scoped_preflight_retains_other_findings_and_immutable_history(self):
        root,initial,packet,graph=fixtures.InterpretationPersistenceTests.fixture(self)
        context=broken(packet,graph);context['rootId']=root
        graph['entities'].append({**graph['entities'][1],'id':'other','name':'Other','parentId':None})
        graph['claims'].append({**graph['claims'][0],'id':'other-lat','subjectId':'other','field':'latitude','value':'38'})
        with connect() as db, patch.object(engine,'handoff_context',side_effect=lambda db,row,packet,**kw:packet):
            unit=db.execute('SELECT * FROM units WHERE id=%s',(initial,)).fetchone()
            version=db.execute('SELECT * FROM versions WHERE id=%s',(unit['version_id'],)).fetchone()
            engine.commit(db,unit,version,{'graph':graph,'validation':k.validate(graph,packet)})
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(root,)).fetchone()
            review_id=engine.work(db,row,'review_interpretation',packet,climbContext=context,
                                   targets=['entity:3','entity:c'],instructions='Inspect the selected originals.')
            old=db.execute('SELECT * FROM units WHERE id=%s',(review_id,)).fetchone()
            revisions=db.execute('SELECT * FROM interpretation_revisions WHERE interpretation_id=%s',(root,)).fetchall()
            checks=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s',(root,)).fetchall()
            changed=engine.refresh_pending_handoffs(db,version['id'],unit_id=review_id)
            fresh=db.execute('SELECT * FROM units WHERE id=%s',(changed.get(str(review_id),review_id),)).fetchone()
            self.assertEqual(fresh['kind'],'repair_interpretation')
            self.assertEqual(fresh['input']['climbContext']['climbId'],context['climbId'])
            self.assertIn('claim:where',fresh['input']['scope'])
            self.assertNotIn('claim:other-lat',fresh['input']['scope'])
            self.assertIn('location_on_wrong_field',{f['code'] for f in fresh['input']['findings']})
            self.assertTrue(any(f['target']=='claim:other-lat' for f in engine.findings(db,root)))
            self.assertEqual(db.execute('SELECT input FROM units WHERE id=%s',(review_id,)).fetchone()['input'],old['input'])
            self.assertEqual(db.execute('SELECT * FROM interpretation_revisions WHERE interpretation_id=%s',(root,)).fetchall(),revisions)
            self.assertEqual(db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s',(root,)).fetchall(),checks)
            self.assertEqual(db.execute('SELECT budget_from FROM interpretation_units WHERE id=%s',(root,)).fetchone()['budget_from'],row['budget_from'])
            db.rollback()
