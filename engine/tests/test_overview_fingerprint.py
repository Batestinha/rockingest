"""19j (2026-11-22): the Sources overview fingerprint reads the token change log instead of every fact and unit, while
fdd22e's fast path still moves a row on the next watch round; the parser summary is kept per version for 10 minutes."""
import unittest
from unittest.mock import patch

import test_engine as fixtures
from rockingest_engine import parser_progress, token_changes, views
from rockingest_engine.db import connect, add_unit, uid, audit


class TheFingerprint(unittest.TestCase):
    setUpClass = classmethod(lambda cls: fixtures.PersistenceTests.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: fixtures.PersistenceTests.tearDownClass.__func__(cls))
    setUp = fixtures.PersistenceTests.setUp
    source = fixtures.PersistenceTests.source
    ready_fact = fixtures.PersistenceTests.ready_fact

    def parts(self, db, version):
        db.commit()
        return views.source_fingerprint_parts(db, [version])[str(version)]

    def test_a_marked_write_moves_churn_and_the_fast_path_moves_stable(self):
        source, fact = self.ready_fact()
        version = str(fact['version_id'])
        with connect() as db:
            self.assertTrue(token_changes.installed(db), 'migration_069 is installed in the test database')
            before = self.parts(db, version)
            # A fact-only change (marked by the facts trigger) is churn: the row refreshes within CHURN_REBUILD_SECONDS.
            db.execute('UPDATE facts SET ready=NOT ready WHERE id=%s', (fact['id'],))
            marked = self.parts(db, version)
            self.assertEqual(marked[0], before[0], 'a fact-only change leaves the stable part')
            self.assertNotEqual(marked[1], before[1], 'and moves the churn part')
            # A write to a table no token reads moves nothing.
            audit(db, None, 'test.unrelated', version, {})
            self.assertEqual(self.parts(db, version), marked)
            # The fast path: an open unit's error code (issues, website / file blocks) is stable, shown on the next round.
            unit = add_unit(db, version, 'repair_interpretation', uid(), {})
            opened = self.parts(db, version)
            self.assertNotEqual(opened[0], marked[0], 'a newly open unit (processing) is stable')
            db.execute("UPDATE units SET error_code='processing_error', retry_at=now()+interval '5 minutes' WHERE id=%s", (unit,))
            failing = self.parts(db, version)
            self.assertNotEqual(failing[0], opened[0], 'an issue appearing is stable')
            # Retry bookkeeping alone (attempt) is churn.
            db.execute('UPDATE units SET attempt=attempt+1 WHERE id=%s', (unit,))
            bumped = self.parts(db, version)
            self.assertEqual(bumped[0], failing[0])
            self.assertNotEqual(bumped[1], failing[1])
            # In progress / Done: the version's own fields are stable.
            db.execute('UPDATE versions SET complete_at=now() WHERE id=%s', (version,))
            self.assertNotEqual(self.parts(db, version)[0], bumped[0])
            db.rollback()

    def test_before_the_change_log_the_full_read_stands(self):
        source, fact = self.ready_fact()
        version = str(fact['version_id'])
        with connect() as db:
            with patch.object(token_changes, 'markers', return_value=None):
                full = views.source_fingerprint_parts(db, [version])
            self.assertEqual(full, views._fingerprint_parts_full(db, [version]))
            db.rollback()

    def test_the_climb_work_churn_stays_in_the_marker_path(self):
        import inspect
        source = inspect.getsource(views.source_fingerprint_parts)
        self.assertIn('token_changes.markers', source)
        self.assertNotIn('hashtext(f.fact_sha256)', source, 'no per-fact read on the marker path')
        self.assertIn('FROM climb_work WHERE version_id=v.id', source)


class TheParserNativeCalls(unittest.TestCase):
    """19l: the parser summary's native-call counts read only the observation units (not every called unit's input)."""
    def test_it_is_driven_from_the_observation_units(self):
        import inspect
        source = inspect.getsource(parser_progress._snapshot)
        self.assertIn('FROM units u JOIN agent_attempts a ON a.unit_id=u.id', source)
        self.assertIn('WHERE u.kind=ANY(%s)', source)
        self.assertIn('u.version_id=%s AND e.version_id=%s', source)
        self.assertNotIn('FROM agent_attempts a JOIN units u', source)
        self.assertEqual(parser_progress.OBSERVATION_KINDS, ('parser_observe', 'parser_verify_observation'))


class TheParserSummary(unittest.TestCase):
    def setUp(self):
        parser_progress._kept.clear()

    tearDown = setUp

    def test_a_version_summary_is_kept_for_ten_minutes(self):
        calls = []
        clock = [1000.0]
        with patch.object(parser_progress, '_snapshot', side_effect=lambda db, v: calls.append(v) or {'v': v, 'n': len(calls)}):
            first = parser_progress.snapshot(None, 'v1', clock=lambda: clock[0])
            clock[0] += parser_progress.SNAPSHOT_SECONDS - 1
            self.assertEqual(parser_progress.snapshot(None, 'v1', clock=lambda: clock[0]), first)
            self.assertEqual(calls, ['v1'])
            clock[0] += 2
            self.assertNotEqual(parser_progress.snapshot(None, 'v1', clock=lambda: clock[0]), first)
            self.assertEqual(calls, ['v1', 'v1'])
            parser_progress.snapshot(None, None)
            parser_progress.snapshot(None, None)
            self.assertEqual(calls, ['v1', 'v1', None, None], 'the whole-system summary is never kept')
        self.assertEqual(parser_progress.SNAPSHOT_SECONDS, 600)


if __name__ == '__main__':
    unittest.main()
