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
            self.original=conn.execute('SELECT assignments,fallbacks,revision,monthly_api_budget_usd FROM processing_settings WHERE singleton').fetchone()
            conn.execute('TRUNCATE agent_calls,agent_attempt_receipts CASCADE')
            self.primary,self.fallback=str(uuid4()),str(uuid4())
            for id,provider in ((self.primary,'anthropic'),(self.fallback,'google')):
                conn.execute("INSERT INTO agent_connections(id,name,provider,access_type) VALUES(%s,'Isolated fixture',%s,'api')",[id,provider])
            conn.execute('UPDATE processing_settings SET assignments=%s,fallbacks=%s,monthly_api_budget_usd=NULL WHERE singleton',[
                Jsonb({'default':{'connectionId':self.primary,'model':'primary-model'},'overrides':{}}),
                Jsonb([{'connectionId':self.fallback,'model':'explicit-fallback-model'}])])
        self.directory=TemporaryDirectory();self.request=AgentRequest('runtime_review','test-only source context',str(uuid4()),Path(self.directory.name),
            output_schema={'type':'object','properties':{'fact':{'type':'string'}},'required':['fact'],'additionalProperties':False})
    def tearDown(self):
        self.directory.cleanup()
        with psycopg.connect(URL) as conn:
            conn.execute('UPDATE processing_settings SET assignments=%s,fallbacks=%s,revision=%s,monthly_api_budget_usd=%s WHERE singleton',[
                Jsonb(self.original[0]),Jsonb(self.original[1]),self.original[2],self.original[3]])

    def test_explicit_fallback_preserves_actual_provider_and_attempt_assignment(self):
        attempted=[]
        def provider(connection,model,request):
            attempted.append((connection['provider'],model))
            if connection['provider']=='anthropic':
                with psycopg.connect(URL) as conn:
                    conn.execute('UPDATE processing_settings SET revision=revision+1 WHERE singleton')
                raise AgentError('subscription_rate_limited',retryable=True)
            return '{"fact":"source-bound"}',{'promptTokenCount':10,'candidatesTokenCount':20}
        with patch('climbing_ingest_worker.agent_runtime.native_api',side_effect=provider):result=execute_agent(URL,self.request)
        self.assertEqual(attempted,[('anthropic','primary-model'),('google','explicit-fallback-model')])
        self.assertEqual((result.provider,result.model,result.settings_revision),('google','explicit-fallback-model',self.original[2]))
        with psycopg.connect(URL) as conn:
            rows=conn.execute('SELECT state,model,settings_revision,job_id FROM agent_calls ORDER BY created_at').fetchall()
            self.assertEqual([row[0] for row in rows],['failed','succeeded'])
            self.assertTrue(all(str(row[3])==self.request.job_id for row in rows))
            self.assertEqual(conn.execute('SELECT count(*) FROM agent_attempt_receipts').fetchone()[0],1)
            with self.assertRaises(psycopg.Error),conn.transaction():
                conn.execute("UPDATE agent_calls SET model='altered-after-execution' WHERE id=%s",[result.call_id])

    def test_schema_failure_never_creates_a_success_receipt(self):
        with patch('climbing_ingest_worker.agent_runtime.native_api',return_value=('{"different":"shape"}',{})),self.assertRaisesRegex(AgentError,'agent_schema_mismatch'):
            execute_agent(URL,self.request)
        with psycopg.connect(URL) as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM agent_attempt_receipts').fetchone()[0],0)
            self.assertEqual(conn.execute("SELECT count(*) FROM agent_calls WHERE state='succeeded'").fetchone()[0],0)

    def test_set_budget_waits_for_pricing_without_calling_a_provider(self):
        with psycopg.connect(URL) as conn:conn.execute('UPDATE processing_settings SET monthly_api_budget_usd=10 WHERE singleton')
        with patch('climbing_ingest_worker.agent_runtime.native_api') as provider,self.assertRaisesRegex(AgentError,'agent_budget_pricing_unavailable'):
            execute_agent(URL,self.request)
        provider.assert_not_called()
        with psycopg.connect(URL) as conn:self.assertEqual(conn.execute('SELECT count(*) FROM agent_calls').fetchone()[0],0)

if __name__=='__main__':unittest.main()
