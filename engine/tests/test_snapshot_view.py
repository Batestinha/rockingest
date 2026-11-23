"""One parsed owner snapshot per cache entry, shared read-only by a completion's readers (19d, 2026-11-22).

Each Cabo da Roca completion parsed the 13.3 MB snapshot again (0.73 s, 39 MiB). completion_snapshot shares one parse
per cache entry; its containers refuse every change, so a reader writing into it fails loudly instead of changing every
later completion's input. A deep copy is an ordinary writable one.
"""
from concurrent.futures import ThreadPoolExecutor
import copy
import inspect
import json
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from rockingest_engine import climb_assembly as assembly
from rockingest_engine.snapshot_view import REFUSED, frozen

BODY = {'sourceId': 's', 'heads': [{'climb_id': 'c', 'records': [['r', 1]]}], 'aliases': [['a', 'r']],
        'records': [{'record': {'id': 'r', 'kind': 'SECTOR', 'name': 'Arribas Direitas', 'revision': 3,
                                'spatial': {'point': [38.78, -9.49]}, 'sources': [{'sourceId': 's'}]}, 'stage': 'PUBLISHED'}],
        'boundaryRecords': [{'id': 'g', 'kind': 'REGION', 'revision': 158, 'stage': 'PUBLISHED', 'name': 'Cabo da Roca',
                             'spatial': {'bbox': [1, 2, 3, 4]}}]}


class TheView(unittest.TestCase):
    def test_it_reads_like_the_json_and_refuses_every_change(self):
        view = frozen(json.dumps(BODY))
        self.assertEqual(view, BODY)
        self.assertEqual(json.loads(json.dumps(view)), BODY)
        record = view['records'][0]['record']
        for change in (lambda: record.__setitem__('name', 'x'), lambda: record.update(name='x'), lambda: record.pop('name'),
                       lambda: record.setdefault('new', 1), lambda: record['spatial']['point'].append(1),
                       lambda: view['records'].__setitem__(0, {}), lambda: view['heads'][0]['records'][0].extend([2]),
                       lambda: view['aliases'].sort(), lambda: record.clear(), lambda: view.__delitem__('heads')):
            with self.assertRaisesRegex(TypeError, REFUSED):
                change()
        self.assertEqual(view, BODY, 'nothing changed')

    def test_a_deep_copy_is_an_ordinary_writable_one(self):
        view = frozen(json.dumps(BODY))
        mine = copy.deepcopy(view['records'][0]['record'])
        self.assertIs(type(mine), dict)
        self.assertIs(type(mine['spatial']['point']), list)
        mine['spatial']['point'].append(0)
        mine['name'] = 'changed'
        self.assertEqual(view['records'][0]['record']['name'], 'Arribas Direitas')
        self.assertEqual({**view}['sourceId'], 's')


