"""A repair keeps a re-emitted entity's existing identity unless it was asked about that identity (sidecar-e7, 2026-11-22:
Penoita b1ccd3a3's containment repair 01f7c6df, asked only about b1/b2's parents, re-emitted p9/p10/p11 with
existingKey null and so dropped their bound keys eec1bb5e / 2eff9258 / 39700960)."""
import copy
import inspect
import unittest

import test_interpretation_v2 as fixtures
from rockingest_engine import knowledge as k

BOUND = 'eec1bb5e-0eee-5a29-a445-03dada03c27f'


def graph_and_patch():
    _packet, graph = fixtures.sample()
    graph = copy.deepcopy(graph)
    climb = next(e for e in graph['entities'] if e['kind'] == 'problem')
    climb['existingKey'] = BOUND
    patch = {'baseRevision': 'r1', **{'upsert' + key.title(): [] for key in k.COLLECTIONS},
             **{'remove' + key.title(): [] for key in k.COLLECTIONS}}
    patch['upsertEntities'] = [{**copy.deepcopy(climb), 'existingKey': None}]
    return graph, patch, climb['id']


def key_after(graph, patch, ref, findings=()):
    return next(e for e in k.apply_patch(graph, patch, 'r1', findings)['entities'] if e['id'] == ref)['existingKey']


class ARepairKeepsTheIdentitiesItWasNotAskedAbout(unittest.TestCase):
    def test_a_containment_repair_re_emitting_a_bound_climb_keeps_its_key(self):
        graph, patch, ref = graph_and_patch()
        containment = [{'target': 'entity:b1', 'property': 'parentId', 'code': 'containment', 'reason': 'parent missing'}]
        self.assertEqual(key_after(graph, patch, ref, containment), BOUND)
        self.assertEqual(key_after(graph, patch, ref), BOUND, 'without findings, nothing may clear a key')

    def test_a_finding_about_that_identity_may_clear_it(self):
        graph, patch, ref = graph_and_patch()
        for finding in ({'target': 'entity:' + ref, 'property': 'existingKey', 'code': 'unknown_existing_identity'},
                        {'target': 'entity:' + ref, 'property': 'record', 'code': 'identity_not_in_evidence'}):
            self.assertIsNone(key_after(graph, patch, ref, [finding]))

    def test_another_entitys_identity_finding_does_not_clear_this_one(self):
        graph, patch, ref = graph_and_patch()
        other = [{'target': 'entity:someone-else', 'property': 'existingKey', 'code': 'duplicate_existing_identity'}]
        self.assertEqual(key_after(graph, patch, ref, other), BOUND)

    def test_a_new_entity_and_the_patch_itself_are_unchanged(self):
        graph, patch, ref = graph_and_patch()
        added = {**copy.deepcopy(patch['upsertEntities'][0]), 'id': 'brand-new', 'existingKey': None}
        patch['upsertEntities'].append(added)
        before = copy.deepcopy(patch)
        result = k.apply_patch(graph, patch, 'r1')
        self.assertIsNone(next(e for e in result['entities'] if e['id'] == 'brand-new')['existingKey'])
        self.assertEqual(patch, before, 'the stored patch stays what the model returned')

    def test_every_patch_path_passes_the_repairs_findings(self):
        from rockingest_engine import interpretation, native_overlay, native_validate
        self.assertIn("k.apply_patch(graph,output,data['revisionId'],data.get('findings',[]))", inspect.getsource(interpretation))
        self.assertIn("payload['baseRevision'], payload.get('findings', []))", inspect.getsource(native_validate))
        self.assertIn("payload['baseRevision'], payload.get('findings', []))", inspect.getsource(native_overlay))


if __name__ == '__main__':
    unittest.main()
