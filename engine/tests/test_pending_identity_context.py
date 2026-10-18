"""Peer repair may withhold publication without erasing current ID candidates."""
import copy
import json
import unittest
from unittest.mock import patch

from psycopg.types.json import Jsonb

import test_identity_comparisons as fixtures
from rockingest_engine import blobs,identity_views,interpretation as engine
from rockingest_engine.db import canonical,connect,uid


class PendingIdentityContextTests(unittest.TestCase):
    setUpClass=classmethod(lambda cls:fixtures.IdentityComparisonTests.setUpClass.__func__(cls))
    tearDownClass=classmethod(lambda cls:fixtures.IdentityComparisonTests.tearDownClass.__func__(cls))
    setUp=fixtures.IdentityComparisonTests.setUp
    tearDown=fixtures.IdentityComparisonTests.tearDown
    fixture=fixtures.IdentityComparisonTests.fixture
    execute=fixtures.IdentityComparisonTests.execute
    next_work=fixtures.IdentityComparisonTests.next_work
    accepted=fixtures.IdentityComparisonTests.accepted
    pair=fixtures.IdentityComparisonTests.pair

    def withheld(self,db):
        first,second,version,key,graph=self.pair()
        db.execute('UPDATE facts f SET superseded=true,ready=false FROM interpretation_publications p '
                   'WHERE p.fact_id=f.id AND p.interpretation_id=%s',(first,))
        row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(second,)).fetchone()
        packet=json.loads(blobs.read(row['evidence_blob']))
        return first,row,packet,engine.graph_for(db,row),key

    def retrieve(self,db,row,packet,graph,key,**kw):
        return identity_views.pending_definitions(db,row,packet,{},graph,
            [{'code':'identity','reason':'Original catalogue entry corresponds; compare registered key '+key,
              'resolution':'Inspect the source; no match is accepted by this hint.'}],**kw)

    def test_current_foreign_definition_is_a_hint_without_restoring_facts_or_checks(self):
        with connect() as db:
            first,row,packet,graph,key=self.withheld(db)
            facts=db.execute('SELECT * FROM facts WHERE version_id=%s ORDER BY id',(row['version_id'],)).fetchall()
            checks=db.execute('SELECT * FROM interpretation_checks ORDER BY interpretation_id,target,dependency_sha256').fetchall()
            work=db.execute('SELECT id,input,receipt FROM units WHERE version_id=%s ORDER BY id',(row['version_id'],)).fetchall()
            # The mutable index can contain a consumer's own locator. It is
            # never the authority for this current foreign-source suggestion.
            db.execute("UPDATE entities SET name='Stale consumer name',citation=jsonb_set(citation,'{locator,anchorId}','\"t2\"'::jsonb) WHERE key=%s",(key,))
            current,origins=self.retrieve(db,row,packet,graph,key)
            self.assertIn(key,current)
            self.assertEqual(current[key]['name'],'Alicate de Crimpar')
            self.assertIn(current[key]['citation']['anchorId'],['t1','i1'])
            self.assertEqual(origins[key]['interpretationId'],first)
            self.assertEqual(facts,db.execute('SELECT * FROM facts WHERE version_id=%s ORDER BY id',(row['version_id'],)).fetchall())
            self.assertEqual(checks,db.execute('SELECT * FROM interpretation_checks ORDER BY interpretation_id,target,dependency_sha256').fetchall())
            self.assertEqual(work,db.execute('SELECT id,input,receipt FROM units WHERE version_id=%s ORDER BY id',(row['version_id'],)).fetchall())

    def change_foreign_graph(self,db,first,change):
        owner=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(first,)).fetchone()
        graph=copy.deepcopy(engine.graph_for(db,owner));change(graph)
        db.execute('UPDATE interpretation_revisions SET graph_blob=%s WHERE id=%s',
                   (blobs.put(canonical(graph)),owner['revision_id']))

    def test_removed_or_renamed_projection_cannot_be_revived_from_historical_publication(self):
        with connect() as db:
            first,row,packet,graph,key=self.withheld(db)
            self.change_foreign_graph(db,first,lambda g:g['entities'][1].update(name='Different climb',label='8'))
            current,origins=self.retrieve(db,row,packet,graph,key)
            self.assertNotIn(key,current)
            self.assertNotIn(key,origins)

    def test_indexed_definition_without_any_publication_is_found_through_its_original_anchor(self):
        with connect() as db:
            first,row,packet,graph,key=self.withheld(db)
            db.execute('DELETE FROM interpretation_publications p USING facts f '
                       'WHERE p.fact_id=f.id AND p.interpretation_id=%s AND f.subject_key=%s',(first,key))
            current,origins=self.retrieve(db,row,packet,graph,key)
            self.assertIn(key,current)
            self.assertEqual(origins[key]['interpretationId'],first)
            self.assertIn(current[key]['citation']['anchorId'],['t1','i1'])

    def test_context_only_foreign_mention_is_not_a_current_definition(self):
        with connect() as db:
            first,row,packet,graph,key=self.withheld(db)
            # Keep the exact technical key but remove the defining source.
            self.change_foreign_graph(db,first,lambda g:g['entities'][1].update(existingKey=key,definitionEvidence=[],evidence=[]))
            current,origins=self.retrieve(db,row,packet,graph,key)
            self.assertNotIn(key,current)
            self.assertNotIn(key,origins)

    def test_own_projection_excluded_peer_or_other_version_cannot_supply_a_hint(self):
        with connect() as db:
            first,row,packet,graph,key=self.withheld(db)
            owner=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(first,)).fetchone()
            source=json.loads(blobs.read(owner['evidence_blob']));own_graph=engine.graph_for(db,owner)
            self.assertEqual(self.retrieve(db,owner,source,own_graph,key),({},{}))
            db.execute("UPDATE interpretation_units SET state='excluded' WHERE id=%s",(first,))
            self.assertEqual(self.retrieve(db,row,packet,graph,key),({},{}))
            db.execute("UPDATE interpretation_units SET state='complete' WHERE id=%s",(first,))
            self.assertEqual(self.retrieve(db,{**row,'version_id':uid()},packet,graph,key),({},{}))

    def test_budget_exhaustion_does_not_return_an_unbounded_context(self):
        with connect() as db:
            _,row,packet,graph,key=self.withheld(db)
            self.assertEqual(self.retrieve(db,row,packet,graph,key,maximum=1),({},{}))

    def test_full_general_context_keeps_existing_hints_and_reserves_bounded_candidate_space(self):
        with connect() as db:
            _,row,packet,graph,key=self.withheld(db)
            current={str(number):{'key':str(number),'kind':'route','name':'Existing source entry. '*60,
                'label':str(number),'parent_key':None,'citation':{'anchorId':'existing-'+str(number)}}
                for number in range(64)}
            before=copy.deepcopy(current)
            result,origins=identity_views.pending_definitions(db,row,packet,current,graph,
                [{'code':'identity','reason':'Original catalogue key '+key,'evidence':['i1']}])
            self.assertIn(key,origins)
            self.assertEqual({key:result[key] for key in before},before)
            self.assertEqual(current,before)
            self.assertLessEqual(sum(len(canonical(value)) for key,value in result.items() if key not in before),8192)

    def test_normal_handoff_exposes_unverified_status_and_original_without_editing_the_candidate(self):
        with connect() as db:
            first,row,packet,graph,key=self.withheld(db)
            active=[{'target':'entity:3','code':'identity','reason':'Catalogue key '+key,
                     'resolution':'Compare original views.','evidence':['i1']}]
            with patch.object(engine,'identities',return_value=[]),patch.object(engine,'findings',return_value=active):
                result=engine.handoff_context(db,row,packet)
            self.assertIn(key,{i['key'] for i in result['identities']})
            self.assertEqual(result['pendingIdentityContext']['authority'],'unverified_current_source_candidates')
            self.assertEqual(result['pendingIdentityContext']['sources'][key]['interpretationId'],first)
            self.assertTrue({'i1','i2'}<={a['id'] for a in result['anchors']})
            visible=engine.prompt_packet(result,False)
            self.assertEqual(visible['pendingIdentityContext'],result['pendingIdentityContext'])
            self.assertEqual(engine.graph_for(db,row),graph)
