"""Status and upkeep loops recompute a source only when what they read of it changed."""
import unittest
from unittest.mock import patch

from rockingest_engine import auto_publish, workflows


class Rows:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows


class Db:
    def __init__(self, rows):
        self.rows = rows

    def execute(self, *_):
        return Rows(self.rows)

    def commit(self):
        pass


class AutoPublishTests(unittest.TestCase):
    def setUp(self):
        auto_publish._checked.clear()

    def test_an_unchanged_source_is_not_read_again_until_it_changes_or_is_due(self):
        db = Db([{'id': 'v1', 'source_id': 's1'}])
        tokens = {'v1': 'a'}
        with patch.object(auto_publish, 'version_tokens', side_effect=lambda _db, ids, reuse=False: {i: tokens[i] for i in ids}), \
                patch.object(auto_publish, 'clean_facts', return_value=[]) as clean:
            auto_publish.maintain(db)
            auto_publish.maintain(db)
            self.assertEqual(clean.call_count, 1, 'nothing changed, nothing to read')
            tokens['v1'] = 'b'
            auto_publish.maintain(db)
            self.assertEqual(clean.call_count, 2, 'a change is read on the next pass')
            due = auto_publish.time.monotonic() + auto_publish.RECHECK_SECONDS + 1
            with patch.object(auto_publish.time, 'monotonic', return_value=due):
                auto_publish.maintain(db)
            self.assertEqual(clean.call_count, 3, 'the safety-net check still runs once due')

    def test_a_source_that_published_is_read_again_for_its_next_batch(self):
        db = Db([{'id': 'v1', 'source_id': 's1'}])
        with patch.object(auto_publish, 'version_tokens', return_value={'v1': 'a'}), \
                patch.object(auto_publish, 'clean_facts', side_effect=[[{'id': 1}], []]) as clean, \
                patch.object(auto_publish, 'deliver', return_value='r1'), patch.object(auto_publish, 'audit'):
            auto_publish.maintain(db)
            auto_publish.maintain(db)
            self.assertEqual(clean.call_count, 2)


class SettledSourceTests(unittest.TestCase):
    def setUp(self):
        workflows._settled_checked.clear()
        workflows._settled_tokens.clear()

    def test_a_settled_source_is_prepared_again_only_when_its_token_changes_or_is_due(self):
        db = Db([{'id': 'v1', 'settled': True}])
        tokens = {'v1': 'a'}
        prepared = []
        clock = [1000.0]
        with patch.object(workflows, '_version_tokens', side_effect=lambda _db, ids: {i: tokens[i] for i in ids}), \
                patch.object(workflows, 'schedule_next', side_effect=lambda _db, version: prepared.append(version)), \
                patch('rockingest_engine.throughput.record_pages'), \
                patch.object(workflows.time, 'monotonic', side_effect=lambda: clock[0]):
            workflows.maintain_interpretations(db)
            self.assertEqual(len(prepared), 1, 'the first check prepares it')
            clock[0] += workflows.SETTLED_RECHECK_SECONDS + 1
            workflows.maintain_interpretations(db)
            self.assertEqual(len(prepared), 1, 'unchanged after the recheck interval: only the token is compared')
            tokens['v1'] = 'b'
            clock[0] += workflows.SETTLED_RECHECK_SECONDS + 1
            workflows.maintain_interpretations(db)
            self.assertEqual(len(prepared), 2, 'a change prepares it again')
            clock[0] += workflows.SETTLED_FULL_RECHECK_SECONDS + 1
            workflows.maintain_interpretations(db)
            self.assertEqual(len(prepared), 3, 'the full safety-net preparation still runs once due')


if __name__ == '__main__':
    unittest.main()
