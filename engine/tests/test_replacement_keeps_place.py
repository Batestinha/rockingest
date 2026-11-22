"""An identity-handoff replacement keeps the original unit's queue place and age (19c, 2026-11-22).

refresh_pending_handoffs replaced a pending unit with a fresh one: a new ordinal (bigserial) and eligible_at now(), so a
unit replaced while it waited went to the back, and its 24 h age for the aged-unit floor started again. On 2026-11-22
~1 replacement per root an hour; 280 units replaced once, 38 twice in 24 h.
"""
import datetime
import inspect
import os
import unittest
from unittest import mock
from urllib.parse import urlsplit
from uuid import uuid4

from rockingest_engine import interpretation, interpretation_schedule as schedule

NOW = datetime.datetime(2026, 11, 22, 8, tzinfo=datetime.timezone.utc)


class TheHandoffKeepsPlace(unittest.TestCase):
    def test_refresh_pending_handoffs_inherits_right_after_recording_the_replacement(self):
        source = inspect.getsource(interpretation.refresh_pending_handoffs)
        self.assertLess(source.index("replacements[str(unit['id'])]=str(replacement)"),
                        source.index("inherit_position(db,replacement,unit['id'])"))

    def test_a_unit_replaced_twice_is_still_picked_by_the_aged_floor_on_its_original_age(self):
        # After two replacements the unit carries the first one's eligible_at (inherit_position takes the earlier).
        original_since = NOW - datetime.timedelta(hours=30)
        candidate = {'id': 'replacement-2', 'kind': 'review_interpretation', 'version_id': 'v', 'ordinal': 5,
                     'eligible_at': original_since, 'input': {'rootId': 'r'}}
        younger = {'id': 'fresh', 'kind': 'review_interpretation', 'version_id': 'v', 'ordinal': 900,
                   'eligible_at': NOW - datetime.timedelta(minutes=5), 'input': {'rootId': 'r'}}
        ranked = {'now': NOW.timestamp(), 'held': {('v', 'r'): {'held_any': 1}}, 'durations': {}}
        with mock.patch('rockingest_engine.root_value.call_seconds', return_value=60):
            pick = schedule.aged_unit_floor([younger, candidate], ranked)
        self.assertEqual(pick['id'], 'replacement-2')


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class OnADatabase(unittest.TestCase):
    def setUp(self):
        import psycopg
        from psycopg.rows import dict_row
        url = urlsplit(os.environ['ENGINE_DATABASE_URL'])
        self.assertIn(url.hostname, ('localhost', '127.0.0.1', 'database-test'))
        self.assertEqual(url.path, '/rockingest_test')
        self.db = psycopg.connect(os.environ['ENGINE_DATABASE_URL'], row_factory=dict_row)
        self.addCleanup(self.db.close)
        self.db.execute('CREATE TEMP TABLE units(id uuid PRIMARY KEY, ordinal bigserial, eligible_at timestamptz NOT NULL DEFAULT now())')

    def unit(self, hours_ago):
        identifier = str(uuid4())
        self.db.execute("INSERT INTO units(id,eligible_at) VALUES(%s, now()-make_interval(hours=>%s))", (identifier, hours_ago))
        return identifier

    def row(self, identifier):
        return self.db.execute('SELECT ordinal, eligible_at FROM units WHERE id=%s', (identifier,)).fetchone()

    def test_two_replacements_keep_the_first_units_ordinal_and_age(self):
        first = self.unit(30)
        second = self.unit(0)
        interpretation.inherit_position(self.db, second, first)
        third = self.unit(0)
        interpretation.inherit_position(self.db, third, second)
        self.assertEqual(self.row(third)['ordinal'], self.row(first)['ordinal'])
        self.assertEqual(self.row(third)['eligible_at'], self.row(first)['eligible_at'])

    def test_a_replacement_never_becomes_younger_or_inherits_from_itself(self):
        older_replacement = self.unit(40)
        newer_original = self.unit(2)
        interpretation.inherit_position(self.db, older_replacement, newer_original)
        self.assertEqual(self.row(older_replacement)['eligible_at'],
                         self.db.execute("SELECT min(eligible_at) m FROM units").fetchone()['m'])
        before = self.row(older_replacement)
        interpretation.inherit_position(self.db, older_replacement, older_replacement)
        self.assertEqual(self.row(older_replacement), before)


if __name__ == '__main__':
    unittest.main()
