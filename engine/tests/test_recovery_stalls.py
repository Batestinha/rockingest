"""Omission recoveries that stopped without a word end visibly (19g2; sidecar-e7 2026-11-22: about 85 climbs waited on
pending_work with nothing live behind them: Cabo 0c4bbaf1's bounded recovery, recoveries that ran and left the element
missing, Dinossauros' never dispatched reviews, exhausted yields, recoveries never planned)."""
import datetime
import inspect
import os
import unittest
from unittest import mock
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from psycopg.types.json import Jsonb

from rockingest_engine import climb_assessment, climb_processing, climb_work
from rockingest_engine import recovery_stalls as stalls

NOW = datetime.datetime(2026, 11, 22, 14, tzinfo=datetime.timezone.utc)
HOURS = lambda h: NOW - datetime.timedelta(hours=h)


def assess(status='PRESENT', unit_id='a1'):
    return {'id': unit_id, 'kind': 'climb_assess', 'receipt': {'assessments': [{'element': 'location', 'status': status}]},
            'completed_at': HOURS(5)}


def review(receipt, **unit):
    return {'id': 'r1', 'kind': 'review_interpretation', 'receipt': receipt, 'completed_at': HOURS(3), **unit}


class EachCause(unittest.TestCase):
    def test_bounded_the_newest_recovery_was_refused_by_the_review_loop(self):
        # Cabo 0c4bbaf1, 12:15Z: 64f9d152 is {'reviewLoop': {'reason': 'lifetime_rounds', ...}} with no assessment.
        self.assertEqual(stalls.cause([assess()], [review({'reviewLoop': {'reason': 'lifetime_rounds'}})], {}, {}, NOW), 'bounded')
        self.assertEqual(stalls.cause([assess()], [review({'budgetSettled': {}})], {}, {}, NOW), 'bounded')

    def test_ran_not_reassessed_the_recovery_ran_and_the_element_is_still_missing(self):
        self.assertEqual(stalls.cause([assess()], [review({'assessment': {'checks': []}, 'progress': {'advanced': True}})], {}, {}, NOW),
                         'ran_not_reassessed')

    def test_undispatched_a_recovery_eligible_for_hours_that_no_worker_took(self):
        # Dinossauros 4da582c3: eligible since 11-21 22:46, attempt 0, no workflow.
        queued = review(None, workflow_id=None, attempt=0, eligible_at=HOURS(15))
        self.assertEqual(stalls.cause([assess()], [queued], {}, {}, NOW), 'undispatched')
        recent = review(None, workflow_id=None, attempt=0, eligible_at=HOURS(1))
        self.assertIsNone(stalls.cause([assess()], [recent], {}, {}, NOW), 'not yet long enough')

    def test_yield_exhausted_and_unplanned(self):
        yields = {'a1': ('root', 'k')}
        self.assertEqual(stalls.cause([assess()], [], yields, {('root', 'k'): 3}, NOW), 'yield_exhausted')
        self.assertEqual(stalls.cause([assess()], [], {}, {}, NOW), 'unplanned')

    def test_every_cause_is_named(self):
        self.assertEqual(set(stalls.CAUSES), {'bounded', 'ran_not_reassessed', 'undispatched', 'yield_exhausted', 'unplanned'})


