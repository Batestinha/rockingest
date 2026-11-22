"""A topo verification that keeps failing settles as unanswered after 5 failed calls, and reopens once (train 18).

2026-11-22: one legacy verification (b2bf2f72) had 6 failed calls (provider_output_incomplete) and was still dispatchable,
with nothing to stop it; ink-region parts are already parked by topo_ink_regions and stay out of this bound."""
import inspect
import unittest
from unittest.mock import patch

from rockingest_engine import topo_unanswered as tu


class FakeDb:
    def __init__(self, calls=5):
        self.calls, self.sql = calls, []

    def execute(self, sql, params=None):
        self.sql.append((' '.join(sql.split()), params))
        calls = self.calls

        class R:
            def fetchone(self):
                return {'n': calls, 'id': 'u1'}

            def fetchall(self):
                return []
        return R()


def unit(stage=None, kind='climb_topo_verify'):
    data = {'assetId': 'a1'}
    if stage:
        data['topoVerification'] = {'policy': 'topo-verification-steps-v1', 'stage': stage}
    return {'id': 'u1', 'version_id': 'v', 'kind': kind, 'input': data}


class TheBound(unittest.TestCase):
    def test_five_failed_calls_settle_a_review_or_legacy_verification_as_unanswered(self):
        for stage in (None, 'review'):
            db = FakeDb(calls=5)
            with patch('rockingest_engine.db.audit') as audited:
                self.assertTrue(tu.failed(db, unit(stage), 'provider_output_incomplete'))
            receipts = [p for sql, p in db.sql if sql.startswith('UPDATE units SET receipt')]
            self.assertEqual(receipts[0][0].obj['verified'], None)
            self.assertEqual(receipts[0][0].obj['unanswered'], 'provider_output_incomplete')
            self.assertEqual(receipts[0][0].obj['failedCalls'], 5)
            self.assertEqual(audited.call_args[0][2], tu.UNANSWERED)

    def test_fewer_calls_a_wait_or_an_ink_part_are_left_to_retry(self):
        self.assertFalse(tu.failed(FakeDb(calls=4), unit(), 'agent_timeout'))
        self.assertFalse(tu.failed(FakeDb(calls=9), unit(), 'inference_account_wait'), 'a wait is no call')
        self.assertFalse(tu.failed(FakeDb(calls=9), unit('ink_region'), 'agent_timeout'), 'topo_ink_regions parks these')
        self.assertFalse(tu.failed(FakeDb(calls=9), unit(kind='climb_photo_check'), 'agent_timeout'))

    def test_an_unanswered_receipt_is_not_a_display_photograph(self):
        from rockingest_engine.climb_topos import display_ready
        self.assertFalse(display_ready({'verified': None, 'unanswered': 'agent_timeout', 'failedCalls': 5, 'policy': tu.POLICY}))

    def test_the_failure_path_and_maintenance_call_it(self):
        from rockingest_engine import climb_work, workflows
        self.assertIn("from .topo_unanswered import failed as topo_failed", inspect.getsource(workflows))
        self.assertIn("guarded(db, 'topo_unanswered', reopen_unanswered_topos)", inspect.getsource(climb_work.maintain))


class ReopenOnce(unittest.TestCase):
    def test_once_when_a_provider_that_did_not_fail_it_is_available(self):
        self.assertTrue(tu.reopen_due(['xai'], {'openai', 'xai'}, False))
        self.assertFalse(tu.reopen_due(['xai'], {'xai'}, False), 'only the failing provider')
        self.assertFalse(tu.reopen_due(['xai', 'openai'], {'openai', 'xai'}, False))
        self.assertFalse(tu.reopen_due(['xai'], {'openai'}, True), 'never twice')
        self.assertIn('NOT EXISTS(SELECT 1 FROM audit a WHERE a.resource_id=u.id AND a.action=%s)', inspect.getsource(tu.maintain))


if __name__ == '__main__':
    unittest.main()
