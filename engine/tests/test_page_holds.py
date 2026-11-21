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
    def __init__(self, state='running', unsettled=('sector-key', 'page-subject'), held=46):
        self.state, self.unsettled, self.held, self.calls = state, unsettled, held, []

    def execute(self, sql, params=None):
        self.calls.append(sql)
        if 'interpretation_runs' in sql:
            rows = [{'state': self.state}] if self.state else []
        elif 'WITH RECURSIVE held' in sql:
            rows = [{'k': k} for k in self.unsettled]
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

    def test_climbs_are_counted_through_the_unsettled_sectors_members_not_the_entities_tree(self):
        # Mito & Meca's Meca Surrounds: its 46 held climbs bind to outline nodes, which the entities tree under the page's
        # subjects never reaches. Only the sector the page unsettles is counted; another outline sector is not.
        places = {'sector-key': {'kind': 'SECTOR', 'subject': NODE}, 'other-key': {'kind': 'SECTOR', 'subject': OTHER},
                  'page-subject': {'kind': 'BOULDER', 'subject': 'b'}}
        with patch.object(access, '_outline', return_value=({'id': 'v1'}, places, {'nodes': {}})), \
                patch('rockingest_engine.climb_omission_evidence.sector_members', return_value={NODE, *CLIMBS}) as members:
            self.assertEqual(access.page_holds(FakeDb(), unit()), 46)
        self.assertEqual([c.args[3] for c in members.call_args_list], [NODE], 'the unsettled sector, never the settled one')

    def test_a_complete_version_reads_every_sector_so_its_pages_keep_nothing_back(self):
        with patch.object(access, '_outline', side_effect=AssertionError('no outline read for a complete version')):
            self.assertEqual(access.page_holds(FakeDb(state='complete'), unit()), 0)
            self.assertEqual(access.page_holds(FakeDb(state=None), unit(page='page-2')), 0, 'no interpretation run: not a branch pass')
        self.assertEqual(lanes.waking_priority(0), lanes.DIRECT_PRIORITY)

    def test_no_page_keeps_nothing_and_a_count_is_reused_across_retier_passes(self):
        self.assertEqual(access.page_holds(FakeDb(), {'version_id': 'v1', 'input': {'stage': 'coordinate_check'}}), 0)
        db = FakeDb()
        places = {'sector-key': {'kind': 'SECTOR', 'subject': NODE}}
        with patch.object(access, '_outline', return_value=({'id': 'v1'}, places, {'nodes': {}})), \
                patch('rockingest_engine.climb_omission_evidence.sector_members', return_value={NODE, *CLIMBS}):
            self.assertEqual(access.page_holds(db, unit(page='page-3')), 46)
            queries = len(db.calls)
            self.assertEqual(access.page_holds(db, unit(page='page-3')), 46)
        self.assertEqual(len(db.calls), queries, 'within PAGE_HOLDS_REUSE_SECONDS: no query')
        self.assertGreater(access.PAGE_HOLDS_REUSE_SECONDS, lanes.RETIER_EVERY_SECONDS)

    def test_it_unsettles_exactly_what_publication_readiness_holds(self):
        from rockingest_engine import publication_readiness
        held = inspect.getsource(publication_readiness.held_subjects_cte)
        self.assertIn("u.kind='map_calibration' AND u.receipt IS NULL", held)
        self.assertIn('e.parent_key', held)
        self.assertIn('e.parent_key=h.k', access._PAGE_SUBJECTS, 'and their descendants, as held_subjects_cte')
        self.assertIn('_HELD_BY_SECTOR', inspect.getsource(access.page_holds), 'the same climbs reading_holds counts')


if __name__ == '__main__':
    unittest.main()
