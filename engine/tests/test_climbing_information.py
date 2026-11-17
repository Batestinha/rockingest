"""Owner/producer parity and source meaning for qualified climbing information."""
import copy
import json
import unittest
from pathlib import Path

import jsonschema

from rockingest_engine import climbing_core as core, climbing_information as information, knowledge as k, semantics
from test_interpretation_v2 import sample


class InformationContractTests(unittest.TestCase):
    def test_timestamp_grammar_matches_the_pinned_owner(self):
        fixtures = json.loads((Path(__file__).with_name('fixtures') / 'climbing-observation-times.json').read_text())
        for fixture in fixtures:
            value = {'schemaVersion': 1, 'key': 'DRYING_TIME', 'valueSchemaVersion': 1,
                     'value': {'observations': [{'text': 'Slow.', 'observedAt': fixture['text']}]}, 'evidence': 'Synthetic'}
            with self.subTest(fixture['text']):
                if fixture['valid']:
                    core.validate_claim('BOULDER', 'characteristic', value)
                else:
                    with self.assertRaises(jsonschema.ValidationError):
                        core.validate_claim('BOULDER', 'characteristic', value)

    def test_every_owner_parity_fixture_has_the_same_producer_result(self):
        fixtures = json.loads((core.DIRECTORY / 'rockexplorer.information-fixtures.json').read_text())
        self.assertGreaterEqual(len(fixtures), 22)
        for fixture in fixtures:
            with self.subTest(fixture['name']):
                if fixture['valid']:
                    core.validate_claim(fixture['kind'], fixture['field'], fixture['value'])
                else:
                    with self.assertRaises((ValueError, jsonschema.ValidationError)):
                        core.validate_claim(fixture['kind'], fixture['field'], fixture['value'])

    def test_types_and_months_are_unique_and_observation_timestamps_are_real(self):
        for key, observation in [
            ('WALL_ANGLE', {'text': 'Slab.', 'types': ['SLAB', 'SLAB']}),
            ('SEASONAL_SUITABILITY', {'text': 'January.', 'months': [1, 1]}),
            ('DRYING_TIME', {'text': 'Slow.', 'observedAt': '2026-02-30T12:00:00Z'}),
        ]:
            with self.subTest(key), self.assertRaises(jsonschema.ValidationError):
                core.validate_claim('BOULDER', 'characteristic', {'schemaVersion': 1,
                    'key': key, 'valueSchemaVersion': 1, 'value': {'observations': [observation]}, 'evidence': 'Synthetic'})

    def test_narrative_fields_derive_from_owner_and_do_not_add_rejected_concepts(self):
        keys = core.narrative_characteristics()
        self.assertEqual(keys['morpho'], 'MORPHO')
        self.assertEqual(keys['start_position'], 'START_POSITION')
        self.assertNotIn('landing', keys)
        for field in (*keys, *information.INFORMATION_FIELDS):
            self.assertIn(field, semantics.FIELDS)
            self.assertEqual(k.CLAIM['properties']['field']['enum'].count(field), 1)
        self.assertNotIn('fall_exposure', semantics.FIELDS)
        self.assertNotIn('ascent_status', semantics.FIELDS)
        self.assertTrue(core.characteristic_applies('CLIFF', 'ROCK_TYPE'))
        self.assertFalse(core.characteristic_applies('REGION', 'ROCK_TYPE'))

    def test_observation_information_never_uses_ingestion_time_as_source_date(self):
        value = {'schemaVersion': 1, 'history': [{'id': 'opening', 'kind': 'OPENED',
            'text': 'Opened in 2021–25.', 'dateText': '2021–25'}]}
        before = copy.deepcopy(value)
        core.validate_claim('ROUTE', 'record_information', value)
        self.assertEqual(value, before)
        self.assertNotIn('from', value['history'][0])
        descent = {'schemaVersion': 1, 'descents': [{'id': 'exit', 'text': 'Descent on the right.'}]}
        core.validate_claim('BOULDER', 'record_information', descent)
        self.assertNotIn('kind', descent['descents'][0])


