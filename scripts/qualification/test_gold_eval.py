import unittest

from gold_eval import score


class GoldEvaluationTests(unittest.TestCase):
    def row(self, field='quality', value='**', **extra):
        return {'id': 'reference', 'path': ['area:Test', 'boulder:A', 'problem:1:Sample'],
                'field': field, 'value': value, **extra}

    def fact(self, field, value):
        return {'field': field, 'value': value, 'subject_key': 'sample', 'path': self.row()['path']}

    def test_literal_star_fields_count_for_recall_and_precision(self):
        for alias in ('quality', 'source_quality', 'source_stars', 'source_rating_stars'):
            result = score([self.row()], [self.fact(alias, '**')])['classes']['quality']
            self.assertEqual((result['found'], result['agree'], result['contradict']), (1, 1, 0), alias)

    def test_a_matching_alias_cannot_hide_a_contradicting_alias(self):
        result = score([self.row()], [self.fact('quality', '**'), self.fact('source_stars', '***')])
        self.assertEqual(result['classes']['quality']['recall'], 1)
        self.assertEqual(result['classes']['quality']['precision'], .5)
        self.assertEqual(result['classes']['quality']['contradict'], 1)

    def test_unrelated_stars_are_not_a_rating(self):
        result = score([self.row()], [self.fact('description', '**'), self.fact('source_difficulty', '**')])
        self.assertEqual(result['classes']['quality']['found'], 0)

    def test_aliased_grade_placeholder_and_contradiction_are_not_ignored(self):
        result = score([self.row('grade', '?', expect='absent')], [self.fact('source_grade', '?')])
        self.assertEqual(result['classes']['grade']['placeholderViolations'], 1)
        result = score([self.row('grade', '6a')], [self.fact('source_grade', '7a')])
        self.assertEqual(result['classes']['grade']['contradict'], 1)

    def test_description_wording_separates_verbatim_paraphrase_and_unsupported_text(self):
        text = 'Start sitting on the left arete, traverse right along the lip and top out above the crack.'
        cases = [(text, 'verbatim'),
                 ('Sit start on the left arete, traverse rightwards along the lip, top out over the crack.', 'paraphrased'),
                 ('Powerful roof climbing on crimps with a dangerous landing onto boulders below.', 'unsupported')]
        for value, kind in cases:
            result = score([self.row('description', text)], [self.fact('description', value)])['classes']['description']
            self.assertEqual(result['wording'][kind], 1, kind)
            self.assertEqual(result['wording']['compared'], 1)
            self.assertEqual(result['precision'], 0 if kind == 'unsupported' else 1, kind)
        result = score([self.row('description', text)], [self.fact('description', cases[2][0]), self.fact('description', text)])
        self.assertEqual(result['classes']['description']['wording']['verbatimRate'], 1, 'The closest description is compared')
        unsupported = score([self.row('description', text)], [self.fact('description', cases[2][0])])['failures']
        self.assertEqual([f['kind'] for f in unsupported], ['missing', 'description_unsupported'])
        self.assertNotIn('crimps', str(unsupported[-1]))

    def test_parent_uses_current_verified_ancestry_without_rewriting_citations(self):
        row = self.row('parent', 'area:Test')
        fact = self.fact('name', 'Sample')
        fact['path'] = fact['path'][1:]
        self.assertEqual(score([row], [fact])['classes']['parent']['found'], 0)
        fact['parentPath'] = row['path']
        self.assertEqual(score([row], [fact])['classes']['parent']['found'], 1)
        self.assertEqual(fact['path'], row['path'][1:])
        fact.update(path=row['path'], parentPath=['area:Elsewhere', *row['path'][1:]])
        self.assertEqual(score([row], [fact])['classes']['parent']['found'], 0)


if __name__ == '__main__':
    unittest.main()