class WhatIsStillLive(unittest.TestCase):
    def test_an_operator_held_recovery_is_not_stalled(self):
        # Dinossauros b54fb740: operator_held:key_drop_20261122, a visible hold already.
        held = review(None, error_code='operator_held:key_drop_20261122', workflow_id=None, attempt=0, eligible_at=HOURS(20))
        self.assertIsNone(stalls.cause([assess()], [held], {}, {}, NOW))

    def test_a_yield_still_being_retried_is_not_stalled(self):
        self.assertIsNone(stalls.cause([assess()], [], {'a1': ('root', 'k')}, {('root', 'k'): 2}, NOW))
        self.assertIsNone(stalls.cause([assess()], [], {'a1': ('root', 'k')}, {}, NOW))

    def test_a_running_recovery_or_an_absence_path_is_not_stalled(self):
        running = review(None, workflow_id='wf', attempt=1, eligible_at=HOURS(9))
        self.assertIsNone(stalls.cause([assess()], [running], {}, {}, NOW))
        self.assertIsNone(stalls.cause([assess('ABSENT')], [], {}, {}, NOW), 'an absence is verified, not recovered')

    def test_recent_activity_waits_for_the_stall_minutes(self):
        class Db:
            def execute(self, sql, params=None):
                class R:
                    def fetchall(self):
                        return [{**assess(), 'completed_at': NOW - datetime.timedelta(minutes=10), 'ordinal': 1}] if 'id=ANY' in sql else []

                    def fetchone(self):
                        return None  # the answer's own row: no recheck to find here
                return R()
        found, _units, _recoveries = stalls.judge(Db(), {'work_ids': ['a1'], 'version_id': 'v'}, {}, {}, NOW)
        self.assertIsNone(found)