class NativeInformationTests(unittest.TestCase):
    def test_printed_project_marker_remains_a_grade_and_does_not_become_a_name(self):
        packet, graph = sample()
        packet['anchors'][0]['text'] += ' Grade: Proj.'
        graph['claims'][0]['value'] = 'Proj.'
        self.assertEqual(k.validate(graph, packet), [])
        self.assertTrue(semantics.placeholder('Proj.'))
        self.assertFalse(semantics.placeholder_grade('Proj.'))
        self.assertTrue(semantics.placeholder_grade('??'))

    def test_legacy_text_path_accepts_project_grades_and_enforces_information_scope(self):
        from test_semantics import boulder_s, page, field
        from rockingest_engine.db import uid
        raw, source = boulder_s(), page(12)
        source['text'] += '\nSynthetic supplement: Grade: Proj. Drying time: three days.'
        raw['entities'][1]['facts'] = [field('grade', 'Proj.', 'Grade: Proj.')]
        semantics.compile_graph(raw, source, uid())
        raw['entities'][1]['facts'] = [field('drying_time', 'three days', 'Drying time: three days.')]
        with self.assertRaisesRegex(ValueError, 'extraction_information_on_wrong_subject'):
            semantics.compile_graph(raw, source, uid())
        raw['entities'][0]['facts'] = raw['entities'][1]['facts']
        raw['entities'][1]['facts'] = []
        semantics.compile_graph(raw, source, uid())

    def test_collective_conditions_are_not_climb_characteristics(self):
        packet, graph = sample()
        graph['claims'][0].update(field='drying_time', value='2 or 3 days in winter.')
        packet['anchors'][0]['text'] += ' Drying time: 2 or 3 days in winter.'
        self.assertIn('information_on_wrong_subject', {v['code'] for v in k.validate(graph, packet)})
        graph['claims'][0]['subjectId'] = 'c'
        self.assertEqual(k.validate(graph, packet), [])
        graph['claims'][0].update(subjectId='3', field='source_attribute', sourceField='DRYING TIME')
        self.assertIn('information_on_wrong_subject', {v['code'] for v in k.validate(graph, packet)})

    def test_morpho_is_valid_on_a_problem_and_not_a_boulder(self):
        packet, graph = sample()
        graph['claims'][0].update(field='morpho', value='Long reach for smaller climbers.')
        packet['anchors'][0]['text'] += ' Long reach for smaller climbers.'
        self.assertEqual(k.validate(graph, packet), [])
        graph['claims'][0]['subjectId'] = 'c'
        self.assertIn('information_on_wrong_subject', {v['code'] for v in k.validate(graph, packet)})

    def test_start_finish_reference_requires_a_distinct_same_rock_problem(self):
        packet, graph = sample()
        graph['entities'].append({**graph['entities'][1], 'id': '4', 'name': 'Four', 'label': '4'})
        packet['anchors'][0]['text'] += ' 4. Four. Finish as problem 4.'
        graph['claims'][0].update(field='finish_rule', value='Finish as problem 4.', targetId='4')
        self.assertEqual(k.validate(graph, packet), [])
        for mutation in ('self', 'wrong_kind', 'unknown_rock', 'uncertain'):
            changed = copy.deepcopy(graph)
            if mutation == 'self':
                changed['claims'][0]['targetId'] = '3'
            elif mutation == 'wrong_kind':
                changed['entities'][-1]['kind'] = 'route'
            elif mutation == 'unknown_rock':
                changed['entities'][-1]['parentId'] = None
            else:
                changed['claims'][0]['uncertain'] = True
            with self.subTest(mutation):
                self.assertIn('unsupported_problem_reference', {v['code'] for v in k.validate(changed, packet)})
        graph['claims'][0].update(targetId=None, uncertain=True)
        self.assertNotIn('unsupported_problem_reference', {v['code'] for v in k.validate(graph, packet)})

    def test_publication_binds_source_identity_and_does_not_assert_an_uncertain_link(self):
        claim = {'field': 'finish_rule', 'value': 'Finish as problem 4.', 'targetId': 'graph-4', 'uncertain': False}
        entities = {'graph-4': {'kind': 'problem', 'sourceSubjectId': 'source-4'}}
        before = copy.deepcopy((claim, entities))
        self.assertEqual(information.related_value(claim, entities),
            {'text': 'Finish as problem 4.', 'relatedSourceSubjectId': 'source-4'})
        self.assertEqual((claim, entities), before)
        self.assertIsNone(information.related_value({**claim, 'uncertain': True}, entities))
        self.assertIsNone(information.related_value({**claim, 'targetId': None}, entities))
        self.assertIsNone(information.related_value({**claim, 'field': 'description'}, entities))


if __name__ == '__main__':
    unittest.main()
