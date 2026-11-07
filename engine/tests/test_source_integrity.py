import itertools
import unittest
from unittest.mock import patch

from rockingest_engine import parent_claims, source_integrity, place_positions, linked_maps


class ParentClaims(unittest.TestCase):
    def test_a_physical_parent_survives_broad_context_in_every_order(self):
        rows = [{'subject_key': child, 'parent_key': parent} for child, parent in
                [('rock', 'sector'), ('sector', 'area'), ('climb', 'sector'), ('climb', 'rock'), ('climb', 'area')]]
        for order in itertools.permutations(rows):
            self.assertEqual(parent_claims.resolve(order)['climb'], 'rock')

    def test_conflicting_branches_and_cycles_are_not_resolved_by_order(self):
        rows = [{'subject_key': child, 'parent_key': parent} for child, parent in
                [('a', 'sector'), ('b', 'sector'), ('climb', 'a'), ('climb', 'b')]]
        self.assertNotIn('climb', parent_claims.resolve(rows))
        self.assertEqual(parent_claims.resolve([{'subject_key': 'a', 'parent_key': 'b'},
                                               {'subject_key': 'b', 'parent_key': 'a'}]), {})

    def test_a_withdrawn_relationship_no_longer_participates(self):
        self.assertEqual(parent_claims.resolve([{'subject_key': 'climb', 'parent_key': 'sector'}]), {'climb': 'sector'})


class RetiredGuesses(unittest.TestCase):
    def test_parent_repair_distinguishes_proximity_from_actual_guide_structure_and_rereading(self):
        fact = {'recipe': 'source-guide-v1', 'field': 'subject_relation', 'value': {}}
        for origin in ['sector:rock', 'tree:rock', 'current:subject', 'nearby-sector']:
            self.assertTrue(source_integrity.unsupported({**fact, 'origin_key': 'guide:subject_relation:' + origin}))
        for origin in ['parent', 'reread:rock', 'ground:rock', 'region-parent', 'region-parent:serra']:
            self.assertFalse(source_integrity.unsupported({**fact, 'origin_key': 'guide:subject_relation:' + origin}))

    def test_real_map_fits_are_preserved_and_all_scatter_rules_are_retired(self):
        fact = {'recipe': place_positions.RECIPE, 'field': 'spatial_observation', 'origin_key': 'sketch-position:inferred'}
        for operation in source_integrity.OPERATIONS:
            self.assertTrue(source_integrity.unsupported({**fact, 'value': {'normalization': {'operation': operation}}}))
        for operation in ['printed coordinates only', 'scale bar and north arrow, placed by printed coordinates',
                          'the map the guide links to: A named map']:
            self.assertFalse(source_integrity.unsupported({**fact, 'value': {'normalization': {'operation': operation}}}))
        class NoQueries:
            def execute(self, *args): raise AssertionError('A retired guess must not inspect or mutate records')
        for operation in [place_positions.adopt_into_sectors, place_positions.adopt_orphans, place_positions.state_current_parents]:
            self.assertEqual(operation(NoQueries(), {}), [])
        self.assertEqual(place_positions.fill_unplaced(NoQueries(), {}, {}), [])

    def test_a_sector_landmark_positions_the_sector_only(self):
        class Result:
            def fetchone(self): return None
            def fetchall(self): return []
        class Db:
            def execute(self, *args): return Result()
        marker = ({'id': 'm', 'subject_key': 'sector'}, -8, 39,
                  {'uncertainty': 25, 'method': 'scale bar'}, {'page_id': 'page', 'work_id': 'work'})
        stored = []
        with patch.object(place_positions, 'located_sectors', return_value=[marker]), \
             patch.object(place_positions, 'located_markers', return_value=[]), \
             patch.object(place_positions, '_approved', return_value=True), \
             patch.object(place_positions, '_store', side_effect=lambda db, version, key, *rest: stored.append(key) or key):
            place_positions.derive(Db(), {'id': 'version', 'source_id': 'source'})
        self.assertEqual(stored, ['sector'])

    def test_linked_maps_store_only_the_individually_identified_subjects(self):
        class Result:
            def fetchall(self): return [{'id': 'unit', 'receipt': {'maps': [{'id': 'map', 'name': 'Guide',
                 'markers': [{'name': 'Sector', 'kind': 'sector', 'point': [-8, 39]}]}]}}]
            def fetchone(self): return {'unit_id': 'unit'}
        class Db:
            def execute(self, sql, *args):
                if 'FROM entities' in sql: raise AssertionError('No positions for neighbouring unnamed rocks')
                return Result()
        stored = []
        with patch.object(linked_maps, 'subjects_by_name', return_value={}), \
             patch.object(linked_maps, 'believable', return_value=True), \
             patch.object(linked_maps, 'resolve', return_value='sector'), \
             patch.object(place_positions, '_approved', return_value=True), \
             patch.object(place_positions, '_store', side_effect=lambda db, version, key, *rest: stored.append(key) or key):
            linked_maps.apply(Db(), {'id': 'version', 'source_id': 'source'})
        self.assertEqual(stored, ['sector'])
