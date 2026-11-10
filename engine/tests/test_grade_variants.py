import unittest
from unittest.mock import patch

from rockingest_engine import grade_variants
from rockingest_engine.grade_variants import bare, label_of, plan, printed_after_name


def claim(i, value, page=18, target='', text=''):
    return {'id': i, 'value': value, 'page': page, 'target': target, 'text': text or value}


class GradeVariants(unittest.TestCase):
    """Real cases from 2026-11-10: the owner kept a variant's grade (Karma da Serra 7a+ instead of 7c)."""

    def test_a_printed_stand_start_becomes_its_own_climb(self):
        description = ('Sit start with both hands on platform, traverse right with crack. throw to lip and mantle. '
                       'Stand start swinging from crimps/crack is 7a+')
        overview = {'id': 9, 'page': 14, 'values': ['7b+', '7c', '7a+'],
                    'explanation': 'The sector overview lists Karma da Serra as 7b+ without specifying a start.'}
        result = plan([claim(1, '7c', target='claim:a2-grade'), claim(2, '7a+', target='claim:a2-stand-grade')],
                      description, [overview], 'Karma da Serra')
        self.assertEqual(result['main'], '7c')
        self.assertEqual([(v['label'], v['grade']) for v in result['variants']], [('stand start', '7a+')])
        self.assertEqual([c['id'] for c in result['moved']], [2])
        self.assertEqual([o['id'] for o in result['overview']], [9])

    def test_finish_and_eliminate_variants_keep_their_printed_qualifier(self):
        description = 'Crouch start with jug and straight exit with slopers. Start on 3 and exit on 2 is 6b. Start on 3 and exit on 1 is 7a'
        result = plan([claim(1, 'V+'), claim(2, '6b'), claim(3, '7a')], description, (), 'XS')
        self.assertEqual(result['main'], 'v+')
        self.assertEqual([v['label'] for v in result['variants']], ['start on 3 and exit on 2', 'start on 3 and exit on 1'])
        result = plan([claim(1, '7a'), claim(2, '7b')], 'Start with sidepulls and throw to right aréte. 7b without using pocket on the right for the foot', (), 'Buraco')
        self.assertEqual([v['label'] for v in result['variants']], ['without using pocket on the right for the foot'])

    def test_a_cs_grade_column_is_a_sit_start_variant(self):
        result = plan([claim(1, '6a', 6, 'claim:r0:a9-grau-cs'), claim(2, 'IV', 6, 'claim:r1:a9-grau')], '', (), 'Fritadeira')
        self.assertEqual((result['main'], [(v['label'], v['grade']) for v in result['variants']]), ('iv', [('sit start', '6a')]))

    def test_cs_printed_in_the_grade_cell_is_a_note(self):
        self.assertEqual(bare('CS V6'), ('V6', True))
        self.assertEqual(bare('IVº'), ('IV', False))
        result = plan([claim(1, 'CS V6', 1), claim(2, 'V6', 8)], '', (), 'Problem 55')
        self.assertEqual(([c['id'] for c in result['format']], result['variants'], result['unclear']), ([1], [], []))

    def test_ocr_alone_does_not_assign_a_start_grade(self):
        line = 'fh 12. Rosa negra V4, CS VS (VE se começado na lage mais baixa). 13. Deixa blocar'
        result = plan([claim(1, 'V4', 7), claim(2, 'V5', 7, text=line), claim(3, 'V8', 7, text=line)], '', (), 'Rosa negra')
        self.assertEqual(result['misread'], [])
        self.assertEqual(len(result['deferred']), 3)
        self.assertEqual(result['unclear'], [])
        self.assertEqual(result['variants'], [])
        self.assertIsNone(result['main'])
        self.assertEqual(printed_after_name('Boulder A O 1. Incha -8at xx Sit start', 'Incha'), set())

    def test_text_does_not_disprove_a_separate_image_reading(self):
        for text in ('Example route V2, CS VE.', 'Example route V2, CS V6.'):
            image = {**claim(2, 'V8', text=text), 'citation': {'locator': {'evidenceKind': 'visual'}},
                     'verification_note': 'Image grade reads V8.'}
            result = plan([claim(1, 'V2'), image], name='Example route')
            self.assertEqual((result['misread'], result['unclear'], result['variants']), ([], [], []))
            self.assertEqual(len(result['deferred']), 2)

    def test_conflicting_pages_are_not_ranked_by_claim_count_or_page_order(self):
        for page in (1, 30):
            claims = [claim(1, '8a+', 16), claim(2, '8a', page), claim(3, '8a', page)]
            result = plan(claims, name='Example route')
            self.assertEqual((result['main'], result['overview'], result['unclear']), (None, [], []))
            self.assertEqual([c['id'] for c in result['deferred']], [1, 2, 3])

    def test_deferred_plan_does_not_copy_withdraw_or_deliver_claims(self):
        claims = [{**claim(1, '8a+', 16), 'delivered': True}, {**claim(2, '8a', 17), 'delivered': True}]
        result = plan(claims, name='Example route')
        with patch.object(grade_variants, 'candidates', return_value=[('subject', claims, result)]), \
                patch.object(grade_variants, 'kept_mains', return_value=[]), \
                patch.object(grade_variants, 'restore_variant_names', return_value=[]), \
                patch('rockingest_engine.source_integrity._subject_of', return_value={'subject_id': 'subject'}), \
                patch('rockingest_engine.source_integrity._copy_fact') as copy, \
                patch('rockingest_engine.source_integrity._withdraw_fact') as withdraw, \
                patch('rockingest_engine.source_integrity._deliver_batches') as deliver:
            self.assertEqual(grade_variants.apply(None, {'id': 'version'}), [])
            copy.assert_not_called()
            withdraw.assert_not_called()
            deliver.assert_not_called()

    def test_literal_cs_clause_splits_existing_readings_and_stops_at_next_entry(self):
        line = '14. Example route, V2, CS V6. 15. Other route, V3, CS V8.'
        result = plan([claim(1, 'V2', text=line), claim(2, 'V6', text=line)], name='Example route')
        self.assertEqual((result['main'], [(v['label'], v['grade']) for v in result['variants']]),
                         ('v2', [('sit start', 'V6')]))
        self.assertEqual(result['variants'][0]['sentence'], 'CS V6')
        other = plan([claim(1, 'V2', text=line), claim(2, 'V8')], name='Example route')
        self.assertEqual(other['variants'], [])

    def test_image_reading_note_identifies_existing_cs_grade_without_a_special_claim_id(self):
        main = {**claim(1, 'V2', text='14'), 'verification_note': 'Main grade; the entry also prints CS V6.'}
        variant = {**claim(2, 'V6', text='14'), 'verification_note': 'Printed entry: V2, CS V6.'}
        result = plan([main, variant], name='Example route')
        self.assertEqual((result['main'], [v['grade'] for v in result['variants']]), ('v2', ['V6']))
        self.assertEqual([c['id'] for c in result['moved']], [2])
        self.assertEqual(plan([main], name='Example route')['variants'], [])

    def test_unreadable_or_uncertain_cs_note_does_not_create_a_variant(self):
        for note, uncertain in [('Printed CS VS.', False), ('Printed CS VE.', False),
                                ('Possibly CS V6?', False), ('Printed CS V6.', True)]:
            variant = {**claim(2, 'V6', text='14'), 'verification_note': note, 'uncertain': uncertain}
            self.assertEqual(plan([claim(1, 'V2'), variant], name='Example route')['variants'], [], note)

    def test_noted_cs_grade_is_moved_without_copying_it_back_to_the_main(self):
        result = plan([claim(1, 'V2'), claim(2, 'CS V6')], name='Example route')
        self.assertEqual((result['main'], result['format']), ('v2', []))
        self.assertEqual([(v['label'], v['grade']) for v in result['variants']], [('sit start', 'V6')])

    def test_a_grade_the_description_prints_is_not_a_misreading(self):
        text = 'ssia à la Gardene- 6c+ kkk Startwithbothhandson the aréte and traverse all the way to the right. Sit start with left arête sloper'
        description = 'Start with both hands on the arête and traverse all the way to the right. Sit start with left arête sloper and traverse right is 7b'
        result = plan([claim(1, '7b', 27, 'claim:r0:gR2sit', text), claim(2, '6c+', 27, 'claim:r1:gR2')], description, (), 'Travessia à la Gardene')
        self.assertEqual((result['misread'], result['main']), ([], '6c+'))

    def test_two_grades_and_nothing_printed_to_tell_them_apart_show_no_grade(self):
        result = plan([claim(1, 'V1', 5, 'claim:p-88-grade1'), claim(2, 'V2', 5, 'claim:p-88-grade2')], '', (), 'Portico')
        self.assertEqual((len(result['unclear']), result['main'], result['variants']), (2, None, []))

    def test_an_overview_that_agrees_changes_nothing(self):
        description = 'Crouch start with crimp and pocket. Stand start with nice shoulder hold is 7a+.'
        result = plan([claim(1, '7a+', 12), claim(2, '7c', 12), claim(3, '7c', 16)], description, (), 'Mito')
        self.assertEqual((result['main'], result['overview']), ('7c', []))

    def test_labels(self):
        self.assertEqual(label_of('Stand start swinging from crimps/crack'), 'stand start')
        self.assertEqual(label_of('com progressão nas presas aplatadas Possível início agachado mais em baixo'), 'crouch start')
        self.assertEqual(label_of('Straight exit using left arête/crack'), 'straight exit using left arête/crack')


if __name__ == '__main__':
    unittest.main()
