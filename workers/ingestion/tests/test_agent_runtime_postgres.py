from __future__ import annotations
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb
from climbing_ingest_worker.agent_runtime import AgentError,AgentRequest,execute_agent
from climbing_ingest_worker.task_routing import record_assessment,evidence_stats,TASK_ROLES
from psycopg.rows import dict_row

URL=os.environ.get('AGENT_RUNTIME_TEST_DATABASE_URL')
EXECUTION_URL=os.environ.get('AGENT_RUNTIME_TEST_EXECUTION_DATABASE_URL') or URL

@unittest.skipUnless(URL,'isolated agent runtime database is not configured')
class AgentRuntimePostgresTest(unittest.TestCase):
    def setUp(self):
        from urllib.parse import urlsplit
        self.assertIn(urlsplit(URL).hostname,{'rockingest-native-db-vnhoul','rockingest-heavy-lane-test-db','rockingest-heavy-lane-role-db'})
        with psycopg.connect(URL) as conn:
            self.assertEqual(conn.execute('SELECT current_database()').fetchone()[0],'climbing_guide_ingest')
            self.original=conn.execute('SELECT assignments,revision,routing FROM processing_settings WHERE singleton').fetchone()
            conn.execute('TRUNCATE agent_calls,agent_attempt_receipts CASCADE')
            self.primary,self.fallback=str(uuid4()),str(uuid4())
            capabilities=Jsonb({'verifiedConfigurations':[{'model':'claude-opus-4-5','reasoningSettings':{'output_config.effort':'high'},'nativeContract':'2026-10-06.1','vision':True,'verifiedAt':'2026-10-06T00:00:00Z'}]})
            for id in (self.primary,self.fallback):
                conn.execute("""INSERT INTO agent_connections(id,name,provider,access_type,credential_file,capabilities)
                    VALUES(%s,'Isolated fixture','anthropic','api','/etc/topomare/rockingest/secrets/test-only',%s)""",[id,capabilities])
            primary={'provider':'anthropic','accessType':'api','endpoint':None,'model':'claude-opus-4-5','reasoningSettings':{'output_config.effort':'high'},'accountPreferences':[self.primary,self.fallback]}
            routing={'version':3,'preferredAccountId':None,'tasks':{task:{'primary':primary,'fallbacks':[]} for task in TASK_ROLES}}
            conn.execute('UPDATE processing_settings SET routing=%s WHERE singleton',[Jsonb(routing)])
        self.directory=TemporaryDirectory();self.request=AgentRequest('runtime_review','test-only source context',str(uuid4()),Path(self.directory.name),
            output_schema={'type':'object','properties':{'fact':{'type':'string'}},'required':['fact'],'additionalProperties':False})
    def tearDown(self):
        self.directory.cleanup()
        with psycopg.connect(URL) as conn:
            conn.execute('UPDATE processing_settings SET assignments=%s,revision=%s,routing=%s WHERE singleton',[
                Jsonb(self.original[0]),self.original[1],Jsonb(self.original[2])])
            conn.execute('TRUNCATE agent_calls,agent_attempt_receipts,agent_connection_tests CASCADE')
            conn.execute('DELETE FROM agent_connections WHERE id=ANY(%s)',[[self.primary,self.fallback]])

    def test_preferred_account_order_retries_the_same_exact_configuration(self):
        attempted=[]
        def provider(connection,model,request):
            attempted.append((str(connection['id']),connection['provider'],model,request.reasoning_settings))
            if str(connection['id'])==self.primary:
                with psycopg.connect(URL) as conn:
                    conn.execute('UPDATE processing_settings SET revision=revision+1 WHERE singleton')
                raise AgentError('subscription_rate_limited',retryable=True)
            return '{"fact":"source-bound"}',{'promptTokenCount':10,'candidatesTokenCount':20}
        with patch('climbing_ingest_worker.agent_runtime.native_api',side_effect=provider):result=execute_agent(EXECUTION_URL,self.request)
        self.assertEqual(attempted,[(self.primary,'anthropic','claude-opus-4-5',{'output_config.effort':'high'}),(self.fallback,'anthropic','claude-opus-4-5',{'output_config.effort':'high'})])
        self.assertEqual((result.connection_id,result.provider,result.model,result.settings_revision),
            (self.fallback,'anthropic','claude-opus-4-5',self.original[1]))
        with psycopg.connect(URL) as conn:
            rows=conn.execute('SELECT state,model,settings_revision,job_id,selection_reason,reasoning_effort FROM agent_calls ORDER BY created_at').fetchall()
            self.assertEqual([row[0] for row in rows],['failed','succeeded'])
            self.assertTrue(all(str(row[3])==self.request.job_id for row in rows))
            self.assertTrue(all(row[4]=='preferred' and row[5]=='high' for row in rows))
            self.assertEqual(conn.execute('SELECT count(*) FROM agent_attempt_receipts').fetchone()[0],1)
            with self.assertRaises(psycopg.Error),conn.transaction():
                conn.execute("UPDATE agent_calls SET model='altered-after-execution' WHERE id=%s",[result.call_id])

    def test_schema_failure_never_creates_a_success_receipt(self):
        with patch('climbing_ingest_worker.agent_runtime.native_api',return_value=('{"different":"shape"}',{})),self.assertRaisesRegex(AgentError,'agent_schema_mismatch'):
            execute_agent(EXECUTION_URL,self.request)
        with psycopg.connect(URL) as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM agent_attempt_receipts').fetchone()[0],0)
            self.assertEqual(conn.execute("SELECT count(*) FROM agent_calls WHERE state='succeeded'").fetchone()[0],0)

    def test_only_independent_assessments_count_and_repeat_cases_are_not_double_counted(self):
        with patch('climbing_ingest_worker.agent_runtime.native_api',return_value=('{"fact":"source-bound"}',{})):
            first=execute_agent(EXECUTION_URL,self.request);second=execute_agent(EXECUTION_URL,self.request)
        with psycopg.connect(URL,row_factory=dict_row) as conn:
            self.assertEqual(evidence_stats(conn,self.request.task),{})
            record_assessment(conn,first.call_id,'agreement-only',True,'Another model agreed',kind='agreement')
            self.assertEqual(evidence_stats(conn,self.request.task),{})
            record_assessment(conn,first.call_id,'independent-fixture',True,'Independent fixture passed')
            record_assessment(conn,second.call_id,'independent-fixture',False,'Independent fixture failed')
            stats=list(evidence_stats(conn,self.request.task).values())
            self.assertEqual(len(stats),1)
            self.assertEqual((len(stats[0]),sum(stats[0].values())),(1,0))

if __name__=='__main__':unittest.main()
