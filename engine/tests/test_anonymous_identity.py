"""An unnamed, unlabelled place takes the identity another reading already minted for it only where this reading would
mint a new one (sidecar-e7, 2026-11-22). The first design also kept stored path tails and adopted any same-page identity;
its parity changed 57 bound keys: 41 self-adoptions of a root's own older twin, and 16 unkeyed children whose keys are
derived from the parent's path. So a supplied key is used as it is, a root's own identities are never adopted, and a key
the version already holds is kept."""
import unittest
from unittest import mock

from rockingest_engine import interpretation, interpretation_publish as publish, knowledge as k, semantics, versions
from rockingest_engine.db import stable_id

VERSION = '9d1a6c0e-0000-5000-8000-000000000001'
ROOT_A, ROOT_B = 'a818a0bc-77e6-5b3c-a2ab-f0624d54fbfb', '86c4790e-a9b9-5000-8000-000000000002'
SECTOR = 'b0b0b0b0-0000-5000-8000-000000000003'


def entity(ref, *, kind='boulder', name='', label='', parent='s1', existing=None):
    return {'id': ref, 'kind': kind, 'name': name, 'label': label, 'parentId': parent, 'existingKey': existing, 'evidence': []}


def box(ref, subject, x, y, w=.05, h=.04, anchor='img25'):
    return {'id': ref, 'kind': 'annotation', 'anchorId': anchor, 'subjectIds': [subject], 'label': '', 'relatedFeatures': [],
            'geometry': {'type': 'box', 'points': [{'x': x, 'y': y}, {'x': x + w, 'y': y + h}]}}


def identity(key, tail, page=25, region=None, kind='boulder', parent=SECTOR, prefix=('sector:1.7',)):
    row = {'key': key, 'kind': kind, 'name': 'Unnamed boulder', 'label': '', 'parent_key': parent, 'path': [*prefix, tail],
           'citation': {'pageId': 'p', 'pageNumber': page, 'locator': {'anchorId': 'img25', **({'region': region} if region else {})}}}
    return interpretation.compact_identity(row)


def graph(entities, features):
    return {'entities': [entity('s1', kind='sector', name='Passeia com os bandongos', parent=None, existing=SECTOR), *entities],
            'features': features, 'claims': [], 'coverage': []}


def packet(identities, anonymous_keys=None):
    anchors = [{'id': 'img25', 'kind': 'image', 'pageNumber': 25}, {'id': 'img5', 'kind': 'image', 'pageNumber': 5},
               {'id': 'img9', 'kind': 'image', 'pageNumber': 9}]
    bundle = {'anchors': anchors, 'targets': [a['id'] for a in anchors], 'identities': identities}
    if anonymous_keys is not False:
        bundle['anonymousKeys'] = sorted(anonymous_keys if anonymous_keys is not None else [i['key'] for i in identities if i.get('anonymous')])
    return bundle


def drawn(item, graph_, bundle):
    """knowledge.anonymous_identity_features, reduced to its subject: the boxes drawn for an unnamed rock."""
    if item['name'] or item['label'] or item['kind'] not in ('boulder', 'cliff'):
        return []
    return [f for f in graph_['features'] if item['id'] in f['subjectIds']]


def project(root, graph_, bundle):
    with mock.patch.object(k, 'anonymous_identity_features', side_effect=drawn), \
            mock.patch.object(k, 'anonymous_identity_claims', return_value=[]):
        return publish.projected_identities({'id': root, 'version_id': VERSION}, graph_, bundle)


SECTOR_PATH = project(ROOT_A, graph([], []), packet([]))['s1']['path']
TAIL = 'boulder:anonymous:' + ROOT_A + ':b7'
KEY = stable_id(VERSION, 'entity', *SECTOR_PATH, TAIL)


def own(root, ref):
    return 'boulder:anonymous:' + root + ':' + ref


