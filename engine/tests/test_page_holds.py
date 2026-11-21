"""A map unit on a page ranks by the held climbs whose sector reading its open page keeps back (sector_access.page_holds).

Ingestion quality, 2026-11-21: 146 coordinate checks queued at the idle priority from 11-20 19:40 never ran, while their open
pages unsettled the sectors whose re-reads 214 held climbs waited on (São Pedro's Blackwoods 39, Santa Eufémia 21)."""
import inspect
import unittest
from unittest.mock import patch

from rockingest_engine import inference_lanes as lanes, sector_access as access

NODE, OTHER = '11111111-1111-4111-8111-111111111111', '22222222-2222-4222-8222-222222222222'
CLIMBS = [f'{n:08d}-3333-4333-8333-333333333333' for n in range(46)]


class FakeDb:
    def __init__(self, state='running', unsettled=('sector-key', 'page-subject'), held=46, processing=0):
        self.state, self.unsettled, self.held, self.processing, self.calls = state, unsettled, held, processing, []

    def execute(self, sql, params=None):
        self.calls.append(sql)
        if 'interpretation_runs' in sql:
            rows = [{'state': self.state}] if self.state else []
        elif 'WITH RECURSIVE held' in sql:
            rows = [{'k': k} for k in self.unsettled]
        elif 'required_processing_pending' in sql:
            rows = [{'n': self.processing}]
        elif 'sector\\_access\\_incomplete' in sql:
            rows = [{'n': self.held if params and params[1] else 0}]
        else:
            raise AssertionError('unexpected query: ' + sql[:80])
        return type('Result', (), {'fetchone': lambda _s: rows[0] if rows else None, 'fetchall': lambda _s: rows})()


def unit(page='page-1', **input):
    return {'kind': 'map_calibration', 'version_id': 'v1', 'input': {'stage': 'coordinate_check', 'pageId': page, **input}}


