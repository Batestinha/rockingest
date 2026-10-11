"""Real transactional workflow failures; no queue/lease mock can pass these."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

URL = os.environ.get('STALE_QUEUE_TEST_DATABASE_URL')
MIGRATION = Path(__file__).resolve().parents[3] / 'db/migrations/076_durable_workflows.sql'


@unittest.skipUnless(URL, 'requires isolated workflow database')
class WorkflowPostgresTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = 'workflow_' + uuid4().hex
        with psycopg.connect(URL, autocommit=True) as conn:
            conn.execute('CREATE SCHEMA ' + cls.schema)
        with cls.connect() as conn:
            conn.execute(MIGRATION.read_text())
            conn.execute((MIGRATION.parent / "087_workflow_stage_fairness.sql").read_text())
            conn.execute((MIGRATION.parent / "088_workflow_empty_allocation_turns.sql").read_text())

    @classmethod
    def connect(cls):
        return psycopg.connect(URL, options='-csearch_path=' + cls.schema, row_factory=dict_row)

    @classmethod
    def tearDownClass(cls):
        with psycopg.connect(URL, autocommit=True) as conn:
            conn.execute('DROP SCHEMA ' + cls.schema + ' CASCADE')

    def setUp(self):
        self.owners = []
        with self.connect() as conn:
            conn.execute('TRUNCATE workflow_runs CASCADE')
        self.run = self.start()

    def tearDown(self):
        for owner in self.owners:
            owner.close()

    def call(self, action, args, conn=None):
        if conn is None:
            with self.connect() as own:
                return self.call(action, args, own)
        return conn.execute('SELECT rockingest_workflow(%s,%s) AS result', [action, Jsonb(args)]).fetchone()['result']

    def start(self, **overrides):
        return self.call('start', {'id': str(uuid4()), 'subjectKind': 'capture', 'subjectId': str(uuid4()),
            'inputKey': 'original-sha256', 'acceptedAt': '2026-10-07T15:47:04Z', **overrides})

    def enqueue(self, key='prepare', run=None, **overrides):
        return self.call('enqueue', {'runId': (run or self.run)['id'], 'key': key, 'kind': 'capture.prepare',
            'executor': 'rockingest-preparation', 'serviceClass': 'foreground', 'input': {'source': 'retained'},
            **overrides})

    def claim(self, task=None, conn=None, *, executor='rockingest-preparation', service_class='foreground'):
        token = str(uuid4())
        if conn is None:
            conn = self.connect()
            self.owners.append(conn)
        conn.execute("SELECT pg_advisory_lock(hashtext('rockingest-workflow-claim'),hashtext(%s))", [token])
        result = self.call('claim', {'token': token, 'executor': executor, 'serviceClass': service_class,
            'leaseSeconds': 300, **({'taskId': task['id']} if task else {})}, conn)
        conn.commit()
        return result

    def output(self, task, **overrides):
        return {'taskId': task['id'], 'token': task['claim_token'], 'sha256': 'a' * 64,
            'evidence': {'validated': True, 'artifactId': str(uuid4())}, **overrides}

    def finish(self, task, **overrides):
        return self.call('finish', self.output(task, **overrides))

    def row(self, task):
        with self.connect() as conn:
            return conn.execute('SELECT * FROM workflow_tasks WHERE id=%s', [task['id']]).fetchone()

    def test_explicit_retry_retains_attempts_and_cannot_bypass_dependencies_or_a_live_owner(self):
        prerequisite=self.enqueue('upstream')
        task=self.claim(prerequisite)
        with self.assertRaisesRegex(psycopg.Error,'only deferred work'):
            self.call('retry',{'taskId':task['id']})
        self.call('defer',{'taskId':task['id'],'token':task['claim_token'],'state':'defective',
            'reason':'isolated_tool_failure','interruptionClass':'defective',
            'retryAt':(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat()})
        dependent=self.enqueue('dependent',dependencies=[{'taskId':task['id']}],
            retryAt=(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat(),
            reason='isolated_recovery',interruptionClass='working')
        self.call('retry',{'taskId':dependent['id']})
        self.call('reconcile',{})
        self.assertIsNone(self.claim(dependent),'An operator retry cannot skip an unfinished prerequisite')
        self.call('retry',{'taskId':task['id']})
        self.call('reconcile',{})
        self.assertEqual(self.row(task)['attempt'],1)
        recovered=self.claim(task);self.assertEqual(recovered['attempt'],2)
        self.finish(recovered);self.call('reconcile',{})
        self.assertIsNotNone(self.claim(dependent))
        with self.assertRaisesRegex(psycopg.Error,'only deferred work'):
            self.call('retry',{'taskId':task['id']})

    def test_claim_requires_owner_and_excludes_duplicate_claims(self):
        task = self.enqueue()
        with self.assertRaisesRegex(psycopg.Error, 'session owner'):
            self.call('claim', {'token': str(uuid4()), 'executor': task['executor'], 'serviceClass': 'foreground', 'leaseSeconds': 300})
        with ThreadPoolExecutor(max_workers=2) as pool:
            claims = list(pool.map(lambda _: self.claim(task), range(2)))
        self.assertEqual(sum(claim is not None for claim in claims), 1)
        self.assertEqual(self.row(task)['attempt'], 1)

    def test_process_kill_recovers_without_waiting_for_lease_expiry(self):
        task = self.enqueue()
        script = '''
import os,sys,psycopg
from psycopg.types.json import Jsonb
from uuid import uuid4
conn=psycopg.connect(sys.argv[1],options='-csearch_path='+sys.argv[2])
token=str(uuid4())
conn.execute("SELECT pg_advisory_lock(hashtext('rockingest-workflow-claim'),hashtext(%s))",[token])
conn.execute("SELECT rockingest_workflow('claim',%s)",[Jsonb({'token':token,'executor':'rockingest-preparation','serviceClass':'foreground','leaseSeconds':900})])
conn.commit()
os._exit(137)
'''
        result = subprocess.run([sys.executable, '-c', script, URL, self.schema], check=False)
        self.assertEqual(result.returncode, 137)
        self.assertEqual(self.row(task)['state'], 'running')
        self.assertEqual(self.call('reconcile', {})['released'], 1)
        replacement = self.claim(task)
        self.assertEqual(replacement['attempt'], 2)
        with self.connect() as conn:
            incidents = conn.execute("SELECT * FROM workflow_events WHERE reason='executor_lost'").fetchall()
        self.assertEqual(len(incidents), 1)
        self.assertEqual(incidents[0]['interruption_class'], 'defective')
        self.assertEqual(self.call('reconcile', {})['released'], 0)

    def test_expired_but_live_owner_cannot_publish_or_renew(self):
        first = self.claim(self.enqueue())
        with self.connect() as conn:
            conn.execute("UPDATE workflow_tasks SET lease_expires_at=now()-interval '1 second' WHERE id=%s", [first['id']])
        self.call('reconcile', {})
        second = self.claim()
        self.assertNotEqual(first['claim_token'], second['claim_token'])
        for action, args in [('finish', self.output(first)), ('checkpoint', self.output(first, key='page:1')),
                             ('heartbeat', {'taskId': first['id'], 'token': first['claim_token'], 'leaseSeconds': 300})]:
            with self.subTest(action=action), self.assertRaisesRegex(psycopg.Error, 'claim lost'):
                self.call(action, args)
        self.finish(second)

    def test_atomic_output_and_successor_rollback_then_idempotent_commit(self):
        task = self.claim(self.enqueue())
        successor = {'key': 'page:1:extract', 'kind': 'page.extract', 'executor': task['executor'],
                     'serviceClass': 'foreground', 'input': {'page': 1}}
        args = self.output(task, successors=[successor])
        conn = self.connect()
        self.call('finish', args, conn)
        conn.close()  # crash before commit, after all completion statements
        with self.connect() as check:
            self.assertEqual(check.execute('SELECT count(*) AS n FROM workflow_results').fetchone()['n'], 0)
            self.assertEqual(check.execute('SELECT count(*) AS n FROM workflow_tasks').fetchone()['n'], 1)
        self.assertEqual(self.row(task)['state'], 'running')
        first = self.call('finish', args)
        self.assertEqual(self.call('finish', args), first)  # lost ACK after commit
        next_task = self.claim()
        self.assertEqual(next_task['task_key'], 'page:1:extract')
        self.assertEqual(next_task['state'], 'running')
        with self.assertRaisesRegex(psycopg.Error, 'completion conflict'):
            self.call('finish', {**args, 'successors': []})

    def test_file_publication_without_commit_is_reusable_and_never_complete(self):
        from climbing_ingest_worker.capture_preparation import publish
        task = self.claim(self.enqueue())
        with tempfile.TemporaryDirectory() as directory:
            source, target = Path(directory)/'input', Path(directory)/'immutable'/'page'
            source.write_bytes(b'validated retained source artifact')
            digest = sha256(source.read_bytes()).hexdigest()
            publish(source, target, digest)
            self.owners[-1].close()  # executor lost between file publication and DB receipt
            self.call('reconcile', {})
            self.assertEqual(self.row(task)['state'], 'ready')
            second = self.claim(task)
            publish(source, target, digest)
            self.finish(second, sha256=digest, evidence={'path': str(target), 'validated': True})
            self.assertEqual(target.read_bytes(), source.read_bytes())

    def test_checkpoints_are_idempotent_and_heartbeat_is_not_progress(self):
        task = self.claim(self.enqueue())
        args = self.output(task, key='page:1')
        self.call('checkpoint', args)
        before = self.row(task)
        self.call('checkpoint', args)
        self.call('heartbeat', {'taskId': task['id'], 'token': task['claim_token'], 'leaseSeconds': 300})
        after = self.row(task)
        self.assertEqual(after['progress_units'], 1)
        self.assertEqual(after['last_progress_at'], before['last_progress_at'])
        self.assertGreater(after['heartbeat_at'], before['heartbeat_at'])
        with self.assertRaisesRegex(psycopg.Error, 'result conflict'):
            self.call('checkpoint', {**args, 'sha256': 'b'*64})

    def test_dependency_release_and_reconciliation_of_missing_release(self):
        parent = self.enqueue()
        child = self.enqueue('present', dependencies=[parent['id']])
        self.assertEqual(child['state'], 'waiting')
        self.assertIsNone(self.claim(child))
        self.finish(self.claim(parent))
        self.assertEqual(self.row(child)['state'], 'ready')
        # Model an older writer losing the release, independently of the finish
        # implementation: reconciliation must restore a runnable successor.
        with self.connect() as conn:
            conn.execute("UPDATE workflow_tasks SET state='waiting' WHERE id=%s", [child['id']])
        self.assertEqual(self.call('reconcile', {})['released'], 1)
        self.assertIsNotNone(self.claim(child))

    def test_task_identity_cannot_change_on_duplicate_enqueue(self):
        self.enqueue()
        with self.assertRaisesRegex(psycopg.Error, 'identity conflict'):
            self.enqueue(input={'source': 'different'})
        other = self.enqueue('other')
        with self.assertRaisesRegex(psycopg.Error, 'identity conflict'):
            self.enqueue(dependencies=[other['id']])

    def test_completion_requires_sealed_discovery_and_all_tasks_and_children(self):
        child = self.start()
        self.call('child', {'runId': self.run['id'], 'childId': child['id']})
        final_task = self.enqueue('final',kind='source.finalize')
        self.assertIsNone(self.claim(final_task))
        self.call('seal',{'runId':self.run['id']})
        self.assertIsNone(self.claim(final_task))
        child_final_task=self.enqueue('final',run=child,kind='source.finalize')
        self.assertIsNone(self.claim(child_final_task))
        self.call('seal',{'runId':child['id']})
        self.finish(self.claim(child_final_task))
        final=self.claim(final_task)
        self.assertIsNotNone(final)
        args=self.output(final)
        # Even after a successful claim, a concurrently registered obligation
        # prevents completion. The finish transaction rechecks closure.
        missing=self.enqueue('required-page')
        with self.assertRaisesRegex(psycopg.Error,'remaining automated obligations'):
            self.call('finish',args)
        self.finish(self.claim(missing))
        self.call('finish',args)
        with self.connect() as conn:
            progress = conn.execute('SELECT * FROM workflow_progress WHERE run_id=%s', [self.run['id']]).fetchone()
        self.assertEqual(progress['state'], 'completed')
        self.assertEqual(progress['remaining_tasks'], 0)
        self.assertEqual(progress['remaining_children'], 0)

    def test_closed_discovery_cannot_accept_unaccounted_children(self):
        child = self.start()
        self.call('seal', {'runId': self.run['id']})
        with self.assertRaisesRegex(psycopg.Error, 'discovery is closed'):
            self.call('child', {'runId': self.run['id'], 'childId': child['id']})

    def test_children_cannot_form_cycles(self):
        child = self.start()
        self.call('child', {'runId': self.run['id'], 'childId': child['id']})
        with self.assertRaisesRegex(psycopg.Error, 'child cycle'):
            self.call('child', {'runId': child['id'], 'childId': self.run['id']})

    def test_retry_and_external_blocks_have_classified_next_action(self):
        task = self.claim(self.enqueue())
        with self.assertRaisesRegex(psycopg.Error, 'next action time'):
            self.call('defer', {'taskId': task['id'], 'token': task['claim_token'], 'state': 'external',
                'reason': 'no_provider_account', 'interruptionClass': 'external'})
        self.call('defer', {'taskId': task['id'], 'token': task['claim_token'], 'state': 'external',
            'reason': 'no_provider_account', 'interruptionClass': 'external',
            'retryAt': (datetime.now(timezone.utc)+timedelta(minutes=5)).isoformat()})
        self.assertIsNone(self.claim())
        with self.connect() as conn:
            pending = conn.execute('SELECT * FROM workflow_pending').fetchone()
            progress = conn.execute('SELECT * FROM workflow_progress WHERE run_id=%s', [self.run['id']]).fetchone()
            self.assertEqual((pending['queued'], pending['blocked'], progress['external_blocks']), (0, 1, 1))
            self.assertEqual(pending['retry_at'], progress['next_action_at'])
            conn.execute("UPDATE workflow_tasks SET available_at=now()-interval '1 second' WHERE id=%s", [task['id']])
        self.call('reconcile', {})
        self.assertIsNotNone(self.claim())

    def test_scheduled_recovery_is_classified_and_respects_prerequisites(self):
        upstream=self.enqueue()
        downstream=self.enqueue(key='repair',dependencies=[upstream['id']],
            retryAt=(datetime.now(timezone.utc)+timedelta(minutes=1)).isoformat(),
            reason='verification_discrepancy',interruptionClass='defective')
        self.assertEqual(self.row(downstream)['state'],'defective')
        self.assertIsNone(self.claim(downstream))
        with self.connect() as conn:
            conn.execute('UPDATE workflow_tasks SET available_at=now() WHERE id=%s',[downstream['id']])
        self.call('reconcile',{})
        self.assertIsNone(self.claim(downstream),'A due retry still needs its prerequisite receipt')
        self.finish(self.claim(upstream))
        self.call('reconcile',{})
        self.assertIsNotNone(self.claim(downstream))

    def test_new_run_preserves_original_acceptance_and_fences_old_owner(self):
        old = self.claim(self.enqueue())
        self.call('checkpoint', self.output(old, key='page:1'))
        self.call('supersede', {'runId': self.run['id'], 'reason': 'reprocess_retained_original'})
        fresh = self.start(subjectId=self.run['subject_id'], predecessorId=self.run['id'])
        self.assertEqual(fresh['accepted_at'], self.run['accepted_at'])
        self.assertGreater(fresh['started_at'], self.run['started_at'])
        with self.assertRaisesRegex(psycopg.Error, 'claim lost'):
            self.finish(old)
        with self.connect() as conn:
            self.assertEqual(conn.execute('SELECT count(*) AS n FROM workflow_results').fetchone()['n'], 1)

    def test_result_history_is_immutable(self):
        task = self.claim(self.enqueue())
        self.finish(task)
        for table in ['workflow_attempts', 'workflow_results', 'workflow_events']:
            with self.subTest(table=table), self.assertRaisesRegex(psycopg.Error, 'append-only'), self.connect() as conn:
                conn.execute('DELETE FROM ' + table)

    def test_source_fairness_rotates_after_bounded_yield(self):
        other = self.start()
        first = self.enqueue()
        second = self.enqueue(run=other)
        claimed = self.claim()
        self.assertEqual(claimed['id'], first['id'])
        self.call('checkpoint', self.output(claimed, key='page:1'))
        self.call('defer', {'taskId': first['id'], 'token': claimed['claim_token'], 'state': 'ready',
            'reason': 'quantum_complete', 'interruptionClass': 'working'})
        self.assertEqual(self.claim()['id'], second['id'])

    def test_allocation_expiry_without_output_preserves_an_unserved_sources_turn(self):
        first = self.enqueue()
        second = self.enqueue(run=self.start())
        empty = self.claim()
        self.call('defer', {'taskId': empty['id'], 'token': empty['claim_token'], 'state': 'ready',
            'reason': 'quantum_complete', 'interruptionClass': 'working'})
        retried = self.claim()
        self.assertEqual(retried['id'], first['id'])
        self.assertEqual(retried['attempt'], 2)
        self.call('checkpoint', self.output(retried, key='page:1'))
        self.call('defer', {'taskId': retried['id'], 'token': retried['claim_token'], 'state': 'ready',
            'reason': 'quantum_complete', 'interruptionClass': 'working'})
        self.assertEqual(self.claim()['id'], second['id'])

    def test_empty_yield_retains_previous_service_and_replayed_output_is_not_new_service(self):
        first = self.enqueue()
        second = self.enqueue(run=self.start())
        receipts = {}
        for task in [first, second]:
            claimed = self.claim(task)
            receipts[task['id']] = self.output(claimed, key='page:1')
            self.call('checkpoint', receipts[task['id']])
            self.call('defer', {'taskId': claimed['id'], 'token': claimed['claim_token'], 'state': 'ready',
                'reason': 'quantum_complete', 'interruptionClass': 'working'})
        before = self.row(first)['last_dispatched_at']
        for replay in [False, True]:
            with self.subTest(replayed_checkpoint=replay):
                empty = self.claim(first)
                if replay:
                    self.call('checkpoint', {**receipts[first['id']], 'token': empty['claim_token']})
                self.call('defer', {'taskId': empty['id'], 'token': empty['claim_token'], 'state': 'ready',
                    'reason': 'quantum_complete', 'interruptionClass': 'working'})
                self.assertEqual(self.row(first)['last_dispatched_at'], before)
        self.assertEqual(self.claim()['id'], first['id'])

    def test_other_executor_cannot_consume_a_sources_extraction_turn(self):
        other = self.start()
        first = self.enqueue('extract', executor='rockingest-ingestion')
        second = self.enqueue('extract', run=other, executor='rockingest-ingestion')
        # A late preparation/check/evidence receipt is service in that stage,
        # not evidence that this source has received any extraction time.
        prepared = self.claim(self.enqueue('prepare'))
        self.finish(prepared)
        self.assertEqual(self.claim(executor='rockingest-ingestion')['id'], first['id'])

    def test_other_service_class_cannot_consume_a_sources_foreground_turn(self):
        other = self.start()
        first = self.enqueue('foreground')
        self.enqueue('foreground', run=other)
        background = self.enqueue('background', serviceClass='background')
        self.finish(self.claim(background, service_class='background'))
        self.assertEqual(self.claim()['id'], first['id'])

    def test_completed_page_tasks_preserve_source_turns_within_the_executor(self):
        other = self.start()
        for page in range(6):
            self.enqueue('page:' + str(page))
        peer = self.enqueue('page:0', run=other)
        self.finish(self.claim())
        # Looking only at ready tasks loses the first source's completed turn
        # and lets a large website's fresh page tasks starve a small PDF.
        self.assertEqual(self.claim()['id'], peer['id'])

    def test_page_receipt_releases_only_its_dependents_before_source_completion(self):
        extraction = self.enqueue('extract')
        first = self.enqueue('present:1', dependencies=[{'taskId': extraction['id'], 'resultKey': 'page:1'}])
        second = self.enqueue('present:2', dependencies=[{'taskId': extraction['id'], 'resultKey': 'page:2'}])
        source_check = self.enqueue('verify', dependencies=[extraction['id']])
        claimed = self.claim(extraction)
        self.call('checkpoint', self.output(claimed, key='page:1'))
        self.assertEqual(self.row(first)['state'], 'ready')
        self.assertEqual(self.row(second)['state'], 'waiting')
        self.assertEqual(self.row(source_check)['state'], 'waiting')
        self.assertEqual(self.row(extraction)['state'], 'running')
        self.assertEqual(self.enqueue('present:1', dependencies=[{'taskId': extraction['id'], 'resultKey': 'page:1'}])['id'], first['id'])
        with self.assertRaisesRegex(psycopg.Error, 'identity conflict'):
            self.enqueue('present:1', dependencies=[{'taskId': extraction['id'], 'resultKey': 'page:2'}])

    def test_lost_owner_rotates_behind_fresh_work_without_losing_retry_identity(self):
        first=self.enqueue('first');second=self.enqueue('second')
        old=self.claim(first)
        self.owners[-1].close()
        self.call('reconcile',{})
        self.assertEqual(self.claim()['id'],second['id'])
        retried=self.claim()
        self.assertEqual(retried['id'],first['id'])
        self.assertEqual(retried['attempt'],2)

    def test_suspend_resume_fences_previous_owner_even_with_a_live_session(self):
        task = self.claim(self.enqueue())
        self.call('suspend', {'runId': self.run['id'], 'reason': 'user_pause'})
        self.assertIsNone(self.claim())
        self.call('resume', {'runId': self.run['id'], 'reason': 'user_continue'})
        self.call('resume', {'runId': self.run['id'], 'reason': 'idempotent_retry'})
        with self.assertRaisesRegex(psycopg.Error, 'claim lost'):
            self.finish(task)
        self.call('reconcile', {})
        replacement = self.claim()
        self.assertEqual(replacement['attempt'], 2)
        self.assertNotEqual(replacement['claim_token'], task['claim_token'])

    def test_repeated_interruption_does_not_jump_a_later_source(self):
        other = self.start()
        first = self.enqueue()
        second = self.enqueue(run=other)
        claimed = self.claim()
        self.owners[-1].close()
        self.call('reconcile', {})
        competitor = self.claim()
        self.assertEqual(competitor['id'],second['id'])
        self.call('checkpoint', self.output(competitor, key='page:1'))
        self.call('defer', {'taskId':second['id'],'token':competitor['claim_token'],'state':'ready',
            'reason':'quantum_complete','interruptionClass':'working'})
        recovered = self.claim()
        self.assertEqual(recovered['id'], first['id'])
        self.call('checkpoint', self.output(recovered, key='page:1'))
        self.call('defer', {'taskId': first['id'], 'token': recovered['claim_token'], 'state': 'ready',
            'reason': 'quantum_complete', 'interruptionClass': 'working'})
        self.assertEqual(self.claim()['id'], second['id'])


if __name__ == '__main__':
    unittest.main()
