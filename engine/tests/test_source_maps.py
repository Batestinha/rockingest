import unittest

from rockingest_engine.source_maps import crop_of, select
from rockingest_engine import source_maps
from rockingest_engine.db import stable_id


def marker(page, number, key, kind, parent, x, y):
    return {'page_id': page, 'number': number, 'key': key, 'kind': kind, 'parent_key': parent,
            'points': [{'x': x - .01, 'y': y - .01}, {'x': x + .01, 'y': y + .01}]}


class SourceMaps(unittest.TestCase):
    """Each place's own maps (user, 2026-11-10): a sector its boulders' map pages, an area its sectors' locator map."""

    def test_a_sector_takes_pages_drawing_two_or_more_of_its_boulders_most_first(self):
        markers = [marker('p4', 4, 'b1', 'boulder', 'S', .2, .2), marker('p4', 4, 'b2', 'boulder', 'S', .4, .3),
                   marker('p4', 4, 'b3', 'boulder', 'S', .3, .5),
                   marker('p5', 5, 'b1', 'boulder', 'S', .5, .5), marker('p5', 5, 'b2', 'boulder', 'S', .6, .6),
                   marker('p9', 9, 'b1', 'boulder', 'S', .5, .5)]  # one boulder only: not the sector's map
        chosen = select(markers, {'S': 'sector'})
        self.assertEqual([(m['page'], m['markers']) for m in chosen['S']], [(4, 3), (5, 2)])
        self.assertEqual(chosen['S'][0]['crop'], [0.11, 0.11, 0.38, 0.48])

    def test_an_area_takes_its_sectors_locator_map_before_its_own_boulders(self):
        markers = [marker('p2', 2, 's1', 'sector', 'A', .3, .3), marker('p2', 2, 's2', 'sector', 'A', .7, .6),
                   marker('p8', 8, 'b1', 'boulder', 'A', .2, .2), marker('p8', 8, 'b2', 'boulder', 'A', .3, .3),
                   marker('p8', 8, 'x1', 'boulder', 'S', .3, .3), marker('p8', 8, 'x2', 'boulder', 'S', .4, .3)]
        chosen = select(markers, {'A': 'area', 'S': 'sector'})
        self.assertEqual([m['page'] for m in chosen['A']], [2])
        self.assertEqual([m['page'] for m in chosen['S']], [8])  # each place only its own maps
        only_boulders = select([m for m in markers if m['kind'] == 'boulder'], {'A': 'area'})
        self.assertEqual([m['page'] for m in only_boulders['A']], [8])

    def test_all_applicable_maps_survive_and_crops_stay_on_the_page(self):
        markers = [marker(f'p{n}', n, f'b{i}', 'boulder', 'S', .05 + .1 * i, .9) for n in range(1, 6) for i in range(n + 1)]
        chosen = select(markers, {'S': 'sector'})
        self.assertEqual([m['page'] for m in chosen['S']], [5, 4, 3, 2, 1])
        x, y, w, h = chosen['S'][0]['crop']
        self.assertTrue(0 <= x and 0 <= y and x + w <= 1 and y + h <= 1.0001)
        self.assertIsNone(crop_of([None]))


