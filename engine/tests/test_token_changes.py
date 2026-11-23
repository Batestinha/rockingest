"""A write touching a source version moves that version's change marker and no other's (19f, 2026-11-22; migration_069).

place_positions.version_tokens() kept a token only while none of its tables took ANY write, so under live ingestion every
pass hashed every current version's facts and (source_maps) every map reading's receipt: the largest reader in the
database. Tokens are now read again only for versions a write touched. A missed input would leave a stale token and
positions never recomputed, so every input table is exercised here: an insert, an update and a delete for version V move
V's marker and leave W's alone.
"""
import inspect
import json
import os
import unittest
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from rockingest_engine import db as engine_db, place_positions, source_maps, token_changes

TABLES = ('facts', 'entities', 'source_map_calibrations', 'decisions', 'decision_requests', 'source_entity_bindings',
          'source_subject_identities', 'deliveries', 'units', 'interpretation_units', 'interpretation_runs', 'pages')
MIGRATION = Path(engine_db.__file__).with_name('migration_069.sql').read_text()


class TheMigration(unittest.TestCase):
    def test_every_token_input_table_is_logged(self):
        for table in place_positions.TOKEN_TABLES + ('pages',):
            self.assertIn("('%s'," % table, MIGRATION, table)
        self.assertIn('SELECT 69 WHERE NOT EXISTS', MIGRATION)
        self.assertGreaterEqual(engine_db.SCHEMA_VERSION, 69)

    def test_the_readers_use_the_markers_and_keep_a_full_rehash(self):
        self.assertIn('token_changes.markers(db, stale)', inspect.getsource(place_positions.version_tokens))
        self.assertIn("inputs = cached_input_digest(db, version['id'])", inspect.getsource(source_maps.maintain))
        self.assertEqual(place_positions.FULL_REHASH_SECONDS, 1800)
        self.assertEqual(source_maps.DIGEST_FULL_SECONDS, 1800)


