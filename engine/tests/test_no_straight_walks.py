"""19h: a walk the router could not route is never delivered as a straight line (user 2026-11-21: "make the approach stack
not work where there is no routing … keeping just the parking and original guidebook maps. this is better than
inventing"; sidecar-e7 2026-11-22, Mito / Albarrasintra's 620 m straight NO_ROUTE connector). The approach keeps its
words and parking, its sector's access goes as stated (complete: false) instead of holding the climbs, and the dropped
segment is released exactly."""
import unittest
from unittest import mock

from rockingest_engine import climb_approach_routing as routing
from rockingest_engine.climb_assembly import released_context
from rockingest_engine.climb_preparation import access_gate

PARKING = [-9.409444, 38.777333]
SECTOR_EDGE = [-9.412306, 38.772222]      # 620 m from the parking, as Mito's connector


def connector(identifier, a, b, outcome=None):
    fields = {'kind': 'PATH_SEGMENT', 'generated': True, 'line': {'type': 'LineString', 'coordinates': [a, b]},
              'pathSections': [{'mode': 'FREE', 'coordinates': [a, b],
                                'path': {'segmentId': identifier, 'classification': 'ESTIMATED_CONNECTOR', 'sources': []}}]}
    if outcome:
        fields['traceComparisons'] = [{'mode': 'ROUTE', 'outcome': outcome, 'chunkId': identifier, 'first': 0, 'last': 1}]
    return {'id': identifier, 'fields': fields}


def traced(identifier, line):
    return {'id': identifier, 'fields': {'kind': 'PATH_SEGMENT', 'line': {'type': 'LineString', 'coordinates': line},
                                         'pathSections': [{'mode': 'FREE', 'coordinates': line, 'path': {'classification': 'UNVERIFIED'}}],
                                         'traceComparisons': [{'mode': 'TRACE', 'outcome': 'ALIGNED', 'first': 0, 'last': len(line) - 1}]}}


def approach(identifier, segments):
    return {'id': identifier, 'fields': {'kind': 'APPROACH', 'sectorId': 'sector', 'parkingId': 'parking', 'segmentIds': segments,
                                         'description': '10 minutes from the parking P1. From P1 pass through the gate …'}}


def candidate(*records):
    sector = {'id': 'sector', 'fields': {'kind': 'SECTOR', 'spatial': {'footprint': {'type': 'Polygon', 'coordinates': []}}}}
    parking = {'id': 'parking', 'fields': {'kind': 'PARKING', 'spatial': {'point': {'type': 'Point', 'coordinates': PARKING}}}}
    return {'errors': [], 'records': [sector, parking, *records],
            'access': {'sectorId': 'sector', 'complete': False, 'missing': ['parking_connection', 'sector_border']}}


class WhichWalksAreStraight(unittest.TestCase):
    def test_a_whole_walk_of_no_route_connectors_at_any_length(self):
        mito = candidate(approach('a', ['s']), connector('s', PARKING, SECTOR_EDGE, 'NO_ROUTE'))
        self.assertEqual(routing.unrouted_walks(mito), {'s'})
        merlin = candidate(approach('a', ['s']), connector('s', PARKING, [-9.409444, 38.777999], 'NO_ROUTE'))   # 74 m
        self.assertEqual(routing.unrouted_walks(merlin), {'s'}, 'short or long, a whole straight walk is dropped')
        monte = candidate(approach('a', ['s1', 's2']), connector('s1', PARKING, SECTOR_EDGE, 'NO_ROUTE'),
                          connector('s2', SECTOR_EDGE, [-9.4125, 38.772], 'NO_ROUTE'))
        self.assertEqual(routing.unrouted_walks(monte), {'s1', 's2'})

    def test_a_short_gap_between_compared_stretches_stays(self):
        line = [[-9.4095, 38.7776], [-9.4105, 38.7760], [-9.4120, 38.7725]]
        gap = connector('g', PARKING, [-9.409444, 38.77760], 'NO_ROUTE')             # ~30 m, Cabo's 21–31 m
        kept = candidate(approach('a', ['g', 't']), gap, traced('t', line))
        self.assertEqual(routing.unrouted_walks(kept), set())
        long_gap = connector('g', PARKING, [-9.409444, 38.77840], 'NO_ROUTE')       # ~118 m
        self.assertEqual(routing.unrouted_walks(candidate(approach('a', ['g', 't']), long_gap, traced('t', line))), {'g', 't'})

    def test_a_routed_walk_is_left_as_it_is(self):
        routed = candidate(approach('a', ['s']), connector('s', PARKING, SECTOR_EDGE, 'ROUTED'))
        self.assertEqual(routing.unrouted_walks(routed), set())


