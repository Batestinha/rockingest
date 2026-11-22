"""Status and upkeep loops recompute a source only when what they read of it changed."""
import unittest
from unittest.mock import patch

from rockingest_engine import auto_publish, workflows


class Rows:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return self.rows[0] if self.rows else None


class Db:
    def __init__(self, rows):
        self.rows = rows

    def execute(self, *_):
        return Rows(self.rows)

    def commit(self):
        pass


class AutoPublishTests(unittest.TestCase):
    def setUp(self):
        # The retired-reviewer reconfirmation runs first in each source's pass; these tests are about the clean batch.
        reconfirm = patch.object(auto_publish, 'reconfirm', return_value=None)
        reconfirm.start(); self.addCleanup(reconfirm.stop)
        # The operation mode names the decisions' note (operation_modes); these tests are about when a source is read.
        reason = patch.object(auto_publish, 'reason', return_value=auto_publish.REASON)
        reason.start(); self.addCleanup(reason.stop)
        # The operation mode decides whose facts a batch approves (operation_modes); these tests are about when it reads.
        mode = patch.object(auto_publish, 'current_mode', return_value='review_doubts')
        mode.start(); self.addCleanup(mode.stop)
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


class TokenWriteGuardTests(unittest.TestCase):
    def setUp(self):
        from rockingest_engine import place_positions
        self.positions = place_positions
        place_positions._token_cache.clear()

    def test_with_the_change_log_a_token_is_read_again_only_after_its_marker_moved(self):
        # 19f (migration_069): per version, the count and last id of its change-log rows.
        positions, marks, reads = self.positions, {'v1': (3, 10), 'v2': (1, 4)}, []
        def read(_db, ids):
            reads.append(sorted(ids))
            return {key: 'token-' + key for key in ids}
        with patch('rockingest_engine.token_changes.markers', side_effect=lambda _db, ids: {k: marks.get(k) for k in ids}), \
                patch.object(positions, '_read_version_tokens', side_effect=read):
            self.assertEqual(positions.version_tokens(None, ['v1', 'v2']), {'v1': 'token-v1', 'v2': 'token-v2'})
            positions.version_tokens(None, ['v1', 'v2'])
            self.assertEqual(reads, [['v1', 'v2'], []], 'no marker moved: both tokens stand')
            marks['v1'] = (4, 12)
            positions.version_tokens(None, ['v1', 'v2'])
            self.assertEqual(reads[-1], ['v1'], 'only the written version is read again')

    def test_a_token_is_read_again_only_after_its_tables_took_a_write(self):
        # Without the change log (before migration_069) the global write counter still guards every token.
        positions, writes, reads = self.positions, [(1, 'r')], []
        def read(_db, ids):
            reads.append(list(ids))
            return {key: 'token-' + key for key in ids}
        with patch('rockingest_engine.token_changes.markers', return_value=None), \
                patch.object(positions, '_token_writes', side_effect=lambda _db: writes[0]), \
                patch.object(positions, '_read_version_tokens', side_effect=read):
            self.assertEqual(positions.version_tokens(None, ['v1']), {'v1': 'token-v1'})
            self.assertEqual(positions.version_tokens(None, ['v1']), {'v1': 'token-v1'})
            self.assertEqual(reads, [['v1'], []], 'no write since: the token stands')
            writes[0] = (2, 'r')
            positions.version_tokens(None, ['v1', 'v2'])
            self.assertEqual(reads[-1], ['v1', 'v2'], 'a write anywhere in its tables reads every token again')
            writes[0] = None
            positions.version_tokens(None, ['v1'])
            self.assertEqual(reads[-1], ['v1'], 'unknown counts read as before')

    def test_the_write_counts_cover_every_table_a_token_reads_and_move_on_a_write(self):
        import time
        import uuid
        from rockingest_engine.db import add_unit, connect, migrate
        migrate()
        with connect() as db:
            before = self.positions._token_writes(db)
        self.assertIsNotNone(before, 'every token table is found in the statistics')
        source, version = str(uuid.uuid4()), str(uuid.uuid4())
        with connect() as db:
            db.execute("INSERT INTO sources(id,identity,kind,display_name) VALUES(%s,%s,'file','Synthetic guide')", (source, source))
            db.execute('INSERT INTO versions(id,source_id,number) VALUES(%s,%s,1)', (version, source))
            add_unit(db, version, 'locate', 'k', {})
        for _ in range(80):  # Postgres publishes a backend's counts within a second or so of it going idle.
            with connect() as db:
                if self.positions._token_writes(db) != before:
                    break
            time.sleep(.25)
        else:
            self.fail('the write never showed in the counts')


if __name__ == '__main__':
    unittest.main()
