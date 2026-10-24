"""Exercise native parser dispatch through timing, migration and real receipts."""
from pathlib import Path
import json
import unittest
from unittest.mock import patch

import psycopg
from psycopg.types.json import Jsonb
import test_parser_visual as visual_tests
import test_parser_improvement as repair_tests
from rockingest_engine import blobs, db as database, workflows, timing
from rockingest_engine import parser_component_feedback as feedback, parser_repair as repair
from rockingest_engine.db import connect, canonical, uid, add_unit


class ParserExecutionTests(unittest.TestCase):
    setUpClass = classmethod(lambda cls: visual_tests.VisualPersistenceTests.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: visual_tests.VisualPersistenceTests.tearDownClass.__func__(cls))
    setUp = visual_tests.VisualPersistenceTests.setUp
    tearDown = visual_tests.VisualPersistenceTests.tearDown
    fixture = visual_tests.VisualPersistenceTests.fixture
    page = visual_tests.VisualPersistenceTests.page
    extracted = visual_tests.VisualPersistenceTests.extracted
    setup_job = repair_tests.ParserPersistenceTests.setup_job

    def next_observation(self, identifier):
        with connect() as db:
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            feedback.maintain(db)
            item = db.execute('SELECT * FROM parser_component_observations WHERE id=%s', (identifier,)).fetchone()
            return db.execute('SELECT * FROM units WHERE id=%s', (item['work_id'],)).fetchone()

    def response(self, output):
        def invoke(task, prompt, schema, work_id, attempt_number, settings, **kwargs):
            # This assertion happens at the provider boundary inside the real
            # workflow; a unit test of perform() alone misses the SQL constraint.
            with connect() as db:
                span = db.execute('SELECT * FROM execution_spans WHERE unit_id=%s ORDER BY started_at DESC LIMIT 1', (work_id,)).fetchone()
                self.assertEqual(span['stage'], 'parser_improvement')
                self.assertEqual(span['outcome'], 'running')
                attempt = uid(); blob = blobs.put(canonical(output))
                db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,
                    settings_revision,reasoning_settings,prompt_sha256,state,output_blob)
                    VALUES(%s,%s,%s,'parser_repair',%s,'test','test',1,'{}',%s,'succeeded',%s)''',
                           (attempt, work_id, attempt_number, uid(), 'a'*64, blob))
            return {'output': output, 'provider': {'attemptId': attempt}}
        return invoke

    def assert_executed(self, unit):
        with connect() as db:
            result = db.execute('SELECT receipt,error_code FROM units WHERE id=%s', (unit['id'],)).fetchone()
            self.assertIsNotNone(result['receipt']); self.assertIsNone(result['error_code'])
            span = db.execute('SELECT stage,outcome FROM execution_spans WHERE unit_id=%s', (unit['id'],)).fetchone()
            self.assertEqual(span, {'stage': 'parser_improvement', 'outcome': 'completed'})

    def test_observation_and_independent_review_cross_the_actual_execution_boundary(self):
        row, _, _, extraction, _, _ = self.extracted()
        with connect() as db:
            identifier = feedback.queue(db, extraction, row)
        first = self.next_observation(identifier)
        observed = self.observation()
        with patch('rockingest_engine.provider.invoke', side_effect=self.response(observed)) as provider:
            self.assertEqual(workflows.attempt_unit(str(first['id']), 0), {'committed': True})
            provider.assert_called_once()
        self.assert_executed(first)
        second = self.next_observation(identifier)
        self.assertEqual(second['kind'], 'parser_verify_observation')
        self.assertNotEqual(second['id'], first['id'])
        with patch('rockingest_engine.provider.invoke', side_effect=self.response(
                {'accepted': False, 'uncertain': True, 'reason': 'Do not accept synthetic source expectations'})) as provider:
            self.assertEqual(workflows.attempt_unit(str(second['id']), 0), {'committed': True})
            provider.assert_called_once()
        self.assert_executed(second)
        with connect() as db:
            item = db.execute('SELECT state,fixture_blob FROM parser_component_observations WHERE id=%s', (identifier,)).fetchone()
            self.assertEqual(item, {'state': 'uncertain', 'fixture_blob': None})

    @staticmethod
    def observation(*, malformed=False):
        return {'uncertain': False, 'polarity': 'positive', 'expectationsJson': json.dumps({
            'mustInclude': [{'admittedText': 'Synthetic source', 'boundingBox':
                [0, 0, 1, 1] if malformed else {'x': 0, 'y': 0, 'width': 1, 'height': 1}}],
            'mustNotInclude': [], 'complete': False}), 'reason': 'Synthetic contract fixture'}

    def test_invalid_observation_is_corrected_before_independent_review(self):
        row, _, _, extraction, _, _ = self.extracted()
        with connect() as db:
            identifier = feedback.queue(db, extraction, row)
        first = self.next_observation(identifier)
        with patch('rockingest_engine.provider.invoke', side_effect=self.response(self.observation(malformed=True))):
            self.assertEqual(workflows.attempt_unit(str(first['id']), 0), {'committed': True})
        second = self.next_observation(identifier)
        self.assertEqual(second['kind'], 'parser_observe')
        self.assertEqual(second['input']['observationError'], 'parser_component_bbox_invalid')
        with patch('rockingest_engine.provider.invoke', side_effect=self.response(self.observation())) as invoke:
            workflows.attempt_unit(str(second['id']), 0)
            self.assertIn('never an array', invoke.call_args.args[1])
        third = self.next_observation(identifier)
        self.assertEqual(third['kind'], 'parser_verify_observation')
        with connect() as db:
            self.assertIsNone(db.execute('SELECT fixture_blob FROM parser_component_observations WHERE id=%s', (identifier,)).fetchone()['fixture_blob'])
        with patch('rockingest_engine.provider.invoke', side_effect=self.response(
                {'accepted': True, 'uncertain': False, 'reason': 'Independent synthetic review'})):
            workflows.attempt_unit(str(third['id']), 0)
        with connect() as db:
            item = db.execute('SELECT state,attempts,fixture_blob FROM parser_component_observations WHERE id=%s', (identifier,)).fetchone()
            self.assertEqual((item['state'], item['attempts']), ('verified', 1))
            self.assertIsNotNone(item['fixture_blob'])

    def test_legacy_invalid_bbox_review_loop_recovers_once_without_erasing_attempts(self):
        row, _, _, extraction, _, _ = self.extracted()
        with connect() as db:
            identifier = feedback.queue(db, extraction, row)
        first = self.next_observation(identifier)
        with patch.object(feedback, 'observation_error', return_value=None), patch(
                'rockingest_engine.provider.invoke', side_effect=self.response(self.observation(malformed=True))):
            workflows.attempt_unit(str(first['id']), 0)
        old_units = []
        for _ in range(3):
            unit = self.next_observation(identifier); old_units.append(unit['id'])
            with patch.object(feedback, 'observation_error', return_value=None), patch.object(
                    feedback, 'record_fixture', side_effect=ValueError('legacy bbox shape error')), patch(
                    'rockingest_engine.provider.invoke', side_effect=self.response(
                        {'accepted': True, 'uncertain': False, 'reason': 'Legacy review'})):
                self.assertEqual(workflows.attempt_unit(str(unit['id']), 0), {'parserObservationFailed': 'processing_error'})
        with connect() as db:
            before = db.execute('SELECT id,receipt,error_code,completed_at FROM units WHERE id=ANY(%s) ORDER BY id', (old_units,)).fetchall()
        for expected_attempts in (3, 4, 5):
            unit = self.next_observation(identifier)
            self.assertEqual(unit['kind'], 'parser_observe'); self.assertNotIn(unit['id'], old_units)
            with connect() as db:
                item = db.execute('SELECT * FROM parser_component_observations WHERE id=%s', (identifier,)).fetchone()
                self.assertEqual(item['attempts'], expected_attempts)
                self.assertTrue(item['observation_contract_recovered'])
            with patch('rockingest_engine.provider.invoke', side_effect=self.response(self.observation(malformed=True))):
                workflows.attempt_unit(str(unit['id']), 0)
        with connect() as db:
            feedback.maintain(db); feedback.maintain(db)
            item = db.execute('SELECT state,attempts FROM parser_component_observations WHERE id=%s', (identifier,)).fetchone()
            self.assertEqual(item, {'state': 'failed', 'attempts': 6})
            self.assertEqual(db.execute('SELECT id,receipt,error_code,completed_at FROM units WHERE id=ANY(%s) ORDER BY id', (old_units,)).fetchall(), before)
            self.assertEqual(db.execute("SELECT count(*) n FROM audit WHERE action='parser.observation_contract_recovered' AND resource_id=%s", (identifier,)).fetchone()['n'], 1)

    def test_parser_patch_crosses_the_actual_execution_boundary(self):
        job, _, _, _, _ = self.setup_job(); request, payload = repair_tests.patch_request()
        with connect() as db:
            db.execute("UPDATE parser_improvement_jobs SET state='ready_for_repair',request_blob=%s WHERE id=%s",
                       (blobs.put(canonical(request)), job))
            db.execute('UPDATE settings SET paused=false WHERE id=1'); repair.maintain(db)
            unit = db.execute('SELECT u.* FROM units u JOIN parser_improvement_jobs j ON j.work_id=u.id WHERE j.id=%s', (job,)).fetchone()
        with patch('rockingest_engine.provider.invoke', side_effect=self.response(payload)) as provider:
            self.assertEqual(workflows.attempt_unit(str(unit['id']), 0), {'committed': True})
            provider.assert_called_once()
        self.assert_executed(unit)
        with connect() as db:
            self.assertEqual(db.execute('SELECT state,attempts FROM parser_improvement_jobs WHERE id=%s', (job,)).fetchone(),
                             {'state': 'needs_verification', 'attempts': 1})

    def old_stage_constraint(self):
        with connect() as db:
            db.execute('DELETE FROM engine_schema WHERE version>=21')
            db.execute('ALTER TABLE execution_spans DROP CONSTRAINT execution_spans_stage_check')
            db.execute("""ALTER TABLE execution_spans ADD CONSTRAINT execution_spans_stage_check CHECK(stage IN
                ('capture','ocr','conversion','extraction','verification','correction')) NOT VALID""")
        self.addCleanup(database.migrate)

    def test_upgrade_recovers_setup_failures_once_and_preserves_receipts_and_retry_bound(self):
        row, _, _, extraction, _, _ = self.extracted()
        with connect() as db:
            identifier = feedback.queue(db, extraction, row)
        self.old_stage_constraint()
        old_units = []
        with patch('rockingest_engine.provider.invoke') as provider:
            for _ in range(3):
                unit = self.next_observation(identifier); old_units.append(unit['id'])
                self.assertEqual(workflows.attempt_unit(str(unit['id']), 0), {'parserObservationFailed': 'processing_error'})
            provider.assert_not_called()
        with connect() as db:
            before = db.execute('SELECT id,receipt,error_code,completed_at FROM units WHERE id=ANY(%s) ORDER BY id', (old_units,)).fetchall()
            self.assertEqual(db.execute('SELECT state,attempts FROM parser_component_observations WHERE id=%s', (identifier,)).fetchone(),
                             {'state': 'failed', 'attempts': 3})
        database.migrate(); database.migrate()
        with connect() as db:
            self.assertEqual(db.execute('SELECT id,receipt,error_code,completed_at FROM units WHERE id=ANY(%s) ORDER BY id', (old_units,)).fetchall(), before)
            item = db.execute('SELECT * FROM parser_component_observations WHERE id=%s', (identifier,)).fetchone()
            self.assertEqual((item['state'], item['attempts'], item['execution_stage_recovered']), ('pending', 0, True))
            receipts = db.execute("SELECT details FROM audit WHERE action='parser.execution_stage_recovered' AND resource_id=%s", (identifier,)).fetchall()
            self.assertEqual(len(receipts), 1); self.assertEqual(receipts[0]['details']['previousAttempts'], 3)
        # A new generation gets distinct unit IDs, but only three real failures.
        with patch('rockingest_engine.provider.invoke', side_effect=ValueError('agent_invalid_output')) as provider:
            for _ in range(3):
                unit = self.next_observation(identifier); self.assertNotIn(unit['id'], old_units)
                self.assertEqual(workflows.attempt_unit(str(unit['id']), 0), {'parserObservationFailed': 'agent_invalid_output'})
            self.assertEqual(provider.call_count, 3)
        with connect() as db:
            # Simulate a later append-only migration replaying the SQL file.
            db.execute(Path(database.__file__).with_name('schema.sql').read_text())
            self.assertEqual(db.execute('SELECT state,attempts FROM parser_component_observations WHERE id=%s', (identifier,)).fetchone(),
                             {'state': 'failed', 'attempts': 3})

    def test_migration_does_not_recover_started_native_or_unrelated_failures(self):
        ids = []
        for evidence in ('span', 'provider', 'different_error'):
            row, _, _, extraction, _, _ = self.extracted()
            with connect() as db:
                identifier = feedback.queue(db, extraction, row)
            ids.append(identifier)
            unit = self.next_observation(identifier)
            if evidence == 'span':
                with timing.execution(unit): pass
            with connect() as db:
                if evidence == 'provider':
                    db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,
                        settings_revision,reasoning_settings,prompt_sha256,state)
                        VALUES(%s,%s,0,'parser_repair',%s,'test','test',1,'{}',%s,'failed')''',
                               (uid(), unit['id'], uid(), 'a'*64))
                feedback.failed(db, unit, 'agent_invalid_output' if evidence == 'different_error' else 'processing_error')
                db.execute("UPDATE parser_component_observations SET state='failed' WHERE id=%s", (identifier,))
        self.old_stage_constraint(); database.migrate()
        with connect() as db:
            for item in db.execute('SELECT state,attempts,execution_stage_recovered FROM parser_component_observations WHERE id=ANY(%s::uuid[])', (ids,)).fetchall():
                self.assertEqual(item, {'state': 'failed', 'attempts': 1, 'execution_stage_recovered': False})

    def test_repair_recovery_keeps_prior_units_and_requires_a_fresh_baseline(self):
        job, _, _, _, _ = self.setup_job(); request, _ = repair_tests.patch_request(); units = []
        with connect() as db:
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            db.execute("UPDATE parser_improvement_jobs SET state='ready_for_repair',request_blob=%s WHERE id=%s", (blobs.put(canonical(request)), job))
            for _ in range(3):
                db.execute('UPDATE parser_improvement_jobs SET retry_at=NULL WHERE id=%s', (job,)); repair.maintain(db)
                unit = db.execute('SELECT u.* FROM units u JOIN parser_improvement_jobs j ON j.work_id=u.id WHERE j.id=%s', (job,)).fetchone()
                units.append(unit['id']); repair.failed(db, unit, 'processing_error')
        self.old_stage_constraint(); database.migrate()
        with connect() as db:
            item = db.execute('SELECT * FROM parser_improvement_jobs WHERE id=%s', (job,)).fetchone()
            self.assertEqual((item['state'], item['attempts'], item['execution_stage_recovered']), ('needs_baseline', 0, True))
            self.assertEqual(db.execute('SELECT count(*) n FROM units WHERE id=ANY(%s) AND receipt IS NOT NULL', (units,)).fetchone()['n'], 3)
            db.execute("UPDATE parser_improvement_jobs SET state='ready_for_repair' WHERE id=%s", (job,)); repair.maintain(db)
            self.assertNotIn(db.execute('SELECT work_id FROM parser_improvement_jobs WHERE id=%s', (job,)).fetchone()['work_id'], units)

    def test_stage_constraint_still_rejects_unknown_stages(self):
        _, work, _, _ = self.fixture()
        with connect() as db:
            unit = db.execute('SELECT * FROM units WHERE id=%s', (work,)).fetchone()
        for stage in ('capture', 'ocr', 'conversion', 'extraction', 'verification', 'correction', 'parser_improvement'):
            with self.subTest(stage=stage), timing.execution(unit, stage): pass
        with self.assertRaises(psycopg.errors.CheckViolation):
            with timing.execution(unit, 'unregistered_stage'): pass

    def test_engine_account_waits_keep_the_same_observation_without_spending_attempts(self):
        row, _, _, extraction, _, _ = self.extracted()
        with connect() as db:
            identifier = feedback.queue(db, extraction, row)
        unit = self.next_observation(identifier)
        for attempt, code in enumerate(('provider_authentication_required', 'provider_account_unavailable')):
            with patch('rockingest_engine.provider.invoke', side_effect=RuntimeError(code)), patch.object(workflows, 'schedule_next'):
                self.assertEqual(workflows.attempt_unit(str(unit['id']), attempt)['waiting'], code)
            with connect() as db:
                item = db.execute('SELECT state,attempts,work_id FROM parser_component_observations WHERE id=%s', (identifier,)).fetchone()
                self.assertEqual(item, {'state': 'observing', 'attempts': 0, 'work_id': unit['id']})
                saved = db.execute('SELECT receipt,error_code,retry_at FROM units WHERE id=%s', (unit['id'],)).fetchone()
                self.assertIsNone(saved['receipt']); self.assertEqual(saved['error_code'], code); self.assertIsNotNone(saved['retry_at'])

    def test_all_authentication_wait_codes_are_non_consuming_for_both_learning_lanes(self):
        from rockingest_engine.connection_health import AUTH_ERRORS
        for code in (*AUTH_ERRORS, 'provider_account_unavailable', 'provider_rate_limited', 'agent_credential_busy',
                     'inference_account_wait', 'inference_settings_changed'):
            with self.subTest(code=code):
                self.assertFalse(feedback.failed(None, {}, code))
                self.assertFalse(repair.failed(None, {}, code))

    def test_wait_recovery_refunds_only_waits_and_preserves_paid_observations(self):
        identifiers = []; retained = {}
        for state, waits, paid, spent in [('failed', 3, False, 0), ('pending', 1, True, 0), ('failed', 2, True, 0), ('failed', 2, False, 1)]:
            row, _, _, extraction, _, _ = self.extracted()
            with connect() as db:
                identifier = feedback.queue(db, extraction, row); identifiers.append(identifier)
                ids = []
                for index in range(waits):
                    unit = add_unit(db, row['version_id'], 'parser_observe', str(identifier)+':'+str(index), {'observationId': identifier})
                    ids.append(unit)
                    db.execute("UPDATE units SET receipt=%s,error_code='provider_authentication_required',completed_at=now() WHERE id=%s",
                               (Jsonb({'componentObservationFailed': 'provider_authentication_required'}), unit))
                if spent:
                    unit = add_unit(db, row['version_id'], 'parser_observe', str(identifier)+':real-failure', {'observationId': identifier})
                    ids.append(unit)
                    db.execute("UPDATE units SET receipt=%s,error_code='agent_invalid_output',completed_at=now() WHERE id=%s",
                               (Jsonb({'componentObservationFailed': 'agent_invalid_output'}), unit))
                observed = blobs.put(canonical({'retained': 'paid source observation'})) if paid else None
                review = blobs.put(canonical({'accepted': False})) if paid and state=='failed' else None
                db.execute('''UPDATE parser_component_observations SET state=%s,attempts=%s,work_id=%s,
                    observation_blob=%s,review_blob=%s WHERE id=%s''', (state, waits+spent, ids[-1], observed, review, identifier))
                retained[identifier] = (observed, review, ids)
        with connect() as db: db.execute('DELETE FROM engine_schema WHERE version>=22')
        self.addCleanup(database.migrate); database.migrate(); database.migrate()
        with connect() as db:
            for index, identifier in enumerate(identifiers):
                row = db.execute('SELECT * FROM parser_component_observations WHERE id=%s', (identifier,)).fetchone()
                self.assertEqual(row['attempts'], 1 if index==3 else 0); self.assertTrue(row['provider_wait_recovered'])
                self.assertEqual(row['state'], 'failed' if index==2 else 'pending')
                self.assertEqual((row['observation_blob'],row['review_blob']), retained[identifier][:2])
                self.assertEqual(db.execute('SELECT count(*) n FROM units WHERE id=ANY(%s::uuid[]) AND receipt IS NOT NULL', (retained[identifier][2],)).fetchone()['n'], len(retained[identifier][2]))
                self.assertEqual(db.execute("SELECT count(*) n FROM audit WHERE action='parser.provider_waits_recovered' AND resource_id=%s", (identifier,)).fetchone()['n'], 1)
            db.execute('UPDATE settings SET paused=false WHERE id=1'); feedback.maintain(db)
            new = db.execute('SELECT work_id FROM parser_component_observations WHERE id=%s', (identifiers[0],)).fetchone()['work_id']
            self.assertNotIn(str(new), retained[identifiers[0]][2])
