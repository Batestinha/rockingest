"""Sources shows a settled capture with its recorded answer and numbers (16k, 2026-11-21).

A website answering the same way three times, or a file that cannot be read as it is (an archive over the upload limits,
unreadable, or holding no supported document), settles on a weekly probe and records sources.capture_blocked. The source
row's issue for that unit carries the settle, opt-in, so already-loaded strict clients keep working."""
import inspect
import unittest
from datetime import datetime, timezone

from rockingest_engine import views


class FakeDb:
    def __init__(self, rows):
        self.rows, self.calls = rows, []

    def execute(self, sql, params):
        self.calls.append((sql, params))
        return self

    def fetchall(self):
        return self.rows


AT = datetime(2026, 11, 21, 18, 0, tzinfo=timezone.utc)
LIMITS = {'entries': 10_000, 'bytes': 10_000_000_000, 'entry': 4 * 1024 ** 3}


def audit(unit, reason, details=None):
    return {'created_at': AT, 'details': {'unitId': unit, 'kind': 'file', 'reason': reason, 'attempt': 1,
                                          'probeSeconds': 604800, 'source': 'Guias', **({'details': details} if details else {})}}


class CaptureSettledView(unittest.TestCase):
    def test_an_issue_settled_on_its_current_answer_carries_the_settle_and_only_known_numbers(self):
        units = [{'id': 'a', 'error_code': 'archive_too_large'}, {'id': 'b', 'error_code': 'processing_error'},
                 {'id': 'c', 'error_code': 'website_bot_challenge'}, {'id': 'd', 'error_code': 'archive_unreadable'}]
        issues = [{'code': unit['error_code']} for unit in units]
        db = FakeDb([
            audit('a', 'archive_too_large', {'entries': 12_000, 'bytes': 11_000_000_000, 'archiveBytes': 3_000_000_000,
                                             'limits': {**LIMITS, 'other': 1}, 'upload': True, 'path': '/srv/blobs/x'}),
            audit('c', 'website_tls_untrusted'),  # an earlier, different answer: not this issue's settle
            audit('d', 'archive_unreadable', {'entry': 'Guia.pdf', 'exitCode': 8, 'reason': 'needs more memory than allowed; re-pack as zip',
                                              'memoryLimitBytes': 384 * 1024 ** 2}),
        ])
        views.mark_settled_captures(db, 'source', units, issues)
        self.assertEqual(db.calls[0][1][2], ['a', 'c', 'd'], 'only website and file answers are looked up')
        self.assertEqual(issues[0]['settled'], {'at': AT.isoformat(), 'probeSeconds': 604800, 'details': {
            'entries': 12_000, 'bytes': 11_000_000_000, 'archiveBytes': 3_000_000_000, 'limits': LIMITS, 'upload': True}})
        self.assertNotIn('settled', issues[1])
        self.assertNotIn('settled', issues[2], 'settled on another answer')
        self.assertEqual(issues[3]['settled']['details'], {'entry': 'Guia.pdf', 'exitCode': 8,
                         'reason': 'needs more memory than allowed; re-pack as zip', 'memoryLimitBytes': 384 * 1024 ** 2})

    def test_nothing_is_read_without_a_website_or_file_answer(self):
        db = FakeDb([])
        views.mark_settled_captures(db, 'source', [{'id': 'b', 'error_code': 'processing_error'}], [{'code': 'processing_error'}])
        self.assertEqual(db.calls, [])

    def test_an_archive_still_being_extracted_is_a_wait_and_a_settled_file_answer_stays_visible(self):
        self.assertEqual(views.issue_kind('archive_in_progress'), 'wait', 'extraction continues by itself across runs')
        self.assertEqual(views.issue_kind('operator_held:capture_oom_20261121'), 'wait', 'held for its fix, audited')
        self.assertEqual(views.issue_kind('archive_too_large'), 'defect')
        self.assertEqual(views.issue_kind('website_bot_challenge'), 'external')

    def test_the_row_marks_settles_only_when_asked_and_the_warm_rows_ask(self):
        row = inspect.getsource(views.source_row)
        self.assertIn('if capture_details:', row)
        self.assertIn('mark_settled_captures(db, source[\'id\'], errors[:30], progress[\'issues\'])', row)
        self.assertIn('capture_details=True', inspect.getsource(views.warm_overview))


if __name__ == '__main__':
    unittest.main()
