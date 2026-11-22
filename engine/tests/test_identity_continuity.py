"""A keyless, published entity keeps its subject across a path change (sidecar-e7, 2026-11-22: Penoita b1ccd3a3's re-parented
p9/p10/p11 would have projected to new keys instead of their published eec1bb5e / 2eff9258 / 39700960)."""
import inspect
import unittest

from rockingest_engine import interpretation

PUBLISHED = {'p9': {'key': 'eec1bb5e', 'name': 'Chicken Wings', 'label': '9', 'parentKey': 'boulder-1b1b'}}


def graph(name='Chicken Wings', label='9'):
    return {'entities': [{'id': 'p9', 'kind': 'problem', 'name': name, 'label': label, 'parentId': 'b1', 'existingKey': None},
                         {'id': 'b1', 'kind': 'boulder', 'name': '', 'label': '', 'parentId': 's1', 'existingKey': 'boulder-1b1b'}]}


def projections(key='de0bf3ac', parent='boulder-1b1b'):
    return {'p9': {'key': key, 'parentKey': parent, 'path': []}, 'b1': {'key': 'boulder-1b1b', 'parentKey': None, 'path': []}}


def key(result):
    return next(e for e in result[0]['entities'] if e['id'] == 'p9')['existingKey']


class AKeylessPublishedEntityKeepsItsSubject(unittest.TestCase):
    def test_a_re_parent_keeps_the_published_key(self):
        moved = projections(parent='another-boulder')
        self.assertEqual(key(interpretation.identity_continuity(graph(), moved, PUBLISHED, set())), 'eec1bb5e')

    def test_b_a_rename_keeps_the_published_key(self):
        renamed = interpretation.identity_continuity(graph(name='Chicken Wing'), projections(), PUBLISHED, set())
        self.assertEqual(key(renamed), 'eec1bb5e', 'label and parent are unchanged')

    def test_c_an_id_reused_for_another_place_does_not_inherit(self):
        other = interpretation.identity_continuity(graph(name='Frango à Sado', label='11'), projections(parent='another-boulder'),
                                                   PUBLISHED, set())
        self.assertIsNone(key(other))
        self.assertEqual(other[1], [])

    def test_d_an_identity_finding_lets_it_change(self):
        self.assertIsNone(key(interpretation.identity_continuity(graph(), projections(), PUBLISHED, {'p9'})))

    def test_an_unchanged_path_needs_nothing_and_a_taken_key_is_not_reused(self):
        same = interpretation.identity_continuity(graph(), projections(key='eec1bb5e'), PUBLISHED, set())
        self.assertIsNone(key(same), 'it already projects to its subject')
        taken = graph();taken['entities'][1]['existingKey'] = 'eec1bb5e'
        self.assertIsNone(key(interpretation.identity_continuity(taken, projections(), PUBLISHED, set())))

    def test_the_commit_keeps_published_identities_before_storing_a_revision(self):
        source = inspect.getsource(interpretation.commit)
        self.assertLess(source.index("keep_published_identities(db,row,result.pop('graph'),packet,data.get('findings',[]))"),
                        source.index("INSERT INTO interpretation_revisions(id,interpretation_id,parent_id,work_id,graph_blob,validation)"))
        helper = inspect.getsource(interpretation.continuity_plan)
        self.assertIn('continuity_blockers([*findings, *open_identity], published, projections)', helper)
        self.assertIn('identity_continuity(graph, projections, published, asked)', helper)
        self.assertIn('continuity_plan(db, row, graph, packet, findings)', inspect.getsource(interpretation.keep_published_identities))


BOUND = 'bfdf805f-df41-5728-9f2d-fae4bc725b90'
NOW = '2877fb45-2c9c-57f6-ba20-aec3f5e2c621'


class AFindingThatAgreesWithContinuityDoesNotBlockIt(unittest.TestCase):
    published = {'p1': {'key': BOUND}}
    projections = {'p1': {'key': NOW}}

    def blockers(self, **finding):
        return interpretation.continuity_blockers([{'target': 'entity:p1', 'property': 'record', 'code': 'identity', **finding}],
                                                  self.published, self.projections)

    def test_asking_for_exactly_the_published_key_does_not_block(self):
        # Penoita MAR26, 2026-11-22: the review's finding named the projected key and asked for the published one.
        self.assertEqual(self.blockers(reason=f'p1 still projects as {NOW}, although continuity with {BOUND} is established',
                                       resolution=f'Set existingKey of p1 to {BOUND}'), set())
        self.assertEqual(self.blockers(details={'reason': f'projects {NOW}; use {BOUND}'}), set(), 'stored findings keep their text in details')

    def test_naming_only_the_published_key_may_be_taking_it_away(self):
        # Cabo da Roca 846c184d, 2026-11-22: "1d95f9c8 identifies the physical Ursa; the candidate reuses it for the sector".
        self.assertEqual(self.blockers(reason=f'The key {BOUND} identifies the rock; do not reuse it for the sector'), {'p1'})

    def test_asking_for_another_key_or_for_none_still_blocks(self):
        other = 'aaaaaaaa-0000-5000-8000-000000000001'
        self.assertEqual(self.blockers(resolution=f'Set existingKey of p1 to {other}, not {BOUND}'), {'p1'})
        self.assertEqual(self.blockers(reason='p1 is a different climb from the published one'), {'p1'})

    def test_a_finding_about_another_entity_is_not_about_this_one(self):
        self.assertEqual(interpretation.continuity_blockers([{'target': 'entity:p2', 'code': 'identity', 'reason': 'x'}],
                                                            self.published, self.projections), {'p2'})


if __name__ == '__main__':
    unittest.main()
