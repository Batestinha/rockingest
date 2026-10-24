import json
import unittest

from rockingest_engine.provider import repeated_answer


class RepeatedAnswerTests(unittest.TestCase):
    def test_exact_repeat_of_an_answer_is_collapsed(self):
        answer = json.dumps({'checks': [], 'findings': [{'target': 'entity:a'}]})
        self.assertEqual(json.loads(repeated_answer(answer + answer)), json.loads(answer))
        self.assertEqual(json.loads(repeated_answer(answer + '\n' + answer + '\n')), json.loads(answer))
        for copies in (3, 4, 12):
            with self.subTest(copies=copies):
                self.assertEqual(repeated_answer(('\n '+answer+' \n')*copies), answer)

    def test_valid_or_differing_output_is_left_alone(self):
        self.assertEqual(repeated_answer('""'), '""')
        self.assertEqual(repeated_answer('{"a":1}'), '{"a":1}')
        self.assertEqual(repeated_answer('{"a":1}{"a":2}'), '{"a":1}{"a":2}')
        for text in ('{"a":1}{"a":1}{"a":2}', '{"a":1}{"a":1}{"a":',
                     '{"a":1}{"a":1} extra', '{"a":1}{ "a":1}', '1 11'):
            self.assertEqual(repeated_answer(text), text)


if __name__ == '__main__':
    unittest.main()
