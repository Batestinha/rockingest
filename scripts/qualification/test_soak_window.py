import unittest
from soak_window import ZeroWorkWindow


class QuietWindowTests(unittest.TestCase):
    def test_requires_two_continuous_hours_without_rounding_up(self):
        window = ZeroWorkWindow()
        for now in range(0, 7200, 30):
            self.assertLess(window.observe(complete=True, activity='receipt-1', now=now), 7200)
        self.assertEqual(window.observe(complete=True, activity='receipt-1', now=7199.9), 7199)
        self.assertEqual(window.observe(complete=True, activity='receipt-1', now=7200), 7200)

    def test_work_completed_between_samples_resets_the_window(self):
        window = ZeroWorkWindow()
        window.observe(complete=True, activity='receipt-1', now=0)
        self.assertEqual(window.observe(complete=True, activity='receipt-1', now=30), 30)
        self.assertEqual(window.observe(complete=True, activity='receipt-2', now=60), 0)
        self.assertEqual(window.observe(complete=True, activity='receipt-2', now=90), 30)

    def test_outstanding_work_or_observation_failure_resets_the_window(self):
        window = ZeroWorkWindow()
        window.observe(complete=True, activity='receipt-1', now=0)
        self.assertEqual(window.observe(complete=False, activity='receipt-1', now=30), 0)
        self.assertEqual(window.observe(complete=True, activity='receipt-1', now=60), 0)
        window.failed_observation()
        self.assertEqual(window.observe(complete=True, activity='receipt-1', now=90), 0)

    def test_monitoring_gap_cannot_count_as_observed_quiet_time(self):
        window = ZeroWorkWindow()
        window.observe(complete=True, activity='receipt-1', now=0)
        self.assertEqual(window.observe(complete=True, activity='receipt-1', now=120), 0)


if __name__ == '__main__':
    unittest.main()
