"""The cached owner snapshot reaches the assembler as raw bytes (19d, 2026-11-22).

Re-encoding the parsed snapshot for compiler() cost 1.38 s and +102 MiB per completion on Cabo da Roca (13.3 MB,
1,912 records), on top of its 0.73 s / 39 MiB parse. The cached JSON text is spliced in through compiler(raw=), the
path built for the owner proofs (2026-11-19); the assembler must see exactly the same input.
"""
import gzip
import inspect
import json
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from rockingest_engine import climb_assembly as assembly, climb_work

NAMES = ['Penedo do Ângelo', 'Fenda da Açoteia', 'Conceição — “a laje”', 'Cova do Tritão', 'São João', 'Maçã ç ã õ é ü']


def captured(operation, value, raw=None):
    """The bytes compiler() sends to the assembler, and the assembler's own stdout, without parsing them."""
    seen = {}
    real = subprocess.run

    def run(args, input=None, **kwargs):
        seen['input'] = input
        result = real(args, input=input, **kwargs)
        seen['stdout'] = result.stdout
        return result
    with patch.object(assembly.subprocess, 'run', side_effect=run):
        try:
            assembly.compiler(operation, value, raw)
        except assembly.CompilerFailure:
            pass
    return seen


def fake_input(operation, value, raw=None):
    """Only the encoded input (no assembler run)."""
    seen = {}

    class Done(Exception):
        pass

    def run(args, input=None, **kwargs):
        seen['input'] = input
        raise Done()
    with patch.object(assembly.subprocess, 'run', side_effect=run):
        try:
            assembly.compiler(operation, value, raw)
        except Done:
            pass
    return seen['input']


class TheSplice(unittest.TestCase):
    def snapshot(self, records=1912):
        return {'sourceId': 's', 'heads': [], 'aliases': [], 'imports': [], 'boundaryRecords': [],
                'records': [{'record': {'id': f'r{i}', 'kind': 'ROUTE', 'name': NAMES[i % len(NAMES)] + f' {i}',
                                        'fields': {'description': 'x' * 6800, 'grade': '6a+'}}, 'stage': 'PUBLISHED'}
                            for i in range(records)]}

    def test_a_cabo_sized_snapshot_with_diacritics_is_the_same_input_either_way(self):
        snapshot = self.snapshot()
        value = {'climbSubjectId': 'c', 'sourceId': 's', 'rows': [{'sequence': 1, 'fact': {'name': 'Ângelo'}}]}
        inline = fake_input('assembleClimb', {**value, 'snapshot': snapshot})
        spliced = fake_input('assembleClimb', value, {'snapshot': json.dumps(snapshot).encode()})
        self.assertGreater(len(spliced), 12 * 2**20)
        self.assertEqual(json.loads(inline), json.loads(spliced))

    def test_the_cache_returns_the_parsed_snapshot_and_the_same_bytes(self):
        assembly._SNAPSHOTS.clear(); self.addCleanup(assembly._SNAPSHOTS.clear)
        body = self.snapshot(3)
        with patch.object(assembly, '_snapshot_text', return_value=json.dumps(body, ensure_ascii=False)) as fetched, \
                patch.object(assembly, 'outbox_marker', return_value=(1,)):
            first, first_raw = assembly.cached_snapshot_raw('s', db=object(), clock=lambda: 0)
            second, second_raw = assembly.cached_snapshot_raw('s', db=object(), clock=lambda: 1)
        self.assertEqual(fetched.call_count, 1)
        self.assertEqual(first, body)
        self.assertEqual(json.loads(first_raw), body)
        self.assertIs(first_raw, second_raw)
        self.assertIn(NAMES[0].encode(), first_raw)
        self.assertEqual(second, body)
        self.assertIsNot(second, first, 'each caller still gets its own parsed copy')

    def test_the_completion_sends_the_snapshot_raw_and_not_inline(self):
        source = inspect.getsource(climb_work._complete)
        self.assertIn('owner, owner_raw = assembly.completion_snapshot(', source)
        self.assertIn("raw={'snapshot':owner_raw}", source)
        self.assertNotIn("'snapshot':owner,", source)


class TheRealAssembler(unittest.TestCase):
    """The bundle's own validateGraph on a real delivered head and its owner snapshot part: stdout is byte-identical."""
    @classmethod
    def setUpClass(cls):
        if not assembly.BUNDLE.exists():
            raise unittest.SkipTest('the assembler bundle is not built here')
        path = Path(__file__).parent / 'fixtures' / 'retraction-head-9b896183.json.gz'
        cls.fixture = json.loads(gzip.decompress(path.read_bytes()))

    def payload(self):
        from rockingest_engine import climb_retraction as retraction
        from rockingest_engine.climb_assembly import stable_id, wire_digest
        f = self.fixture
        envelope, _ = retraction.build(f['base'], f['head'], [tuple(h) for h in f['held']], f['revisions'],
                                       newer={tuple(key): record for key, record in f['newer']}, current=f['current'],
                                       next_revision=lambda record_id, hashed: f['nextRevisions'][record_id],
                                       stable_id=stable_id, wire_digest=wire_digest)
        return envelope['payload']

    def same(self, snapshot):
        payload = self.payload()
        inline = captured('validateGraph', {'payload': payload, 'snapshot': snapshot})
        assembly._SNAPSHOTS.clear()
        self.addCleanup(assembly._SNAPSHOTS.clear)
        with patch.object(assembly, '_snapshot_text', return_value=json.dumps(snapshot, ensure_ascii=False)), \
                patch.object(assembly, 'outbox_marker', return_value=(1,)):
            view, raw = assembly.completion_snapshot(snapshot['sourceId'], db=object(), clock=lambda: 0)
        self.assertEqual(view, snapshot)
        spliced = captured('validateGraph', {'payload': payload}, {'snapshot': raw})
        self.assertTrue(inline.get('stdout'))
        self.assertEqual(inline['stdout'], spliced['stdout'])

    def test_the_real_snapshot(self):
        self.same(self.fixture['snapshot'])

    def test_with_portuguese_names(self):
        snapshot = json.loads(json.dumps(self.fixture['snapshot']))
        for i, state in enumerate(snapshot.get('records') or []):
            record = state.get('record') or {}
            if record.get('name') is not None:
                record['name'] = NAMES[i % len(NAMES)]
        self.same(snapshot)


if __name__ == '__main__':
    unittest.main()
