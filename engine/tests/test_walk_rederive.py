"""Every delivered walk derived again under rules 7 (user 2026-11-21: "resend all imported walks"): the pass asks each live
climb once, lists the rest, and does nothing until switched on. Its candidate SQL was proven read-only on live data (10
sectors, 40 to ask, 43 listed, 2026-11-21 16:45Z)."""
import unittest
from unittest.mock import patch

from rockingest_engine import walk_rederive as rederive


def row(climb, state='imported', sector='Altos Picos', requested=None, rules=6, walk=None):
    return {'climb_id': climb, 'source_id': 'src', 'source': 'Altos Picos.pdf', 'work_id': 'w-' + climb, 'version_id': 'v1',
            'state': state, 'rules': rules, 'sector_id': 's-' + sector, 'sector': sector, 'requested_at': requested,
            'walk': walk if walk is not None else [{'id': 'seg', 'kind': 'PATH_SEGMENT', 'comparisons': [{'mode': 'ROUTE', 'outcome': 'NO_ROUTE'}]},
                                                   {'id': 'app', 'kind': 'APPROACH', 'comparisons': None}]}


class Plan(unittest.TestCase):
    def test_live_climbs_are_asked_once_and_the_rest_listed_by_sector(self):
        planned = rederive.plan([row('a'), row('b', state='blocked'), row('c', requested='2026-11-22T00:00:00Z'),
                                 row('d', sector='Dinossauros', state='pending')])
        by = {p['sector']: p for p in planned}
        self.assertEqual([c['climbId'] for c in by['Altos Picos']['request']], ['a'])
        self.assertEqual(sorted(c['climbId'] for c in by['Altos Picos']['listed']), ['b', 'c'])
        self.assertEqual([c['climbId'] for c in by['Dinossauros']['listed']], ['d'])
        self.assertEqual(by['Altos Picos']['walk'], [{'id': 'app', 'kind': 'APPROACH', 'comparisons': []},
                                                     {'id': 'seg', 'kind': 'PATH_SEGMENT', 'comparisons': ['ROUTE:NO_ROUTE']}])

    def test_the_rules_it_resends_to_are_the_assemblys(self):
        from rockingest_engine.climb_assembly import RULES_VERSION
        self.assertEqual(rederive.rules(), RULES_VERSION)
        self.assertEqual(RULES_VERSION, 7)


