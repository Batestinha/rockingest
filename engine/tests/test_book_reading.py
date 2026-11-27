import datetime
import inspect
import unittest
import unittest.mock

from rockingest_engine import book_reading as books


def row(minutes, age=60, reading=None, closed=True):
    return {'id': str(minutes), 'display_name': f'{minutes}.pdf', 'version_id': str(minutes), 'first_page_id': f'page-{minutes}',
            'capture_closed': closed, 'reading_version': reading,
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
        archive = {**row(0), 'first_page_id': None}
        self.assertFalse(books._due([archive, row(1, reading=books.READING_VERSION)]))
        self.assertTrue(books._due([archive, row(1)]))
        self.assertFalse(books._due([row(0), {**archive, 'capture_closed': False}]))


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


class Script:
    """A database that answers book_reading.maintain's statements from a small table of units and sources."""
    def __init__(self, units=(), existing=False, attachments=()):
        self.units, self.existing, self.attachments, self.settled, self.rows = list(units), existing, set(attachments), [], None

    def execute(self, sql, params=()):
        if 'SELECT paused' in sql:
            self.rows = [{'paused': False}]
        elif 'workflow_id IS NULL AND (retry_at IS NULL OR retry_at<=now())' in sql:  # a due retry counts (train 18)
            self.rows = self.units
        elif 'FROM sources WHERE id=ANY' in sql:
            self.rows = [{'id': i} for i in params[0] if i not in self.attachments]
        elif sql.lstrip().startswith('UPDATE units SET receipt'):
            self.settled.append(params[1])
            self.rows = []
        elif "error_code IS NULL LIMIT 1" in sql:
            self.rows = []
        elif 'input_key=%s' in sql:
            self.rows = [{'?column?': 1}] if self.existing else []
        else:
            self.rows = []
        return self

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


class OneReadingNeverLoops(unittest.TestCase):
    """bbbf6678, 2026-11-19: Cabo's attachment "topo" got a book reading of its own; once it waited, maintain
    restarted it from attempt 0 every pass and recovery re-ran it every 1.6 min, its results thrown away."""

    def maintain(self, db):
        from unittest.mock import patch
        with patch.object(books, 'PUBLISH_REGIONS', False), patch.object(books, 'batches', return_value=[[row(0)]]), \
                patch.object(books, '_start') as start, patch.object(books, 'add_unit', return_value='new-unit') as add, \
                patch.object(books, 'audit'):
            books.maintain(db)
        return start, add

    def test_a_reading_already_waiting_or_failing_is_left_to_its_own_retry(self):
        start, add = self.maintain(Script(existing=True))
        start.assert_not_called()
        add.assert_not_called()

    def test_a_new_upload_is_read(self):
        start, _ = self.maintain(Script())
        start.assert_called_once_with(unittest.mock.ANY, 'new-unit', 0)

    def test_a_reading_of_only_a_guide_s_attachments_ends_with_a_receipt_and_never_runs(self):
        db = Script(units=[{'id': 'u1', 'attempt': 19, 'input': {'sourceIds': ['topo']}}], existing=True, attachments={'topo'})
        start, _ = self.maintain(db)
        self.assertEqual(db.settled, ['u1'])
        start.assert_not_called()

    def test_batches_leave_attachments_out(self):
        seen = []

        class Recording(Db):
            def execute(self, sql, params=()):
                seen.append((sql, params))
                return self
        books.batches(Recording([]))
        self.assertIn('scope IS DISTINCT FROM', seen[0][0])
        self.assertEqual(seen[0][1], ('attachment',))


if __name__ == '__main__':
    unittest.main()
