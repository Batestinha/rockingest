import json
import unittest
from unittest.mock import patch

from rockingest_engine import climb_assembly as assembly


class SnapshotCacheTests(unittest.TestCase):
    """A completion shares the owner snapshot briefly per source; any outbox change refetches (2026-11-19)."""

    def setUp(self):
        assembly._SNAPSHOTS.clear()
        self.addCleanup(assembly._SNAPSHOTS.clear)
        self.fetches = []
        self.tags = {'a': 'W/"a-1"', 'b': 'W/"b-1"'}
        self.marker = {'a': (1, 't', 't', 0, 0), 'b': (5, 't', 't', 0, 0)}
        patcher = patch.object(assembly, 'conditional_snapshot', side_effect=self.fetch)
        patcher.start(); self.addCleanup(patcher.stop)
        fresh = patch.object(assembly, 'snapshot', side_effect=self.fresh)
        fresh.start(); self.addCleanup(fresh.stop)
        marker = patch.object(assembly, 'outbox_marker', side_effect=lambda db, source: self.marker[source])
        marker.start(); self.addCleanup(marker.stop)
        self.now = [0.0]

    def fresh(self, source):
        text, etag = self.fetch(source, None)
        body = assembly.OwnerSnapshot(json.loads(text)); body.etag = etag
        return body

    def fetch(self, source, etag):
        self.fetches.append((source, etag))
        if etag is not None and etag == self.tags[source]:
            return None, etag
        return json.dumps({'sourceId': source, 'heads': [], 'aliases': [], 'n': len(self.fetches)}), self.tags[source]

    def get(self, source):
        return assembly.cached_snapshot(source, db=object(), clock=lambda: self.now[0])

    def test_a_second_completion_within_the_ttl_shares_the_snapshot(self):
        first = self.get('a'); self.now[0] = 30
        second = self.get('a')
        self.assertEqual(self.fetches, [('a', None)], 'the first fetch is unconditional')
        self.assertEqual(first, second)
        second['heads'].append('mutated')
        self.assertEqual(self.get('a')['heads'], [], 'each caller gets its own copy')

    def test_an_outbox_change_or_the_ttl_asks_the_owner_with_its_tag(self):
        first = self.get('a')
        self.marker['a'] = (2, 't', 't', 0, 0)  # a delivery, withdrawal or refusal for the source
        self.tags['a'] = 'W/"a-2"'  # the owner's state moved with it
        second = self.get('a')
        self.assertNotEqual(first['n'], second['n'], 'a changed tag brings the new body')
        self.now[0] = assembly.SNAPSHOT_TTL_SECONDS + 1
        third = self.get('a')
        self.assertEqual(self.fetches, [('a', None), ('a', 'W/"a-1"'), ('a', 'W/"a-2"')])
        self.assertEqual(third, second, '304: the cached body is still current')

    def test_a_not_modified_answer_restarts_the_shared_window(self):
        self.get('a')
        self.now[0] = assembly.SNAPSHOT_TTL_SECONDS + 1
        self.get('a')  # 304
        self.now[0] = assembly.SNAPSHOT_TTL_SECONDS * 1.5
        self.get('a')  # within the restarted window: no request
        self.assertEqual(self.fetches, [('a', None), ('a', 'W/"a-1"')])

    def test_a_snapshot_never_crosses_sources(self):
        self.assertEqual(self.get('a')['sourceId'], 'a')
        self.assertEqual(self.get('b')['sourceId'], 'b')
        self.assertEqual(self.fetches, [('a', None), ('b', None)])

    def test_a_mismatched_source_is_refused_even_from_the_owner(self):
        self.get('a')
        with assembly._SNAPSHOT_LOCK:  # a cached body is checked again on every hit
            stamp, marker, _, etag = assembly._SNAPSHOTS['a']
            assembly._SNAPSHOTS['a'] = (stamp, marker, json.dumps({'sourceId': 'other'}), etag)
        with self.assertRaisesRegex(RuntimeError, 'climb_identity_mismatch'):
            self.get('a')



class SnapshotRequestTests(unittest.TestCase):
    """Only the cached path asks conditionally; a fresh snapshot is a real fetch and a 304 there is no answer."""

    def respond(self, status, headers=None, body=b''):
        import httpx
        seen = []
        def handler(request):
            seen.append(dict(request.headers))
            return httpx.Response(status, headers=headers or {}, content=body)
        real = httpx.Client
        client = patch.object(assembly.httpx, 'Client', side_effect=lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
        client.start(); self.addCleanup(client.stop)
        for target, value in ((assembly, 'token'),):
            p = patch.object(target, value, return_value='t'); p.start(); self.addCleanup(p.stop)
        env = patch.dict('os.environ', {'ROCKDB_APPROVED_DELIVERY_ORIGIN': 'http://owner.test'}); env.start(); self.addCleanup(env.stop)
        return seen

    def test_the_cached_path_sends_its_tag_and_reads_a_304_as_current(self):
        seen = self.respond(304)
        self.assertEqual(assembly.conditional_snapshot('a', 'W/"a-1"'), (None, 'W/"a-1"'))
        self.assertEqual(seen[0].get('if-none-match'), 'W/"a-1"')

    def test_a_fresh_snapshot_never_asks_conditionally(self):
        seen = self.respond(200, {'etag': 'W/"a-1"'}, json.dumps({'sourceId': 'a', 'heads': []}).encode())
        self.assertEqual(assembly.snapshot('a')['sourceId'], 'a')
        self.assertNotIn('if-none-match', seen[0])

    def test_a_304_without_a_question_fails(self):
        self.respond(304)
        with self.assertRaisesRegex(RuntimeError, 'climb_identity_unavailable'):
            assembly.snapshot('a')

if __name__ == '__main__':
    unittest.main()
