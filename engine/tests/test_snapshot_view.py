"""One parsed owner snapshot per cache entry, shared read-only by a completion's readers (19d, 2026-11-22).

Each Cabo da Roca completion parsed the 13.3 MB snapshot again (0.73 s, 39 MiB). completion_snapshot shares one parse
per cache entry; its containers refuse every change, so a reader writing into it fails loudly instead of changing every
later completion's input. A deep copy is an ordinary writable one.
"""
import copy
import json
import unittest
from unittest.mock import patch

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
        assembly._SNAPSHOTS.clear(); assembly._SHARED.clear()
        self.addCleanup(assembly._SNAPSHOTS.clear); self.addCleanup(assembly._SHARED.clear)
        self.marker = [1]
        self.fetches = []
        patches = [patch.object(assembly, 'snapshot', side_effect=lambda source: self.fetches.append(source) or {**BODY, 'sourceId': source}),
                   patch.object(assembly, 'outbox_marker', side_effect=lambda db, source: (self.marker[0],))]
        for p in patches:
            p.start(); self.addCleanup(p.stop)

    def get(self, now=0):
        return assembly.completion_snapshot('s', db=object(), clock=lambda: now)

    def test_completions_of_one_cache_entry_share_one_parse(self):
        first, raw = self.get(0)
        second, raw2 = self.get(10)
        self.assertIs(first, second)
        self.assertEqual(raw, raw2)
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
        with patch.object(assembly, 'snapshot', return_value={**BODY, 'sourceId': 'other'}):
            with self.assertRaisesRegex(RuntimeError, 'climb_identity_mismatch'):
                self.get(0)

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
