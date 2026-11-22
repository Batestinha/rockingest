"""The owner unreachable for a moment makes the positions pass wait, never fit without people's corrections (19d).

RockDB was recreated for a release at 09:38:46-09:39:18 on 2026-11-22: human_positions.corrected logged 4 ConnectError
tracebacks and answered "no human anchors" for 120 s. A fit's positions are stored and delivered (place_positions.derive),
so a fit made without the corrections would publish positions that ignore a person's correction.
"""
import inspect
import unittest
from unittest.mock import patch

import httpx

from rockingest_engine import human_positions as human, place_positions


class Db:
    def execute(self, sql, params=None):
        class R:
            def fetchone(self):
                return {'source_id': 'source'}
        return R()


class Response:
    def __init__(self, status):
        self.status_code, self.is_success, self.content = status, 200 <= status < 300, b'{}'

    def json(self):
        return {}


def client(answer):
    class Client:
        def __init__(self, **_):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def get(self, url, headers=None):
            if isinstance(answer, Exception):
                raise answer
            return Response(answer)
    return Client


class TheUnreachableOwner(unittest.TestCase):
    def setUp(self):
        human.forget(); self.addCleanup(human.forget)

    def test_a_connection_refusal_is_a_wait_logged_in_one_line_and_never_cached(self):
        with patch.object(human, 'fetch', side_effect=httpx.ConnectError('[Errno 111] Connection refused')) as fetch, \
                self.assertLogs(human.LOG, 'WARNING') as logged:
            for _ in range(2):
                with self.assertRaises(human.Unreachable):
                    human.corrected(Db(), 'v')
        self.assertEqual(fetch.call_count, 2, 'asked again on the next pass')
        self.assertTrue(all(r.exc_info is None for r in logged.records))
        self.assertIn('ConnectError', logged.output[0])

    def test_a_gateway_status_while_the_owner_restarts_is_a_wait_too(self):
        with patch.dict('os.environ', {'ROCKDB_APPROVED_DELIVERY_ORIGIN': 'http://owner'}), \
                patch('rockingest_engine.delivery.token', return_value='t'):
            for status in (502, 503, 504, 429):
                with patch.object(human.httpx, 'Client', client(status)), self.assertRaises(human.Unreachable):
                    human.fetch('source')
            with patch.object(human.httpx, 'Client', client(500)), self.assertRaises(RuntimeError) as raised:
                human.fetch('source')
        self.assertNotIsInstance(raised.exception, human.Unreachable)

    def test_any_other_trouble_still_fits_without_them_and_keeps_its_traceback(self):
        with patch.object(human, 'fetch', side_effect=RuntimeError('corrected_positions_source_mismatch')), \
                self.assertLogs(human.LOG, 'WARNING') as logged:
            self.assertEqual(human.corrected(Db(), 'v'), {})
        self.assertIsNotNone(logged.records[0].exc_info)


class ThePositionsPass(unittest.TestCase):
    def test_an_unreachable_owner_skips_the_version_and_keeps_nothing_it_derived(self):
        source = inspect.getsource(place_positions.schedule)
        digest = source.index('human = _human_digest(db, version[\'id\'])')
        self.assertLess(source.rindex('try:', 0, digest), digest)
        self.assertIn('except human_positions.Unreachable:\n            # Never a pass without', source)
        unreachable = source.index('except human_positions.Unreachable:\n            # The owner went away during the pass')
        self.assertLess(unreachable, source.index("logging.getLogger(__name__).exception('positions pass failed"))
        self.assertIn('db.rollback()', source[unreachable:unreachable + 300])


if __name__ == '__main__':
    unittest.main()
