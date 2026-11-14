"""Multipitch catalogue cells retain their scope and native correction authority."""
import copy
import unittest
from unittest.mock import patch

from rockingest_engine import interpretation as engine, knowledge as k
from rockingest_engine.db import connect
from test_interpretation_v2 import sample, InterpretationPersistenceTests as Helpers


def table_sample(grade='A0/7a, 6a,V+,III, IV', kind='Multipitch'):
    packet, graph = sample()
    packet['anchors'][0]['text'] = (
        '#: 3 | Sub Sector: Example sector | Wall: Example cliff | Route Name: Example | Grade: '
        + grade + ' | Type: ' + kind)
    graph['entities'][0].update(kind='cliff', name='Example cliff', label='')
    graph['entities'][1].update(kind='route', name='Example')
    graph['claims'][0].update(sourceField='Grade', value=grade)
    return packet, graph


class GradeScopeTests(unittest.TestCase):
    def defects(self, packet, graph):
        return [f for f in k.validate(graph, packet) if f['code']=='pitch_grade_sequence_on_route']

    def test_literal_pitch_sequence_is_not_an_overall_route_grade(self):
        packet, graph = table_sample()
        original = copy.deepcopy(graph)
        issues = self.defects(packet, graph)
        self.assertEqual([(f['target'], f['property']) for f in issues], [('claim:grade3', 'field')])
        self.assertEqual(issues[0]['evidence'], ['t1'])
        self.assertEqual(graph, original)

    def test_selecting_first_or_hardest_pitch_does_not_establish_an_overall_grade(self):
        for value in ('A0/7a', '6a', 'V+'):
            packet, graph = table_sample()
            graph['claims'][0]['value'] = value
            self.assertTrue(self.defects(packet, graph), value)

    def test_sequence_cannot_be_misrepresented_as_overall_grade_alternatives(self):
        packet, graph = table_sample()
        graph['claims'][0].update(value=None, uncertain=True,
            alternatives=[{'value':v,'evidence':['t1']} for v in ('6a','V+')])
        self.assertTrue(self.defects(packet, graph))

    def test_raw_source_cell_retains_exact_sequence_without_creating_pitches(self):
        packet, graph = table_sample()
        graph['claims'][0]['field'] = 'source_attribute'
        self.assertEqual(k.validate(graph, packet), [])
        self.assertEqual(len(graph['entities']), 2)

    def test_single_printed_overall_grade_remains_valid_on_multipitch_route(self):
        packet, graph = table_sample('6a+')
        self.assertEqual(k.validate(graph, packet), [])

    def test_free_aid_slash_is_not_a_pitch_sequence(self):
        packet, graph = table_sample('6c/A0')
        self.assertEqual(k.validate(graph, packet), [])

    def test_semicolon_sequence_has_the_same_scope(self):
        packet, graph = table_sample('6a; V+; IV')
        self.assertTrue(self.defects(packet, graph))

    def test_single_pitch_and_problem_records_are_not_automatically_reclassified(self):
        packet, graph = table_sample(kind='Single')
        self.assertFalse(self.defects(packet, graph))
        packet, graph = table_sample()
        graph['entities'][1]['kind'] = 'problem'
        graph['entities'][0]['kind'] = 'boulder'
        self.assertFalse(self.defects(packet, graph))

    def test_context_row_does_not_change_an_unrelated_claims_scope(self):
        packet, graph = sample()
        extra, _ = table_sample()
        packet['anchors'].append({**extra['anchors'][0], 'id':'other'})
        self.assertFalse(self.defects(packet, graph))

    def test_supported_pitch_grade_retains_its_own_identity(self):
        packet, graph = table_sample()
        graph['entities'][1]['kind'] = 'pitch'
        graph['entities'][0]['kind'] = 'route'
        graph['claims'][0]['value'] = '6a'
        self.assertFalse(self.defects(packet, graph))