class TheSpreadRechecks(unittest.TestCase):
    """Every version's 30-min recheck fell due in the same minute after a restart (2026-11-22 11:18 and 11:47: ~7 GB/min)."""
    def test_each_version_has_a_fixed_offset_and_the_offsets_spread(self):
        keys = [str(uuid4()) for _ in range(200)]
        offsets = [place_positions.recheck_offset(k) for k in keys]
        self.assertEqual(offsets, [place_positions.recheck_offset(k) for k in keys], 'fixed per version')
        self.assertTrue(all(0 <= o < place_positions.RECHECK_SPREAD_SECONDS for o in offsets))
        buckets = {o * 6 // place_positions.RECHECK_SPREAD_SECONDS for o in offsets}
        self.assertEqual(len(buckets), 6, 'spread over the whole window')

    def test_age_alone_forces_at_most_a_few_rechecks_per_pass(self):
        source = inspect.getsource(place_positions.schedule)
        self.assertIn('POSITIONS_RECHECK_SECONDS + recheck_offset(key)', source)
        self.assertIn('if aged and aged_rechecks >= RECHECKS_PER_PASS:', source)
        self.assertEqual(place_positions.RECHECKS_PER_PASS, 3)
        self.assertIn('FULL_REHASH_SECONDS + recheck_offset(key)', inspect.getsource(place_positions.version_tokens))
        self.assertIn('DIGEST_FULL_SECONDS + recheck_offset(key)', inspect.getsource(source_maps.cached_input_digest))


class _PassDb:
    """Just enough of a connection for place_positions.schedule(): the settings row and the current versions."""
    def __init__(self, versions):
        self.versions = versions

    def execute(self, sql, params=None):
        rows = {'one': {'paused': False}} if 'FROM settings' in sql else {'all': self.versions} if 'FROM versions v JOIN sources' in sql else None
        if rows is None:
            raise AssertionError('unexpected query: ' + sql[:80])

        class Result:
            def fetchone(self):
                return rows.get('one')

            def fetchall(self):
                return rows.get('all')
        return Result()

    def transaction(self):
        import contextlib
        return contextlib.nullcontext()

    def commit(self):
        pass

    def rollback(self):
        pass


class _SchemaDb:
    """A database at the given schema whose to_regclass check finds no log."""
    def __init__(self, schema):
        self.schema = schema

    def execute(self, sql, params=None):
        row = {'name': None} if 'to_regclass' in sql else {'version': self.schema} if 'engine_schema' in sql else None

        class Result:
            def fetchone(self):
                return row
        return Result()

    def transaction(self):
        import contextlib
        return contextlib.nullcontext()


class AMissingLogOnSchema69(unittest.TestCase):
    """A quirk in the check must not silently put live back on the full rehash while 19f looks deployed (sidecar-e7)."""
    def setUp(self):
        token_changes._schema_checked[0] = False

    tearDown = setUp

    def test_is_an_error_and_an_audit_once_per_process(self):
        from unittest.mock import patch
        audits = []
        with patch('rockingest_engine.db.audit', side_effect=lambda *a: audits.append(a)):
            with self.assertLogs(token_changes.__name__, 'ERROR') as logged:
                self.assertFalse(token_changes.installed(_SchemaDb(69)))
            self.assertFalse(token_changes.installed(_SchemaDb(69)))
        self.assertEqual(len(logged.records), 1)
        self.assertIn('schema 69', logged.output[0])
        self.assertEqual([a[2] for a in audits], [token_changes.MISSING])

    def test_before_schema_69_it_is_the_expected_fallback(self):
        from unittest.mock import patch
        with patch('rockingest_engine.db.audit') as audit, patch.object(token_changes.logging.getLogger(token_changes.__name__), 'error') as error:
            self.assertFalse(token_changes.installed(_SchemaDb(68)))
        audit.assert_not_called()
        error.assert_not_called()


class TheFirstPassAfterARestart(unittest.TestCase):
    """A restart empties the positions caches; the first pass re-derived every version at once (2026-11-22 12:02-12:09)."""
    def setUp(self):
        self.versions = [{'id': uuid4(), 'interpretation_state': 'complete' if i >= 5 else 'reading'} for i in range(47)]
        self.passed, self.tokened, self.dispatched = [], [], []
        place_positions._seen.clear()
        place_positions._positions_checked.clear()
        def run(db, version, paused):
            self.passed[-1].append(str(version['id']))
        def tokens(db, ids):
            self.tokened[-1].extend(str(i) for i in ids)
            return {str(i): 't' for i in ids}
        from unittest.mock import patch
        self.patches = [patch.object(place_positions, '_schedule_version', side_effect=run),
                        patch.object(place_positions, '_schedule_settled_version', side_effect=run),
                        patch.object(place_positions, 'version_tokens', side_effect=tokens),
                        patch.object(place_positions, '_human_digest', return_value='h'),
                        patch.object(place_positions, 'dispatch_ready_calibrations',
                                     side_effect=lambda db, version_id, paused: self.dispatched[-1].append(str(version_id))),
                        patch.object(place_positions, 'schedule_unread_map_links'),
                        patch('rockingest_engine.token_changes.prune'),
                        patch('rockingest_engine.sector_access.wake_more', new=set())]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        place_positions._seen.clear()
        place_positions._positions_checked.clear()

    def one_pass(self):
        self.passed.append([]); self.tokened.append([]); self.dispatched.append([])
        place_positions.schedule(_PassDb(self.versions))
        return self.passed[-1]

    def test_pass_one_checks_at_most_twenty_and_every_version_is_checked_within_the_passes_it_needs(self):
        import math
        cap = place_positions.FIRST_CHECKS_PER_PASS
        self.assertEqual(cap, 20)
        first = self.one_pass()
        self.assertEqual(len(first), cap)
        self.assertLessEqual(set(str(v['id']) for v in self.versions[:5]), set(first), 'sources still being read go first')
        self.assertEqual(len(self.tokened[-1]), cap, 'and only their tokens are read')
        self.assertEqual(len(self.dispatched[-1]), len(self.versions) - cap, 'the others keep their calibration dispatch')
        passes = 1
        while len(place_positions._seen) < len(self.versions):
            self.assertLessEqual(len(self.one_pass()), cap)
            passes += 1
        self.assertEqual(passes, math.ceil(len(self.versions) / cap))
        self.assertEqual(sorted(sum(self.passed, [])), sorted(str(v['id']) for v in self.versions), 'each first pass once')
        self.assertEqual(self.one_pass(), [], 'then nothing changed, nothing re-derived')

    def test_a_re_read_is_not_a_first_pass(self):
        while len(place_positions._seen) < len(self.versions):
            self.one_pass()
        dropped = [str(v['id']) for v in self.versions[:25]]
        for key in dropped:  # a failed pass or wake_more: read again next pass, all of them
            place_positions._positions_checked.pop(key)
        self.assertEqual(sorted(self.one_pass()), sorted(dropped))


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class TheMigrationOnALiveDatabase(unittest.TestCase):
    """069 runs at every engine start, beside the api, the web and monitors reading and writing. DROP TRIGGER would lock each
    table ACCESS EXCLUSIVE and queue every reader and writer behind the longest read (found before the 19f deploy)."""
    def holder(self, table='facts'):
        import psycopg
        conn = psycopg.connect(os.environ['ENGINE_DATABASE_URL'])
        conn.execute(f'LOCK TABLE {table} IN ROW EXCLUSIVE MODE')  # what a writer holds
        return conn

    def triggers(self, table='facts'):
        with engine_db.connect() as db:
            return {r['tgname'] for r in db.execute("SELECT tgname FROM pg_trigger WHERE tgrelid=%s::regclass AND NOT tgisinternal",
                                                    (table,)).fetchall()}

    def as_schema_68(self):
        # Remove later markers too, so the current-schema fast path cannot skip 069.
        with engine_db.connect() as db:
            db.execute('DELETE FROM engine_schema WHERE version>=69')
            db.commit()

    def assert_069_replayed(self):
        with engine_db.connect() as db:
            self.assertIsNotNone(db.execute('SELECT 1 FROM engine_schema WHERE version=69').fetchone())
            self.assertEqual(db.execute('SELECT max(version) AS v FROM engine_schema').fetchone()['v'],
                             engine_db.SCHEMA_VERSION)

    def test_running_069_again_takes_no_table_lock(self):
        import time
        engine_db.migrate()
        self.as_schema_68()
        writer = self.holder()
        try:
            start = time.monotonic()
            engine_db.migrate()  # a CREATE or DROP TRIGGER on facts would wait 2 s slices behind the writer
            self.assertLess(time.monotonic() - start, 1.5)
        finally:
            writer.rollback(); writer.close()
        self.assert_069_replayed()
        self.assertLessEqual({'facts_token_ins', 'facts_token_upd', 'facts_token_del'}, self.triggers())

    def test_a_first_install_waits_for_a_writer_in_short_slices_then_creates_the_trigger(self):
        import threading
        import time
        engine_db.migrate()
        with engine_db.connect() as db:
            db.execute('DROP TRIGGER facts_token_ins ON facts')
            db.commit()
        self.as_schema_68()
        writer = self.holder()
        release = threading.Timer(3.0, lambda: (writer.rollback()))
        try:
            start = time.monotonic()
            release.start()
            engine_db.migrate()
            waited = time.monotonic() - start
        finally:
            release.cancel(); writer.close()
        self.assertGreaterEqual(waited, 2.0, 'it waited for the writer')
        self.assertLess(waited, 15.0)
        self.assertIn('facts_token_ins', self.triggers())
        self.assert_069_replayed()
        with engine_db.connect() as db:
            self.assertEqual(db.execute("SELECT current_setting('lock_timeout') AS t").fetchone()['t'], '0', 'the timeout was local')

    def test_the_migration_has_no_drop_and_no_unguarded_index(self):
        sql = Path(engine_db.__file__).with_name('migration_069.sql').read_text()
        code = '\n'.join(line for line in sql.splitlines() if not line.lstrip().startswith('--'))
        self.assertNotIn('DROP TRIGGER', code)
        self.assertNotIn('IF NOT EXISTS', code)
        self.assertIn("IF to_regclass('version_token_changes') IS NULL", code)


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class OnADatabase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        url = urlsplit(os.environ['ENGINE_DATABASE_URL'])
        assert url.hostname in ('localhost', '127.0.0.1', 'database-test') and url.path == '/rockingest_test'
        engine_db.migrate()

    def setUp(self):
        self.db = engine_db.connect().__enter__()
        self.addCleanup(self.db.rollback)
        self.source, self.other_source = self.make_source(), self.make_source()
        self.version, self.other = self.make_version(self.source), self.make_version(self.other_source)

    def x(self, sql, *params):
        return self.db.execute(sql, params)

    def make_source(self):
        identity = str(uuid4())
        self.x("INSERT INTO sources(id,identity,kind,display_name) VALUES(%s,%s,'file',%s)", identity, identity, 'token ' + identity[:8])
        return identity

    def make_version(self, source):
        version = str(uuid4())
        self.x('INSERT INTO versions(id,source_id,number) VALUES(%s,%s,1)', version, source)
        return version

    def marks(self):
        found = token_changes.markers(self.db, [self.version, self.other])
        return found[self.version], found[self.other]

    def moved(self, write):
        before_v, before_w = self.marks()
        write()
        after_v, after_w = self.marks()
        return after_v != before_v, after_w != before_w

    def base_rows(self):
        """One row in every input table for version V (and its source), returned by name."""
        v, s = self.version, self.source
        unit, page, fact, request, identity, entity = (str(uuid4()) for _ in range(6))
        self.x("INSERT INTO units(id,version_id,kind,input_key,input) VALUES(%s,%s,'map_calibration',%s,'{}')", unit, v, unit)
        self.x("INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256) VALUES(%s,%s,%s,1,'p','t','b','s')", page, v, unit)
        self.x("""INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,citation,fact_sha256,
                  evidence_sha256,ready) VALUES(%s,%s,%s,%s,'k','boulder','B','name','{}','{}','f','e',false)""", fact, v, page, unit)
        self.x("""INSERT INTO entities(key,version_id,kind,name,source_label,identity_path,citation)
                  VALUES(%s,%s,'boulder','B','1','[]','{}')""", entity, v)
        self.x("INSERT INTO source_subject_identities(id,source_id) VALUES(%s,%s)", identity, s)
        self.x("INSERT INTO source_entity_bindings(entity_key,source_subject_id) VALUES(%s,%s)", entity, identity)
        self.x("INSERT INTO decision_requests(id,source_id,actor_id,input_sha256,input) VALUES(%s,%s,%s,'i','{}')", request, s, str(uuid4()))
        self.x("""INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value)
                  VALUES(%s,%s,%s,%s,'approved','f','e','{}')""", str(uuid4()), request, fact, str(uuid4()))
        self.x("INSERT INTO deliveries(id,version_id,payload,payload_sha256,authorization_id) VALUES(%s,%s,'{}','p',%s)", request, v, str(uuid4()))
        self.x("INSERT INTO source_map_calibrations(page_id,version_id,work_id,calibration,status,detail) VALUES(%s,%s,%s,'{}','fitted','{}')", page, v, unit)
        self.x("INSERT INTO interpretation_runs(version_id,recipe) VALUES(%s,'r')", v)
        self.x("""INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal)
                  VALUES(%s,%s,'sk','eb','[]',1)""", str(uuid4()), v)
        return {'unit': unit, 'page': page, 'fact': fact, 'request': request, 'identity': identity, 'entity': entity}

    def test_an_insert_in_every_input_table_moves_only_its_versions_marker(self):
        v, s = self.version, self.source
        unit, page, fact, request, identity, entity = (str(uuid4()) for _ in range(6))
        writes = [
            ('units', lambda: self.x("INSERT INTO units(id,version_id,kind,input_key,input) VALUES(%s,%s,'map_calibration',%s,'{}')", unit, v, unit)),
            ('pages', lambda: self.x("INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256) VALUES(%s,%s,%s,1,'p','t','b','s')", page, v, unit)),
            ('facts', lambda: self.x("""INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,citation,
                fact_sha256,evidence_sha256,ready) VALUES(%s,%s,%s,%s,'k','boulder','B','name','{}','{}','f','e',false)""", fact, v, page, unit)),
            ('entities', lambda: self.x("""INSERT INTO entities(key,version_id,kind,name,source_label,identity_path,citation)
                VALUES(%s,%s,'boulder','B','1','[]','{}')""", entity, v)),
            ('source_subject_identities', lambda: self.x("INSERT INTO source_subject_identities(id,source_id) VALUES(%s,%s)", identity, s)),
            ('source_entity_bindings', lambda: self.x("INSERT INTO source_entity_bindings(entity_key,source_subject_id) VALUES(%s,%s)", entity, identity)),
            ('decision_requests', lambda: self.x("INSERT INTO decision_requests(id,source_id,actor_id,input_sha256,input) VALUES(%s,%s,%s,'i','{}')", request, s, str(uuid4()))),
            ('decisions', lambda: self.x("""INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value)
                VALUES(%s,%s,%s,%s,'approved','f','e','{}')""", str(uuid4()), request, fact, str(uuid4()))),
            ('deliveries', lambda: self.x("INSERT INTO deliveries(id,version_id,payload,payload_sha256,authorization_id) VALUES(%s,%s,'{}','p',%s)", request, v, str(uuid4()))),
            ('source_map_calibrations', lambda: self.x("INSERT INTO source_map_calibrations(page_id,version_id,work_id,calibration,status,detail) VALUES(%s,%s,%s,'{}','fitted','{}')", page, v, unit)),
            ('interpretation_runs', lambda: self.x("INSERT INTO interpretation_runs(version_id,recipe) VALUES(%s,'r')", v)),
            ('interpretation_units', lambda: self.x("""INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal)
                VALUES(%s,%s,'sk','eb','[]',1)""", str(uuid4()), v)),
        ]
        self.assertEqual(sorted(t for t, _ in writes), sorted(TABLES))
        for table, write in writes:
            mine, theirs = self.moved(write)
            self.assertTrue(mine, table + ': an insert moves its version')
            self.assertFalse(theirs, table + ': and no other version')

    def test_an_update_and_a_delete_in_every_input_table_move_its_marker(self):
        rows = self.base_rows()
        v, s = self.version, self.source
        updates = {
            'facts': ("UPDATE facts SET ready=true WHERE id=%s", rows['fact']),
            'entities': ("UPDATE entities SET name='C' WHERE key=%s", rows['entity']),
            'units': ("UPDATE units SET receipt='{}' WHERE id=%s", rows['unit']),
            'pages': ("UPDATE pages SET title='q' WHERE id=%s", rows['page']),
            'source_map_calibrations': ("UPDATE source_map_calibrations SET status='unusable' WHERE page_id=%s", rows['page']),
            'decisions': ("UPDATE decisions SET decision='rejected' WHERE fact_id=%s", rows['fact']),
            'decision_requests': ("UPDATE decision_requests SET input_sha256='j' WHERE id=%s", rows['request']),
            'deliveries': ("UPDATE deliveries SET payload_sha256='q' WHERE id=%s", rows['request']),
            'source_entity_bindings': ("UPDATE source_entity_bindings SET source_subject_id=source_subject_id WHERE entity_key=%s", rows['entity']),
            'source_subject_identities': ("UPDATE source_subject_identities SET source_id=source_id WHERE id=%s", rows['identity']),
            'interpretation_runs': ("UPDATE interpretation_runs SET recipe='r2' WHERE version_id=%s", v),
            'interpretation_units': ("UPDATE interpretation_units SET ordinal=2 WHERE version_id=%s", v),
        }
        self.assertEqual(sorted(updates), sorted(TABLES))
        for table, (sql, key) in updates.items():
            mine, theirs = self.moved(lambda: self.x(sql, key))
            self.assertTrue(mine, table + ': an update moves its version')
            self.assertFalse(theirs, table + ': and no other version')
        deletes = [('decisions', "DELETE FROM decisions WHERE fact_id=%s", rows['fact']),
                   ('deliveries', "DELETE FROM deliveries WHERE id=%s", rows['request']),
                   ('source_entity_bindings', "DELETE FROM source_entity_bindings WHERE entity_key=%s", rows['entity']),
                   ('source_map_calibrations', "DELETE FROM source_map_calibrations WHERE page_id=%s", rows['page'])]
        for table, sql, key in deletes:
            mine, theirs = self.moved(lambda: self.x(sql, key))
            self.assertTrue(mine, table + ': a delete moves its version')
            self.assertFalse(theirs, table + ': and no other version')

    def test_a_version_nobody_wrote_keeps_its_token_and_a_written_one_is_read_again(self):
        self.base_rows()
        place_positions._token_cache.clear(); self.addCleanup(place_positions._token_cache.clear)
        reads = []
        real = place_positions._read_version_tokens

        def counting(db, ids):
            reads.append(sorted(ids))
            return real(db, ids)
        from unittest import mock
        with mock.patch.object(place_positions, '_read_version_tokens', side_effect=counting):
            place_positions.version_tokens(self.db, [self.version, self.other])
            self.x("UPDATE facts SET ready=true WHERE version_id=%s", self.version)
            place_positions.version_tokens(self.db, [self.version, self.other])
            place_positions.version_tokens(self.db, [self.version, self.other])
        self.assertEqual(reads[0], sorted([self.version, self.other]))
        self.assertEqual(reads[1], [self.version], 'only the written version is hashed again')
        self.assertEqual(reads[2:], [[]], 'nothing moved: nothing hashed')

    def test_a_late_commit_with_a_lower_id_still_moves_the_marker(self):
        # The count moves even when the newest id does not: a writer that committed after a higher id was seen.
        self.x('INSERT INTO version_token_changes(version_id) VALUES(%s)', self.version)
        before, _ = self.marks()
        lowest = self.x('SELECT min(id)-1000 AS id FROM version_token_changes').fetchone()['id']
        self.x('INSERT INTO version_token_changes(id,version_id) VALUES(%s,%s)', lowest, self.version)
        after, _ = self.marks()
        self.assertNotEqual(before, after)

    def test_a_statement_whose_rows_carry_no_key_still_commits_and_logs_nothing(self):
        # The trigger can never fail an ingestion write: NULL keys are skipped, nothing is looked up.
        self.x('CREATE TEMP TABLE keyless(version_id uuid)')
        self.x("CREATE TRIGGER keyless_ins AFTER INSERT ON keyless REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT "
               "EXECUTE FUNCTION version_token_changed('version')")
        before = self.x('SELECT count(*) AS n FROM version_token_changes').fetchone()['n']
        self.x('INSERT INTO keyless SELECT NULL FROM generate_series(1,5)')
        self.assertEqual(self.x('SELECT count(*) AS n FROM version_token_changes').fetchone()['n'], before)
        self.x('INSERT INTO keyless VALUES(%s),(%s),(NULL)', self.version, self.version)
        self.assertEqual(self.x('SELECT count(*) AS n FROM version_token_changes').fetchone()['n'], before + 1,
                         'one row per distinct key per statement, never one per row')

    def test_pruning_drops_only_old_rows_in_bounded_batches(self):
        self.x("INSERT INTO version_token_changes(version_id,logged_at) SELECT %s, now()-interval '3 hours' FROM generate_series(1,5)",
               self.version)
        self.x("INSERT INTO version_token_changes(version_id) VALUES(%s)", self.version)
        from unittest import mock
        with mock.patch.object(token_changes, 'PRUNE_BATCH', 3):
            token_changes._pruned['at'] = None
            self.assertEqual(token_changes.prune(self.db, clock=lambda: 0.0), 3, 'one bounded batch')
            self.assertEqual(token_changes.prune(self.db, clock=lambda: 1.0), 0, 'not again within PRUNE_EVERY_SECONDS')
            token_changes.prune(self.db, clock=lambda: 10_000.0)
        left = self.x("SELECT count(*) AS n FROM version_token_changes WHERE version_id=%s", self.version).fetchone()['n']
        self.assertEqual(left, 1, 'the recent row stays')

    def test_the_full_rehash_reports_an_input_the_log_does_not_see(self):
        self.base_rows()
        place_positions._token_cache.clear(); self.addCleanup(place_positions._token_cache.clear)
        place_positions.version_tokens(self.db, [self.version])
        self.x('ALTER TABLE facts DISABLE TRIGGER facts_token_upd')  # rolled back with the test
        self.x('UPDATE facts SET ready=true WHERE version_id=%s', self.version)
        cached = place_positions._token_cache[self.version]
        place_positions._token_cache[self.version] = (cached[0], cached[1], cached[2],
                                                      cached[3] - place_positions.FULL_REHASH_SECONDS - place_positions.RECHECK_SPREAD_SECONDS - 1)
        before = place_positions.marker_misses['count']
        place_positions.version_tokens(self.db, [self.version])
        self.assertEqual(place_positions.marker_misses['count'], before + 1)
        self.assertEqual(self.x("SELECT count(*) AS n FROM audit WHERE resource_id=%s AND action=%s",
                                self.version, place_positions.MARKER_MISSED).fetchone()['n'], 1)


if __name__ == '__main__':
    unittest.main()
