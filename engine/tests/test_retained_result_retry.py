import unittest

from rockingest_engine.interpretation_schedule import choose


class RetainedResultRetryTests(unittest.TestCase):
    def candidate(self, root, ordinal, replay=False, lane='recovery'):
        return {'version_id': 'source', 'kind': 'review_interpretation',
                'input': {'rootId': root, 'lane': lane}, 'ordinal': ordinal,
                'retained_result_retry': replay}

    def test_retained_response_commit_does_not_wait_for_another_paid_root_rotation(self):
        waiting = self.candidate('waiting', 1, lane='advance')
        replay = self.candidate('reviewed', 2, replay=True)
        self.assertEqual(choose([waiting, replay], {('source', 'reviewed', 'recovery'): 600}), replay)

    def test_multiple_retained_responses_replay_in_durable_order(self):
        first = self.candidate('first', 4, replay=True)
        later = self.candidate('later', 5, replay=True)
        self.assertEqual(choose([later, first], {}), first)

    def test_failed_replay_returns_to_normal_fairness(self):
        waiting = self.candidate('waiting', 1)
        retry = self.candidate('retry', 2)
        self.assertEqual(choose([retry, waiting], {}, {('source', 'retry'): 100,
                                                               ('source', 'waiting'): 50}), waiting)
