from __future__ import annotations

import base64
import json
import types
import unittest
from unittest.mock import patch

from climbing_ingest_worker import agent_broker
from climbing_ingest_worker.agent_catalog import catalog_entries,openai_session_identity
from climbing_ingest_worker.agent_runtime import AgentError


class FakeConnection:
    def __init__(self, *, another_model_ready: bool) -> None:
        self.another_model_ready = another_model_ready
        self.calls: list[tuple[str, list[object]]] = []

    def __enter__(self) -> "FakeConnection":
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def execute(self, statement: str, values: list[object]) -> object:
        self.calls.append((statement, values))
        if "SELECT EXISTS" in statement:
            return types.SimpleNamespace(fetchone=lambda: {"ready": self.another_model_ready})
        if "SELECT connection_revision FROM agent_connection_tests" in statement:
            return types.SimpleNamespace(fetchone=lambda: {"connection_revision": 1})
        if "SELECT capabilities FROM agent_connections" in statement:
            return types.SimpleNamespace(fetchone=lambda: {"capabilities": {}})
        return types.SimpleNamespace(rowcount=1)


class AgentBrokerConnectionTestPolicy(unittest.TestCase):
    def test_session_identity_fallback_is_isolated_and_exports_only_display_fields(self):
        def session(email,plan):
            claims={'email':email,'https://api.openai.com/auth':{'chatgpt_plan_type':plan,'chatgpt_account_id':'private-id'},'sub':'private-subject'}
            token='header.'+base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip('=')+'.signature'
            return {'tokens':{'id_token':token,'access_token':'private-access','refresh_token':'private-refresh'}}
        with patch('climbing_ingest_worker.agent_catalog.load_credential',side_effect=[session('first@example.org','plus'),session('second@example.org','pro')]):
            self.assertEqual(openai_session_identity('first-private-path'),{'email':'first@example.org','source':'provider','plan':'plus'})
            self.assertEqual(openai_session_identity('second-private-path'),{'email':'second@example.org','source':'provider','plan':'pro'})
        for invalid in [{'tokens':{'id_token':'invalid'}},{'email':'user-entered@example.org'},
                        {**session('stale@example.org','plus'),'OPENAI_API_KEY':'private-key'}]:
            with self.subTest(invalid_type=list(invalid)),patch('climbing_ingest_worker.agent_catalog.load_credential',return_value=invalid):
                self.assertEqual(openai_session_identity('private-path'),{'email':None,'source':'provider','plan':None})

    def test_subscription_catalog_retains_picker_metadata_without_descriptions(self) -> None:
        self.assertEqual(catalog_entries([{
            'model':'gpt-6.1-sol','displayName':'GPT-6.1 Sol','hidden':False,
            'defaultReasoningEffort':'medium','supportedReasoningEfforts':[
                {'reasoningEffort':'low','description':'discard me'},
                {'reasoningEffort':'medium','description':'discard me too'},
                {'reasoningEffort':'unsupported'}],
            'inputModalities':['text','image','unknown'],'secret':'must-not-survive'}],codex=True),[{
                'model':'gpt-6.1-sol','displayName':'GPT-6.1 Sol','reasoningEfforts':['low','medium','unsupported'],
                'defaultReasoningEffort':'medium','inputModalities':['text','image']}])

    def test_openai_api_catalog_keeps_only_text_models_newest_first(self) -> None:
        from climbing_ingest_worker.agent_catalog import openai_agent_catalog, openai_agent_model
        listing = [{'id': 'omni-moderation-2024-09-26', 'created': 9}, {'id': 'gpt-5.5', 'created': 5},
                   {'id': 'text-embedding-3-large', 'created': 8}, {'id': 'gpt-6.1-sol', 'created': 7},
                   {'id': 'gpt-image-2', 'created': 10}, {'id': 'gpt-realtime-2', 'created': 6}, {'id': 'whisper-1'},
                   {'id': 'tts-1-hd'}, {'id': 'gpt-4o-mini-transcribe'}, {'id': 'gpt-5-search-api'}, {'id': 'gpt-live-1'},
                   {'id': 'o3', 'created': 4}, {'id': 'chat-latest', 'created': 3}, {'id': 'ft:gpt-4o:org::abc', 'created': 2}]
        self.assertEqual([v['id'] for v in openai_agent_catalog(listing)], ['gpt-6.1-sol', 'gpt-5.5', 'o3', 'chat-latest', 'ft:gpt-4o:org::abc'])
        self.assertFalse(openai_agent_model(None))
        self.assertEqual([e['model'] for e in catalog_entries(openai_agent_catalog(listing))][0], 'gpt-6.1-sol')

    def test_catalog_parser_is_bounded_and_retains_only_model_identifiers(self) -> None:
        payload = {"data": [{"id": f"model-{index}", "secret": "must-not-survive"} for index in range(700)]}
        models = agent_broker.bounded_catalog_models("openai", payload)
        self.assertEqual(len(models), 500)
        self.assertEqual(models[0], "model-0")
        self.assertNotIn("must-not-survive", repr(models))

    def test_google_catalog_uses_native_names_and_rejects_unbounded_identifiers(self) -> None:
        self.assertEqual(agent_broker.bounded_catalog_models("google", {"models": [
            {"name": "models/gemini-2.5-flash"}, {"name": "invalid model"}, {"displayName": "not-an-id"}
        ]}), ["models/gemini-2.5-flash"])

    def test_account_fingerprint_survives_token_refresh_without_exposing_identity(self) -> None:
        first = agent_broker.credential_fingerprint("anthropic", {"claudeAiOauth": {"accountUuid": "account-1", "accessToken": "old"}})
        refreshed = agent_broker.credential_fingerprint("anthropic", {"claudeAiOauth": {"accountUuid": "account-1", "accessToken": "new"}})
        other = agent_broker.credential_fingerprint("anthropic", {"claudeAiOauth": {"accountUuid": "account-2", "accessToken": "new"}})
        self.assertEqual(first, refreshed)
        self.assertNotEqual(first, other)
        self.assertNotIn("account-1", first)
        openai_first = agent_broker.credential_fingerprint("openai", {"tokens": {"account_id": "account-3", "refresh_token": "old"}})
        openai_refreshed = agent_broker.credential_fingerprint("openai", {"tokens": {"account_id": "account-3", "refresh_token": "new"}})
        self.assertEqual(openai_first, openai_refreshed)

    def test_failed_catalog_refresh_preserves_the_last_successful_catalog_as_stale(self) -> None:
        captured: list[object] = []
        class CatalogConnection:
            def __enter__(self): return self
            def __exit__(self, *_args): return None
            def execute(self, _statement, values):
                captured.extend(values)
                return types.SimpleNamespace(rowcount=1)
        row = {"provider": "openai", "access_type": "api", "capabilities": {"modelCatalog": {
            "models": ["gpt-6-luna"], "fetchedAt": "2026-10-04T00:00:00Z", "stale": False,
            "errorCode": None, "source": "provider_api"}}}
        with patch.object(agent_broker, "connection", return_value=row), \
             patch.object(agent_broker, "_catalog_request", side_effect=AgentError("agent_catalog_unavailable")), \
             patch.object(agent_broker, "connect", return_value=CatalogConnection()):
            result = agent_broker._refresh_model_catalog("connection-1")
        self.assertEqual(result, {"state": "stale", "modelCount": 1, "errorCode": "agent_catalog_unavailable"})
        patch_value = captured[0].obj
        self.assertEqual(patch_value["modelCatalog"]["models"], ["gpt-6-luna"])
        self.assertTrue(patch_value["modelCatalog"]["stale"])

    def test_unsupported_model_does_not_degrade_connection_with_another_passed_model(self) -> None:
        connection = FakeConnection(another_model_ready=True)
        with patch.object(agent_broker, "connect", return_value=connection):
            agent_broker._record_connection_test_failure(
                "connection-1", "unsupported-model", "test-1",
                AgentError("agent_model_unavailable", retryable=True),
            )

        connection_update = next(call for call in connection.calls if "UPDATE agent_connections" in call[0])
        test_update = next(call for call in connection.calls if "UPDATE agent_connection_tests" in call[0])
        self.assertEqual(connection_update[1], ["ready", None, "connection-1", 1])
        self.assertEqual(test_update[1], ["failed", 3600, "agent_model_unavailable", "failed", "test-1"])
        self.assertIn("lease_expires_at=NULL", test_update[0])

    def test_unsupported_only_model_fails_closed_and_becomes_non_runnable(self) -> None:
        connection = FakeConnection(another_model_ready=False)
        with patch.object(agent_broker, "connect", return_value=connection):
            agent_broker._record_connection_test_failure(
                "connection-1", "unsupported-model", "test-1",
                AgentError("agent_model_unavailable", retryable=True),
            )

        connection_update = next(call for call in connection.calls if "UPDATE agent_connections" in call[0])
        test_update = next(call for call in connection.calls if "UPDATE agent_connection_tests" in call[0])
        self.assertEqual(connection_update[1], ["waiting", "agent_model_unavailable", "connection-1", 1])
        self.assertEqual(test_update[1][0], "failed")

    def test_retryable_canary_stays_queued_for_a_later_success(self) -> None:
        connection = FakeConnection(another_model_ready=False)
        with patch.object(agent_broker, "connect", return_value=connection):
            agent_broker._record_connection_test_failure(
                "connection-1", "gpt-6-luna", "test-1",
                AgentError("agent_test_waiting", retryable=True),
            )

        test_update = next(call for call in connection.calls if "UPDATE agent_connection_tests" in call[0])
        self.assertEqual(test_update[1][0], "queued")
        self.assertFalse(any("SELECT capabilities FROM agent_connections" in statement for statement, _ in connection.calls))


if __name__ == "__main__":
    unittest.main()