class PageGroupPublicationTests(unittest.TestCase):
    @staticmethod
    def stored(pages, *, known=True):
        sha = 'a' * 64
        meta = {'page': pages[0], 'mapId': stable_id('version', 'source-map', '-'.join(map(str, pages)), sha),
                'full': {'imageSha256': sha}, 'cropped': None}
        if not known:
            meta['mapId'] = 'unrecognized-external-map'
        return meta, {'full': sha, 'cropped': None}

    def row(self, *groups, known=True):
        entries = [self.stored(pages, known=known) for pages in groups]
        return {'payload': {'maps': [entry[0] for entry in entries]}, 'images': [entry[1] for entry in entries]}

    def test_legacy_single_pages_and_spreads_have_content_bound_footprints(self):
        for pages in ([2], [2, 3]):
            meta, image = self.stored(pages)
            self.assertEqual(source_maps.map_pages('version', meta), set(pages))
            self.assertIsNone(source_maps.map_pages('another-version', meta))
        meta, image = self.stored([2, 3, 4])
        self.assertIsNone(source_maps.map_pages('version', meta))

    def test_incomplete_inventory_preserves_the_complete_accepted_set(self):
        current = {'area': self.row([2], [5])}
        partial = source_maps.reconcile('version', {'complete':False,'completePages':[2],'places':{}}, current)
        self.assertTrue(partial['area']['preserve'])
        self.assertEqual(source_maps.reconcile('version', {'complete':True,'places':{}}, current), {})

    def test_an_unknown_retained_identity_holds_that_place_without_blocking_other_places(self):
        current = {'unknown': self.row([2], known=False)}
        figure = {'page': 8, 'spread': {'pages': [8, 9]}}
        result = source_maps.reconcile('version', {'complete': False, 'completePages': [8, 9],
            'places': {'ready': [figure]}}, current)
        self.assertTrue(result['unknown']['preserve'])
        self.assertEqual(result['ready']['maps'], [figure])

    def test_a_partial_replacement_does_not_evict_unread_maps_at_the_contract_limit(self):
        current = {'sector': self.row(*[[100+i] for i in range(300)])}
        result = source_maps.reconcile('version', {'complete': False, 'completePages': [2, 3],
            'places': {'sector': [{'page': 2, 'spread': {'pages': [2, 3]}}]}}, current)
        self.assertTrue(result['sector']['preserve'])

    def test_an_unread_half_holds_every_connected_spread_but_not_a_disjoint_one(self):
        current = {'old': self.row([2, 3])}
        crossing = {'page': 3, 'spread': {'pages': [3, 4]}}
        independent = {'page': 8, 'spread': {'pages': [8, 9]}}
        result = source_maps.reconcile('version', {'complete': False, 'completePages': [3, 4, 8, 9],
            'places': {'crossing': [crossing], 'independent': [independent]}}, current)
        self.assertTrue(result['old']['preserve'])
        self.assertEqual(result['crossing']['maps'], [])
        self.assertEqual(result['independent']['maps'], [independent])


if __name__ == '__main__':
    unittest.main()


class UnchangedPlanTests(unittest.TestCase):
    """b9, 2026-11-19: Cabo re-planned 22 times in 70 min with an identical plan, each time under its version lock.
    A version whose maps would be planned exactly as last time only records its new inputs."""
    PLANNED = {'sector-1': {'maps': [{'spread': {'pageId': 'p1', 'layout': 'SPREAD'}}, {'retained': {'map': {'mapId': 'm1'}}}]}}

    def run_pass(self, *, seen=True, last=('source.maps_planned', None), planned=None):
        import contextlib
        from unittest.mock import patch
        from rockingest_engine import source_maps
        planned = planned or self.PLANNED
        version = {'id': 'v', 'source_id': 's'}
        details = last[1] if last[1] is not None else {'sets': 3, **source_maps._decisions(self.PLANNED)}
        writes, calls = [], []
        class Result:
            def __init__(self, rows): self.rows = rows
            def fetchone(self): return self.rows[0] if self.rows else None
            def fetchall(self): return self.rows
        class Db:
            def execute(self, sql, params=()):
                if 'FROM versions v' in sql: return Result([version])
                if 'SELECT inputs_sha' in sql: return Result([{'inputs_sha': 'old'}] if seen else [])
                if 'FROM audit' in sql: return Result([{'action': last[0], 'details': details}])
                writes.append((sql.split()[0], params)); return Result([])
            def transaction(self): return contextlib.nullcontext()
        # This stand-in records every statement it does not know as a write: it has no change log (19f), so the digest
        # is the pre-19f one, as on a database before migration 069.
        with patch('rockingest_engine.token_changes.markers', return_value=None), \
                patch.object(source_maps, 'input_digest', return_value='new'), \
                patch.object(source_maps, 'plan', return_value=planned), \
                patch.object(source_maps, 'lock_version', side_effect=lambda db, v: calls.append('lock')), \
                patch.object(source_maps, 'build', side_effect=lambda db, v, p: calls.append('build') or 0), \
                patch.object(source_maps, 'audit', side_effect=lambda db, a, action, r, d: calls.append(action)):
            source_maps.maintain(Db())
        return writes, calls

    def test_an_identical_plan_only_records_its_inputs(self):
        writes, calls = self.run_pass()
        self.assertEqual(calls, [])
        self.assertEqual(writes, [('UPDATE', ('new', 'v'))])

    def test_a_changed_plan_is_built_under_the_lock(self):
        changed = {'sector-1': {'maps': [{'retained': {'map': {'mapId': 'm2'}}}]}}
        writes, calls = self.run_pass(planned=changed)
        self.assertEqual(calls, ['lock', 'build', 'source.maps_planned'])
        self.assertEqual(writes[0][0], 'INSERT')

    def test_a_failure_after_the_last_plan_is_always_retried(self):
        _, calls = self.run_pass(last=('source.maps_plan_failed', {'failed': 'ValueError'}))
        self.assertEqual(calls, ['lock', 'build', 'source.maps_planned'])

    def test_a_version_never_planned_is_always_planned(self):
        _, calls = self.run_pass(seen=False)
        self.assertEqual(calls, ['lock', 'build', 'source.maps_planned'])


