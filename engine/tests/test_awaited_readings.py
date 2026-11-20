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

    def test_the_two_allowances_take_turns(self):
        # Cabo, 2026-11-20: with one interpretation slot, a finishing review was always available, so Espinhaço's awaited
        # reading (eligible from 04:34) never had a turn. Whichever allowance had its turn less recently goes first.
        closing = unit('closing', kind='review_interpretation', climb='one', review_after_correction=True)
        reading = unit('topo', kind='understand', lane='advance', awaited_reading=True)
        self.assertIs(scheduler.choose([reading, closing], {}, finish_reviews=True, read_awaited=True, awaited_first=True), reading)
        self.assertIs(scheduler.choose([closing], {}, finish_reviews=True, read_awaited=True, awaited_first=True), closing,
                      'nothing awaited: the finishing review as before')
        self.assertIs(scheduler.choose([reading, closing], {}, finish_reviews=True, read_awaited=False, awaited_first=True), closing,
                      'a running reading still holds its allowance')
        self.assertTrue(scheduler.awaited_goes_first({}), 'never had a turn')
        self.assertTrue(scheduler.awaited_goes_first({'awaited': 10.0, 'closing': 20.0}))
        self.assertFalse(scheduler.awaited_goes_first({'awaited': 30.0, 'closing': 20.0}))
        self.assertFalse(scheduler.awaited_goes_first({'awaited': 30.0}), 'no finishing review waits on it')

    def test_each_turn_is_read_by_its_own_indexed_action(self):
        seen = []

        class Db:
            def execute(self, sql, params=None):
                seen.append((sql, params))

                class R:
                    def fetchone(self):
                        return {'at': 5.0} if params[1].endswith('.closing') else None
                return R()
        self.assertEqual(scheduler.allowance_turns(Db()), {'closing': 5.0})
        self.assertTrue(all('resource_id=%s AND action=%s' in sql for sql, _ in seen))
        self.assertEqual(sorted(params[1] for _, params in seen),
                         [scheduler.ALLOWANCE_TURN + '.awaited', scheduler.ALLOWANCE_TURN + '.closing'])

    def test_a_unit_waiting_for_its_account_is_one_turn_not_one_per_readmission(self):
        written, seen = [], []

        class Db:
            def execute(self, sql, params=None):
                seen.append((sql, params))
                recorded = any(p[2:] == params[2:] for p in written) if params and len(params) == 4 else False

                class R:
                    def fetchone(self):
                        return {'?column?': 1} if recorded else None
                return R()
        from unittest.mock import patch
        unit = {'id': 'u1', 'version_id': 'v', 'kind': 'understand', 'attempt': 3}
        with patch('rockingest_engine.db.audit', side_effect=lambda db, actor, action, resource, details:
                   written.append((resource, action, details['unitId'], str(details['attempt'])))):
            self.assertTrue(scheduler.record_turn(Db(), 'awaited', unit))
            self.assertFalse(scheduler.record_turn(Db(), 'awaited', unit), 'readmitted at the same attempt')
            self.assertTrue(scheduler.record_turn(Db(), 'awaited', {**unit, 'attempt': 4}), 'a new attempt is a new turn')
        self.assertEqual(len(written), 2)
        self.assertIn("created_at>now()-interval", seen[0][0], 'bounded to recent turns on the indexed resource')

    def test_the_fewest_roots_per_climb_woken_go_first(self):
        # Cabo da Roca, 2026-11-20: Espinhaço's 66 roots wake 14 climbs (4.7 each), Praia da Ursa's 13 wake 2 (6.5 each).
        espinhaco = unit('espinhaco', kind='understand', ordinal=2231, lane='advance', awaited_reading=True,
                         awaited_rank=climb_work.reading_rank(66, 14, 2231))
        ursa = unit('ursa', kind='understand', ordinal=2288, lane='advance', awaited_reading=True,
                    awaited_rank=climb_work.reading_rank(13, 2, 2288))
        self.assertIs(scheduler.choose([ursa, espinhaco], {}, read_awaited=True), espinhaco)
        fewer = {**espinhaco, 'awaited_rank': climb_work.reading_rank(66, 5, 2231)}
        self.assertIs(scheduler.choose([fewer, ursa], {}, read_awaited=True), ursa, 'Not when they wake only 5 (13.2 each)')

    def test_more_waiting_climbs_break_a_tie_and_unscored_roots_come_last(self):
        few = unit('few', kind='understand', ordinal=1, awaited_reading=True, awaited_rank=climb_work.reading_rank(8, 1, 1))
        many = unit('many', kind='understand', ordinal=9, awaited_reading=True, awaited_rank=climb_work.reading_rank(8, 30, 9))
        bare = unit('bare', kind='understand', ordinal=0, awaited_reading=True, awaited_rank=climb_work.reading_rank(None, None, 0))
        self.assertIs(scheduler.choose([few, bare, many], {}, read_awaited=True), many)
        self.assertIs(scheduler.choose([bare, few], {}, read_awaited=True), few)

    def test_the_ranking_is_reused_briefly_per_version_set(self):
        from unittest.mock import patch
        clock = iter([0, 10, 31, 31])
        scheduler._awaited.update(key=None, at=None, value=None)
        with patch.object(climb_work, 'awaited_readings', side_effect=lambda db, versions: {('v', str(len(versions))): ()}) as read:
            scheduler.awaited_ranks(None, ['a'], clock=lambda: next(clock))
            scheduler.awaited_ranks(None, ['a'], clock=lambda: next(clock))
            self.assertEqual(read.call_count, 1, 'Within AWAITED_SECONDS the ranking is reused')
            scheduler.awaited_ranks(None, ['a'], clock=lambda: next(clock))
            scheduler.awaited_ranks(None, ['a', 'b'], clock=lambda: next(clock))
            self.assertEqual(read.call_count, 3, 'After it, or for other versions, it is read again')

    def test_without_an_awaited_reading_nothing_changes(self):
        repair = unit('repair', climb='near-done')
        other = unit('other', climb='far', blockers=5, ordinal=0)
        self.assertIs(scheduler.choose([repair, other], {}, read_awaited=True),
                      scheduler.choose([repair, other], {}))


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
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
            CREATE TEMP TABLE climb_work(id uuid,version_id uuid,state text,blocker jsonb,subject_id uuid);
            CREATE TEMP TABLE pages(id uuid,version_id uuid,url text);
            CREATE TEMP TABLE pdf_referrers(version_id uuid,page_url text,pdf_id uuid);
            CREATE TEMP TABLE discovered_pdfs(id uuid,decision text,child_id uuid);
            CREATE TEMP TABLE source_entity_bindings(entity_key text,source_subject_id uuid);
            CREATE TEMP TABLE facts(id uuid,version_id uuid,subject_key text,page_id uuid,field text,value jsonb,
              superseded boolean DEFAULT false,removed boolean DEFAULT false);
        ''')
        self.parent = self.version(None)
        self.topo = self.version('attachment')

    def version(self, scope, current=True, retired=False):
        source, version = str(uuid4()), str(uuid4())
        self.db.execute('INSERT INTO sources VALUES(%s,%s,CASE WHEN %s THEN now() END)', (source, scope, retired))
        self.db.execute('INSERT INTO versions VALUES(%s,%s,%s)', (version, source, current))
        self.sources = {**getattr(self, 'sources', {}), version: source}
        return version

    def root(self, attachment, state='pending', ordinal=1, key='page:1'):
        identifier = str(uuid4())
        self.db.execute('INSERT INTO interpretation_units VALUES(%s,%s,%s,%s,%s)',
                        (identifier, self.parent, f'attachment:{attachment}:{key}', state, ordinal))
        return identifier

    def held(self, *codes, state='blocked', reads=()):
        subject = str(uuid4())
        self.db.execute('INSERT INTO climb_work(id,version_id,state,blocker,subject_id) VALUES(%s,%s,%s,%s,%s)',
                        (str(uuid4()), self.parent, state, Jsonb(list(codes)), subject))
        self.db.execute('INSERT INTO source_entity_bindings VALUES(%s,%s)', ('key-' + subject, subject))
        for page in reads:
            # Where the climb is listed: its name was read on that page. A grade elsewhere does not link it.
            self.db.execute("INSERT INTO facts(id,version_id,subject_key,page_id,field) VALUES(%s,%s,%s,%s,'name')",
                            (str(uuid4()), self.parent, 'key-' + subject, page))

    def page(self, *documents):
        page, url = str(uuid4()), 'https://guide.example/' + str(uuid4())
        self.db.execute('INSERT INTO pages VALUES(%s,%s,%s)', (page, self.parent, url))
        for document in documents:
            pdf = str(uuid4())
            self.db.execute("INSERT INTO discovered_pdfs VALUES(%s,'adopt',%s)", (pdf, self.sources[document]))
            self.db.execute('INSERT INTO pdf_referrers VALUES(%s,%s,%s)', (self.parent, url, pdf))
        return page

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
        self.assertEqual(climb_work.awaited_readings(self.db, [str(uuid4())]), {})

    def test_only_unfinished_roots_of_a_live_current_attachment_are_awaited(self):
        self.held('original_linked_document:2')
        unread = self.root(self.topo)
        self.root(self.topo, state='complete'); self.root(self.topo, state='excluded')
        self.root(self.version('attachment', current=False))
        self.root(self.version('attachment', retired=True))
        self.root(self.version(None))
        self.assertEqual(self.readings(), {unread})

    def test_the_document_that_wakes_climbs_soonest_ranks_first(self):
        small, large, unlinked = self.topo, self.version('attachment'), self.version('attachment')
        tail = self.root(small, ordinal=50, key='page:9')
        for ordinal in range(3):
            self.root(large, ordinal=ordinal, key=f'page:{ordinal}')
        self.root(unlinked, ordinal=-1, key='page:0')
        self.held('original_linked_document:1', reads=[self.page(small)])
        self.held('original_linked_document:2', reads=[self.page(large, small)])
        ranks = climb_work.awaited_readings(self.db, [self.parent])
        order = sorted(ranks, key=ranks.get)
        self.assertEqual(order[0][1], tail, 'One root wakes a climb: before three that wake one only with it')
        self.assertTrue(ranks[order[-1]][0], 'A document no held climb links comes last, whatever its order')

    def test_a_climb_listed_under_its_rock_waits_on_what_the_sector_page_links(self):
        # Most Espinhaço climbs are read on their rock's page, not the sector page; their photo and line slices still
        # hold the sector page, which links the documents (original_signals.absence_blockers).
        document = self.topo
        self.root(document)
        sector_page, rock_page = self.page(document), self.page()
        rock = str(uuid4())
        self.db.execute('INSERT INTO source_entity_bindings VALUES(%s,%s)', ('key-' + rock, rock))
        self.db.execute("INSERT INTO facts(id,version_id,subject_key,page_id,field) VALUES(%s,%s,%s,%s,'name')",
                        (str(uuid4()), self.parent, 'key-' + rock, sector_page))
        self.held('original_linked_document:1', reads=[rock_page])
        climb = self.db.execute('SELECT subject_id FROM climb_work ORDER BY ctid DESC LIMIT 1').fetchone()['subject_id']
        self.db.execute('''INSERT INTO facts(id,version_id,subject_key,page_id,field,value)
            VALUES(%s,%s,%s,%s,'subject_relation',%s)''', (str(uuid4()), self.parent, 'key-' + str(climb), rock_page,
                                                           Jsonb({'relation': 'parent', 'targetSourceSubjectId': rock})))
        (rank,) = climb_work.awaited_readings(self.db, [self.parent]).values()
        self.assertFalse(rank[0], 'Scored: its sector page links the document')
        self.assertEqual(rank[1], 1.0, 'One root wakes one climb')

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