class AnotherReadingsIdentityIsTakenOnlyInsteadOfANewOne(unittest.TestCase):
    def test_the_packet_says_which_identities_are_anonymous(self):
        offered = identity(KEY, TAIL, region={'x': .1, 'y': .2, 'width': .05, 'height': .04})
        self.assertEqual((offered['anonymous'], offered['anonymousTail'], offered['citation']['region']['x']), (True, TAIL, .1))
        self.assertEqual(publish.tail_root(TAIL), ROOT_A)
        named = interpretation.compact_identity({**{k_: offered[k_] for k_ in ('key', 'kind', 'name', 'label', 'parent_key')},
                                                 'path': ['sector:1.7', 'boulder:o'], 'citation': {'pageId': 'p', 'pageNumber': 25}})
        self.assertNotIn('anonymous', named)

    def test_a_reading_that_would_mint_takes_the_one_other_readings_identity_on_its_page(self):
        result = project(ROOT_B, graph([entity('x9')], [box('f1', 'x9', .1, .2)]), packet([identity(KEY, TAIL, prefix=SECTOR_PATH)]))
        self.assertEqual((result['x9']['key'], result['x9']['path'][-1]), (KEY, TAIL))
        self.assertNotIn('adoption', result['x9'])

    def test_a_version_copy_keeps_the_anonymous_key_and_its_childrens(self):
        # versions.copy_entity keys the new version's entities from their stored paths; the new version's first root, with
        # its own id and refs, takes the copied boulder and its named child follows onto the copied child's key.
        new_version = '9d1a6c0e-0000-5000-8000-0000000000ff'
        child_token = semantics.identity('1') + ':' + semantics.identity('Aresta')
        rows = {KEY: {'key': KEY, 'version_id': VERSION, 'kind': 'boulder', 'name': 'Unnamed boulder', 'source_label': '',
                      'parent_key': None, 'identity_path': [*SECTOR_PATH, TAIL], 'citation': {'pageId': 'p', 'pageNumber': 25}},
                'child': {'key': 'child', 'version_id': VERSION, 'kind': 'problem', 'name': 'Aresta', 'source_label': '1',
                          'parent_key': None, 'identity_path': [*SECTOR_PATH, TAIL, 'problem:' + child_token], 'citation': {}}}

        class Db:
            def execute(self, sql, params=()):
                row = rows.get(params[0]) if sql.startswith('SELECT * FROM entities') else None
                return type('R', (), {'fetchone': lambda s: row})()
        copied, copied_child = versions.copy_entity(Db(), KEY, new_version), versions.copy_entity(Db(), 'child', new_version)
        self.assertEqual(copied, stable_id(new_version, 'entity', *SECTOR_PATH, TAIL))
        offered = identity(copied, TAIL, prefix=SECTOR_PATH)
        reading = graph([entity('z1'), entity('c1', kind='problem', name='Aresta', label='1', parent='z1')], [box('f9', 'z1', .1, .2)])
        new_root = 'c0c0c0c0-0000-5000-8000-000000000009'
        with mock.patch.object(k, 'anonymous_identity_features', side_effect=drawn), \
                mock.patch.object(k, 'anonymous_identity_claims', return_value=[]):
            result = publish.projected_identities({'id': new_root, 'version_id': new_version}, reading, packet([offered]))
        self.assertEqual((result['z1']['key'], result['c1']['key']), (copied, copied_child))


