"""The owner unreachable for a moment costs human anchors for seconds, not two minutes, and logs no traceback (19d).

RockDB was recreated for a release at 09:38:46-09:39:18 on 2026-11-22: human_positions.corrected logged 4 ConnectError
tracebacks and kept "no human anchors" for CACHE_SECONDS (120 s).
"""
import unittest
from unittest.mock import patch

import httpx

from rockingest_engine import human_positions as human


class Db:
    def execute(self, sql, params=None):
        class R:
            def fetchone(self):
                return {'source_id': 'source'}
        return R()


class TheUnreachableOwner(unittest.TestCase):
    def setUp(self):
        human.forget(); self.addCleanup(human.forget)

    def test_a_connection_refusal_is_one_line_and_asked_again_soon(self):
        clock = [100.0]
        with patch.object(human.time, 'monotonic', side_effect=lambda: clock[0]), \
                patch.object(human, 'fetch', side_effect=httpx.ConnectError('[Errno 111] Connection refused')) as fetch, \
                self.assertLogs(human.LOG, 'WARNING') as logged:
            self.assertEqual(human.corrected(Db(), 'v'), {})
            clock[0] += human.UNREACHABLE_CACHE_SECONDS - 1
            human.corrected(Db(), 'v')
            self.assertEqual(fetch.call_count, 1, 'cached briefly')
            clock[0] += 2
            human.corrected(Db(), 'v')
            self.assertEqual(fetch.call_count, 2, 'asked again after the short wait')
        self.assertTrue(all(r.exc_info is None for r in logged.records))
        self.assertIn('ConnectError', logged.output[0])

    def test_any_other_trouble_keeps_its_traceback_and_the_usual_cache(self):
        clock = [100.0]
        with patch.object(human.time, 'monotonic', side_effect=lambda: clock[0]), \
                patch.object(human, 'fetch', side_effect=RuntimeError('corrected_positions_source_mismatch')) as fetch, \
                self.assertLogs(human.LOG, 'WARNING') as logged:
            human.corrected(Db(), 'v')
            clock[0] += human.UNREACHABLE_CACHE_SECONDS + 1
            human.corrected(Db(), 'v')
        self.assertEqual(fetch.call_count, 1)
        self.assertIsNotNone(logged.records[0].exc_info)

    def test_a_good_answer_is_kept_for_the_usual_while(self):
        clock = [100.0]
        with patch.object(human.time, 'monotonic', side_effect=lambda: clock[0]), \
                patch.object(human, 'fetch', return_value={'s': {'point': (1.0, 2.0)}}) as fetch:
            human.corrected(Db(), 'v')
            clock[0] += human.CACHE_SECONDS - 1
            human.corrected(Db(), 'v')
        self.assertEqual(fetch.call_count, 1)


if __name__ == '__main__':
    unittest.main()