class TheClimbSaysIt(unittest.TestCase):
    def test_a_stalled_requirement_is_said_and_never_left_as_owed_work(self):
        self.assertEqual(climb_processing.WORK['recovery_stalled'], 'stalled', 'preparation still runs beside it')
        source = inspect.getsource(climb_assessment.ask)
        self.assertIn("'recovery_stalled:' + element", source)
        self.assertIn("work_ids=recovered", source, 'the requirement lists its recovery, so the scheduler admits it')

    def test_a_shared_sector_question_recovers_for_the_judged_climb_never_the_sector(self):
        from unittest import mock
        asked = []
        unit = {'id': 'u1', 'input_key': 'question', 'version_id': 'v', 'input': {'subjectIds': ['s'], 'elements': ['location'],
                                                         'climb': {'id': 'sector-9f71b32b', 'kind': 'SECTOR'}}}
        result = {'assessments': [{'element': 'location', 'status': 'PRESENT', 'pageIds': ['p']}]}

        class Db:
            def execute(self, sql, params=None):
                rows = [{'interpretation_id': 'root', 'targets': ['entity:x']}] if 'interpretation_publications' in sql else \
                       [{'id': 'root', 'revision_id': 'r'}]
                return type('R', (), {'fetchall': lambda s: rows, 'fetchone': lambda s: rows[0]})()
        with mock.patch('rockingest_engine.climb_recovery.recheck', lambda *a, climb_id=None, **k: asked.append(climb_id) or 'w1'), \
                mock.patch('rockingest_engine.climb_omission_evidence.recovery_targets', lambda g, e, t: sorted(t)), \
                mock.patch('rockingest_engine.interpretation.graph_for', lambda db, root: {}), \
                mock.patch('rockingest_engine.current_publications.active_sql', lambda: 'true'):
            self.assertEqual(climb_assessment.recover_missing(Db(), unit, result), ['w1'])
            self.assertEqual(climb_assessment.recover_missing(Db(), unit, result, climb_id='climb-1'), ['w1'])
        self.assertEqual(asked, [None, 'climb-1'], 'a sector is never the climb context; the judged climb is')

    def test_the_pass_runs_in_climb_maintenance(self):
        self.assertIn("guarded(db, 'recovery_stalls', mark_recovery_stalls)", inspect.getsource(climb_work.maintain))


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class ThePass(unittest.TestCase):
    """The pass on real SQL: shadowing temp tables with the columns it reads."""
    def setUp(self):
        enabled = patch.object(stalls, 'ENABLED', True)  # off in 19k; its pass is what these test
        enabled.start()
        self.addCleanup(enabled.stop)
        import psycopg
        from psycopg.rows import dict_row
        url = urlsplit(os.environ['ENGINE_DATABASE_URL'])
        self.assertIn(url.hostname, ('localhost', '127.0.0.1', 'database-test'))
        self.db = psycopg.connect(os.environ['ENGINE_DATABASE_URL'], row_factory=dict_row)
        self.addCleanup(self.db.close)
        self.db.execute('''CREATE TEMP TABLE audit(id bigserial PRIMARY KEY,actor_id uuid,action text,resource_id uuid,details jsonb,
                created_at timestamptz DEFAULT now());
            CREATE TEMP TABLE versions(id uuid PRIMARY KEY,current boolean);
            CREATE TEMP TABLE units(id uuid PRIMARY KEY,version_id uuid,kind text,input jsonb,receipt jsonb,error_code text,
                workflow_id text,attempt integer DEFAULT 0,eligible_at timestamptz,completed_at timestamptz,ordinal bigserial);
            CREATE TEMP TABLE climb_requirements(id uuid PRIMARY KEY,version_id uuid,kind text,resource_key text,input jsonb,
                state text CHECK(state IN ('pending','running','waiting','verified','absent','blocked','failed')),
                receipt jsonb,reason text,work_ids uuid[],updated_at timestamptz);
            CREATE TEMP TABLE climb_dependencies(work_id uuid,requirement_id uuid,generation integer,blocking boolean);
            CREATE TEMP TABLE climb_work(id uuid PRIMARY KEY,version_id uuid,climb_id uuid,generation integer,
                completed_generation integer,queued_generation integer DEFAULT 0,state text,blocker jsonb,updated_at timestamptz);''')
        self.version = str(uuid4())
        self.db.execute('INSERT INTO versions VALUES(%s,true)', (self.version,))
        stalls._checked[0] = float('-inf')
        stalls._cursor[0] = None
        stalls._cycles.clear()

    def requirement(self, recovery_receipt=None, held=False):
        unit, req, work, climb = str(uuid4()), str(uuid4()), str(uuid4()), str(uuid4())
        self.db.execute("INSERT INTO units(id,version_id,kind,input,receipt,completed_at) VALUES(%s,%s,'climb_assess',%s,%s,now()-interval '5 hours')",
                        (unit, self.version, Jsonb({}), Jsonb(assess()['receipt'])))
        if recovery_receipt is not None or held:
            self.db.execute('''INSERT INTO units(id,version_id,kind,input,receipt,error_code,eligible_at,completed_at)
                VALUES(%s,%s,'review_interpretation',%s,%s,%s,now()-interval '20 hours',%s)''',
                (str(uuid4()), self.version, Jsonb({'cycle': unit, 'interpretationId': str(uuid4())}),
                 None if held else Jsonb(recovery_receipt), 'operator_held:key_drop' if held else None,
                 None if held else datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=3)))
        self.db.execute('''INSERT INTO climb_requirements VALUES(%s,%s,'omission:location','climb',%s,'pending',NULL,NULL,%s::uuid[],
            now()-interval '3 hours')''', (req, self.version, Jsonb({}), [unit]))
        self.db.execute('''INSERT INTO climb_work(id,version_id,climb_id,generation,completed_generation,state,blocker,updated_at)
            VALUES(%s,%s,%s,4,4,'blocked',%s,now())''', (work, self.version, climb, Jsonb(['pending_work:location'])))
        self.db.execute('INSERT INTO climb_dependencies VALUES(%s,%s,4,true)', (work, req))
        return req, work

    def rejudged(self):
        """The woken climbs' next judgement: their requirements attached at the new generation, the stall said."""
        self.db.execute("""INSERT INTO climb_dependencies SELECT d.work_id, d.requirement_id, w.generation, d.blocking
            FROM climb_dependencies d JOIN climb_work w ON w.id=d.work_id WHERE d.generation=w.completed_generation""")
        self.db.execute("""UPDATE climb_work w SET completed_generation=generation, blocker=CASE WHEN EXISTS(
            SELECT 1 FROM climb_dependencies d JOIN climb_requirements r ON r.id=d.requirement_id
            WHERE d.work_id=w.id AND d.generation=w.generation AND r.reason LIKE 'recovery_stalled:%')
            THEN '["recovery_stalled:location"]'::jsonb ELSE blocker END""")

    def state(self, req):
        return self.db.execute('SELECT state,reason FROM climb_requirements WHERE id=%s', (req,)).fetchone()

    def test_each_requirement_is_marked_once_with_its_cause_and_its_climb_judged_again(self):
        unplanned, work = self.requirement()
        ran, _ = self.requirement({'assessment': {'checks': []}})
        held, _ = self.requirement(held=True)
        done = stalls.maintain(self.db, clock=lambda: 0)
        self.assertEqual(sorted(done['stalled']), sorted([unplanned, ran]))
        self.assertEqual(self.state(unplanned), {'state': 'pending', 'reason': 'recovery_stalled:unplanned'})
        self.assertEqual(self.state(ran)['reason'], 'recovery_stalled:ran_not_reassessed')
        self.assertEqual(self.state(held), {'state': 'pending', 'reason': None}, 'an operator hold is visible already')
        self.assertEqual(self.db.execute('SELECT generation FROM climb_work WHERE id=%s', (work,)).fetchone()['generation'], 5)
        audits = self.db.execute("SELECT resource_id::text r, details->>'cause' c FROM audit WHERE action=%s", (stalls.STALLED_AUDIT,)).fetchall()
        self.assertEqual(sorted(a['c'] for a in audits), ['ran_not_reassessed', 'unplanned'])
        # The climb now says it (its next judgement): the pass marks nothing twice.
        self.rejudged()
        stalls._checked[0] = float('-inf')
        again = stalls.maintain(self.db, clock=lambda: 10 ** 6)
        self.assertEqual(again['stalled'], [])
        self.assertEqual(self.db.execute('SELECT count(*) n FROM audit WHERE action=%s', (stalls.STALLED_AUDIT,)).fetchone()['n'], 2)

    def test_a_stalled_requirement_whose_recovery_is_live_again_is_released(self):
        req, work = self.requirement()
        stalls.maintain(self.db, clock=lambda: 0)
        self.rejudged()
        assessment = self.db.execute('SELECT work_ids[1] w FROM climb_requirements WHERE id=%s', (req,)).fetchone()['w']
        self.db.execute('''INSERT INTO units(id,version_id,kind,input,workflow_id,attempt,eligible_at)
            VALUES(%s,%s,'review_interpretation',%s,'wf',1,now())''', (str(uuid4()), self.version, Jsonb({'cycle': str(assessment)})))
        stalls._checked[0] = float('-inf')
        done = stalls.maintain(self.db, clock=lambda: 10 ** 6)
        self.assertEqual(done['released'], [req])
        self.assertEqual(self.state(req), {'state': 'pending', 'reason': None})


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class JoiningTheRecoveryKeepsTheAssessment(unittest.TestCase):
    """climb_requirements.require MERGES work ids (a union), so the requirement keeps its climb_assess unit when ask()
    joins the recovery: the stall scope and the next judgement read the same requirement (sidecar-e7's 19g2 review)."""
    def test_a_requirement_that_lists_its_assessment_keeps_it_after_the_recovery_is_joined(self):
        import psycopg
        from psycopg.rows import dict_row
        from rockingest_engine import climb_requirements as requirements
        db = psycopg.connect(os.environ['ENGINE_DATABASE_URL'], row_factory=dict_row)
        self.addCleanup(db.close)
        db.execute('''CREATE TEMP TABLE climb_requirements(id uuid PRIMARY KEY,version_id uuid,resource_key text,kind text,
            input_sha256 text,input jsonb,work_ids uuid[],state text DEFAULT 'pending',receipt jsonb,reason text,updated_at timestamptz)''')
        version, assessment, recovery = str(uuid4()), str(uuid4()), str(uuid4())
        inputs = {'question': {'element': 'location'}, 'slice': 'abc'}
        first = requirements.require(db, version, 'climb', 'omission:location', inputs, work_ids=[assessment])
        joined = requirements.require(db, version, 'climb', 'omission:location', inputs, work_ids=[recovery])
        self.assertEqual(joined['id'], first['id'], 'the same requirement')
        self.assertEqual(sorted(str(w) for w in joined['work_ids']), sorted([assessment, recovery]))
        again = requirements.require(db, version, 'climb', 'omission:location', inputs, work_ids=[recovery])
        self.assertEqual(len(again['work_ids']), 2, 'joining it again changes nothing')