class Apply(unittest.TestCase):
    def setUp(self):
        self.audits, self.requests = [], []
        patches = [patch.object(rederive, 'candidates', side_effect=lambda db, **k: self.rows),
                   patch('rockingest_engine.climb_assembly.request', side_effect=lambda db, v, climb_id=None: self.requests.append(climb_id)),
                   patch('rockingest_engine.db.audit', side_effect=lambda db, actor, action, resource, details: self.audits.append((action, details)))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.rows = [row('a'), row('b', state='blocked'), row('c', requested='t'), row('d'), row('e')]

    def test_off_until_switched_on(self):
        with patch.object(rederive, 'enabled', return_value=False):
            with self.assertRaises(ValueError):
                rederive.apply(None, by='e7', request_id='r1')
        self.assertEqual(self.requests, [])

    def test_asks_live_unasked_climbs_up_to_its_limit_each_audited(self):
        with patch.object(rederive, 'enabled', return_value=True):
            asked = rederive.apply(None, by='e7', request_id='r1', limit=2)
        self.assertEqual(asked, ['a', 'd'])
        self.assertEqual(self.requests, ['a', 'd'])
        self.assertEqual([(a, d['climbId'], d['workId'], d['rulesFrom'], d['rulesTo']) for a, d in self.audits],
                         [(rederive.ACTION, 'a', 'w-a', 6, 7), (rederive.ACTION, 'd', 'w-d', 6, 7)])

    def test_who_and_why_are_required(self):
        with patch.object(rederive, 'enabled', return_value=True):
            with self.assertRaises(ValueError):
                rederive.apply(None, by='', request_id='r1')


class Census(unittest.TestCase):
    def test_straight_connectors_and_unmatched_drawing_are_measured_per_segment(self):
        from unittest.mock import MagicMock
        p = lambda x, y=0: [-8 + x / 85_180, 40 + y / 111_195]
        stub = {'mode': 'FREE', 'coordinates': [p(0), p(30)], 'path': {'classification': 'ESTIMATED_CONNECTOR', 'sources': [{'kind': 'GUIDEBOOK'}]}}
        mapped = {'mode': 'FREE', 'coordinates': [p(30), p(130)], 'path': {'classification': 'UNVERIFIED', 'sources': [{'kind': 'GUIDEBOOK'}, {'kind': 'OSM'}]}}
        drawn = {'mode': 'FREE', 'coordinates': [p(130), p(130, 50)], 'path': {'classification': 'UNVERIFIED', 'sources': [{'kind': 'GUIDEBOOK'}]}}
        segment = {'id': 'seg', 'fields': {'kind': 'PATH_SEGMENT', 'name': 'Approach segment', 'pathSections': [stub, mapped, drawn],
                                           'traceComparisons': [{'mode': 'ROUTE', 'outcome': 'ROUTED'},
                                                                {'mode': 'TRACE', 'outcome': 'ALIGNED', 'gaps': [
                                                                    {'first': 3, 'last': 5, 'reason': 'OFF_NETWORK'}]}]}}
        db = MagicMock()
        db.execute.return_value.fetchall.return_value = [{'source': 'Altos Picos.pdf', 'sector': 'Altos Picos', 'climb_id': c, 'rules': 7,
                                                          'segments': [segment]} for c in ('a', 'b')]
        (sector,) = rederive.census(db)
        self.assertEqual((sector['climbs'], sector['rules'], sector['longestStraight'], sector['unmatchedDrawn']), (2, {'7': 2}, 30, 50))
        self.assertEqual(sector['segments'][0]['stubbed'], True)
        self.assertEqual(sector['segments'][0]['gapReasons'], {'OFF_NETWORK': 1})


class AlongWays(unittest.TestCase):
    """User 2026-11-21: "rockexplorer trails should not be created on top of roads. the roads are also foot navigable"."""
    def test_free_metres_within_ten_metres_of_a_way_are_counted_by_its_kind(self):
        p = lambda x, y=0: [-8 + x / 85_180, 40 + y / 111_195]
        road = ([p(-10, 4), p(110, 4)], 'residential')
        far_path = ([p(0, 40), p(100, 40)], 'path')
        along = rederive.along_ways([p(0), p(100)], [road, far_path])
        self.assertEqual(list(along), ['residential'])
        self.assertAlmostEqual(along['residential'], 80, delta=3, msg='its first and last 10 m are joins')
        self.assertEqual(rederive.along_ways([p(0, 60), p(100, 60)], [road]), {})
        self.assertEqual(rederive.along_ways([p(0), p(100)], []), {})


class RulesSevenNeedTheirGaps(unittest.TestCase):
    """a2, 2026-11-21: the no-gaps fallback must never coincide with rulesVersion 7."""
    def test_a_bundle_without_core_s_gaps_never_stamps_rules_7(self):
        import tempfile
        from pathlib import Path
        from rockingest_engine import climb_assembly
        with tempfile.TemporaryDirectory() as folder:
            old, new = Path(folder) / 'old.mjs', Path(folder) / 'new.mjs'
            old.write_text('export function compareGuideTrace(){}')
            new.write_text('export function compareGuideTraceWithGaps(){} export function compareGuideTrace(){}')
            with self.assertRaisesRegex(ValueError, 'rules_without_trace_gaps'):
                climb_assembly.stamped_rules(old)
            self.assertEqual(climb_assembly.stamped_rules(new), 7)


if __name__ == '__main__':
    unittest.main()
