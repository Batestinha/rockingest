"""A website answering the same way again and again settles visibly and is only probed weekly (16k, 2026-11-21).

Five municipal pages behind a bot challenge were asked daily for weeks (attempt 97); the user's rule: nothing fails
repeatedly. A challenge is never solved or worked around."""
import inspect
import unittest

from rockingest_engine import capture, workflows


class CaptureBlocked(unittest.TestCase):
    def test_a_repeated_website_answer_waits_a_week_after_three_attempts(self):
        for code in ('website_bot_challenge', 'website_tls_untrusted', 'website_http_403'):
            self.assertEqual(capture.blocked_retry(code, code, capture.BLOCKED_AFTER_ATTEMPTS), capture.BLOCKED_PROBE_SECONDS)
            self.assertIsNone(capture.blocked_retry(code, code, capture.BLOCKED_AFTER_ATTEMPTS - 1), 'not yet')
        self.assertEqual(capture.BLOCKED_PROBE_SECONDS, 7 * 86400)

    def test_a_first_or_different_answer_and_other_failures_keep_their_usual_retry(self):
        self.assertIsNone(capture.blocked_retry('website_bot_challenge', None, 97), 'the first such answer')
        self.assertIsNone(capture.blocked_retry('website_bot_challenge', 'website_tls_untrusted', 97), 'a different answer')
        self.assertIsNone(capture.blocked_retry('processing_error', 'processing_error', 97), 'not a website answer')
        self.assertIsNone(capture.blocked_retry('inference_account_wait', 'inference_account_wait', 97))

    def test_the_failure_path_uses_it_and_records_one_settle_per_unit_and_answer(self):
        source = inspect.getsource(workflows)
        self.assertIn('blocked_retry(code, unit.get(\'error_code\'), attempt)', source)
        self.assertIn('CAPTURE_BLOCKED', source)
        self.assertIn("details->>'reason'=%s", source, 'audited once per unit and answer')
        self.assertEqual(capture.CAPTURE_BLOCKED, 'sources.capture_blocked')


if __name__ == '__main__':
    unittest.main()
