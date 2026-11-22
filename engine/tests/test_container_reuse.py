"""A container a reading names from its context reuses the version's identity of that name (sidecar-e7, 2026-11-22: Cabo
da Roca root 7ae826d1 declared the area "Farol Sul", printed on pp. 2/26/30/… but in none of its evidence; no identity of it
was offered, so ten repairs could neither cite nor reuse it and every lap failed identity_not_in_evidence)."""
import copy
import inspect
import unittest

import test_interpretation_v2 as fixtures
from rockingest_engine import interpretation, knowledge as k

FAROL = 'f279a14f-0000-5000-8000-000000000001'


def farol(existing=None, kind='area', name='Farol Sul'):
    packet, graph = fixtures.sample()
    graph['entities'].append({**copy.deepcopy(graph['entities'][0]), 'id': 'farolsul', 'kind': kind, 'name': name, 'label': '',
                              'parentId': None, 'existingKey': existing, 'evidence': ['t1']})
    return packet, graph


def not_in_evidence(graph, packet):
    return [f for f in k.validate(graph, packet) if f['target'] == 'entity:farolsul' and f['code'] == 'identity_not_in_evidence']


def offered(name='Farol Sul', kind='area', key=FAROL):
    return {'key': key, 'kind': kind, 'name': name, 'label': '', 'parent_key': None, 'citation': {'pageId': 'p2', 'pageNumber': 2}}


class AContainerNamedFromItsContextReusesTheVersionsIdentity(unittest.TestCase):
    def test_without_a_supplied_identity_it_is_not_in_evidence_and_the_finding_says_reuse_or_remove(self):
        packet, graph = farol()
        found = not_in_evidence(graph, packet)
        self.assertEqual(len(found), 1)
        self.assertIn('reuses the supplied identity of that name', found[0]['reason'])
        self.assertIn('remove the container', found[0]['reason'])

    def test_reusing_the_supplied_farol_sul_is_that_identity(self):
        packet, graph = farol(existing=FAROL)
        packet['identities'] = [offered()]
        self.assertEqual(not_in_evidence(graph, packet), [])
        self.assertNotIn('unknown_existing_identity', {f['code'] for f in k.validate(graph, packet)})

    def test_a_similar_but_different_name_is_not_that_identity(self):
        packet, graph = farol(existing=FAROL)
        packet['identities'] = [offered(name='Farol Norte')]
        self.assertEqual(len(not_in_evidence(graph, packet)), 1)

    def test_only_containers_and_only_the_supplied_kind(self):
        packet, graph = farol(existing=FAROL, kind='boulder')
        packet['identities'] = [offered(kind='boulder')]
        self.assertEqual(len(not_in_evidence(graph, packet)), 1, 'a boulder must still be printed where it is cited')
        packet, graph = farol(existing=FAROL)
        packet['identities'] = [offered(kind='sector')]
        self.assertEqual(len(not_in_evidence(graph, packet)), 1, 'an identity of another kind is not this area')


class TheHandoffOffersTheVersionsSameNameContainers(unittest.TestCase):
    class Db:
        rows = [{'key': FAROL, 'kind': 'area', 'name': 'Farol Sul', 'label': '', 'parent_key': None, 'path': ['area:farol sul'],
                 'citation': {'pageId': 'p2', 'pageNumber': 2}},
                {'key': '287b55c8-0000-5000-8000-000000000002', 'kind': 'area', 'name': ' farol  SUL ', 'label': '', 'parent_key': None,
                 'path': ['area:farol sul'], 'citation': {'pageId': 'p26', 'pageNumber': 26}},
                {'key': 'c547c001-0000-5000-8000-000000000003', 'kind': 'area', 'name': 'Farol Norte', 'label': '', 'parent_key': None,
                 'path': ['area:farol norte'], 'citation': {'pageId': 'p3', 'pageNumber': 3}},
                {'key': 'aaaa0000-0000-5000-8000-000000000004', 'kind': 'sector', 'name': 'Farol Sul', 'label': '', 'parent_key': None,
                 'path': ['sector:farol sul'], 'citation': {'pageId': 'p4', 'pageNumber': 4}}]

        def execute(self, sql, params=()):
            rows = [r for r in self.rows if r['kind'] in params[1]]
            return type('R', (), {'fetchall': lambda s: rows})()

    def test_the_same_kind_and_name_only(self):
        graph = {'entities': [{'id': 'farolsul', 'kind': 'area', 'name': 'Farol Sul', 'existingKey': None},
                              {'id': 'b', 'kind': 'boulder', 'name': 'Farol Sul', 'existingKey': None},
                              {'id': 'x', 'kind': 'area', 'name': 'Bound', 'existingKey': 'already'}]}
        found = interpretation.named_containers(self.Db(), 'version', graph)
        self.assertEqual(found, {}, "twins (two live 'Farol Sul' areas) are not offered: the reading could bind either")
        unique = [r for r in self.Db.rows if r['key'] != '287b55c8-0000-5000-8000-000000000002']
        db = self.Db(); db.rows = unique
        self.assertEqual(sorted(interpretation.named_containers(db, 'version', graph)), [FAROL], 'a unique one is offered')
        self.assertEqual(interpretation.named_containers(self.Db(), 'version', {'entities': [graph['entities'][2]]}), {})

    def test_offered_before_the_graphs_needed_references_are_resolved(self):
        source = inspect.getsource(interpretation.handoff_context)
        self.assertLess(source.index('named_containers(db,row'), source.index('needed=('))
        self.assertIn('key not in own_only', source[source.index('named_containers(db,row'):][:120])


if __name__ == '__main__':
    unittest.main()