class TheOpenPagesHeldClimbsSetItsTier(unittest.TestCase):
    def setUp(self):
        access._page_holds.clear()
        self.addCleanup(access._page_holds.clear)

    def test_a_page_bound_map_unit_ranks_by_its_page_holds_and_dispatch_and_retier_agree(self):
        with patch('rockingest_engine.sector_access.page_holds', return_value=46) as holds:
            self.assertEqual(lanes.map_priority(None, unit()), lanes.waking_priority(46))
            self.assertEqual(lanes.live_priority(None, unit()), lanes.waking_priority(46), 'retier_queued lifts it the same way')
        holds.assert_called()
        with patch('rockingest_engine.sector_access.page_holds', return_value=0):
            self.assertEqual(lanes.map_priority(None, unit(blockedClimbs=600)), lanes.WAKING_PRIORITY, 'the planned count still counts')
            self.assertEqual(lanes.map_priority(None, unit()), lanes.DIRECT_PRIORITY, 'a page that keeps nothing back stays idle')
        with patch('rockingest_engine.sector_access.page_holds') as holds:
            lanes.map_priority(None, {'input': {'stage': 'source_map_inventory'}})
        holds.assert_not_called()

    def test_an_owed_re_read_counts_its_sectors_waiting_climbs_found_through_sector_members(self):
        # Mito & Meca's Meca Surrounds: its 46 held climbs bind to outline nodes, which the entities tree under the page's
        # subjects never reaches. Only the sector the page unsettles is looked at; another outline sector is not.
        places = {'sector-key': {'kind': 'SECTOR', 'subject': NODE}, 'other-key': {'kind': 'SECTOR', 'subject': OTHER},
                  'page-subject': {'kind': 'BOULDER', 'subject': 'b'}}
        with patch.object(access, '_outline', return_value=({'id': 'v1'}, places, {'nodes': {}})), \
                patch('rockingest_engine.climb_omission_evidence.sector_members', return_value={NODE, *CLIMBS}) as members, \
                patch.object(access, 'owed_reading', return_value=(True, 46)) as owed:
            self.assertEqual(access.page_holds(FakeDb(), unit()), 46)
        self.assertEqual([c.args[3] for c in members.call_args_list], [NODE], 'the unsettled sector, never the settled one')
        self.assertEqual([c.args[3] for c in owed.call_args_list], ['sector-key'])

    def test_a_sector_neither_owed_nor_settled_is_held_by_something_else(self):
        # Its reading is still open or unverified (settled_reading None): the page's coordinate check is not what it waits on.
        places = {'sector-key': {'kind': 'SECTOR', 'subject': NODE}}
        with patch.object(access, '_outline', return_value=({'id': 'v1'}, places, {'nodes': {}})), \
                patch('rockingest_engine.climb_omission_evidence.sector_members', return_value={NODE, *CLIMBS}), \
                patch.object(access, 'owed_reading', return_value=(False, 86)), \
                patch.object(access, 'settled_reading', return_value=None):
            self.assertEqual(access.page_holds(FakeDb(held=86), unit()), 0)

    def test_a_settled_verdict_its_page_keeps_unapplied_holds_its_climbs(self):
        # Dinossauros, 2026-11-21 (16i): the walk start A0P2 confirmed, but in a branch pass sector_access.apply writes only
        # settled subjects and three open coordinate checks on the page keep the sector unsettled: its 56 access-held climbs
        # wait on those checks, which sat at the idle tier since 11-20 19:40.
        places = {'sector-key': {'kind': 'SECTOR', 'subject': NODE}}
        with patch.object(access, '_outline', return_value=({'id': 'v1'}, places, {'nodes': {}})), \
                patch('rockingest_engine.climb_omission_evidence.sector_members', return_value={NODE, *CLIMBS}), \
                patch.object(access, 'owed_reading', return_value=(False, 0)), \
                patch.object(access, 'settled_reading', return_value=({'id': 'reading'}, {'A0P2'})) as settled:
            held = access.page_holds(FakeDb(held=56), unit(page='page-dino'))
        self.assertEqual(held, 56)
        self.assertEqual(settled.call_args.args[2], 'sector-key')
        self.assertEqual(lanes.waking_priority(held), lanes.waking_priority(56))
        self.assertLess(lanes.waking_priority(held), lanes.DIRECT_PRIORITY, 'lifted off the idle tier')
        with patch.object(access, '_outline', side_effect=AssertionError('complete: every sector is applied')):
            self.assertEqual(access.page_holds(FakeDb(state='complete', held=56), unit(page='page-dino-2')), 0)
        with patch.object(access, '_outline', return_value=({'id': 'v1'}, places, {'nodes': {}})), \
                patch('rockingest_engine.climb_omission_evidence.sector_members', return_value={NODE, *CLIMBS}), \
                patch.object(access, 'owed_reading', side_effect=AssertionError('no costly check without a held climb')):
            self.assertEqual(access.page_holds(FakeDb(held=0), unit(page='page-9')), 0)

    def test_owed_is_dues_own_decision_without_dues_writes(self):
        source = inspect.getsource(access.owed_reading)
        self.assertIn('sector_context(db, version, structure, place_key, place)', source)
        self.assertIn("sector_key(place['subject']", source)
        self.assertIn("get('superseded')", source)
        for write in ('UPDATE', 'INSERT', 'supersede_open', 'not_stated', 'wake_held'):
            self.assertNotIn(write, source)
        due = inspect.getsource(access.due)
        self.assertIn("{'said': [(line['field'], line['subject'], line['text']) for line in context['said']]}", due)
        self.assertIn("{'said': [(line['field'], line['subject'], line['text']) for line in context['said']]}", source, 'the same key')

    def test_a_complete_version_reads_every_sector_so_only_processing_only_climbs_count(self):
        with patch.object(access, '_outline', side_effect=AssertionError('no outline read for a complete version')):
            self.assertEqual(access.page_holds(FakeDb(state='complete'), unit()), 0, 'a complete version gets no lift')
            self.assertEqual(access.page_holds(FakeDb(state=None), unit(page='page-2')), 0, 'no interpretation run: not a branch pass')
            self.assertEqual(access.page_holds(FakeDb(state='complete', processing=5), unit(page='page-3')), 5,
                             '(b): a climb whose only blocker is processing those subjects hold')
        self.assertEqual(access.page_holds(FakeDb(unsettled=()), unit(page='page-4')), 0, 'a page with nothing on it holds nothing')

    def test_no_page_keeps_nothing_and_a_count_is_reused_across_retier_passes(self):
        self.assertEqual(access.page_holds(FakeDb(), {'version_id': 'v1', 'input': {'stage': 'coordinate_check'}}), 0)
        db = FakeDb()
        places = {'sector-key': {'kind': 'SECTOR', 'subject': NODE}}
        with patch.object(access, '_outline', return_value=({'id': 'v1'}, places, {'nodes': {}})), \
                patch('rockingest_engine.climb_omission_evidence.sector_members', return_value={NODE, *CLIMBS}):
            with patch.object(access, 'owed_reading', return_value=(True, 46)):
                self.assertEqual(access.page_holds(db, unit(page='page-5')), 46)
                queries = len(db.calls)
                self.assertEqual(access.page_holds(db, unit(page='page-5')), 46)
        self.assertEqual(len(db.calls), queries, 'within PAGE_HOLDS_REUSE_SECONDS: no query')
        self.assertGreater(access.PAGE_HOLDS_REUSE_SECONDS, lanes.RETIER_EVERY_SECONDS)

    def test_it_unsettles_exactly_what_publication_readiness_holds(self):
        from rockingest_engine import publication_readiness
        held = inspect.getsource(publication_readiness.held_subjects_cte)
        self.assertIn("u.kind='map_calibration' AND u.receipt IS NULL", held)
        self.assertIn('e.parent_key', held)
        self.assertIn('e.parent_key=h.k', access._PAGE_SUBJECTS, 'and their descendants, as held_subjects_cte')
        self.assertIn('_HELD_BY_SECTOR', inspect.getsource(access.page_holds), 'the same climbs reading_holds counts')
        self.assertIn('_PROCESSING_ONLY', inspect.getsource(access.page_holds))


if __name__ == '__main__':
    unittest.main()
