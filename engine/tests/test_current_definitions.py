import copy
import unittest
from unittest.mock import patch

from rockingest_engine import current_definitions as definitions, knowledge as k
from rockingest_engine.db import canonical, digest
from rockingest_engine.interpretation_publish import projected_identities
from test_interpretation_v2 import sample


class CurrentDefinitionTests(unittest.TestCase):
    def test_current_fingerprints_match_retained_protocol_without_hashing_discarded_legacy_closures(self):
        # Recorded with the pre-optimization code at 1526377360. Both supported
        # packet policies and an unaccounted original retain their exact hashes.
        packet,graph=sample();packet['anchors'][0]['pageId']='00000000-0000-4000-8000-000000000001'
        packet['targets'].append('t2');packet['anchors'].append({**packet['anchors'][0],'id':'t2','text':'Synthetic unaccounted original'})
        golden={
            'direct-feature-support-v1':[
                '6d10cde2bb37fdc9d391a353be86e8597b39de0a5df1deeb8403ee5731a538d4',
                'e02774938c0570e2f9793621c7661df58a1485e3473745dc81dfc4e9d6b6d918',
                'b92de953293ebc0044a9e20ada6d014ad84c52940654a3c94d69ee460665e7f5'],
            'direct-feature-support-v2':[
                '010abc837560101d0e889c643d9c87aea9c23d36b3185c1a363009b7eee2cfe9',
                '8120e4f2047bb5d2c652c8dbeb9b69b76b8c36d82080ff527bffe26eda1255a7',
                '50745815b8dd4723b0bd0df92c688833d60887ca0bcc27718010c03e74b56561']}
        for policy,values in golden.items():
            expected=dict(zip(['entity:c','entity:3','claim:grade3'],values))
            expected.update({'coverage:t1':'e2eb1d21b74b2599be9533d1cca2d391e57958eb5c5d0693c674733e66e35be5',
                'coverage:t2':'54377fe1d89a7cda739127fa60c1800e9b6f757ffc4a57b7977a2d882c6532a5'})
            with self.subTest(policy=policy),patch.object(k,'source_dependencies',wraps=k.source_dependencies) as traversals:
                self.assertEqual(k.dependencies(graph,{**packet,'dependencyPolicy':policy}),expected)
                self.assertEqual(traversals.call_count,1)

    def setUp(self):
        definitions._targets.cache_clear()
        self.addCleanup(definitions._targets.cache_clear)
        self.packet,self.graph=sample()
        self.root={'id':'root','version_id':'version'}

    def row(self,graph=None,packet=None):
        graph=graph or self.graph;packet=packet or self.packet
        return dict(interpretation_id='root',version_id='version',target='entity:3',
                    key=projected_identities(self.root,graph,packet)['3']['key'],
                    dependency_sha256=k.dependencies(graph,packet)['entity:3'],
                    graph_blob=digest(self.graph),evidence_blob=digest(self.packet))

    def select(self,rows):
        content={digest(self.graph):canonical(self.graph),digest(self.packet):canonical(self.packet)}
        with patch.object(definitions.blobs,'read',side_effect=content.__getitem__) as read:
            result=definitions.publications(rows)
            self.assertEqual(definitions.publications(rows),result)
            self.assertEqual(read.call_count,2)
        return result

    def test_current_binding_excludes_retained_old_key_without_rewriting_it(self):
        old=copy.deepcopy(self.graph);old['entities'][1]['existingKey']='retained-key'
        rows=[self.row(old),self.row()];before=copy.deepcopy(rows)
        self.assertEqual(self.select(rows),[rows[1]])
        self.assertEqual(rows,before)

    def test_old_dependency_is_not_a_current_definition_even_if_key_is_unchanged(self):
        row=self.row();row['dependency_sha256']='old-definition'
        self.assertEqual(self.select([row]),[])

    def test_unrelated_revision_keeps_unchanged_entity_publication(self):
        old=copy.deepcopy(self.graph)
        self.graph['claims'][0]['note']='Unrelated native correction'
        self.assertNotEqual(digest(old),digest(self.graph))
        row=self.row(old)
        self.assertEqual(self.select([row]),[row])

    def test_context_reference_cannot_use_a_retained_defining_publication(self):
        self.packet['targets']=[]
        self.assertEqual(self.select([self.row()]),[])
