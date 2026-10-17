"""Synthetic citation authority fixtures; persistence uses an isolated database."""
import copy
import json
import unittest
from unittest.mock import patch

from psycopg.types.json import Jsonb

import test_interpretation_v2 as fixtures
from rockingest_engine import blobs,interpretation as engine,interpretation_publish as publisher,knowledge as k
from rockingest_engine.db import canonical,connect


class SubjectCitationTests(unittest.TestCase):
    def test_subject_crop_requires_accepted_transitive_geometry(self):
        packet,graph=fixtures.sample()
        graph['features']=[{'id':identifier,'anchorId':'image','subjectIds':['3'],
            'kind':'route_line','relatedFeatures':related}
            for identifier,related in [('rejected',[]),('dependent',['rejected']),('accepted',[])]]
        # The closure excludes a direct rejection and a checked dependent.
        accepted=lambda target:target!='feature:rejected'
        verified=publisher.verification_closure(graph,packet,accepted)
        selected=publisher.subject_feature(graph,'image','3',lambda ref:'feature:'+ref in verified)
        self.assertEqual(selected['id'],'accepted')

    def test_no_verified_subject_region_retains_the_uncropped_original(self):
        graph={'features':[{'id':'unknown','anchorId':'image','subjectIds':['3']}]}
        self.assertIsNone(publisher.subject_feature(graph,'image','3',lambda _:False))
        self.assertIsNone(publisher.subject_feature(graph,'other-image','3',lambda _:True))
        self.assertIsNone(publisher.subject_feature(graph,'image','other-subject',lambda _:True))

    def test_identity_support_is_cited_without_expanding_extraction_scope(self):
        packet,graph=fixtures.sample();packet['targets']=['image']
        packet['anchors'].append({'id':'image','kind':'image'})
        item={**graph['entities'][1],'definitionEvidence':['image'],
              'evidence':['image','t1','t1','missing']}
        packet['definitionPolicy']=k.DEFINITION_POLICY
        self.assertEqual(publisher.subject_evidence(item,packet),['image','t1'])
        self.assertEqual(packet['targets'],['image'])


