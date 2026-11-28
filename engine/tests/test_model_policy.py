"""Selection needs independent evidence, never transport success or duplicate votes."""
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from rockingest_engine import model_policy as p


class ModelPolicyTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 11, 16, tzinfo=timezone.utc)
        self.policy = p.policy({'adaptive': {'enabled': True}})

    def evidence(self, case, passed=True, model='challenger', **values):
        return {'configuration_key': model, 'case_key': case, 'kind': 'independent_review',
                'passed': passed, 'observed_at': self.now, 'source_key': 'source-' + str(int(case) % 3),
                'details': {}, **values}

    def test_successful_execution_and_self_report_do_not_qualify(self):
        rows = [self.evidence(str(i), kind='execution') for i in range(100)]
        rows += [self.evidence(str(i), kind='self_report') for i in range(100)]
        stats = p.statistics(rows, self.policy, self.now)['challenger']
        self.assertEqual(stats['cases'], 0)
        self.assertEqual(stats['completedCalls'], 100)
        self.assertFalse(stats['qualified'])

    def test_multiple_human_facts_have_one_vote_and_do_not_erase_other_rejections(self):
        rows = [self.evidence('1', False, kind='human_review', details={'facetKey': 'fact:one'}),
                self.evidence('1', True, kind='human_review', details={'facetKey': 'fact:two'},
                              observed_at=self.now + timedelta(seconds=1))]
        stats = p.statistics(rows, self.policy, self.now + timedelta(seconds=2))['challenger']
        self.assertEqual((stats['cases'], stats['failed'], stats['passed']), (1, 1, 0))
        rows.append({**rows[0], 'passed': True, 'observed_at': self.now + timedelta(seconds=2)})
        stats = p.statistics(rows * 3, self.policy, self.now + timedelta(seconds=3))['challenger']
        self.assertEqual((stats['cases'], stats['passed']), (1, 1))

    def test_source_diversity_and_recency_are_required(self):
        rows = [self.evidence(str(i), source_key='one-source') for i in range(20)]
        self.assertFalse(p.statistics(rows, self.policy, self.now)['challenger']['qualified'])
        rows = [self.evidence(str(i)) for i in range(20)]
        self.assertTrue(p.statistics(rows, self.policy, self.now)['challenger']['qualified'])
        self.assertFalse(p.statistics(rows, self.policy, self.now + timedelta(days=90))['challenger']['qualified'])

    def test_exploration_is_replay_stable_and_respects_caps_and_retries(self):
        order = ['primary', 'new', 'older']
        stats = {'older': {'weight': 10}}
        work = next(str(i) for i in range(1000) if p.experiment(order, stats, str(i), self.policy))
        self.assertEqual(p.experiment(order, stats, work, self.policy), 'new')
        self.assertEqual(p.experiment(order, stats, work, self.policy), p.experiment(order, stats, work, self.policy))
        for options in ({'used': 12}, {'attempt': 1}, {'route_offset': 1}):
            self.assertIsNone(p.experiment(order, stats, work, self.policy, **options))

    def test_measured_performance_reorders_only_tried_models(self):
        def choice(provider, model):
            return {'provider': provider, 'accessType': 'subscription', 'model': model, 'reasoningSettings': {}}
        prior = [choice('openai', 'gpt-6.1-sol'), choice('anthropic', 'claude-opus-5-5'), choice('xai', 'grok-4.7')]
        keys = [p.key(item) for item in prior]
        extra = choice('openai', 'gpt-untried')
        self.assertEqual(p.performance_order(prior, prior + [extra], {}), keys)
        self.assertFalse(p.any_measured({}))
        grok = {'cases': 8, 'lower': 0.9, 'completedCalls': 8, 'otherCalls': 0, 'meanSeconds': 30}
        self.assertEqual(p.performance_order(prior, prior, {keys[2]: grok}), keys, 'one measurement cannot pass an untried model')
        stats = {keys[0]: {'cases': 8, 'lower': 0.4, 'completedCalls': 8, 'otherCalls': 0, 'meanSeconds': 40},
                 keys[1]: {'cases': 8, 'lower': 0.55, 'completedCalls': 8, 'otherCalls': 0, 'meanSeconds': 50},
                 keys[2]: grok}
        self.assertEqual(p.performance_order(prior, prior, stats), [keys[2], keys[1], keys[0]])
        timeouts = {keys[0]: {'completedCalls': 5, 'otherCalls': 0, 'meanSeconds': 40},
                    keys[1]: {'completedCalls': 5, 'otherCalls': 0, 'meanSeconds': 50},
                    keys[2]: {'completedCalls': 0, 'otherCalls': 5}}
        self.assertEqual(p.performance_order(prior, prior, timeouts)[0], keys[0])
        self.assertNotEqual(p.performance_order(prior, prior, timeouts)[0], keys[2])

    def test_quality_first_cannot_bypass_promotion_with_raw_measurements(self):
        from rockingest_engine import model_learning
        def choice(provider, model):
            return {'provider': provider, 'accessType': 'subscription', 'model': model, 'reasoningSettings': {}, 'accountPreferences': []}
        task = 'topo_verification'
        prior = [choice('openai', 'gpt-6.1-sol'), choice('anthropic', 'claude-opus-5-5'), choice('xai', 'grok-4.7')]
        keys = [p.key(item) for item in prior]
        config = {'routing': {'tasks': {task: {'primary': prior[0], 'fallbacks': prior[1:], 'adaptive': {'enabled': True}}}}}

        class Rows:
            def __init__(self, one=None):
                self.one = one
            def __iter__(self):
                return iter(())
            def fetchone(self):
                return self.one
            def fetchall(self):
                return []

        class DB:
            def __init__(self, statistics):
                self.statistics = statistics
            def execute(self, sql, args=None):
                if 'FROM model_routing_plans' in sql:
                    return Rows({'revision': 2, 'statistics': self.statistics, 'ordering': prior})
                return Rows()

        def run(statistics):
            request = {'work_id': 'work', 'unit_id': 'work', 'task': task, 'needs_vision': True,
                       'quality_first': True, 'route_offset': 2, 'attempt': 2}
            with patch.object(model_learning.p, 'candidate_pool', return_value=list(prior)):
                model_learning.decorate(DB(statistics), config, [request])
            return [item['provider'] for item in request.get('_adaptive_choices', [])]

        self.assertEqual(run({}), ['openai', 'anthropic', 'xai'])
        ranked = {keys[0]: {'cases': 8, 'lower': 0.3, 'completedCalls': 4, 'otherCalls': 0, 'meanSeconds': 40},
                  keys[1]: {'cases': 8, 'lower': 0.45, 'completedCalls': 4, 'otherCalls': 0, 'meanSeconds': 50},
                  keys[2]: {'cases': 8, 'lower': 0.92, 'completedCalls': 4, 'otherCalls': 0, 'meanSeconds': 20}}
        self.assertEqual(run(ranked), ['openai', 'anthropic', 'xai'], 'Measurements alone cannot bypass the held-out/live trial gate')

    def test_invalid_policy_is_rejected(self):
        for setting in ({'enabled': 'yes'}, {'maxDailyExplorations': -1}, {'explorationEvery': 1}, {'extra': 1}):
            with self.assertRaises(ValueError):
                p.policy({'adaptive': setting})


if __name__ == '__main__':
    unittest.main()
