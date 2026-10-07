"""Compare the SQL hint with the worker's historical-canary interpretation."""
import os
from pathlib import Path
import unittest
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb
from climbing_ingest_worker.native_reasoning import legacy_settings
from climbing_ingest_worker.task_routing import access_checked

URL = os.environ.get("LEGACY_CHECK_TEST_DATABASE_URL")


@unittest.skipUnless(URL, "requires isolated readiness parity database")
class LegacyCheckReadinessTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        assert "@rockingest-readiness-parity-db-20261007/" in URL
        cls.conn = psycopg.connect(URL, autocommit=True)
        cls.conn.execute("""CREATE TABLE agent_connections(id uuid,provider text,access_type text,
          endpoint text,enabled boolean,lifecycle_state text,credential_file text,capabilities jsonb);
          CREATE TABLE processing_settings(routing jsonb);""")
        cls.conn.execute((Path(__file__).resolve().parents[3] / "db/migrations/068_legacy_check_readiness.sql").read_text())

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()

    def compare(self, provider, model, access, settings, caps, vision=True):
        with self.conn.transaction():
            self.conn.execute("TRUNCATE agent_connections,processing_settings")
            self.conn.execute("""INSERT INTO agent_connections VALUES(%s,%s,%s,NULL,true,'active',
              '/etc/topomare/rockingest/secrets/test-only.json',%s)""", [uuid4(),provider,access,Jsonb(caps)])
            task = "runtime_review" if vision else "parser_repair"
            configuration = {"provider":provider,"model":model,"accessType":access,"reasoningSettings":settings}
            self.conn.execute("INSERT INTO processing_settings VALUES(%s)", [Jsonb({"tasks":{task:{"primary":configuration,"fallbacks":[]}}})])
            actual = self.conn.execute("SELECT access_checked FROM rockingest_task_accounts(%s)", [task]).fetchone()[0]
            expected = access_checked({"provider":provider,"access_type":access,"capabilities":caps},model,settings,vision)
            self.assertEqual(actual, expected)
            return actual

    def test_legacy_native_parameters_match_for_all_adapters(self):
        cases = [("openai","gpt-5.6-sol","subscription","high",None),
                 ("openai","gpt-6-luna","subscription","model_default",None),
                 ("anthropic","claude-opus-4-5","api","high",None),
                 ("anthropic","claude-sonnet-4-5","api","high",None),
                 ("anthropic","claude-sonnet-4-5","api",None,2048),
                 ("anthropic","claude-sonnet-4-5","subscription","high",2048),
                 ("google","gemini-3-pro","api","high",None),
                 ("google","gemini-3-pro","api","high",0),
                 ("cohere","command-a","api","high",2048)]
        cases += [(provider,"fixture-model","api","none",None)
                  for provider in ("deepseek","qwen","zai","xai","mistral","meta","kimi","minimax","cohere","compatible")]
        for provider,model,access,effort,budget in cases:
            for vision in (False,True):
                with self.subTest(provider=provider, model=model, budget=budget, vision=vision):
                    settings=legacy_settings(provider,model,access,effort,budget)
                    caps={"verifiedConfigurations":[{"model":model,"reasoningEffort":effort,
                          "reasoningBudget":budget,"vision":True,"registryVersion":"2026-10-05.3"}]}
                    self.assertTrue(self.compare(provider,model,access,settings,caps,vision))

    def test_invalid_evidence_never_becomes_a_successful_check(self):
        model="gpt-5.6-sol"; settings={"reasoning.effort":"high"}
        for entry in ({"reasoningEffort":"medium"}, {"reasoningEffort":"high","vision":False},
                      {"reasoningEffort":"high","registryVersion":"unknown"},
                      {"reasoningEffort":"high","reasoningSettings":settings,"nativeContract":"unknown"}):
            with self.subTest(entry=entry):
                self.assertFalse(self.compare("openai",model,"subscription",settings,
                  {"verifiedConfigurations":[{"model":model,**entry}],"testedModels":[model]}))
        self.assertTrue(self.compare("openai",model,"subscription",{}, {"testedModels":[model]}))
        self.assertFalse(self.compare("openai",model,"subscription",{},
          {"testedModels":[model],"verifiedConfigurations":[{"model":model,"reasoningEffort":"high"}]}))


if __name__ == "__main__":
    unittest.main()