class TheSweep(ThePass):
    """19l: the pass walks every candidate (a keyset cursor that wraps), reads each version's rounds once and then only
    new ones, spreads the full reads after a restart, and counts a recheck its answer requested as its recovery."""

    def live(self):
        """A requirement whose assessment is still queued and recent: nothing stalls it."""
        unit, req, work = str(uuid4()), str(uuid4()), str(uuid4())
        self.db.execute("INSERT INTO units(id,version_id,kind,input,eligible_at) VALUES(%s,%s,'climb_assess',%s,now())",
                        (unit, self.version, Jsonb({})))
        self.db.execute('''INSERT INTO climb_requirements VALUES(%s,%s,'omission:location','climb',%s,'pending',NULL,NULL,
            %s::uuid[],now()-interval '5 hours')''', (req, self.version, Jsonb({}), [unit]))
        self.db.execute('''INSERT INTO climb_work(id,version_id,climb_id,generation,completed_generation,state,blocker,updated_at)
            VALUES(%s,%s,%s,4,4,'blocked',%s,now())''', (work, self.version, str(uuid4()), Jsonb(['pending_work:location'])))
        self.db.execute('INSERT INTO climb_dependencies VALUES(%s,%s,4,true)', (work, req))
        return req

    def test_live_candidates_ahead_never_starve_a_stalled_one_and_the_cursor_wraps(self):
        for _ in range(7):
            self.live()
        stalled, _ = self.requirement()  # updated 3 hours ago: after the 7 live ones
        with mock.patch.object(stalls, 'BATCH', 5):
            first = stalls.maintain(self.db, clock=lambda: 0)
            self.assertEqual(first['stalled'], [])
            self.assertIsNotNone(stalls._cursor[0], 'a full page leaves the cursor after its last row')
            second = stalls.maintain(self.db, clock=lambda: 10 ** 6)
            self.assertEqual(second['stalled'], [stalled])
            self.assertIsNone(stalls._cursor[0], 'a short page ends the sweep: the next pass starts again at the front')

    def test_a_second_pass_with_no_new_rounds_reads_no_inputs(self):
        self.requirement({'assessment': {'checks': []}})
        reads = []
        real = self.db.execute

        def execute(sql, params=None):
            result = real(sql, params)
            if "input->>'cycle' AS cycle" in sql:
                reads.append(result.rowcount)
            return result
        with mock.patch.object(self.db, 'execute', side_effect=execute):
            stalls._cycle_map(self.db, self.version)
            stalls._cycle_map(self.db, self.version)
        self.assertEqual(reads, [1, 0], 'the first read takes the round once; the second reads nothing new')

    def test_a_pass_loads_a_few_versions_and_resumes_before_the_next(self):
        first, _ = self.requirement({'assessment': {'checks': []}})
        other = str(uuid4())
        self.db.execute('INSERT INTO versions VALUES(%s,true)', (other,))
        mine = self.version
        self.version = other
        second, _ = self.requirement({'assessment': {'checks': []}})
        self.db.execute("UPDATE climb_requirements SET updated_at=now()-interval '2 hours' WHERE id=%s", (second,))
        self.version = mine
        with mock.patch.object(stalls, 'FULL_READS_PER_PASS', 1):
            done = stalls.maintain(self.db, clock=lambda: 0)
            self.assertEqual(done['stalled'], [first])
            self.assertEqual(set(stalls._cycles), {mine}, 'the other version waits for the next pass')
            again = stalls.maintain(self.db, clock=lambda: 10 ** 6)
        self.assertEqual(again['stalled'], [second])

    def test_a_recheck_its_answer_requested_and_completed_reads_ran_not_reassessed(self):
        # Meca (2026-11-22): the shared sector question 06fc6077 requested recheck 3b563d0e in its own transaction; the
        # recheck completed; its requirements listed only the answer and read 'unplanned'.
        req, _ = self.requirement()
        answer = self.db.execute('SELECT unnest(work_ids) a FROM climb_requirements WHERE id=%s', (req,)).fetchone()['a']
        root, work, early = str(uuid4()), str(uuid4()), str(uuid4())
        completed = self.db.execute('SELECT completed_at FROM units WHERE id=%s', (answer,)).fetchone()['completed_at']
        self.db.execute("INSERT INTO units(id,version_id,kind,input,receipt,completed_at) VALUES(%s,%s,'review_interpretation',%s,%s,now()-interval '2 hours')",
                        (work, self.version, Jsonb({'interpretationId': root}), Jsonb({'progress': {}})))
        for request, at, w in ((str(answer), completed, work), (str(uuid4()), completed, early),
                               (str(answer), completed - datetime.timedelta(minutes=1), early)):
            self.db.execute('INSERT INTO audit(action,resource_id,details,created_at) VALUES(%s,%s,%s,%s)',
                            (stalls.RECHECK_AUDIT, root, Jsonb({'requestId': request, 'workId': w}), at))
        with mock.patch.object(stalls, '_roots', lambda db, version, subjects, pages: [root]), \
                mock.patch.object(stalls, '_answer_rechecks', wraps=stalls._answer_rechecks) as spy:
            self.db.execute("UPDATE units SET input=%s WHERE id=%s", (Jsonb({'subjectIds': [str(uuid4())]}), answer))
            done = stalls.maintain(self.db, clock=lambda: 0)
        self.assertEqual(done['stalled'], [req])
        self.assertEqual(self.state(req)['reason'], 'recovery_stalled:ran_not_reassessed')
        self.assertTrue(spy.called)

    def test_only_the_answers_own_request_at_or_after_it_counts(self):
        req, _ = self.requirement()
        answer = str(self.db.execute('SELECT unnest(work_ids) a FROM climb_requirements WHERE id=%s', (req,)).fetchone()['a'])
        self.db.execute("UPDATE units SET input=%s WHERE id=%s", (Jsonb({'subjectIds': [str(uuid4())]}), answer))
        completed = self.db.execute('SELECT completed_at FROM units WHERE id=%s', (answer,)).fetchone()['completed_at']
        root = str(uuid4())
        rows = (('same', answer, completed), ('other request', str(uuid4()), completed),
                ('before the answer', answer, completed - datetime.timedelta(seconds=1)))
        for work, request, at in rows:
            self.db.execute('INSERT INTO audit(action,resource_id,details,created_at) VALUES(%s,%s,%s,%s)',
                            (stalls.RECHECK_AUDIT, root, Jsonb({'requestId': request, 'workId': work}), at))
        with mock.patch.object(stalls, '_roots', lambda db, version, subjects, pages: [root]):
            self.assertEqual(stalls._answer_rechecks(self.db, self.version, [answer], {}), ['same'])


