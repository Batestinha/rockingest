import copy
import unittest

from rockingest_engine import semantics, source_context


def row(ordinal, path=(), role='general', text=True):
    return {'id': str(ordinal), 'ordinal': ordinal, 'section': {'path': list(path), 'role': role},
            'has_text': text}


class GeographicContextTests(unittest.TestCase):
    def test_overview_retrieves_distant_named_sections_and_full_ancestor_evidence(self):
        target = {'id': '7', 'text': 'Espinhaço, Boulder Azul and Cascata have different conditions.'}
        rows = [row(1, role='welcome'), *[row(i) for i in range(2, 110)],
                row(331, ['Forte do Espinhaço'], 'area'),
                row(356, ['Forte do Espinhaço', 'Espinhaço'], 'sector'),
                row(450, ['Casa da Pirolita'], 'area'),
                row(455, ['Casa da Pirolita', 'Ponta Atlântida'], 'sector'),
                row(473, ['Casa da Pirolita', 'Ponta Atlântida', 'Boulder Azul'], 'climbing', False),
                row(150, ['Farol Norte'], 'area'), row(180, ['Farol Norte', 'Praia da Ursa'], 'sector'),
                row(211, ['Farol Norte', 'Praia da Ursa', 'Cascata'], 'climbing', False),
                row(250, ['Farol Sul'], 'area'), row(260, ['Farol Sul', 'Praia Louriçal'], 'sector'),
                row(287, ['Farol Sul', 'Praia Louriçal', 'Cascata'], 'climbing')]
        before = copy.deepcopy(rows)
        ordered = source_context.guidebook_context_order(rows, target, {'path': []}, 7)
        first = {r['ordinal'] for r in ordered[:12]}
        self.assertTrue({1, 331, 356, 450, 455, 150, 180, 250, 260, 287} <= first)
        self.assertNotIn('7', [r['id'] for r in ordered])
        self.assertFalse(any(not r['has_text'] for r in ordered))
        self.assertEqual(rows, before, 'retrieval must not alter the reviewed outline')

    def test_image_work_gets_containing_area_even_without_transcribed_image_text(self):
        target = {'id': '500', 'text': ''}
        rows = [row(1, role='welcome'), row(100, ['Outer area'], 'area'),
                row(300, ['Outer area', 'Sector'], 'sector'),
                row(499, ['Outer area', 'Sector', 'Rock'], 'climbing'),
                row(500, ['Outer area', 'Sector', 'Rock'], 'climbing', False),
                *[row(i) for i in range(501, 610)]]
        ordered = source_context.guidebook_context_order(rows, target,
            {'path': ['Outer area', 'Sector', 'Rock']}, 500)
        self.assertEqual([r['ordinal'] for r in ordered[:4]], [1, 100, 300, 499])

    def test_partial_words_and_single_letter_labels_do_not_select_other_locations(self):
        rows = [row(i) for i in range(1, 100)] + [row(200, ['Roca'], 'area'), row(201, ['A'], 'sector')]
        ordered = source_context.guidebook_context_order(rows,
            {'id': '1', 'text': 'A trip to Rocamadour.'}, {'path': []}, 1)
        self.assertFalse({200, 201} & {r['ordinal'] for r in ordered[:80]})

    def test_prompt_keeps_reviewed_structure_distinct_from_original_citable_text(self):
        parent = {'id': 'parent', 'version_id': 'version', 'number': 1597,
            'text': 'Forte do Espinhaço contains the main wall of Espinhaço.',
            'title': 'Forte do Espinhaço', 'url': 'https://example.org/area', 'sha256': 'a'*64,
            'image_blob': None, 'section': {'path': ['Forte do Espinhaço'], 'role': 'area'}}
        context = source_context.snapshot(parent)
        target = {'id': 'target', 'number': 7, 'title': 'Overview', 'text': 'Espinhaço'}
        prompt = semantics.evidence_prompt({'input': {'context': [context]}}, target)
        self.assertIn('CONTEXT PAGE 1597', prompt)
        self.assertIn('REVIEWED GUIDEBOOK SECTION (retrieval context)', prompt)
        self.assertIn(parent['text'], prompt)
        self.assertIn('not quotations or authority to invent places', prompt)
        self.assertIn('reject skipped supported parents', prompt)
        self.assertNotIn('guidebookSection', parent)


if __name__ == '__main__':
    unittest.main()
