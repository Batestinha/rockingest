"""The owner unreachable for a moment is a wait, never a failure (19b, 2026-11-22).

a2's owner API recreate at 05:55:27Z (~7 s): two climb completions fetching the assembly snapshot raised RuntimeError
('climb_identity_unavailable') and their workflows ended in ERROR.
"""
import inspect
import os
import unittest
from unittest.mock import patch

import httpx

from rockingest_engine import climb_assembly as assembly, climb_work


class Response:
    def __init__(self, status, text='{"sourceId": "s"}'):
        self.status_code, self.text = status, text
        self.content = text.encode()
        self.is_success = 200 <= status < 300


def owner(*answers):
    """A fake httpx.Client whose successive GETs give these answers (a status, or an exception instance)."""
    calls = list(answers)

    class Client:
        def __init__(self, **_):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def get(self, url, headers=None):
            answer = calls.pop(0)
            if isinstance(answer, Exception):
                raise answer
            if isinstance(answer, tuple):
                return Response(*answer)
            return Response(answer)
    return Client


class TheSnapshotFetch(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {'ROCKDB_APPROVED_DELIVERY_ORIGIN': 'http://owner'})
        env.start(); self.addCleanup(env.stop)
        tok = patch.object(assembly, 'token', return_value='t')
        tok.start(); self.addCleanup(tok.stop)
        self.slept = []

    def fetch(self, client):
        with patch.object(assembly.httpx, 'Client', client):
            return assembly._snapshot_text('s', sleep=self.slept.append)

    def test_an_owner_down_for_one_call_is_retried_and_read(self):
        self.assertEqual(self.fetch(owner(httpx.ConnectError('refused'), 200)), '{"sourceId": "s"}')
        self.assertEqual(self.slept, [2])

    def test_publication_poll_only_reads_a_changed_owner_snapshot(self):
        with patch.object(assembly.httpx, 'Client') as factory:
            get = factory.return_value.__enter__.return_value.get
            get.side_effect = [httpx.Response(200, headers={'etag':'"one"'}, json={'sourceId':'s'}),
                               httpx.Response(304, headers={'etag':'"one"'}),
                               httpx.Response(200, headers={'etag':'"two"'}, json={'sourceId':'s','imports':[]})]
            first, snapshot = assembly.changed_snapshot('s')
            self.assertEqual((first, snapshot), ('"one"', {'sourceId':'s'}))
            self.assertEqual(assembly.changed_snapshot('s', first), (first, None))
            self.assertEqual(get.call_args.kwargs['headers']['if-none-match'], first)
            self.assertEqual(assembly.changed_snapshot('s', first), ('"two"', {'sourceId':'s','imports':[]}))

    def test_an_owner_still_down_is_owner_unavailable_after_bounded_waits(self):
        with self.assertRaises(assembly.OwnerUnavailable) as raised:
            self.fetch(owner(503, httpx.ReadTimeout('slow'), 502, 503))
        self.assertEqual(self.slept, list(assembly.SNAPSHOT_RETRY_WAITS))
        self.assertEqual(str(raised.exception), 'owner_snapshot_unavailable')
        self.assertEqual(raised.exception.detail, 'http_503')

    def test_an_owner_500_naming_its_upstream_restarting_is_retried(self):
        upstream = (500, '{"statusCode":500,"error":"Internal Server Error","message":"fetch failed: getaddrinfo ENOTFOUND rockexplorer-climbing"}')
        self.assertEqual(self.fetch(owner(upstream, 200)), '{"sourceId": "s"}')
        self.assertEqual(self.slept, [2])

    def test_an_owner_500_still_upstream_after_the_waits_is_owner_unavailable(self):
        closed = (500, '{"message":"terminated: other side closed"}')
        with self.assertRaises(assembly.OwnerUnavailable) as raised:
            self.fetch(owner(closed, closed, (500, '{"message":"climbing_unavailable"}'), closed))
        self.assertEqual(raised.exception.detail, 'http_500')

    def test_any_other_owner_500_fails_at_once_with_its_status(self):
        with self.assertRaises(RuntimeError) as raised:
            self.fetch(owner((500, '{"message":"Cannot read properties of undefined (reading \'records\')"}')))
        self.assertNotIsInstance(raised.exception, assembly.OwnerUnavailable)
        self.assertEqual(str(raised.exception), 'climb_identity_unavailable')
        self.assertEqual(raised.exception.detail, 'http_500')
        self.assertEqual(self.slept, [])

    def test_a_refusal_that_is_not_passing_fails_at_once(self):
        with self.assertRaises(RuntimeError) as raised:
            self.fetch(owner(404))
        self.assertNotIsInstance(raised.exception, assembly.OwnerUnavailable)
        self.assertEqual(str(raised.exception), 'climb_identity_unavailable')
        self.assertEqual(self.slept, [])


class Db:
    def __init__(self):
        self.sql = []

    def execute(self, sql, params=None):
        self.sql.append((sql, params))


class TheCompletion(unittest.TestCase):
    def test_an_unavailable_owner_leaves_the_climb_pending_with_its_reason_and_does_not_propagate(self):
        db = Db()
        error = assembly.OwnerUnavailable('owner_snapshot_unavailable')
        with patch.object(climb_work, 'audit') as audit:
            self.assertFalse(climb_work.record_failure(db, 'w', 7, error))
        (sql, params), = db.sql
        self.assertIn("state='pending'", sql)
        self.assertIn('retry_at=now()+make_interval(secs=>%s)', sql)
        self.assertEqual(params[0].obj, [climb_work.OWNER_UNAVAILABLE])
        self.assertEqual(params[3], climb_work.OWNER_RETRY_SECONDS)
        audit.assert_not_called()

    def test_any_other_error_is_still_a_counted_failure_that_propagates(self):
        db = Db()
        with patch.object(climb_work, 'audit') as audit:
            self.assertTrue(climb_work.record_failure(db, 'w', 7, RuntimeError('climb_identity_unavailable')))
        self.assertIn("state='failed'", db.sql[0][0])
        audit.assert_called_once()

    def test_the_step_raises_only_for_a_failure(self):
        source = inspect.getsource(climb_work.complete_once)
        self.assertIn('failure = record_failure(db, work_id, generation, error)', source)
        self.assertIn('if failure:', source)


if __name__ == '__main__':
    unittest.main()
