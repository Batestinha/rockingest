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


class OneParentEach(unittest.TestCase):
    def claim(self, key, name, label='', children=0, current=False):
        return {'target_key': key, 'target_name': name, 'target_label': label, 'target_children': children, 'current': current}

    def test_the_same_boulder_read_twice_keeps_the_one_the_engine_uses(self):
        claims = [self.claim('f1', 'Boulder F', 'F'), self.claim('f2', 'Boulder F', 'F', children=2, current=True)]
        self.assertEqual(source_integrity.choose_parent(claims), 'f2')
        claims = [self.claim('f1', 'Boulder F'), self.claim('f2', 'Boulder  f', children=3)]
        self.assertEqual(source_integrity.choose_parent(claims), 'f2', 'else the copy holding the climbs')
        self.assertIsNone(source_integrity.choose_parent([self.claim('f1', 'Boulder F'), self.claim('f2', 'Boulder F')]))

    def test_the_topo_label_names_the_boulder_wherever_the_photo_shows_it(self):
        claims = [self.claim('j', 'Boulder J', 'J'), self.claim('piano', 'Piano')]
        # Matador: "J2" printed on the Boulder I photograph is problem 2 of boulder J.
        self.assertEqual(source_integrity.choose_parent(claims, ['J2'], {'piano': 5}), 'j')
        self.assertEqual(source_integrity.choose_parent([self.claim('j', 'Boulder J'), self.claim('piano', 'Piano')], ['J 2']), 'j')

    def test_otherwise_the_boulder_of_the_other_climbs_on_the_same_photo(self):
        claims = [self.claim('a', 'Boulder A'), self.claim('piano', 'Piano')]
        self.assertEqual(source_integrity.choose_parent(claims, ['5'], {'piano': 3, 'bouldera': 1}), 'piano')
        self.assertIsNone(source_integrity.choose_parent(claims, ['5'], {'piano': 2, 'bouldera': 2}), 'a tie says nothing')
        self.assertIsNone(source_integrity.choose_parent(claims, [], {}), 'no topo, no decision')
        self.assertIsNone(source_integrity.choose_parent(claims, ['K3'], {}), 'a label naming neither boulder decides nothing')

    def test_one_letter_is_one_boulder_whatever_a_reading_called_it(self):
        claims = [self.claim('j', 'Boulder J', 'J', children=4, current=True), self.claim('piano', 'Piano', 'J')]
        self.assertEqual(source_integrity.choose_parent(claims, ['1'], {'piano': 9}), 'j')

    def test_placeholder_names_are_not_one_boulder(self):
        claims = [self.claim('u1', 'Unnamed boulder', children=3, current=True), self.claim('u2', 'Unnamed boulder')]
        self.assertIsNone(source_integrity.choose_parent(claims))


class CaptionMentions(unittest.TestCase):
    def test_a_climb_named_only_in_a_photo_caption_is_a_mention(self):
        from rockingest_engine.interpretation_publish import caption_mention
        for fields in [{'name', 'grade', 'climbing_discipline', 'source_photo_caption_climber_pictured'},
                       {'name', 'grade', 'source_caption'}, {'name', 'grade', 'climbing_discipline', 'source_photographed_climber'}]:
            self.assertTrue(caption_mention('problem', fields), fields)

    def test_anything_that_places_describes_labels_or_draws_it_makes_it_a_climb(self):
        from rockingest_engine.interpretation_publish import caption_mention
        caption = {'name', 'grade', 'source_photo_caption_climber_pictured'}
        self.assertFalse(caption_mention('problem', caption | {'description'}))
        self.assertFalse(caption_mention('problem', caption | {'topo_line'}))
        self.assertFalse(caption_mention('problem', caption, parented=True))
        self.assertFalse(caption_mention('problem', caption, labelled=True))
        self.assertFalse(caption_mention('problem', caption, drawn=True))
        self.assertFalse(caption_mention('problem', caption, holds=True))
        self.assertFalse(caption_mention('problem', {'name', 'grade'}), 'no caption, not a caption mention')
        self.assertFalse(caption_mention('boulder', caption))