def answer(outcome, a=PARKING, b=SECTOR_EDGE):
    section = {'mode': 'FREE', 'coordinates': [a, [-9.411, 38.775], b] if outcome == 'ROUTED' else [a, b],
               'path': {'segmentId': 's', 'classification': 'UNVERIFIED' if outcome == 'ROUTED' else 'ESTIMATED_CONNECTOR',
                        'sources': [{'kind': 'OSM'}] if outcome == 'ROUTED' else []}}
    return {'result': {'outcome': outcome, 'sections': [section],
                       'comparison': {'mode': 'ROUTE', 'outcome': outcome, 'chunkId': 's', 'first': 0, 'last': 1}}}


class ThePreparationPass(unittest.TestCase):
    def prepare(self, outcome):
        mito = candidate(approach('a', ['s']), connector('s', PARKING, SECTOR_EDGE))
        recomputed = []

        def compiler(operation, data):
            recomputed.append(operation)
            ids = {r['id'] for r in data['records']}
            starts = any(r['fields']['kind'] == 'APPROACH' and r['fields']['segmentIds'] for r in data['records'])
            missing = [] if starts else ['parking_connection', 'sector_border']
            return {'sectorId': 'sector', 'complete': not missing, 'missing': missing, 'records': sorted(ids)}
        with mock.patch.object(routing, 'check_parkings', lambda *a: (False, False)), \
                mock.patch.object(routing, 'estimate_parkings', lambda *a: False), \
                mock.patch.object(routing, 'suppress_unplaced_parkings', lambda c: []), \
                mock.patch.object(routing, 'prepare_traces', lambda *a: (False, set(), False)), \
                mock.patch.object(routing, '_proof_unit', lambda *a: ({'assessmentId': 'u'}, answer(outcome))), \
                mock.patch.object(routing, '_retain', lambda c, done: None), \
                mock.patch('rockingest_engine.climb_assembly.compiler', compiler):
            routing.prepare(None, {'id': 'v', 'source_id': 'src'}, mito)
        return mito, recomputed

    def test_a_no_route_walk_leaves_words_and_parking_and_is_delivered_not_held(self):
        mito, recomputed = self.prepare('NO_ROUTE')
        kinds = {r['id']: r['fields']['kind'] for r in mito['records']}
        self.assertNotIn('s', kinds, 'the straight segment leaves the candidate')
        walk = next(r for r in mito['records'] if r['id'] == 'a')
        self.assertEqual(walk['fields']['segmentIds'], [])
        self.assertEqual(walk['fields']['parkingId'], 'parking')
        self.assertTrue(walk['fields']['description'].startswith('10 minutes from the parking'))
        self.assertTrue(mito['accessRoutingYieldedNothing'])
        self.assertIn('recomputeAccess', recomputed)
        self.assertEqual((mito['access']['complete'], mito['access']['missing']), (False, ['parking_connection', 'sector_border']))
        access_gate(mito)
        self.assertEqual(mito['errors'], [], 'delivered with its access stated, not held')

    def test_a_routed_walk_is_unchanged(self):
        routed, _ = self.prepare('ROUTED')
        segment = next(r for r in routed['records'] if r['id'] == 's')
        self.assertEqual(len(segment['fields']['line']['coordinates']), 3)
        self.assertNotIn('accessRoutingYieldedNothing', routed)
        self.assertTrue(routed['access']['complete'])


class TheGateStillHoldsWhatTheSourceLacks(unittest.TestCase):
    def test_no_placed_parking_or_no_words_still_holds(self):
        for missing, held in ((['parking', 'parking_connection', 'sector_border'], 'parking'),
                              (['approach', 'parking_connection', 'sector_border'], 'approach')):
            c = {**candidate(), 'accessRoutingYieldedNothing': True,
                 'access': {'sectorId': 'sector', 'complete': False, 'missing': missing}}
            access_gate(c)
            self.assertEqual(c['errors'], [f'sector_access_incomplete:{held}:sector'])


class TheDroppedWalkIsReleasedExactly(unittest.TestCase):
    def test_a_redelivery_releases_exactly_the_dropped_segment(self):
        head = {'context_ids': ['sector', 'parking', 'a', 's', 'rock']}
        records = [{'id': i} for i in ('climb', 'sector', 'parking', 'a', 'rock')]
        self.assertEqual(released_context(head, records), ['s'])
        self.assertEqual(released_context(None, records), [], 'a first delivery releases nothing')

    def test_a_shared_walk_is_released_by_each_climb_that_carried_it(self):
        # Monte da Cruz: three approaches, every climb of the sector carries the same segments. Each climb's re-delivery
        # releases them; the owner archives a segment only when the last head carrying it has released it.
        heads = [{'context_ids': ['sector', 'parking', 'a1', 's1', 's2', f'rock{n}']} for n in range(3)]
        for n, head in enumerate(heads):
            records = [{'id': i} for i in (f'climb{n}', 'sector', 'parking', 'a1', f'rock{n}')]
            self.assertEqual(released_context(head, records), ['s1', 's2'])


if __name__ == '__main__':
    unittest.main()
