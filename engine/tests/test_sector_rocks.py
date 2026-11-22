"""A walk to a sector with neither border nor point aims only at its real rock positions (train 20 E′, sidecar-e7 2026-11-22)."""
import inspect
import unittest

from rockingest_engine import climb_approach_routing, climb_work
from rockingest_engine import sector_rocks as rocks


def observation(point=(-7.53, 40.30), *, warnings=(), operation='', metres=None, role='subject_position'):
    return {'role': role, 'normalized': {'crs': 'EPSG:4326', 'geometry': {'type': 'Point', 'coordinates': list(point)}},
            'normalization': {'warnings': list(warnings), 'operation': operation},
            'positionalUncertainty': {'horizontalMetres': metres}}


class WhichPositionsAWalkMayAimAt(unittest.TestCase):
    def test_a_non_sketch_position_counts(self):
        self.assertEqual(rocks.classify(observation(metres=10)), ('non_sketch', [-7.53, 40.3]))
        self.assertEqual(rocks.classify(observation())[0], 'non_sketch', 'printed coordinates often state no metres')

    def test_a_fitted_sketch_counts_only_within_100_m(self):
        sketch = (rocks.FROM_SKETCH,)
        self.assertEqual(rocks.classify(observation(warnings=sketch, metres=80))[0], 'fitted')
        self.assertIsNone(rocks.classify(observation(warnings=sketch, metres=150)), 'a walk 150 m off can take the wrong trail')
        self.assertIsNone(rocks.classify(observation(warnings=sketch)), 'a sketch with no stated bound is no target')

    def test_never_an_arrangement_or_a_very_rough_position(self):
        # Pedra do Urso, 2026-11-22: "the place named Pedra do Urso; scale and direction are unknown", 1005 m.
        self.assertIsNone(rocks.classify(observation(warnings=(rocks.FROM_SKETCH, rocks.ARRANGEMENT_ONLY), metres=60)))
        self.assertIsNone(rocks.classify(observation(warnings=(rocks.FROM_SKETCH,), metres=60,
                                                     operation='the place named Pedra do Urso; scale and direction are unknown')))
        self.assertIsNone(rocks.classify(observation(metres=600)), 'very rough')

    def test_only_a_rocks_own_position(self):
        self.assertIsNone(rocks.classify(observation(role='area_reference', metres=5)))
        self.assertIsNone(rocks.classify({'role': 'subject_position', 'normalized': {'geometry': {'type': 'Polygon', 'coordinates': []}}}))

    def test_non_sketch_rocks_first_then_fitted(self):
        self.assertEqual(rocks.best([('fitted', (1.0, 2.0)), ('non_sketch', (3.0, 4.0))]), [[3.0, 4.0]])
        self.assertEqual(rocks.best([('fitted', (1.0, 2.0)), ('fitted', (0.5, 2.0))]), [[0.5, 2.0], [1.0, 2.0]])
        self.assertEqual(rocks.best([]), [])


class TheSectorsRocks(unittest.TestCase):
    def test_rocks_under_a_place_inside_the_sector_count_and_a_cycle_ends(self):
        entities = [('s', None, 'sector'), ('p', 's', 'place'), ('r1', 'p', 'boulder'), ('r2', 's', 'cliff'), ('x', 'y', 'boulder'), ('y', 'x', 'place')]
        found = rocks.rocks_by_entity(entities, {'r1': ('fitted', [1.0, 2.0]), 'r2': ('non_sketch', [3.0, 4.0]), 'x': ('fitted', [9.0, 9.0])})
        self.assertEqual(found['s'], {('fitted', (1.0, 2.0)), ('non_sketch', (3.0, 4.0))})
        self.assertEqual(found['y'], {('fitted', (9.0, 9.0))})

    def test_an_outline_node_and_its_readings_share_one_list(self):
        structure = {'nodes': {'node': {'kind': 'SECTOR'}}, 'legacy': {'reading-1': 'node', 'reading-2': 'node', 'other': 'node-2'}}
        groups = rocks.sector_groups(structure, ['node', 'reading-1'])
        self.assertEqual(groups['node'], {'node', 'reading-1', 'reading-2'})
        self.assertEqual(groups['reading-1'], groups['node'])

    def test_only_sector_subjects_get_a_list(self):
        rocks._cache['v'] = (0.0, ({'sector-key': {('fitted', (1.0, 2.0))}, 'area-key': {('fitted', (1.0, 2.0))}},
                                   {'sector-subject': {'sector-key'}, 'area-subject': {'area-key'}}, {}, {'sector-subject'}, {}))
        self.addCleanup(rocks._cache.pop, 'v', None)
        self.assertEqual(rocks.for_subjects(None, 'v', None, ['sector-subject', 'area-subject'], clock=lambda: 1.0),
                         {'sector-subject': [[1.0, 2.0]]})

    def test_a_rock_the_outline_placed_in_the_sector_counts(self):
        structure = {'nodes': {'node': {'kind': 'SECTOR'}}, 'legacy': {}, 'legacyRocks': {'rock-subject': 'node'}}
        rocks._cache['w'] = (0.0, ({}, {'rock-subject': {'rock-key'}}, {'rock-key': ('non_sketch', [5.0, 6.0])}, set(), {}))
        self.addCleanup(rocks._cache.pop, 'w', None)
        self.assertEqual(rocks.for_subjects(None, 'w', structure, ['node'], clock=lambda: 1.0), {'node': [[5.0, 6.0]]})


class ASectorsOwnFittedLabel(unittest.TestCase):
    def test_qualifies_only_from_a_fitted_sheet_within_the_bar_with_its_offset(self):
        sketch = (rocks.FROM_SKETCH,)
        self.assertEqual(rocks.label_target(observation(warnings=sketch, metres=40)), [-7.53, 40.3])
        self.assertIsNone(rocks.label_target(observation(warnings=sketch, metres=60)), '60 + 50 > 100')
        self.assertIsNone(rocks.label_target(observation(warnings=(rocks.FROM_SKETCH, rocks.ARRANGEMENT_ONLY), metres=20)))
        self.assertIsNone(rocks.label_target(observation(metres=5)), 'a non-sketch point is the assembler\'s own sectorPoint')

    def test_it_is_the_target_only_when_no_rock_qualifies(self):
        rocks._cache['x'] = (0.0, ({'s-key': {('fitted', (1.0, 2.0))}}, {'s': {'s-key'}}, {}, {'s'}, {'s-key': [9.0, 9.0]}))
        self.addCleanup(rocks._cache.pop, 'x', None)
        self.assertEqual(rocks.for_subjects(None, 'x', None, ['s'], clock=lambda: 1.0), {'s': [[1.0, 2.0]]}, 'its rock first')
        rocks._cache['y'] = (0.0, ({}, {'s': {'s-key'}}, {}, {'s'}, {'s-key': [9.0, 9.0]}))
        self.addCleanup(rocks._cache.pop, 'y', None)
        self.assertEqual(rocks.for_subjects(None, 'y', None, ['s'], clock=lambda: 1.0), {'s': [[9.0, 9.0]]})


class BothAssemblerCallsCarryThem(unittest.TestCase):
    def test_the_climb_and_the_guide_access_finish(self):
        self.assertIn("**({'sectorRocks':rocks} if rocks else {})", inspect.getsource(climb_work))
        self.assertIn("**({'sectorRocks': [list(p) for p in rocks]} if rocks else {})", inspect.getsource(climb_approach_routing))


if __name__ == '__main__':
    unittest.main()
