"""An unnamed, unlabelled place keeps one identity across readings and versions (sidecar-e7, 2026-11-22: Penoita's
"Unnamed boulder" f53ffbdf took the path of whichever of two roots published last; 1,267 anonymous records carry a root id
in their path, and a version copy keyed each from it)."""
import unittest
from unittest import mock

from rockingest_engine import interpretation, interpretation_publish as publish, knowledge as k, versions
from rockingest_engine.db import stable_id

VERSION = '9d1a6c0e-0000-5000-8000-000000000001'
ROOT_A, ROOT_B = 'a818a0bc-77e6-5b3c-a2ab-f0624d54fbfb', '86c4790e-a9b9-5000-8000-000000000002'
SECTOR = 'b0b0b0b0-0000-5000-8000-000000000003'


def entity(ref, *, kind='boulder', name='', label='', parent='s1', existing=None):
    return {'id': ref, 'kind': kind, 'name': name, 'label': label, 'parentId': parent, 'existingKey': existing, 'evidence': []}


def box(ref, subject, x, y, w=.05, h=.04, anchor='img25'):
    return {'id': ref, 'kind': 'annotation', 'anchorId': anchor, 'subjectIds': [subject], 'label': '', 'relatedFeatures': [],
            'geometry': {'type': 'box', 'points': [{'x': x, 'y': y}, {'x': x + w, 'y': y + h}]}}


def identity(key, tail, page=25, region=None, kind='boulder', parent=SECTOR):
    row = {'key': key, 'kind': kind, 'name': 'Unnamed boulder', 'label': '', 'parent_key': parent, 'path': ['sector:1.7', tail],
           'citation': {'pageId': 'p', 'pageNumber': page, 'locator': {'anchorId': 'img25', **({'region': region} if region else {})}}}
    return interpretation.compact_identity(row)


def graph(entities, features):
    return {'entities': [entity('s1', kind='sector', name='Passeia com os bandongos', parent=None, existing=SECTOR), *entities],
            'features': features, 'claims': [], 'coverage': []}


def packet(identities, pages=None):
    anchors = [{'id': 'img25', 'kind': 'image', 'pageNumber': 25}, {'id': 'img5', 'kind': 'image', 'pageNumber': 5},
               {'id': 'img9', 'kind': 'image', 'pageNumber': 9}]
    return {'anchors': anchors, 'targets': [a['id'] for a in anchors], 'identities': identities}


def drawn(item, graph_, bundle):
    """knowledge.anonymous_identity_features, reduced to its subject: the boxes drawn for an unnamed rock."""
    if item['name'] or item['label'] or item['kind'] not in ('boulder', 'cliff'):
        return []
    return [f for f in graph_['features'] if item['id'] in f['subjectIds']]


def project(root, graph_, bundle):
    with mock.patch.object(k, 'anonymous_identity_features', side_effect=drawn), \
            mock.patch.object(k, 'anonymous_identity_claims', return_value=[]):
        return publish.projected_identities({'id': root, 'version_id': VERSION}, graph_, bundle)


TAIL = 'boulder:anonymous:' + ROOT_A + ':b7'
KEY = stable_id(VERSION, 'entity', 'sector:1.7', TAIL)


class AnAnonymousIdentityIsAdopted(unittest.TestCase):
    def test_the_packet_says_which_identities_are_anonymous(self):
        offered = identity(KEY, TAIL, region={'x': .1, 'y': .2, 'width': .05, 'height': .04})
        self.assertEqual((offered['anonymous'], offered['anonymousTail'], offered['citation']['region']['x']), (True, TAIL, .1))
        named = interpretation.compact_identity({**{k_: offered[k_] for k_ in ('key', 'kind', 'name', 'label', 'parent_key')},
                                                 'path': ['sector:1.7', 'boulder:o'], 'citation': {'pageId': 'p', 'pageNumber': 25}})
        self.assertNotIn('anonymous', named)

    def test_penoita_two_roots_one_key_and_an_unchanged_path(self):
        # Root B reads the boulder root A first drew, and its reviewer supplied the key: before, B rewrote the path with its id.
        result = project(ROOT_B, graph([entity('r2', existing=KEY)], [box('f1', 'r2', .1, .2)]), packet([identity(KEY, TAIL)]))
        self.assertEqual((result['r2']['key'], result['r2']['path'][-1]), (KEY, TAIL))

    def test_a_reading_without_a_supplied_key_adopts_the_one_anonymous_identity_on_its_page(self):
        result = project(ROOT_B, graph([entity('x9')], [box('f1', 'x9', .1, .2)]), packet([identity(KEY, TAIL)]))
        self.assertEqual((result['x9']['key'], result['x9']['path'][-1]), (KEY, TAIL))
        self.assertNotIn('adoption', result['x9'])

    def test_a_version_copy_keeps_every_anonymous_key(self):
        # versions.copy_entity keys the new version's entity from the stored path; the new version's first root, with
        # its own id and refs, adopts that key instead of minting one.
        new_version = '9d1a6c0e-0000-5000-8000-0000000000ff'
        old = {'key': KEY, 'version_id': VERSION, 'kind': 'boulder', 'name': 'Unnamed boulder', 'source_label': '',
               'parent_key': None, 'identity_path': ['sector:1.7', TAIL], 'citation': {'pageId': 'p', 'pageNumber': 25}}

        class Db:
            inserted = []

            def execute(self, sql, params=()):
                if sql.startswith('SELECT * FROM entities'):
                    return type('R', (), {'fetchone': lambda s: old if params[0] == KEY else None})()
                self.inserted.append((sql.split()[2], params))
                return type('R', (), {'fetchone': lambda s: None})()
        copied = versions.copy_entity(Db(), KEY, new_version)
        self.assertEqual(copied, stable_id(new_version, 'entity', 'sector:1.7', TAIL))
        offered = identity(copied, TAIL)
        result = project('c0c0c0c0-0000-5000-8000-000000000009', graph([entity('z1')], [box('f9', 'z1', .1, .2)]), packet([offered]))
        self.assertEqual(result['z1']['key'], copied)

    def test_one_boulder_cited_on_different_pages_keeps_its_supplied_key_and_tail(self):
        # Dinossauros 5a52d0b1: one root cites the p. 9 photo, the other the p. 5 map marker.
        result = project(ROOT_B, graph([entity('o-small', existing=KEY)], [box('f5', 'o-small', .08, .42, anchor='img5')]),
                         packet([identity(KEY, TAIL, page=9)]))
        self.assertEqual((result['o-small']['key'], result['o-small']['path'][-1]), (KEY, TAIL))


