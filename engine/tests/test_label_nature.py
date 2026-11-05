import unittest

import jsonschema

from rockingest_engine import label_nature as labels


class LabelNature(unittest.TestCase):
    def test_most_pages_decide_and_a_tie_stays_a_place(self):
        answers = [{'name': 'Rocky Heap', 'nature': 'terrain_feature'}, {'name': 'ROCKY HEAP ', 'nature': 'terrain_feature'}, {'name': 'Rocky Heap', 'nature': 'climbing_place'},
                   {'name': 'Even', 'nature': 'terrain_feature'}, {'name': 'Even', 'nature': 'climbing_place'},
                   {'name': 'Crag', 'nature': 'climbing_place'}, {'name': 'Elsewhere', 'nature': 'not_shown'}, {'name': 'Pair & Trio', 'nature': 'several_sectors'}]
        self.assertEqual(labels.terrain_names(answers), {'rocky heap'})

    def test_a_page_not_showing_a_name_says_nothing_about_it(self):
        self.assertEqual(labels.terrain_names([{'name': 'Hill', 'nature': 'not_shown'}, {'name': 'Hill', 'nature': 'terrain_feature'}]), {'hill'})

    def test_the_answer_shape_is_strict(self):
        good = {'labels': [{'name': 'A', 'nature': 'several_sectors', 'parts': ['B', 'C'], 'evidence': 'title'}]}
        jsonschema.validate(good, labels.SCHEMA)
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate({'labels': [{'name': 'A', 'nature': 'sector', 'parts': [], 'evidence': ''}]}, labels.SCHEMA)

    def test_it_changes_nothing_until_answers_have_been_checked(self):
        self.assertFalse(labels.APPLY)
        self.assertEqual(labels.apply(None, {'id': 'unused'}), [])

    def test_the_prompt_names_no_place_from_a_guide(self):
        self.assertNotIn('caos', labels.PROMPT.lower())


if __name__ == '__main__':
    unittest.main()