class TheFirstDigestsAfterARestart(unittest.TestCase):
    """19g: after a restart every current version's first digest was read in one pass (2026-11-22 13:40: units TOAST 4.7 GB/min,
    outside place_positions' first-pass cap). At most FIRST_DIGESTS_PER_PASS per pass, never planned first."""
    def setUp(self):
        from rockingest_engine import source_maps
        self.maps = source_maps
        source_maps._digests.clear()
        source_maps._first_digests.clear()
        self.clock = [0.0]
        self.versions = [{'id': 'v%02d' % i, 'source_id': 's'} for i in range(47)]
        self.digested = []

    def tearDown(self):
        self.maps._digests.clear()

    def one_pass(self):
        import contextlib
        from unittest.mock import patch
        maps, versions, digested = self.maps, self.versions, []
        class Result:
            def __init__(self, rows): self.rows = rows
            def fetchall(self): return self.rows
            def fetchone(self): return self.rows[0] if self.rows else None
        class Db:
            def execute(self, sql, params=()):
                if 'FROM versions v' in sql:
                    self.order_sql = sql
                    return Result(list(versions))
                return Result([])
            def transaction(self): return contextlib.nullcontext()
        def digest(db, version_id, clock=None):
            digested.append(version_id)
            maps._digests[str(version_id)] = (None, 'd', 0.0)
            return None  # nothing to plan: the pass goes on to the next version
        db = Db()
        with patch.object(maps, 'cached_input_digest', side_effect=digest):
            maps.maintain(db, clock=lambda: self.clock[0])
        self.clock[0] += 61  # passes a minute apart: only the per-pass cap applies
        self.digested.append(digested)
        return db

    def test_at_most_twenty_first_digests_a_pass_and_every_version_within_its_passes(self):
        import math
        cap = self.maps.FIRST_DIGESTS_PER_PASS
        self.assertEqual(cap, 20)
        db = self.one_pass()
        self.assertEqual(len(self.digested[-1]), cap)
        self.assertIn('ORDER BY (SELECT p.planned_at FROM source_map_plans p WHERE p.version_id=v.id) NULLS FIRST', db.order_sql)
        passes = 1
        while len(self.maps._digests) < len(self.versions):
            self.one_pass(); passes += 1
        self.assertEqual(passes, math.ceil(len(self.versions) / cap))
        firsts = [v for run in self.digested for v in run]
        self.assertEqual(sorted(set(firsts)), sorted(v['id'] for v in self.versions))

    def test_a_version_with_a_cached_digest_is_not_a_first_digest(self):
        for v in self.versions[:40]:
            self.maps._digests[v['id']] = (None, 'd', 0.0)
        self.one_pass()
        firsts = [v for v in self.digested[-1] if v not in [x['id'] for x in self.versions[:40]]]
        self.assertEqual(len(firsts), 7, 'the 7 uncached ones fit under the cap')
        self.assertEqual(len(self.digested[-1]), 47, 'cached versions are still looked at every pass')

    def test_passes_seconds_apart_still_read_at_most_twenty_first_digests_a_minute(self):
        cap = self.maps.FIRST_DIGESTS_PER_MINUTE
        self.assertEqual(cap, 20)
        for _ in range(3):  # three restart passes a few seconds apart
            self.one_pass()
            self.clock[0] -= 61 - 5
        self.assertEqual(len(self.maps._digests), cap, 'first digests in the first minute')
        self.clock[0] += 61
        self.one_pass()
        self.assertEqual(len(self.maps._digests), 2 * cap, 'the next minute reads the next twenty')
