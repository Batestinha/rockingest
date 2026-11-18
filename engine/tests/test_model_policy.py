"""Selection needs independent evidence, never transport success or duplicate votes."""
import unittest
from datetime import datetime, timedelta, timezone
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

    def test_invalid_policy_is_rejected(self):
        for setting in ({'enabled': 'yes'}, {'maxDailyExplorations': -1}, {'explorationEvery': 1}, {'extra': 1}):
            with self.assertRaises(ValueError):
                p.policy({'adaptive': setting})


if __name__ == '__main__':
    unittest.main()
