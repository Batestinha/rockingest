import datetime
import inspect
import unittest

from rockingest_engine import book_reading as books


def row(minutes, age=60, reading=None, closed=True):
    return {'id': str(minutes), 'display_name': f'{minutes}.pdf', 'version_id': str(minutes), 'capture_closed': closed, 'reading_version': reading,
            'created_at': datetime.datetime(2026, 11, 2, 21, 0) + datetime.timedelta(minutes=minutes), 'age': datetime.timedelta(minutes=age)}


class Db:
    def __init__(self, rows):
        self.rows = rows

    def execute(self, *args):
        return self

    def fetchall(self):
        return self.rows


class Batches(unittest.TestCase):
    def test_a_quiet_gap_starts_a_new_upload(self):
        found = books.batches(Db([row(0), row(10), row(24), row(60)]))
        self.assertEqual([[item['id'] for item in batch] for batch in found], [['0', '10', '24'], ['60']])

    def test_due_once_settled_and_captured_with_something_unread(self):
        self.assertTrue(books._due([row(0)]))
        self.assertFalse(books._due([row(0, age=2)]), 'an upload may still be arriving')
        self.assertFalse(books._due([row(0), row(1, closed=False)]))
        self.assertFalse(books._due([row(0, reading=books.READING_VERSION)]))
        self.assertTrue(books._due([row(0, reading=books.READING_VERSION), row(1)]))


class Reading(unittest.TestCase):
    def book(self, stated=True):
        return {'title': 'T', 'parts': [{'file': 'a', 'area': None}],
                'region': {'name': 'Some Range', 'kind': 'mountain_range', 'stated': stated, 'evidence': 'Range' if stated else ''}}

    def test_every_file_exactly_once(self):
        books.check({'books': [self.book()]}, ['a'])
        for files in (['a', 'b'], []):
            with self.assertRaises(ValueError):
                books.check({'books': [self.book()]}, files)

    def test_a_stated_region_is_never_replaced_by_a_municipality(self):
        fail = lambda *_: self.fail('no lookup is needed')
        self.assertEqual(books.resolve(self.book(), [[1, 2]], locate=fail)['name'], 'Some Range')

    def test_an_unstated_region_falls_back_on_the_municipality_its_places_are_in(self):
        seen = []
        region = books.resolve(self.book(False), [[1, 2], [3, 4], [5, 6]], locate=lambda x, y: seen.append((x, y)) or 'Town')
        self.assertEqual((region['name'], region['kind'], region['agentName'], seen), ('Town', 'municipality', 'Some Range', [(3, 4)]))

    def test_the_agent_judgement_stands_when_nothing_can_be_looked_up(self):
        self.assertEqual(books.resolve(self.book(False), [], locate=lambda *_: self.fail('no places'))['name'], 'Some Range')
        self.assertEqual(books.resolve(self.book(False), [[1, 2]], locate=lambda *_: None)['name'], 'Some Range')

    def test_a_region_another_book_states_is_kept_over_a_municipality(self):
        region = books.resolve(self.book(False), [[1, 2]], {'some range'}, lambda *_: self.fail('no lookup is needed'))
        self.assertEqual(region['name'], 'Some Range')
        self.assertEqual(books.resolve(self.book(False), [[1, 2]], {'another range'}, lambda *_: 'Town')['name'], 'Town')

    def test_nothing_names_a_particular_book(self):
        source = inspect.getsource(books)
        for printed in ('Sintra', 'Cascais', 'Malveira', 'Portugal'):
            self.assertNotIn(printed, source)


if __name__ == '__main__':
    unittest.main()
