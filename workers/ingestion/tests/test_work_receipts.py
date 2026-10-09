import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from climbing_ingest_worker.work_receipts import VerifiedWebEntries, WorkQuantumYield, WorkReceipts
from climbing_ingest_worker.source_asset_storage import promote_captured_assets
from test_captured_asset_resume import CapturedAssetResumeTest, ReadOnlyDatabase


class MemoryReceipts:
    def __init__(self, saved=None, deadline=None):
        self.saved = saved if saved is not None else {}
        self.deadline = deadline

    phase = WorkReceipts.phase
    yield_if_due = WorkReceipts.yield_if_due

    def read(self, stage, key):
        return copy.deepcopy(self.saved.get(self.phase(stage, key)))

    def write(self, stage, key, result):
        self.saved[self.phase(stage, key)] = copy.deepcopy(result)


class WorkReceiptsTest(unittest.TestCase):
    def test_entry_hash_survives_process_restart_but_not_archive_replacement(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'archive'
            path.write_bytes(b'original archive')
            receipts = MemoryReceipts()
            first = VerifiedWebEntries(receipts, path)
            first['entry'] = ('a' * 64, 123)
            resumed = VerifiedWebEntries(MemoryReceipts(receipts.saved), path)
            self.assertEqual(resumed.get('entry'), ('a' * 64, 123))
            path.write_bytes(b'replaced archive')
            self.assertIsNone(VerifiedWebEntries(receipts, path).get('entry'))
            with self.assertRaisesRegex(ValueError, 'changed'):
                first['other'] = ('b' * 64, 456)

    def test_expired_quantum_yields_after_committing_one_verified_entry(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'archive'
            path.write_bytes(b'original archive')
            receipts = MemoryReceipts(deadline=0)
            with self.assertRaises(WorkQuantumYield):
                VerifiedWebEntries(receipts, path)['entry'] = ('a' * 64, 123)
            self.assertEqual(VerifiedWebEntries(receipts, path).get('entry'), ('a' * 64, 123))

    def test_promoted_prefix_is_not_read_or_decoded_again_and_corruption_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            job, page, locator, crop, row = CapturedAssetResumeTest().fixture(root)
            db = ReadOnlyDatabase([row])
            receipts = MemoryReceipts()
            original = promote_captured_assets(db, job=job, page=page, storage_dir=root, receipts=receipts)
            with patch('zipfile.ZipFile.open', side_effect=AssertionError('completed prefix was reread')), \
                    patch('PIL.Image.open', side_effect=AssertionError('completed prefix was decoded')):
                resumed = promote_captured_assets(db, job=job, page=page, storage_dir=root,
                    receipts=MemoryReceipts(receipts.saved))
            self.assertEqual(resumed, original)
            target = Path(crop['storagePath'])
            target.chmod(0o600)
            target.write_bytes(b'x' * target.stat().st_size)
            target.chmod(0o400)
            with self.assertRaisesRegex(ValueError, 'hash mismatch'):
                promote_captured_assets(db, job=job, page=page, storage_dir=root, receipts=receipts)
