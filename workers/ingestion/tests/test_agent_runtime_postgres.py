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

URL=os.environ.get('AGENT_RUNTIME_TEST_DATABASE_URL')

@unittest.skipUnless(URL,'isolated agent runtime database is not configured')
class AgentRuntimePostgresTest(unittest.TestCase):
    def setUp(self):
        with psycopg.connect(URL) as conn:
            self.assertEqual(conn.execute('SELECT current_database()').fetchone()[0],'rockingest_unattended')
            self.original=conn.execute('SELECT assignments,revision FROM processing_settings WHERE singleton').fetchone()
            conn.execute('TRUNCATE agent_calls,agent_attempt_receipts CASCADE')
            self.primary,self.fallback=str(uuid4()),str(uuid4())
            capabilities=Jsonb({'verifiedConfigurations':[{'model':'exact-model','reasoningEffort':'high','verifiedAt':'2026-10-05T00:00:00Z'}]})
            for id in (self.primary,self.fallback):
                conn.execute("""INSERT INTO agent_connections(id,name,provider,access_type,credential_file,capabilities)
                    VALUES(%s,'Isolated fixture','anthropic','api','/fixture/credential',%s)""",[id,capabilities])
            conn.execute('UPDATE processing_settings SET assignments=%s WHERE singleton',[
                Jsonb({'default':{'provider':'anthropic','model':'exact-model','reasoningEffort':'high',
                    'accountPreferences':[self.primary,self.fallback]},'overrides':{}})])
        self.directory=TemporaryDirectory();self.request=AgentRequest('runtime_review','test-only source context',str(uuid4()),Path(self.directory.name),
            output_schema={'type':'object','properties':{'fact':{'type':'string'}},'required':['fact'],'additionalProperties':False})
    def tearDown(self):
        self.directory.cleanup()
        with psycopg.connect(URL) as conn:
            conn.execute('UPDATE processing_settings SET assignments=%s,revision=%s WHERE singleton',[
                Jsonb(self.original[0]),self.original[1]])
            conn.execute('DELETE FROM agent_connections WHERE id=ANY(%s)',[[self.primary,self.fallback]])

    def test_preferred_account_order_retries_the_same_exact_configuration(self):
        attempted=[]
        def provider(connection,model,request):
            attempted.append((str(connection['id']),connection['provider'],model,request.reasoning_effort))
            if str(connection['id'])==self.primary:
                with psycopg.connect(URL) as conn:
                    conn.execute('UPDATE processing_settings SET revision=revision+1 WHERE singleton')
                raise AgentError('subscription_rate_limited',retryable=True)
            return '{"fact":"source-bound"}',{'promptTokenCount':10,'candidatesTokenCount':20}
        with patch('climbing_ingest_worker.agent_runtime.native_api',side_effect=provider):result=execute_agent(URL,self.request)
        self.assertEqual(attempted,[(self.primary,'anthropic','exact-model','high'),(self.fallback,'anthropic','exact-model','high')])
        self.assertEqual((result.connection_id,result.provider,result.model,result.settings_revision),
            (self.fallback,'anthropic','exact-model',self.original[1]))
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
            execute_agent(URL,self.request)
        with psycopg.connect(URL) as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM agent_attempt_receipts').fetchone()[0],0)
            self.assertEqual(conn.execute("SELECT count(*) FROM agent_calls WHERE state='succeeded'").fetchone()[0],0)

if __name__=='__main__':unittest.main()
