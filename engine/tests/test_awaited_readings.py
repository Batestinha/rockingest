"""The reading of a source's own topo that held climbs wait on always gets a turn (Cabo, 2026-11-19)."""
import os
import unittest
from urllib.parse import urlsplit
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from rockingest_engine import climb_work, interpretation_schedule as scheduler


def unit(id, kind='repair_interpretation', ordinal=1, lane='recovery', climb=None, blockers=1, **flags):
    data = {'id': id, 'version_id': 'cabo', 'kind': kind, 'ordinal': ordinal,
            'input': {'rootId': id, 'lane': lane, 'targets': ['entity:rock']}, **flags}
    if climb:
        data['climb_work'] = {climb: {'climbId': climb, 'blockers': blockers}}
    return data


class OneSlotForTheAwaitedReading(unittest.TestCase):
    def test_a_cheaper_climb_repair_no_longer_outranks_the_awaited_topo_reading(self):
        repair = unit('repair', climb='near-done', blockers=1)
        reading = unit('topo', kind='understand', ordinal=500, lane='advance', awaited_reading=True)
        self.assertIs(scheduler.choose([repair, reading], {}), repair, 'Reproduce: the climb preference always won')
        self.assertIs(scheduler.choose([repair, reading], {}, read_awaited=True), reading)

    def test_a_running_reading_holds_the_allowance_so_the_other_slot_stays_for_climbs(self):
        repair = unit('repair', climb='near-done')
        reading = unit('topo', kind='understand', lane='advance', awaited_reading=True)
        self.assertIs(scheduler.choose([repair, reading], {}, read_awaited=False), repair)

    def test_the_oldest_awaited_reading_goes_first(self):
        later = unit('later', kind='understand', ordinal=9, lane='advance', awaited_reading=True)
        first = unit('first', kind='review_interpretation', ordinal=3, awaited_reading=True)
        self.assertIs(scheduler.choose([later, first], {}, read_awaited=True), first)

    def test_a_finishing_review_keeps_its_allowance_before_the_reading(self):
        closing = unit('closing', kind='review_interpretation', climb='one', review_after_correction=True)
        reading = unit('topo', kind='understand', lane='advance', awaited_reading=True)
        self.assertIs(scheduler.choose([reading, closing], {}, finish_reviews=True, read_awaited=True), closing)
        self.assertIs(scheduler.choose([reading, closing], {}, finish_reviews=False, read_awaited=True), reading)

    def test_without_an_awaited_reading_nothing_changes(self):
        repair = unit('repair', climb='near-done')
        other = unit('other', climb='far', blockers=5, ordinal=0)
        self.assertIs(scheduler.choose([repair, other], {}, read_awaited=True),
                      scheduler.choose([repair, other], {}))


class AwaitedReadings(unittest.TestCase):
    def setUp(self):
        url = urlsplit(os.environ['ENGINE_DATABASE_URL'])
        self.assertIn(url.hostname, ('localhost', '127.0.0.1', 'database-test'))
        self.assertEqual(url.path, '/rockingest_test')
        self.db = psycopg.connect(os.environ['ENGINE_DATABASE_URL'], row_factory=dict_row)
        self.addCleanup(self.db.close)
        self.db.execute("SET statement_timeout='5s'")
        self.db.execute('''
            CREATE TEMP TABLE sources(id uuid,scope text,retired_at timestamptz);
            CREATE TEMP TABLE versions(id uuid,source_id uuid,current boolean);
            CREATE TEMP TABLE interpretation_units(id uuid,version_id uuid,source_key text,state text,ordinal bigint);
            CREATE TEMP TABLE climb_work(id uuid,version_id uuid,state text,blocker jsonb);
        ''')
        self.parent = self.version(None)
        self.topo = self.version('attachment')

    def version(self, scope, current=True, retired=False):
        source, version = str(uuid4()), str(uuid4())
        self.db.execute('INSERT INTO sources VALUES(%s,%s,CASE WHEN %s THEN now() END)', (source, scope, retired))
        self.db.execute('INSERT INTO versions VALUES(%s,%s,%s)', (version, source, current))
        return version

    def root(self, attachment, state='pending', ordinal=1, key='page:1'):
        identifier = str(uuid4())
        self.db.execute('INSERT INTO interpretation_units VALUES(%s,%s,%s,%s,%s)',
                        (identifier, self.parent, f'attachment:{attachment}:{key}', state, ordinal))
        return identifier

    def held(self, *codes, state='blocked'):
        self.db.execute('INSERT INTO climb_work VALUES(%s,%s,%s,%s)', (str(uuid4()), self.parent, state, Jsonb(list(codes))))

    def readings(self):
        return {root for _, root in climb_work.awaited_readings(self.db, [self.parent])}

    def test_only_a_source_with_a_climb_held_on_an_unread_own_document_has_awaited_readings(self):
        root = self.root(self.topo)
        self.held('pending_work:line', 'original_linked_document_unreadable:website_bot_challenge',
                  'original_linked_document_unbound:1', 'original_location_signal:2')
        self.assertEqual(self.readings(), set(), 'Unreadable, unbound and location holds wait on no reading')
        self.held('original_linked_document:3', state='imported')
        self.assertEqual(self.readings(), set(), 'A finished climb waits on nothing')
        self.held('original_linked_document:3', 'pending_work:line')
        self.assertEqual(self.readings(), {root})
        self.assertEqual(climb_work.awaited_readings(self.db, [str(uuid4())]), frozenset())

    def test_only_unfinished_roots_of_a_live_current_attachment_are_awaited(self):
        self.held('original_linked_document:2')
        unread = self.root(self.topo)
        self.root(self.topo, state='complete'); self.root(self.topo, state='excluded')
        self.root(self.version('attachment', current=False))
        self.root(self.version('attachment', retired=True))
        self.root(self.version(None))
        self.assertEqual(self.readings(), {unread})

    def test_awaited_roots_are_bounded(self):
        self.held('original_linked_document:2')
        for ordinal in range(5):
            self.root(self.topo, ordinal=ordinal, key=f'page:{ordinal}')
        previous = climb_work.MAX_AWAITED_READINGS
        climb_work.MAX_AWAITED_READINGS = 3
        self.addCleanup(setattr, climb_work, 'MAX_AWAITED_READINGS', previous)
        self.assertEqual(len(self.readings()), 3)


if __name__ == '__main__':
    unittest.main()
