"""A reading held only because its provider kept failing reopens once when another provider is available (train 18).

2026-11-21: Penoita 6aeaa45e was held at 19:44 (held:repeated_recovery_plan) after Grok cut its diagnose and repair
answers short (agent_incomplete_output) while Grok was the only route. OpenAI came back at ~21:10 without a routing change
(routing_epoch last moved 11-19), so reopen_on_routing_change never reopened it and ~25 climbs waited on it."""
import inspect
import unittest
from unittest.mock import patch

from rockingest_engine import completion_policy as policy


class TheRule(unittest.TestCase):
    def test_held_on_one_provider_reopens_once_another_is_available(self):
        self.assertTrue(policy.technical_reopen_due(['agent_incomplete_output'], ['xai'], {'xai', 'openai'}, False))

    def test_it_stays_held_while_only_the_failing_provider_is_available(self):
        self.assertFalse(policy.technical_reopen_due(['agent_incomplete_output'], ['xai'], {'xai'}, False))
        self.assertFalse(policy.technical_reopen_due(['agent_incomplete_output'], ['xai', 'openai'], {'xai', 'openai'}, False))

    def test_never_twice_so_a_second_technical_failure_keeps_it_held(self):
        self.assertFalse(policy.technical_reopen_due(['agent_incomplete_output'], ['xai'], {'openai'}, True))
        self.assertIn('NOT EXISTS(SELECT 1 FROM audit a WHERE a.resource_id=i.id AND a.action=%s)',
                      inspect.getsource(policy.reopen_technical_holds), 'one reopen per root, ever')

    def test_only_holds_that_followed_technical_errors(self):
        self.assertFalse(policy.technical_reopen_due(['agent_incomplete_output', 'extraction_quote_not_in_evidence'],
                                                     ['xai'], {'openai'}, False))
        self.assertFalse(policy.technical_reopen_due([], ['xai'], {'openai'}, False), 'no recovery taken: no evidence')
        self.assertFalse(policy.technical_reopen_due(['agent_timeout'], [], {'openai'}, False), 'no failing provider known')


class FakeDb:
    def __init__(self):
        self.audits = []

    def execute(self, sql, params=None):
        text = ' '.join(sql.split())
        if 'FROM interpretation_units i JOIN versions v' in text:
            rows = [{'id': 'root-1', 'version_id': 'v'}, {'id': 'root-2', 'version_id': 'v'}]
        elif "receipt->>'replannedAfter' code" in text:
            rows = [{'code': 'agent_incomplete_output'}] if params[0] == 'root-1' else [{'code': 'extraction_quote_not_in_evidence'}]
        elif 'SELECT DISTINCT a.provider' in text:
            rows = [{'provider': 'xai'}]
        else:
            rows = []

        class R:
            def fetchall(self):
                return rows

            def fetchone(self):
                return rows[0] if rows else None
        return R()


class TheStep(unittest.TestCase):
    def setUp(self):
        policy._technical_checked[0] = float('-inf')

    def test_it_reopens_the_qualifying_root_only_and_audits_it(self):
        db = FakeDb()
        with patch.object(policy, 'available_providers', return_value={'xai', 'openai'}), \
                patch.object(policy, 'reopen_settled', return_value=['root-1']) as reopen, \
                patch('rockingest_engine.db.audit') as audited:
            self.assertEqual(policy.reopen_technical_holds(db, clock=lambda: 0.0), ['root-1'])
        reopen.assert_called_once_with(db, 'v', policy.TECHNICAL_HOLDS, only=['root-1'])
        self.assertEqual(audited.call_count, 1)
        self.assertEqual(audited.call_args[0][2], policy.TECHNICAL_REOPENED)
        self.assertEqual(audited.call_args[0][3], 'root-1')

    def test_it_runs_once_per_interval(self):
        db = FakeDb()
        with patch.object(policy, 'available_providers', return_value={'openai'}), \
                patch.object(policy, 'reopen_settled', return_value=['root-1']) as reopen, patch('rockingest_engine.db.audit'):
            policy.reopen_technical_holds(db, clock=lambda: 0.0)
            policy.reopen_technical_holds(db, clock=lambda: policy.TECHNICAL_REOPEN_EVERY_SECONDS - 1)
        self.assertEqual(reopen.call_count, 1)

    def test_reopen_settled_can_take_one_root_and_maintenance_calls_the_step_isolated(self):
        self.assertIn('i.id=ANY(%s::uuid[])', inspect.getsource(policy.reopen_settled))
        from rockingest_engine import workflows
        source = inspect.getsource(workflows)
        self.assertIn('reopen_technical_holds(db)', source)
        self.assertIn('with db.transaction():\n                reopen_technical_holds(db)', source)


if __name__ == '__main__':
    unittest.main()
