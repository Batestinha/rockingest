"""Real workflow failures separated by account waits retain their recovery bound."""
import unittest
import threading
import time
from unittest.mock import patch

import test_interpretation_v2 as fixtures
from rockingest_engine import workflows, recovery
from rockingest_engine.db import connect, enqueue, uid


class ExecutionRecoveryTests(unittest.TestCase):
    setUpClass = classmethod(lambda cls: fixtures.InterpretationPersistenceTests.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: fixtures.InterpretationPersistenceTests.tearDownClass.__func__(cls))
    setUp = fixtures.InterpretationPersistenceTests.setUp
    tearDown = fixtures.InterpretationPersistenceTests.tearDown
    fixture = fixtures.InterpretationPersistenceTests.fixture

    def test_waits_do_not_hide_a_real_failure_or_spend_its_retry(self):
        identifier, work, _, _ = self.fixture()
        with connect() as db:
            db.execute('UPDATE settings SET paused=false WHERE id=1')
        errors = ['inference_account_wait', 'agent_incomplete_output', 'inference_account_wait',
                  'administrative_pause', 'provider_authentication_required', 'agent_incomplete_output']
        for number, code in enumerate(errors):
            with patch.object(workflows, 'perform', side_effect=RuntimeError(code)):
                result = workflows.attempt_unit(str(work), number)
            with connect() as db:
                unit = db.execute('SELECT * FROM units WHERE id=%s', (work,)).fetchone()
            if number == 0:
                self.assertIsNone(unit['last_execution_error'])
            else:
                self.assertEqual(unit['last_execution_error'], 'agent_incomplete_output')
            if number < len(errors)-1:
                self.assertIsNone(unit['receipt'])
            else:
                self.assertEqual(result, {'replanned': True})
                self.assertFalse(unit['receipt']['acceptedCoverage'])
        with connect() as db:
            row = db.execute('SELECT state FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()
            self.assertEqual(row['state'], 'diagnosing')
            self.assertEqual(db.execute('SELECT count(*) n FROM facts WHERE version_id=%s', (unit['version_id'],)).fetchone()['n'], 0)

    def test_large_queue_attempt_number_is_not_a_model_failure(self):
        unit = {'attempt': 1000, 'error_code': 'inference_account_wait', 'last_execution_error': None}
        self.assertFalse(recovery.should_replan(unit, 'agent_incomplete_output'))
        self.assertTrue(recovery.should_replan({**unit, 'last_execution_error': 'agent_timeout'}, 'agent_incomplete_output'))
        self.assertFalse(recovery.should_replan({**unit, 'last_execution_error': 'agent_timeout'}, 'provider_authentication_required'))

    def test_delayed_retry_waits_for_source_without_locking_its_unit(self):
        _, work, _, _ = self.fixture()
        with connect() as db:
            db.execute('UPDATE units SET workflow_id=%s WHERE id=%s', ('retry:'+str(work)+':0', work))
            version = db.execute('SELECT version_id FROM units WHERE id=%s', (work,)).fetchone()['version_id']
        label = 'retry-lock-test-'+str(uid())
        errors = []
        def connection():
            db = connect()
            db.execute("SELECT set_config('application_name',%s,false)", (label,))
            return db
        def retry():
            try: workflows.retry_once(str(work), 0)
            except Exception as error: errors.append(error)
        with patch.object(workflows, 'connect', side_effect=connection):
            worker = threading.Thread(target=retry)
            try:
                with connect() as source_lock:
                    source_lock.execute('SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE', (version,))
                    worker.start()
                    deadline = time.monotonic()+5
                    with connect() as observer:
                        while time.monotonic()<deadline:
                            waiting = observer.execute("SELECT 1 FROM pg_stat_activity WHERE application_name=%s AND wait_event_type='Lock'", (label,)).fetchone()
                            observer.commit()
                            if waiting: break
                            time.sleep(.02)
                    self.assertTrue(waiting, 'Retry did not reach the source lock')
                    # Arbitration can still lock its unit while the retry is
                    # waiting. The previous unit-then-source order fails here.
                    source_lock.execute('SELECT id FROM units WHERE id=%s FOR UPDATE NOWAIT', (work,))
            finally:
                worker.join(timeout=5)
            self.assertFalse(worker.is_alive())
            self.assertEqual(errors, [])
        with connect() as db:
            unit = db.execute('SELECT receipt,workflow_id FROM units WHERE id=%s', (work,)).fetchone()
            self.assertIsNone(unit['receipt']); self.assertIsNone(unit['workflow_id'])

    def test_execution_failure_and_publication_take_source_before_unit(self):
        for fails in (False, True):
            with self.subTest(failure=fails):
                _, work, _, _ = self.fixture()
                with connect() as db:
                    db.execute('UPDATE settings SET paused=false WHERE id=1')
                    db.execute("UPDATE units SET last_execution_error='agent_timeout' WHERE id=%s", (work,))
                    version = db.execute('SELECT version_id FROM units WHERE id=%s', (work,)).fetchone()['version_id']
                label = 'handoff-lock-test-'+str(uid())
                errors = []; performed = threading.Event()
                def connection():
                    db = connect(); db.execute("SELECT set_config('application_name',%s,false)", (label,)); return db
                def perform(*args):
                    performed.set()
                    if fails: raise RuntimeError('agent_timeout')
                    return {}
                def publish(db, unit, source, version, result):
                    # A version update is one of the operations a publication
                    # may need after owning its unit; it must not invert locks.
                    db.execute('SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE', (unit['version_id'],))
                    db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s", (unit['id'],))
                def execute():
                    try: workflows.attempt_unit(str(work), 0)
                    except Exception as error: errors.append(error)
                with patch.object(workflows, 'connect', side_effect=connection), patch.object(
                        workflows, 'perform', side_effect=perform), patch.object(workflows, 'commit_result', side_effect=publish):
                    worker = threading.Thread(target=execute)
                    try:
                        with connect() as source_lock:
                            source_lock.execute('SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE', (version,))
                            worker.start(); self.assertTrue(performed.wait(timeout=5))
                            deadline = time.monotonic()+5; waiting = None
                            with connect() as observer:
                                while time.monotonic()<deadline:
                                    waiting = observer.execute("SELECT 1 FROM pg_stat_activity WHERE application_name=%s AND wait_event_type='Lock'", (label,)).fetchone()
                                    observer.commit()
                                    if waiting: break
                                    time.sleep(.02)
                            self.assertTrue(waiting)
                            source_lock.execute('SELECT id FROM units WHERE id=%s FOR UPDATE NOWAIT', (work,))
                    finally:
                        worker.join(timeout=5)
                    self.assertFalse(worker.is_alive()); self.assertEqual(errors, [])
                with connect() as db:
                    unit = db.execute('SELECT receipt FROM units WHERE id=%s', (work,)).fetchone()
                    self.assertIsNotNone(unit['receipt'])
                    if fails: self.assertFalse(unit['receipt']['acceptedCoverage'])

    def test_finished_scheduler_without_work_receipt_recovers_once(self):
        cases = {}
        for kind in ('stranded', 'completed', 'queued', 'retired', 'running_call'):
            _, work, _, _ = self.fixture()
            cases[kind] = work
            with connect() as db:
                workflow = 'unit:'+str(work)+':legacy'
                enqueue(db, 'unit', workflow, [str(work), 0], queue='inference')
                if kind != 'queued':
                    db.execute("UPDATE dbos.workflow_status SET status='SUCCESS' WHERE workflow_uuid=%s", (workflow,))
                db.execute("UPDATE units SET workflow_id=%s,error_code='provider_authentication_required',last_execution_error='agent_timeout' WHERE id=%s", (workflow, work))
                if kind == 'completed':
                    db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s", (work,))
                if kind == 'retired':
                    db.execute('UPDATE sources SET retired_at=now() WHERE id=(SELECT v.source_id FROM versions v JOIN units u ON u.version_id=v.id WHERE u.id=%s)', (work,))
                if kind == 'running_call':
                    db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,
                        settings_revision,reasoning_settings,prompt_sha256,state)
                        VALUES(%s,%s,0,'topo_extraction',%s,'test','test',1,'{}',%s,'running')''',
                        (uid(), work, uid(), 'a'*64))
                    self.addCleanup(self.finish_native_fixture, work)
        with connect() as db:
            before = {r['id']: r for r in db.execute('SELECT * FROM units WHERE id=ANY(%s::uuid[])', (list(cases.values()),)).fetchall()}
            workflows.recover_jobs(db); workflows.recover_jobs(db)
            for name, work in cases.items():
                unit = db.execute('SELECT * FROM units WHERE id=%s', (work,)).fetchone()
                if name == 'stranded':
                    self.assertEqual(unit['attempt'], 1)
                    self.assertEqual(unit['workflow_id'], 'retry:'+str(work)+':1')
                    self.assertEqual(unit['last_execution_error'], 'agent_timeout')
                    self.assertIsNone(unit['receipt'])
                    self.assertEqual(db.execute("SELECT count(*) n FROM audit WHERE action='processing.workflow_recovered' AND resource_id=%s", (work,)).fetchone()['n'], 1)
                else:
                    self.assertEqual(unit, before[unit['id']])

    @staticmethod
    def finish_native_fixture(work):
        with connect() as db:
            db.execute("UPDATE agent_attempts SET state='failed',error_code='fixture_complete',finished_at=now() WHERE unit_id=%s", (work,))