class SubjectCitationPersistenceTests(unittest.TestCase):
    helpers=fixtures.InterpretationPersistenceTests
    setUpClass=classmethod(lambda cls:fixtures.DatabaseFixture.setUpClass.__func__(cls))
    tearDownClass=classmethod(lambda cls:fixtures.DatabaseFixture.tearDownClass.__func__(cls))
    setUp=helpers.setUp
    tearDown=helpers.tearDown
    fixture=helpers.fixture
    execute=helpers.execute
    next_work=helpers.next_work
    accepted=helpers.accepted

    def source(self,reject=True):
        identifier,work,packet,graph=self.fixture(with_topo=True)
        packet.update(targets=['i1'],definitionPolicy=k.DEFINITION_POLICY)
        for item in graph['entities']:
            item.update(definitionEvidence=['i1'],evidence=['i1','t1'])
        graph['coverage']=[entry for entry in graph['coverage'] if entry['anchorId']=='i1']
        with connect() as db:
            blob=blobs.put(canonical(packet))
            db.execute('UPDATE interpretation_units SET evidence_blob=%s WHERE id=%s',(blob,identifier))
            unit=db.execute('SELECT input FROM units WHERE id=%s',(work,)).fetchone()
            db.execute('UPDATE units SET input=%s WHERE id=%s',(Jsonb({**unit['input'],'evidenceBlob':blob}),work))
        self.assertEqual(self.execute(work,graph)['validation'],[])
        review=self.next_work(identifier);response=self.accepted(review)
        if reject:
            next(check for check in response['checks'] if check['target']=='feature:b').update(
                status='rejected',reason='Synthetic linked geometry does not match its source.')
            response['findings']=[k.finding('feature:b','geometry','geometry',
                'Synthetic linked geometry requires correction.',['i1'],resolution='Inspect the synthetic original.')]
        self.execute(str(review['id']),response)
        return identifier,packet,graph

    def name_fact(self,db,identifier):
        return db.execute("""SELECT f.* FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id
            WHERE p.interpretation_id=%s AND p.target='entity:3' AND f.field='name'
            AND f.ready AND NOT f.superseded AND NOT f.removed""",(identifier,)).fetchone()

    def test_rejected_related_line_cannot_leak_into_ready_name_or_identity_index(self):
        identifier,packet,graph=self.source()
        with connect() as db:
            fact=self.name_fact(db,identifier);self.assertIsNotNone(fact)
            nested=fact['citation']['locator']['subject']['citation']
            self.assertNotIn('featureGeometry',nested['locator'])
            stored=db.execute('SELECT citation FROM entities WHERE key=%s',(fact['subject_key'],)).fetchone()['citation']
            self.assertNotIn('featureGeometry',stored['locator'])
            self.assertEqual(fact['value'],'Alicate de Crimpar')
            support=db.execute('SELECT citation FROM fact_evidence WHERE fact_id=%s',(fact['id'],)).fetchall()
            self.assertTrue(any(item['citation']['locator'].get('anchorId')=='t1' for item in support))
            # Read-only catalogue support is not a new standalone climb grade.
            self.assertFalse(db.execute("SELECT 1 FROM facts WHERE version_id=%s AND field='grade' AND ready",(fact['version_id'],)).fetchone())
            self.assertEqual(db.execute('SELECT count(*) n FROM decisions WHERE fact_id=%s',(fact['id'],)).fetchone()['n'],0)

    def test_accepted_source_geometry_remains_available_in_subject_citation(self):
        identifier,_,graph=self.source(reject=False)
        with connect() as db:
            fact=self.name_fact(db,identifier)
            self.assertEqual(fact['citation']['locator']['subject']['citation']['locator']['featureGeometry'],
                             graph['features'][0]['geometry'])

    def test_automatic_reprojection_repairs_legacy_citation_without_changing_native_authority(self):
        def legacy(graph,anchor,subject,verified):
            return next((feature for feature in graph['features']
                         if feature['anchorId']==anchor and subject in feature['subjectIds']),None)
        with patch.object(publisher,'subject_feature',legacy),patch.object(publisher,'READINESS_POLICY','current-native-dependencies-v2'):
            identifier,_,_=self.source()
        with connect() as db:
            before=self.name_fact(db,identifier);old=copy.deepcopy(before)
            self.assertIn('featureGeometry',before['citation']['locator']['subject']['citation']['locator'])
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            graph=engine.graph_for(db,row)
            checks=db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target,dependency_sha256',(identifier,)).fetchall()
            publisher.reconcile(db,row)
            after=self.name_fact(db,identifier)
            self.assertEqual(after['value'],before['value']);self.assertNotEqual(after['id'],before['id'])
            self.assertNotIn('featureGeometry',after['citation']['locator']['subject']['citation']['locator'])
            stored=db.execute('SELECT citation FROM entities WHERE key=%s',(after['subject_key'],)).fetchone()['citation']
            self.assertNotIn('featureGeometry',stored['locator'])
            retained=db.execute('SELECT * FROM facts WHERE id=%s',(before['id'],)).fetchone()
            self.assertFalse(retained['ready']);self.assertTrue(retained['superseded'])
            for key in ('value','citation','fact_sha256','evidence_sha256'):
                self.assertEqual(retained[key],old[key])
            self.assertEqual(checks,db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target,dependency_sha256',(identifier,)).fetchall())
            self.assertEqual(graph,engine.graph_for(db,row))
            count=db.execute('SELECT count(*) n FROM facts WHERE version_id=%s',(row['version_id'],)).fetchone()['n']
            publisher.reconcile(db,row)
            self.assertEqual(count,db.execute('SELECT count(*) n FROM facts WHERE version_id=%s',(row['version_id'],)).fetchone()['n'])


if __name__=='__main__':unittest.main()