class NamedMapDots(unittest.TestCase):
    def test_placeholder_names_never_match_a_namesake(self):
        for name in ['Problem 3', 'problem 17', 'Unnamed problem', 'Route 2']:
            self.assertTrue(source_integrity.PLACEHOLDER_NAME.match(name), name)
        for name in ['Izigo', 'Baixa Tensão', 'Problemático', 'Lastra Mobil']:
            self.assertFalse(source_integrity.PLACEHOLDER_NAME.match(name), name)


def _climb(key, sector, label, *, on_boulder=None, pages=('p25',), decided=False, name=None, kind='problem'):
    return {'key': key, 'kind': kind, 'name': name or key, 'source_label': label, 'decided': decided, 'pages': list(pages),
            'parent_key': on_boulder or sector, 'parent_kind': 'boulder' if on_boulder else 'sector', 'grandparent_key': sector if on_boulder else 'area'}


class TableMapTwins(unittest.TestCase):
    """Bosque Encantado, 2026-11-10: the problem table (p25) and the sketch map (p24) each made the same 44 climbs."""
    def test_a_table_climb_and_the_placed_climb_with_its_label_are_one(self):
        pairs = source_integrity.table_twin_pairs([
            _climb('t12', 'bosque', '12', name='Rojões à Penoita'),
            _climb('m12', 'bosque', '12 ', on_boulder='b7', pages=['p24'], name='Rojões a Penoita')])
        self.assertEqual([(p['table'], p['placed'], p['boulder']) for p in pairs], [('t12', 'm12', 'b7')])

    def test_labels_printed_twice_in_a_sector_match_nothing(self):
        # Parque de Merendas prints 1-9 twice on one page: neither copy can be told apart.
        self.assertEqual(source_integrity.table_twin_pairs([
            _climb('t1', 'parque', '1'), _climb('t1b', 'parque', '1'), _climb('m1', 'parque', '1', on_boulder='b1', pages=['p6'])]), [])
        self.assertEqual(source_integrity.table_twin_pairs([
            _climb('t1', 'parque', '1'), _climb('m1', 'parque', '1', on_boulder='b1', pages=['p6']),
            _climb('m1b', 'parque', '1', on_boulder='b2', pages=['p6'])]), [])

    def test_only_within_one_sector_from_different_pages_and_never_over_a_decision(self):
        self.assertEqual(source_integrity.table_twin_pairs([
            _climb('t3', 'bosque', '3'), _climb('m3', 'other', '3', on_boulder='b3', pages=['p24'])]), [])
        self.assertEqual(source_integrity.table_twin_pairs([
            _climb('t3', 'bosque', '3', pages=['p24']), _climb('m3', 'bosque', '3', on_boulder='b3', pages=['p24'])]), [])
        self.assertEqual(source_integrity.table_twin_pairs([
            _climb('t3', 'bosque', '3', decided=True), _climb('m3', 'bosque', '3', on_boulder='b3', pages=['p24'])]), [])
        self.assertEqual(source_integrity.table_twin_pairs([
            _climb('t3', 'bosque', '3'), _climb('m3', 'bosque', '3', on_boulder='b3', pages=['p24'])], {'t3'}), [])
        self.assertEqual(source_integrity.table_twin_pairs([
            _climb('t3', 'bosque', '3', kind='route'), _climb('m3', 'bosque', '3', on_boulder='b3', pages=['p24'])]), [])

    def test_a_placeholder_name_never_replaces_a_printed_one(self):
        self.assertTrue(source_integrity.placeholder_name('Problem 11'))
        self.assertTrue(source_integrity.placeholder_name({'value': 'Unnamed boulder'}))
        self.assertFalse(source_integrity.placeholder_name('Abre as portas meu amor'))