class CompoundGradeScopeTests(unittest.TestCase):
    def defects(self, packet, graph):
        return [f for f in k.validate(graph, packet) if f['code']=='compound_grade_requires_scope']

    def test_image_catalogue_without_type_column_keeps_grade_scope(self):
        packet, graph = table_sample('V+, 6a+', 'Single')
        packet['anchors'][0].update(kind='image', text='', imageSha256='f'*64)
        original = copy.deepcopy(graph)
        issues = self.defects(packet, graph)
        self.assertEqual([(f['target'], f['property']) for f in issues], [('claim:grade3', 'value')])
        self.assertEqual(issues[0]['evidence'], ['t1'])
        self.assertEqual(graph, original)

    def test_single_type_label_cannot_authorize_an_unqualified_sequence(self):
        packet, graph = table_sample('6a, IV;', 'Single')
        self.assertTrue(self.defects(packet, graph))

    def test_selecting_one_grade_cannot_hide_a_conflicting_single_type_cell(self):
        for value in ('6a', 'IV', None):
            packet, graph = table_sample('6a, IV;', 'Single')
            graph['claims'][0].update(value=value, uncertain=value is None,
                alternatives=[{'value':v,'evidence':['t1']} for v in ('6a','IV')] if value is None else [])
            self.assertTrue(self.defects(packet, graph), value)

    def test_compound_values_on_problems_and_pitches_also_need_meaning(self):
        for kind in ('problem', 'pitch'):
            packet, graph = table_sample('6a; 6b', 'Single')
            graph['entities'][1]['kind'] = kind
            graph['entities'][0]['kind'] = 'boulder' if kind=='problem' else 'route'
            self.assertTrue(self.defects(packet, graph), kind)

    def test_attributed_literal_and_explicit_alternatives_are_preserved(self):
        packet, graph = table_sample('6a, 6b', 'Single')
        graph['claims'][0]['field'] = 'source_attribute'
        self.assertEqual(k.validate(graph, packet), [])
        packet['anchors'][0]['text'] = packet['anchors'][0]['text'].replace(
            'Grade: 6a, 6b', 'Grade: 6a or 6b (explicit alternative overall grades)')
        graph['claims'][0].update(field='grade', value=None, uncertain=True,
            note='The source explicitly gives alternative overall grades.',
            alternatives=[{'value':v,'evidence':['t1']} for v in ('6a','6b')])
        self.assertEqual(k.validate(graph, packet), [])

    def test_single_slash_and_decimal_readings_are_not_reclassified(self):
        for value in ('6a+', 'IV+', '6c/A0', '5,10a', '5,5'):
            packet, graph = table_sample(value, 'Single')
            self.assertEqual(self.defects(packet, graph), [], value)


