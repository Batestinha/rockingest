import unittest

from rockingest_engine import inference_capacity as capacity


class InferenceCapacityTests(unittest.TestCase):
    def test_default_is_two_and_a_typo_cannot_lift_the_limit(self):
        self.assertEqual(capacity.slots({}), 2)
        for value in ('', 'three', '2.5'):
            self.assertEqual(capacity.slots({'ROCKINGEST_INFERENCE_SLOTS': value}), 2, value)
        self.assertEqual(capacity.slots({'ROCKINGEST_INFERENCE_SLOTS': '1'}), 1)
        self.assertEqual(capacity.slots({'ROCKINGEST_INFERENCE_SLOTS': '0'}), 1)
        for value in ('3', '99'):
            self.assertEqual(capacity.slots({'ROCKINGEST_INFERENCE_SLOTS': value}), 2, 'one call per worker at most')

    def test_a_worker_never_runs_two_calls(self):
        # Its child-UID reaper would SIGKILL the other call's client (2026-11-20 05:23).
        self.assertEqual(capacity.MAXIMUM, capacity.WORKERS)
        self.assertEqual(capacity.worker_concurrency(capacity.slots({'ROCKINGEST_INFERENCE_SLOTS': '4'})), 1)

    def test_the_two_workers_together_can_fill_every_slot(self):
        for total, each in ((1, 1), (2, 1)):
            self.assertEqual(capacity.worker_concurrency(total), each, total)
            self.assertGreaterEqual(capacity.worker_concurrency(total) * capacity.WORKERS, total)

    def test_every_counter_reads_the_one_setting(self):
        from rockingest_engine import inference_lanes, interpretation_schedule, provider_admission
        self.assertEqual({provider_admission.CAPACITY, inference_lanes.CAPACITY, interpretation_schedule.CAPACITY},
                         {capacity.SLOTS})


if __name__ == '__main__':
    unittest.main()