class TheCompletionSnapshot(unittest.TestCase):
    def setUp(self):
        assembly._SNAPSHOTS.clear()
        self.addCleanup(assembly._SNAPSHOTS.clear)
        self.marker = [1]
        self.fetches = []
        patches = [patch.object(assembly, '_snapshot_text', side_effect=self.fetch),
                   patch.object(assembly, 'outbox_marker', side_effect=lambda db, source: (self.marker[0],))]
        for p in patches:
            p.start(); self.addCleanup(p.stop)

    def fetch(self, source):
        self.fetches.append(source)
        return json.dumps({**BODY, 'sourceId': source, 'marker': self.marker[0]}, ensure_ascii=False)

    def get(self, now=0, source='s'):
        return assembly.completion_snapshot(source, db=object(), clock=lambda: now)

    def test_completions_of_one_cache_entry_share_one_parse(self):
        with patch.object(assembly, '_snapshot_body', wraps=assembly._snapshot_body) as mutable, \
                patch.object(assembly, '_frozen_snapshot', wraps=assembly._frozen_snapshot) as immutable:
            first, raw = self.get(0)
            for _ in range(3):
                second, raw2 = self.get(10)
                self.assertIs(first, second)
                self.assertIs(raw, raw2)
            mutable.assert_not_called()
            immutable.assert_called_once()
        self.assertEqual(json.loads(raw), first)
        self.assertEqual(self.fetches, ['s'])

    def test_a_new_cache_entry_gets_a_new_parse(self):
        first, _ = self.get(0)
        self.marker[0] = 2  # a delivery, withdrawal or refusal for the source
        second, _ = self.get(1)
        self.assertIsNot(first, second)
        third, _ = self.get(assembly.SNAPSHOT_TTL_SECONDS + 5)
        self.assertIsNot(second, third)
        self.assertEqual(self.fetches, ['s', 's', 's'])

    def test_a_mismatched_source_is_refused(self):
        with patch.object(assembly, '_snapshot_text', return_value='{"sourceId":"other"}'):
            with self.assertRaisesRegex(RuntimeError, 'climb_identity_mismatch'):
                self.get(0)

    def test_expiry_sweeps_other_sources_on_lookup_and_the_idle_tick(self):
        self.get(0, 'a')
        self.get(15, 'b')
        self.get(30, 'c')
        self.get(60, 'c')
        self.assertEqual(set(assembly._SNAPSHOTS), {'b', 'c'})
        assembly.expire_snapshot_cache(clock=lambda: 75)
        self.assertEqual(set(assembly._SNAPSHOTS), {'c'})
        assembly.expire_snapshot_cache(clock=lambda: 90)
        self.assertFalse(assembly._SNAPSHOTS)

    def test_the_existing_paused_engine_tick_also_releases_expired_views(self):
        from rockingest_engine import climb_execution
        self.get(0, 'a')
        self.get(1, 'b')
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = {'paused': True}
        connect = MagicMock()
        connect.return_value.__enter__.return_value = db
        expire = assembly.expire_snapshot_cache
        with patch.object(assembly, 'expire_snapshot_cache', side_effect=lambda: expire(clock=lambda: 61)), \
                patch.object(climb_execution, 'connect', connect), \
                patch.object(climb_execution, 'DBOS', SimpleNamespace(workflow_id='fixture')), \
                patch.object(climb_execution, 'enqueue') as enqueue:
            inspect.unwrap(climb_execution.tick)()
        self.assertFalse(assembly._SNAPSHOTS)
        self.assertEqual(db.execute.call_count, 1)
        self.assertEqual(enqueue.call_args.kwargs['delay'], 60)

    def test_large_single_source_reuses_bytes_with_a_bounded_cache(self):
        # Two representative 13 MiB captures fit. A third evicts the oldest.
        bulk = 'a' * (13 * 1024 * 1024)
        fetch = lambda source: json.dumps({'sourceId': source, 'bulk': bulk})
        with patch.object(assembly, '_snapshot_text', side_effect=fetch) as owner:
            a, raw = self.get(0, 'a')
            self.get(1, 'b')
            self.assertIs(self.get(2, 'a')[1], raw)
            self.get(3, 'c')
        self.assertEqual(list(assembly._SNAPSHOTS), ['a', 'c'])
        self.assertEqual(owner.call_count, 3)
        self.assertEqual(a['bulk'], bulk)
        self.assertLessEqual(sum(len(entry.raw) for entry in assembly._SNAPSHOTS.values()),
                             assembly.SNAPSHOT_CACHE_BYTES)

    def test_oversize_capture_remains_usable_without_retention(self):
        with patch.object(assembly, 'SNAPSHOT_CACHE_BYTES', 1):
            view, raw = self.get()
        self.assertEqual(json.loads(raw), view)
        self.assertFalse(assembly._SNAPSHOTS)

    def test_concurrent_freeze_keeps_the_capture_that_it_parsed(self):
        parse = assembly._frozen_snapshot
        for capacity_eviction in (False, True):
            with self.subTest(capacity_eviction=capacity_eviction), \
                    patch.object(assembly, 'SNAPSHOT_CACHE_SOURCES', 1):
                assembly._SNAPSHOTS.clear()
                self.marker[0] = 1
                _, old_raw = assembly.cached_snapshot_raw('s', db=object(), clock=lambda: 0)
                started, proceed = threading.Event(), threading.Event()

                def stall_old(source, raw):
                    if raw is old_raw:
                        started.set()
                        if not proceed.wait(5):
                            raise TimeoutError('snapshot freeze was not released')
                    return parse(source, raw)

                with patch.object(assembly, '_frozen_snapshot', side_effect=stall_old), ThreadPoolExecutor(1) as pool:
                    waiting = pool.submit(self.get, 1)
                    try:
                        self.assertTrue(started.wait(5))
                        self.marker[0] = 2
                        new_source = 'other' if capacity_eviction else 's'
                        new_view, new_raw = self.get(2, new_source)
                    finally:
                        proceed.set()
                    old_view, returned = waiting.result(timeout=5)
                self.assertIs(returned, old_raw)
                self.assertEqual(old_view, json.loads(old_raw))
                self.assertEqual(old_view['marker'], 1)
                warm_view, warm_raw = self.get(3, new_source)
                self.assertIs(warm_view, new_view)
                self.assertIs(warm_raw, new_raw)
                self.assertEqual(warm_view, json.loads(warm_raw))
                self.assertEqual(warm_view['marker'], 2)
                self.assertEqual(list(assembly._SNAPSHOTS), [new_source])

    def test_fresh_snapshot_reads_ignore_completion_cache(self):
        cached, _ = self.get()
        self.marker[0] = 2
        first = assembly.snapshot('s')
        second = assembly.snapshot('s')
        self.assertEqual(cached['marker'], 1)
        self.assertEqual(first['marker'], 2)
        self.assertEqual(second, first)
        self.assertIsNot(second, first)
        self.assertEqual(self.fetches, ['s', 's', 's'])

    def test_the_plain_cached_snapshot_still_gives_each_caller_its_own_copy(self):
        view, _ = self.get(0)
        mine = assembly.cached_snapshot('s', db=object(), clock=lambda: 1)
        self.assertIs(type(mine), dict)
        mine['heads'].append('mutated')
        self.assertEqual(len(view['heads']), 1)


class TheContextReference(unittest.TestCase):
    def test_a_reference_built_from_the_shared_snapshot_is_its_own_copy(self):
        view = frozen(json.dumps(BODY))
        held = view['boundaryRecords'][0]
        reference = assembly.context_reference(held)
        reference['fields']['spatial']['bbox'].append(5)
        reference['fields']['name'] = 'x'
        self.assertEqual(held['spatial']['bbox'], [1, 2, 3, 4])
        self.assertEqual(reference['referenceRevision'], 158)


if __name__ == '__main__':
    unittest.main()
