"""Older readings of roped climbs get one guided review of their roped records only (2026-11-12)."""
import copy
import unittest

from rockingest_engine import roped_reading as roped
from rockingest_engine.db import connect
from test_interpretation_v2 import sample
from test_identity_comparisons import IdentityComparisonTests as Helpers


def roped_sample(parent_kind='sector', multipitch=True):
    packet, graph = sample()
    graph['entities'][0].update(kind=parent_kind, name='Espinhaço', label='')
    graph['entities'][1].update(kind='route', name='Alicate de Crimpar', label='3')
    if multipitch:
        graph['claims'].append({'id': 'style3', 'subjectId': '3', 'field': 'discipline', 'sourceField': '', 'value': 'multipitch',
                                'targetId': None, 'evidence': ['t1'], 'featureId': None, 'uncertain': False, 'note': '', 'alternatives': []})
        graph['coverage'][0]['claimIds'].append('style3')
    return packet, graph


class RopedReadingTargets(unittest.TestCase):
    def test_routes_outside_a_sector_or_cliff_multipitch_routes_and_pitches_need_the_guidance(self):
        self.assertTrue(roped._needs(roped_sample('area', multipitch=False)[1]))
        self.assertTrue(roped._needs(roped_sample('boulder', multipitch=False)[1]))
        self.assertTrue(roped._needs(roped_sample('sector', multipitch=True)[1]))
        self.assertFalse(roped._needs(roped_sample('sector', multipitch=False)[1]))
        _, graph = roped_sample('cliff', multipitch=False)
        self.assertFalse(roped._needs(graph))
        graph['entities'].append({'id': 'p1', 'kind': 'pitch', 'name': 'L1', 'label': 'L1', 'parentId': '3', 'existingKey': None, 'evidence': ['t1']})
        self.assertTrue(roped._needs(graph))
        # Boulder problems never do.
        self.assertFalse(roped._needs(sample()[1]))

    def test_only_roped_records_and_what_holds_them_are_reopened(self):
        _, graph = roped_sample('area')
        graph['entities'].append({'id': 'rock', 'kind': 'boulder', 'name': 'Rock', 'label': '', 'parentId': None, 'existingKey': None, 'evidence': ['t1']})
        graph['entities'].append({'id': '9', 'kind': 'problem', 'name': 'Problem', 'label': '9', 'parentId': 'rock', 'existingKey': None, 'evidence': ['t1']})
        graph['claims'].append({**copy.deepcopy(graph['claims'][0]), 'id': 'grade9', 'subjectId': '9'})
        self.assertEqual(roped.targets(graph), ['claim:grade3', 'claim:style3', 'entity:3', 'entity:c'])


class RopedReadingPersistence(unittest.TestCase):
    setUpClass = classmethod(lambda cls: Helpers.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: Helpers.tearDownClass.__func__(cls))
    setUp = Helpers.setUp
    tearDown = Helpers.tearDown
    fixture = Helpers.fixture
    execute = Helpers.execute
    next_work = Helpers.next_work
    accepted = Helpers.accepted
    finish_reviews = Helpers.finish_reviews

    def finished(self, graph_change):
        identifier, work, packet, graph = self.fixture(definition_policy=True)
        graph_change(graph)
        self.assertEqual(self.execute(work, graph)['validation'], [])
        self.finish_reviews(identifier)
        with connect() as db:
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()
            self.assertEqual(row['state'], 'complete')
            # A reading revised before the guidance existed.
            db.execute("UPDATE interpretation_revisions SET created_at='2026-11-01T00:00:00Z' WHERE interpretation_id=%s", (identifier,))
        return identifier, row

    def test_an_older_multipitch_reading_gets_one_guided_review_of_its_route(self):
        def multipitch(graph):
            # Routes stand on cliffs (the user's rule, 2026-11-20; validation refuses a route directly under a sector):
            # an older multipitch reading still needs the guided review for its route's style (roped_reading._needs).
            graph['entities'][0]['kind'] = 'cliff'
            graph['entities'][1]['kind'] = 'route'
            graph['claims'].append({'id': 'style3', 'subjectId': '3', 'field': 'discipline', 'sourceField': '', 'value': 'multipitch',
                                    'targetId': None, 'evidence': ['t1'], 'featureId': None, 'uncertain': False, 'note': '', 'alternatives': []})
            graph['coverage'][0]['claimIds'].append('style3')
        identifier, row = self.finished(multipitch)
        with connect() as db:
            checks = db.execute("SELECT target,status FROM interpretation_checks WHERE interpretation_id=%s AND target NOT LIKE 'claim:%%' AND target NOT LIKE 'entity:%%' ORDER BY target", (identifier,)).fetchall()
            self.assertEqual(roped.refresh(db, row['version_id']), 1)
            work = db.execute("SELECT * FROM units WHERE input->>'rootId'=%s AND receipt IS NULL", (identifier,)).fetchone()
            self.assertEqual(work['kind'], 'review_interpretation')
            self.assertEqual(sorted(work['input']['targets']), ['claim:grade3', 'claim:style3', 'entity:3', 'entity:c'])
            self.assertEqual(work['input']['cycle'], roped.POLICY)
            self.assertIn('sector > cliff > route > pitch', work['input']['instructions'])
            # Coverage and other checks keep their state; the reading's facts stay published meanwhile.
            self.assertEqual(checks, db.execute("SELECT target,status FROM interpretation_checks WHERE interpretation_id=%s AND target NOT LIKE 'claim:%%' AND target NOT LIKE 'entity:%%' ORDER BY target", (identifier,)).fetchall())
            self.assertTrue(db.execute("SELECT 1 FROM facts WHERE version_id=%s AND field='grade' AND ready AND NOT superseded", (row['version_id'],)).fetchone())
        # The unchanged reading is accepted again and the step never asks twice.
        self.finish_reviews(identifier)
        with connect() as db:
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()['state'], 'complete')
            self.assertEqual(roped.refresh(db, row['version_id']), 0)

    def test_a_boulder_reading_is_left_alone(self):
        identifier, row = self.finished(lambda graph: None)
        with connect() as db:
            self.assertEqual(roped.refresh(db, row['version_id']), 0)
            self.assertFalse(db.execute("SELECT 1 FROM units WHERE input->>'rootId'=%s AND receipt IS NULL", (identifier,)).fetchone())


if __name__ == '__main__':
    unittest.main()
