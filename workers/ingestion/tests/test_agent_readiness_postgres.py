from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import patch

import psycopg
from psycopg.rows import dict_row

from test_agent_runtime_postgres import AgentRuntimePostgresTest, URL, EXECUTION_URL
from climbing_ingest_worker.agent_runtime import AgentError, execute_agent
from climbing_ingest_worker import agent_broker
import os


class AgentReadinessPostgresTest(AgentRuntimePostgresTest):
    def override(self, account=None):
        return {'connectionId':account or self.primary,'model':'claude-opus-4-5',
                'reasoningSettings':{'output_config.effort':'high'}}

    def test_invalid_auth_blocks_overrides_until_changed_credentials_then_resumes_same_job(self):
        with patch('climbing_ingest_worker.agent_runtime.native_api',side_effect=AgentError('agent_auth_refresh_reused',retryable=True)) as provider:
            for _ in range(3):
                with self.assertRaisesRegex(AgentError,'agent_auth_refresh_reused'):
                    execute_agent(EXECUTION_URL,self.request,assignment_override=self.override())
            self.assertEqual(provider.call_count,1)
        with psycopg.connect(URL,row_factory=dict_row) as conn:
            row=conn.execute('SELECT * FROM agent_connections WHERE id=%s',[self.primary]).fetchone()
            self.assertEqual(row['auth_state'],'error')
            self.assertEqual(row['auth_blocked_revision'],row['configuration_revision'])
            self.assertEqual(row['auth_last_error_code'],'agent_auth_refresh_reused')
            conn.execute('UPDATE agent_connections SET configuration_revision=configuration_revision+1 WHERE id=%s',[self.primary])
        with patch('climbing_ingest_worker.agent_runtime.native_api',return_value=('{"fact":"source-bound"}',{})):
            execute_agent(EXECUTION_URL,self.request,assignment_override=self.override())
        with psycopg.connect(URL) as conn:
            self.assertEqual(conn.execute('SELECT auth_state,failure_streak,auth_blocked_revision,cooldown_until FROM agent_connections WHERE id=%s',[self.primary]).fetchone(),('ready',0,None,None))
            rows=conn.execute('SELECT state,job_id FROM agent_calls WHERE connection_id=%s ORDER BY created_at',[self.primary]).fetchall()
            self.assertEqual([r[0] for r in rows],['failed','succeeded'])
            self.assertTrue(all(str(r[1])==self.request.job_id for r in rows))

    def test_transient_backoff_is_account_scoped_and_overrides_cannot_bypass_it(self):
        for expected in (900,1800,3600,3600):
            with patch('climbing_ingest_worker.agent_runtime.native_api',side_effect=AgentError('agent_provider_unavailable',retryable=True)) as provider:
                with self.assertRaisesRegex(AgentError,'agent_provider_unavailable'):
                    execute_agent(EXECUTION_URL,self.request,assignment_override=self.override())
                with self.assertRaisesRegex(AgentError,'agent_account_cooldown'):
                    execute_agent(EXECUTION_URL,self.request,assignment_override=self.override())
                self.assertEqual(provider.call_count,1)
            with psycopg.connect(URL) as conn:
                delay=conn.execute('SELECT extract(epoch FROM cooldown_until-now()) FROM agent_connections WHERE id=%s',[self.primary]).fetchone()[0]
                self.assertTrue(expected-10 < delay <= expected)
            with patch('climbing_ingest_worker.agent_runtime.native_api',return_value=('{"fact":"source-bound"}',{})):
                result=execute_agent(EXECUTION_URL,self.request,assignment_override=self.override(self.fallback))
                self.assertEqual(result.connection_id,self.fallback)
            with psycopg.connect(URL) as conn:
                conn.execute("UPDATE agent_connections SET cooldown_until=now()-interval '1 second' WHERE id=%s",[self.primary])

    def test_concurrent_calls_share_one_account_refresh_lease(self):
        entered,release=Event(),Event()
        def provider(*args):
            entered.set()
            if not release.wait(10):raise RuntimeError('test synchronization timeout')
            return '{"fact":"source-bound"}',{}
        with patch('climbing_ingest_worker.agent_runtime.native_api',side_effect=provider) as call,ThreadPoolExecutor(max_workers=2) as pool:
            first=pool.submit(execute_agent,EXECUTION_URL,self.request,assignment_override=self.override())
            try:
                self.assertTrue(entered.wait(10))
                with self.assertRaisesRegex(AgentError,'agent_account_busy'):
                    execute_agent(EXECUTION_URL,self.request,assignment_override=self.override())
                self.assertEqual(call.call_count,1)
            finally:
                release.set()
            self.assertEqual(first.result(timeout=10).connection_id,self.primary)

    def test_provider_retry_after_extends_the_local_backoff(self):
        with patch('climbing_ingest_worker.agent_runtime.native_api',side_effect=AgentError('subscription_rate_limited',retryable=True,retry_after_seconds=7200)):
            with self.assertRaises(AgentError):execute_agent(EXECUTION_URL,self.request,assignment_override=self.override())
        with psycopg.connect(URL) as conn:
            delay=conn.execute('SELECT extract(epoch FROM cooldown_until-now()) FROM agent_connections WHERE id=%s',[self.primary]).fetchone()[0]
            self.assertTrue(7190 < delay <= 7200)

    def test_scheduler_checks_claim_only_one_canary_for_the_same_account(self):
        with psycopg.connect(URL) as conn:
            conn.execute('UPDATE agent_connections SET enabled=false WHERE id=%s',[self.fallback])
            for model in ('claude-opus-4-5','claude-sonnet-4-5'):
                conn.execute("""INSERT INTO agent_connection_tests(connection_id,model,reasoning_settings,
                    registry_version,needs_vision,connection_revision) VALUES(%s,%s,'{}','2026-10-06.1',true,1)""",[self.primary,model])
        entered,release=Event(),Event()
        def canary(account,model,run_id,*args):
            self.assertEqual(account,self.primary)
            entered.set()
            if not release.wait(10):raise RuntimeError('test synchronization timeout')
            with psycopg.connect(EXECUTION_URL) as conn:
                conn.execute("UPDATE agent_connection_tests SET state='succeeded',lease_expires_at=NULL WHERE id=%s",[run_id])
        with patch.dict(os.environ,{'DATABASE_URL':EXECUTION_URL}),patch.object(agent_broker,'test_connection',side_effect=canary) as call,ThreadPoolExecutor(max_workers=2) as pool:
            first=pool.submit(agent_broker.run_connection_check)
            try:
                self.assertTrue(entered.wait(10))
                self.assertEqual(agent_broker.run_connection_check()['outcome'],'idle')
                self.assertEqual(call.call_count,1)
            finally:release.set()
            self.assertEqual(first.result(timeout=10)['outcome'],'completed')

    def test_admitted_quantum_drains_ready_checks_but_preserves_future_retries(self):
        with psycopg.connect(URL) as conn:
            conn.execute('UPDATE agent_connections SET enabled=false WHERE id=%s',[self.fallback])
            ids=[]
            for model,delay in [('claude-opus-4-5',0),('claude-sonnet-4-5',0),('future-check',3600)]:
                ids.append(conn.execute("""INSERT INTO agent_connection_tests(connection_id,model,reasoning_settings,
                    registry_version,needs_vision,connection_revision,next_retry_at)
                    VALUES(%s,%s,'{}','2026-10-06.1',true,1,now()+(%s * interval '1 second')) RETURNING id""",
                    [self.primary,model,delay]).fetchone()[0])
        checked=[]
        def canary(account,model,run_id,settings,vision,revision,timeout):
            self.assertEqual(account,self.primary)
            self.assertGreaterEqual(timeout,60)
            self.assertLessEqual(timeout,170)
            checked.append(run_id)
            with psycopg.connect(EXECUTION_URL) as conn:
                conn.execute("UPDATE agent_connection_tests SET state='succeeded',lease_expires_at=NULL WHERE id=%s",[run_id])
        with patch.dict(os.environ,{'DATABASE_URL':EXECUTION_URL,'TOPOMARE_WORK_QUANTUM_SECONDS':'180'}), \
                patch.object(agent_broker,'test_connection',side_effect=canary):
            outcome=agent_broker.run_connection_checks()
        self.assertEqual(outcome['outcome'],'completed')
        self.assertEqual(set(checked),{str(i) for i in ids[:2]})
        with psycopg.connect(URL) as conn:
            self.assertEqual(conn.execute('SELECT state FROM agent_connection_tests WHERE id=%s',[ids[2]]).fetchone()[0],'queued')