class GradeScopePersistenceTests(unittest.TestCase):
    setUpClass = classmethod(lambda cls: Helpers.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: Helpers.tearDownClass.__func__(cls))
    setUp = Helpers.setUp
    tearDown = Helpers.tearDown
    fixture = Helpers.fixture
    execute = Helpers.execute
    next_work = Helpers.next_work
    accepted = Helpers.accepted

    def legacy(self):
        with patch('test_interpretation_v2.sample', side_effect=table_sample), \
                patch.object(k, 'pitch_grade_cells', return_value=[]), \
                patch.object(k, 'compound_grade_value', return_value=False):
            identifier, work, packet, graph = self.fixture()
            self.assertEqual(self.execute(work, graph)['validation'], [])
            review = self.next_work(identifier)
            self.execute(str(review['id']), self.accepted(review))
        return identifier, packet, graph

    def test_automatic_contract_adoption_withholds_bad_grade_and_retains_native_history(self):
        identifier, packet, graph = self.legacy()
        with connect() as db:
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()
            self.assertEqual(row['state'], 'complete')
            self.assertTrue(db.execute("SELECT 1 FROM facts WHERE version_id=%s AND field='grade' AND ready", (row['version_id'],)).fetchone())
            revisions = db.execute('SELECT * FROM interpretation_revisions WHERE interpretation_id=%s ORDER BY id', (identifier,)).fetchall()
            checks = db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target', (identifier,)).fetchall()
            engine.refresh_contract(db, row['version_id'])
            updated = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()
            self.assertEqual(updated['state'], 'repairing')
            self.assertEqual(updated['revision_id'], row['revision_id'])
            self.assertEqual(engine.graph_for(db, updated), graph)
            self.assertEqual(revisions, db.execute('SELECT * FROM interpretation_revisions WHERE interpretation_id=%s ORDER BY id', (identifier,)).fetchall())
            self.assertEqual(checks, db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target', (identifier,)).fetchall())
            self.assertFalse(db.execute("SELECT 1 FROM facts WHERE version_id=%s AND field='grade' AND ready", (row['version_id'],)).fetchone())
            self.assertTrue(db.execute("SELECT 1 FROM facts WHERE version_id=%s AND field='name' AND ready", (row['version_id'],)).fetchone())
            pending = db.execute("SELECT * FROM units WHERE input->>'rootId'=%s AND receipt IS NULL", (identifier,)).fetchall()
            self.assertEqual(len(pending), 1)
            self.assertEqual(pending[0]['kind'], 'repair_interpretation')
            self.assertIn('pitch_grade_sequence_on_route', {f['code'] for f in pending[0]['input']['findings']})
            engine.refresh_contract(db, row['version_id'])
            self.assertEqual(pending, db.execute("SELECT * FROM units WHERE input->>'rootId'=%s AND receipt IS NULL", (identifier,)).fetchall())

    def test_native_patch_and_independent_review_release_literal_cell_under_correct_field(self):
        identifier, _, graph = self.legacy()
        with connect() as db:
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()
            engine.refresh_contract(db, row['version_id'])
        repair = self.next_work(identifier)
        delta = {'baseRevision':repair['input']['revisionId'],
            **{'upsert'+name.title():[] for name in k.COLLECTIONS},
            **{'remove'+name.title():[] for name in k.COLLECTIONS}}
        delta['upsertClaims'] = [{**graph['claims'][0], 'field':'source_attribute'}]
        self.assertEqual(self.execute(str(repair['id']), delta)['validation'], [])
        review = self.next_work(identifier)
        self.assertEqual(review['kind'], 'review_interpretation')
        with connect() as db:
            self.assertFalse(db.execute("SELECT 1 FROM facts WHERE version_id=%s AND field='source_grade' AND ready", (row['version_id'],)).fetchone())
        self.execute(str(review['id']), self.accepted(review))
        with connect() as db:
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()['state'], 'complete')
            fact = db.execute("SELECT value FROM facts WHERE version_id=%s AND field='source_grade' AND ready AND NOT superseded", (row['version_id'],)).fetchone()
            self.assertEqual(fact['value'], graph['claims'][0]['value'])
            self.assertFalse(db.execute("SELECT 1 FROM facts WHERE version_id=%s AND field='grade' AND ready", (row['version_id'],)).fetchone())

    def test_accepting_all_checks_cannot_bypass_structural_grade_scope(self):
        with patch('test_interpretation_v2.sample', side_effect=table_sample):
            identifier, work, _, graph = self.fixture()
        self.assertTrue(self.execute(work, graph)['validation'])
        review = self.next_work(identifier)
        self.execute(str(review['id']), self.accepted(review))
        with connect() as db:
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()
            self.assertEqual(row['state'], 'repairing')
            self.assertFalse(db.execute("SELECT 1 FROM facts WHERE version_id=%s AND field='grade' AND ready", (row['version_id'],)).fetchone())

    def test_legacy_single_label_is_reopened_without_overwriting_native_evidence(self):
        fixture = lambda: table_sample('6a, IV;', 'Single')
        with patch('test_interpretation_v2.sample', side_effect=fixture), \
                patch.object(k, 'compound_grade_value', return_value=False):
            identifier, work, _, graph = self.fixture()
            self.assertEqual(self.execute(work, graph)['validation'], [])
            review = self.next_work(identifier)
            self.execute(str(review['id']), self.accepted(review))
        with connect() as db:
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()
            self.assertEqual(row['state'], 'complete')
            checks = db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target', (identifier,)).fetchall()
            engine.refresh_contract(db, row['version_id'])
            self.assertEqual(checks, db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target', (identifier,)).fetchall())
            self.assertEqual(engine.graph_for(db, row), graph)
            self.assertFalse(db.execute("SELECT 1 FROM facts WHERE version_id=%s AND field='grade' AND ready", (row['version_id'],)).fetchone())
        repair = self.next_work(identifier)
        self.assertEqual(repair['kind'], 'repair_interpretation')
        self.assertIn('compound_grade_requires_scope', {f['code'] for f in repair['input']['findings']})