class TheTestTableKeepsTheProductionCheck(unittest.TestCase):
    def test_the_temp_tables_state_check_is_schema_sqls(self):
        # 19g wrote state 'stalled', which the production CHECK refuses; the hand-made table above had none (sidecar-e7).
        from pathlib import Path
        schema = (Path(stalls.__file__).parent / 'schema.sql').read_text()
        self.assertIn("CHECK(state IN ('pending','running','waiting','verified','absent','blocked','failed'))", schema)
        self.assertIn("CHECK(state IN ('pending','running','waiting','verified','absent','blocked','failed'))",
                      inspect.getsource(ThePass.setUp))


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class OnTheRealSchema(unittest.TestCase):
    """The mark against the migrated climb_requirements: its state CHECK and its input-retaining trigger."""
    @classmethod
    def setUpClass(cls):
        from rockingest_engine import db as engine_db
        url = urlsplit(os.environ['ENGINE_DATABASE_URL'])
        assert url.hostname in ('localhost', '127.0.0.1', 'database-test') and url.path == '/rockingest_test'
        engine_db.migrate()

    def test_a_requirement_is_marked_and_cleared_without_leaving_pending(self):
        from rockingest_engine import db as engine_db
        from rockingest_engine import climb_requirements as requirements
        db = engine_db.connect().__enter__()
        self.addCleanup(db.rollback)
        source, version = str(uuid4()), str(uuid4())
        db.execute("INSERT INTO sources(id,identity,kind,display_name) VALUES(%s,%s,'file',%s)", (source, source, 'stall ' + source[:8]))
        db.execute('INSERT INTO versions(id,source_id,number) VALUES(%s,%s,1)', (version, source))
        row = requirements.require(db, version, 'climb', 'omission:name', {'question': 'q'}, work_ids=[str(uuid4())])
        self.assertTrue(stalls._set(db, row['id'], stalls.MARK + 'unplanned'))
        marked = db.execute('SELECT state,reason FROM climb_requirements WHERE id=%s', (row['id'],)).fetchone()
        self.assertEqual(marked, {'state': 'pending', 'reason': 'recovery_stalled:unplanned'})
        self.assertTrue(stalls.stalled({**row, **marked}))
        self.assertFalse(stalls._set(db, row['id'], stalls.MARK + 'unplanned'), 'marked once')
        self.assertTrue(stalls._set(db, row['id'], None))
        self.assertEqual(db.execute('SELECT state,reason FROM climb_requirements WHERE id=%s', (row['id'],)).fetchone(),
                         {'state': 'pending', 'reason': None})
        db.execute("UPDATE climb_requirements SET reason='native_proof_revoked' WHERE id=%s", (row['id'],))
        self.assertFalse(stalls._set(db, row['id'], None), 'only a stall mark is ever cleared')

    def test_a_reason_another_step_gave_a_pending_requirement_is_never_marked_over_nor_cleared(self):
        from rockingest_engine import db as engine_db
        from rockingest_engine import climb_requirements as requirements
        db = engine_db.connect().__enter__()
        self.addCleanup(db.rollback)
        source, version = str(uuid4()), str(uuid4())
        db.execute("INSERT INTO sources(id,identity,kind,display_name) VALUES(%s,%s,'file',%s)", (source, source, 'stall ' + source[:8]))
        db.execute('INSERT INTO versions(id,source_id,number) VALUES(%s,%s,1)', (version, source))
        row = requirements.require(db, version, 'climb', 'omission:name', {'question': 'q'}, work_ids=[str(uuid4())])
        db.execute("UPDATE climb_requirements SET reason='awaiting_operator' WHERE id=%s", (row['id'],))
        self.assertFalse(stalls._set(db, row['id'], stalls.MARK + 'unplanned'), 'a foreign reason is never marked over')
        self.assertFalse(stalls._set(db, row['id'], None), 'nor cleared')
        self.assertEqual(db.execute('SELECT state,reason FROM climb_requirements WHERE id=%s', (row['id'],)).fetchone(),
                         {'state': 'pending', 'reason': 'awaiting_operator'})
        self.assertIn('AND r.reason IS NULL', stalls.STALE_SQL, 'and the scan never judges it')


if __name__ == '__main__':
    unittest.main()


class OffIn19k(unittest.TestCase):
    """19k switched the pass off; 19l turns it on again with the incremental cycle map. Disabled, it reads nothing."""
    def test_disabled_it_touches_no_database(self):
        class NoDb:
            def execute(self, *a, **k):
                raise AssertionError('a disabled pass must not touch the database')
        self.assertTrue(stalls.ENABLED, 'on again in 19l')
        with patch.object(stalls, 'ENABLED', False):
            self.assertEqual(stalls.maintain(NoDb(), clock=lambda: 10 ** 9), {'stalled': [], 'released': []})
