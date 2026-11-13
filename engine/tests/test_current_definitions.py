import copy
import unittest
from unittest.mock import patch

from rockingest_engine import current_definitions as definitions, knowledge as k
from rockingest_engine.db import canonical, digest
from rockingest_engine.interpretation_publish import projected_identities
from test_interpretation_v2 import sample


class CurrentDefinitionTests(unittest.TestCase):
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