class WhatIsNeverAdopted(unittest.TestCase):
    def test_a_supplied_key_is_used_as_it_is_and_the_path_stays_this_readings(self):
        # Penoita f53ffbdf / Dinossauros 5a52d0b1: the path flip is cosmetic; rewriting it would re-key unkeyed children.
        result = project(ROOT_B, graph([entity('r2', existing=KEY)], [box('f1', 'r2', .1, .2)]), packet([identity(KEY, TAIL, prefix=SECTOR_PATH)]))
        self.assertEqual((result['r2']['key'], result['r2']['path'][-1]), (KEY, own(ROOT_B, 'r2')))

    def test_a_roots_own_older_twin_is_not_adopted(self):
        # 06d49270: an older projection of this root and ref (its tail names this root) sits beside the current one.
        twin = stable_id(VERSION, 'entity', 'sector:old', own(ROOT_B, 'north-a'))
        result = project(ROOT_B, graph([entity('north-a')], [box('f1', 'north-a', .1, .2)]),
                         packet([identity(twin, own(ROOT_B, 'north-a'), prefix=SECTOR_PATH)]))
        self.assertEqual(result['north-a']['key'], stable_id(VERSION, 'entity', *SECTOR_PATH, own(ROOT_B, 'north-a')))

    def test_a_key_the_version_already_holds_is_kept(self):
        current = stable_id(VERSION, 'entity', *SECTOR_PATH, own(ROOT_B, 'x9'))
        result = project(ROOT_B, graph([entity('x9')], [box('f1', 'x9', .1, .2)]),
                         packet([identity(KEY, TAIL, prefix=SECTOR_PATH)], anonymous_keys=[KEY, current]))
        self.assertEqual(result['x9']['key'], current)

    def test_an_unkeyed_child_under_an_anonymous_parent_keeps_its_key(self):
        # 87ebf67d: routes 3–6 under an unnamed cliff whose key the reviewer supplied.
        reading = graph([entity('c', kind='cliff', existing=KEY), entity('r3', kind='route', name='', label='3', parent='c')],
                        [box('f1', 'c', .1, .2)])
        before = project(ROOT_B, reading, packet([], anonymous_keys=False))
        after = project(ROOT_B, reading, packet([identity(KEY, TAIL, kind='cliff', prefix=SECTOR_PATH)]))
        self.assertEqual(after['r3']['key'], before['r3']['key'])

    def test_a_packet_without_the_versions_anonymous_keys_projects_as_before(self):
        result = project(ROOT_B, graph([entity('x9')], [box('f1', 'x9', .1, .2)]), packet([identity(KEY, TAIL, prefix=SECTOR_PATH)], anonymous_keys=False))
        self.assertEqual(result['x9']['key'], stable_id(VERSION, 'entity', *result['x9']['path']))
        self.assertEqual(result['x9']['path'][-1], own(ROOT_B, 'x9'))

    def test_another_page_or_parent_or_a_named_boulder(self):
        result = project(ROOT_B, graph([entity('o', name='Boulder O')], [box('fo', 'o', .1, .2)]), packet([identity(KEY, TAIL, prefix=SECTOR_PATH)]))
        self.assertEqual(result['o']['path'][-1], 'boulder:o')
        result = project(ROOT_B, graph([entity('x9')], [box('f1', 'x9', .1, .2, anchor='img9')]), packet([identity(KEY, TAIL, prefix=SECTOR_PATH)]))
        self.assertNotEqual(result['x9']['key'], KEY)
        result = project(ROOT_B, graph([entity('x9')], [box('f1', 'x9', .1, .2)]), packet([identity(KEY, TAIL, parent='other', prefix=SECTOR_PATH)]))
        self.assertNotEqual(result['x9']['key'], KEY)


class TwoOnOnePageAreToldApartByWhereTheyAreDrawn(unittest.TestCase):
    def setUp(self):
        self.left = stable_id(VERSION, 'entity', *SECTOR_PATH, own(ROOT_A, 'b1'))
        self.right = stable_id(VERSION, 'entity', *SECTOR_PATH, own(ROOT_A, 'b2'))
        self.offered = [identity(self.left, own(ROOT_A, 'b1'), region={'x': .10, 'y': .20, 'width': .05, 'height': .04}, prefix=SECTOR_PATH),
                        identity(self.right, own(ROOT_A, 'b2'), region={'x': .60, 'y': .20, 'width': .05, 'height': .04}, prefix=SECTOR_PATH)]

    def test_the_box_picks_the_one_it_overlaps(self):
        result = project(ROOT_B, graph([entity('q1'), entity('q2')], [box('fa', 'q1', .601, .201), box('fb', 'q2', .099, .199)]),
                         packet(self.offered))
        self.assertEqual((result['q1']['key'], result['q2']['key']), (self.right, self.left))

    def test_no_single_overlap_mints_and_reports_the_candidates(self):
        result = project(ROOT_B, graph([entity('q1')], [box('fa', 'q1', .35, .60)]), packet(self.offered))
        self.assertNotIn(result['q1']['key'], (self.left, self.right))
        self.assertEqual(result['q1']['adoption'], {'reason': 'ambiguous', 'candidates': sorted([self.left, self.right]), 'overlapping': 0})

    def test_a_key_another_entity_holds_is_not_offered_twice(self):
        result = project(ROOT_B, graph([entity('q1', existing=self.left), entity('q2')], [box('fa', 'q1', .10, .20), box('fb', 'q2', .35, .60)]),
                         packet(self.offered))
        self.assertEqual((result['q1']['key'], result['q2']['key']), (self.left, self.right))


if __name__ == '__main__':
    unittest.main()
