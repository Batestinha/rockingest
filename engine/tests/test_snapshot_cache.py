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
        self.marker = {'a': (1, 't', 't', 0, 0), 'b': (5, 't', 't', 0, 0)}
        patcher = patch.object(assembly, 'snapshot', side_effect=self.fetch)
        patcher.start(); self.addCleanup(patcher.stop)
        marker = patch.object(assembly, 'outbox_marker', side_effect=lambda db, source: self.marker[source])
        marker.start(); self.addCleanup(marker.stop)
        self.now = [0.0]

    def fetch(self, source):
        self.fetches.append(source)
        return {'sourceId': source, 'heads': [], 'aliases': [], 'n': len(self.fetches)}

    def get(self, source):
        return assembly.cached_snapshot(source, db=object(), clock=lambda: self.now[0])

    def test_a_second_completion_within_the_ttl_shares_the_snapshot(self):
        first = self.get('a'); self.now[0] = 30
        second = self.get('a')
        self.assertEqual(self.fetches, ['a'])
        self.assertEqual(first, second)
        second['heads'].append('mutated')
        self.assertEqual(self.get('a')['heads'], [], 'each caller gets its own copy')

    def test_an_outbox_change_or_the_ttl_refetches(self):
        self.get('a')
        self.marker['a'] = (2, 't', 't', 0, 0)  # a delivery, withdrawal or refusal for the source
        self.get('a')
        self.now[0] = assembly.SNAPSHOT_TTL_SECONDS + 1
        self.get('a')
        self.assertEqual(self.fetches, ['a', 'a', 'a'])

    def test_a_snapshot_never_crosses_sources(self):
        self.assertEqual(self.get('a')['sourceId'], 'a')
        self.assertEqual(self.get('b')['sourceId'], 'b')
        self.assertEqual(self.fetches, ['a', 'b'])

    def test_a_mismatched_source_is_refused_even_from_the_owner(self):
        self.get('a')
        with assembly._SNAPSHOT_LOCK:  # a cached body is checked again on every hit
            stamp, marker, _ = assembly._SNAPSHOTS['a']
            assembly._SNAPSHOTS['a'] = (stamp, marker, json.dumps({'sourceId': 'other'}))
        with self.assertRaisesRegex(RuntimeError, 'climb_identity_mismatch'):
            self.get('a')


if __name__ == '__main__':
    unittest.main()