class TwoOnOnePageAreToldApartByWhereTheyAreDrawn(unittest.TestCase):
    LEFT = stable_id(VERSION, 'entity', 'sector:1.7', 'boulder:anonymous:' + ROOT_A + ':b1')
    RIGHT = stable_id(VERSION, 'entity', 'sector:1.7', 'boulder:anonymous:' + ROOT_A + ':b2')

    def offered(self):
        return [identity(self.LEFT, 'boulder:anonymous:' + ROOT_A + ':b1', region={'x': .10, 'y': .20, 'width': .05, 'height': .04}),
                identity(self.RIGHT, 'boulder:anonymous:' + ROOT_A + ':b2', region={'x': .60, 'y': .20, 'width': .05, 'height': .04})]

    def test_the_box_picks_the_one_it_overlaps(self):
        result = project(ROOT_B, graph([entity('q1'), entity('q2')], [box('fa', 'q1', .601, .201), box('fb', 'q2', .099, .199)]),
                         packet(self.offered()))
        self.assertEqual((result['q1']['key'], result['q2']['key']), (self.RIGHT, self.LEFT))

    def test_no_single_overlap_mints_and_reports_the_candidates(self):
        result = project(ROOT_B, graph([entity('q1')], [box('fa', 'q1', .35, .60)]), packet(self.offered()))
        self.assertNotIn(result['q1']['key'], (self.LEFT, self.RIGHT))
        self.assertEqual(result['q1']['adoption'], {'reason': 'ambiguous', 'candidates': sorted([self.LEFT, self.RIGHT]), 'overlapping': 0})
        self.assertIn(ROOT_B, result['q1']['path'][-1], 'a first identity is minted from this reading')

    def test_a_key_another_entity_holds_is_not_offered_twice(self):
        result = project(ROOT_B, graph([entity('q1', existing=self.LEFT), entity('q2')], [box('fa', 'q1', .10, .20), box('fb', 'q2', .35, .60)]),
                         packet(self.offered()))
        self.assertEqual((result['q1']['key'], result['q2']['key']), (self.LEFT, self.RIGHT))


class OthersAreUnaffected(unittest.TestCase):
    def test_a_named_boulder_and_another_page_or_parent(self):
        result = project(ROOT_B, graph([entity('o', name='Boulder O')], [box('fo', 'o', .1, .2)]), packet([identity(KEY, TAIL)]))
        self.assertEqual(result['o']['path'][-1], 'boulder:o')
        result = project(ROOT_B, graph([entity('x9')], [box('f1', 'x9', .1, .2, anchor='img9')]), packet([identity(KEY, TAIL, page=25)]))
        self.assertNotEqual(result['x9']['key'], KEY, 'drawn on another page: not this identity')
        result = project(ROOT_B, graph([entity('x9')], [box('f1', 'x9', .1, .2)]), packet([identity(KEY, TAIL, parent='other')]))
        self.assertNotEqual(result['x9']['key'], KEY, 'under another parent: not this identity')

    def test_no_packet_identities_projects_as_before(self):
        result = project(ROOT_B, graph([entity('x9')], [box('f1', 'x9', .1, .2)]), packet([]))
        self.assertEqual(result['x9']['path'][-1], 'boulder:anonymous:' + ROOT_B + ':x9')
        self.assertEqual(result['x9']['key'], stable_id(VERSION, 'entity', *result['x9']['path']), 'the key from its path, as before')


if __name__ == '__main__':
    unittest.main()
