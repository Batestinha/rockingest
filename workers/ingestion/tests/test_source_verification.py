from __future__ import annotations

import copy
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from climbing_ingest_worker.db import IngestionJob
from climbing_ingest_worker.main import source_file_sha256
from climbing_ingest_worker.source_verification import assert_source_file_identity, verify_ingestion_source
from climbing_ingest_worker.work_receipts import WorkReceipts, WorkQuantumYield


class _Receipts:
    def __init__(self):
        self.saved = None
        self.writes = []

    def read_source_verification(self, _job):
        return self.saved

    def write_source_verification(self, _job, evidence):
        self.saved = copy.deepcopy(evidence)
        self.writes.append(self.saved)


class SourceVerificationTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'sealed.web-snapshot.zip'
        self.path.write_bytes(b'original sealed source bytes')
        self.job = IngestionJob('11111111-1111-4111-8111-111111111111',
            '22222222-2222-4222-8222-222222222222',str(self.path),
            'application/vnd.climbing-guide.web-snapshot+zip',self.path.name,
            source_file_sha256(self.path))
        self.receipts = _Receipts()
        self.hash_file = Mock(wraps=source_file_sha256)
        self.minimum = patch('climbing_ingest_worker.source_verification.LARGE_SOURCE_BYTES',1)
        self.minimum.start()
        self.addCleanup(self.minimum.stop)

    def verify(self, job=None):
        return verify_ingestion_source(self.receipts, job or self.job,self.path,self.hash_file,None)

    def test_unchanged_resume_uses_verified_bytes_without_rereading_archive(self):
        self.verify()
        self.assertEqual(self.hash_file.call_count,1)
        self.assertIsNotNone(self.verify(replace(self.job,next_page_number=100)))
        self.assertEqual(self.hash_file.call_count,1)
        self.assertEqual(len(self.receipts.writes),1)

    def test_same_size_edit_with_restored_mtime_requires_hash_and_rejects_changed_bytes(self):
        self.verify()
        before=self.path.stat()
        self.path.write_bytes(b'X' * before.st_size)
        os.utime(self.path,ns=(before.st_atime_ns,before.st_mtime_ns))
        with self.assertRaisesRegex(ValueError,'hash mismatch'):
            self.verify()
        self.assertEqual(self.hash_file.call_count,2)
        self.assertEqual(len(self.receipts.writes),1)

    def test_atomic_replacement_with_identical_bytes_requires_fresh_verification(self):
        self.verify()
        replacement=self.path.with_suffix('.new')
        replacement.write_bytes(self.path.read_bytes())
        replacement.replace(self.path)
        self.verify()
        self.assertEqual(self.hash_file.call_count,2)
        self.assertEqual(len(self.receipts.writes),2)

    def test_receipt_is_bound_to_run_document_and_expected_digest(self):
        self.verify()
        for key in ['ingestionRunId','sourceDocumentId','sourceSha256','storagePath','schemaVersion']:
            with self.subTest(key=key):
                self.receipts.saved[key]='different'
                before=self.hash_file.call_count
                self.verify()
                self.assertEqual(self.hash_file.call_count,before+1)

    def test_metadata_edit_requires_fresh_verification(self):
        self.verify()
        self.path.chmod(0o400)
        self.verify()
        self.assertEqual(self.hash_file.call_count,2)

    def test_file_change_during_verification_does_not_create_receipt(self):
        def mutate(path,_budget):
            digest=source_file_sha256(path)
            path.write_bytes(b'changed during verification')
            return digest
        with self.assertRaisesRegex(ValueError,'changed during ingestion'):
            verify_ingestion_source(self.receipts,self.job,self.path,mutate,None)
        self.assertEqual(self.receipts.writes,[])

    def test_file_change_during_page_work_is_rejected_before_next_checkpoint(self):
        identity=self.verify()
        self.path.write_bytes(b'changed after source verification')
        with self.assertRaisesRegex(ValueError,'changed during ingestion'):
            assert_source_file_identity(self.path,identity)

    def test_small_inputs_keep_direct_hash_check_without_checkpoint(self):
        with patch('climbing_ingest_worker.source_verification.LARGE_SOURCE_BYTES',10_000):
            self.assertIsNone(self.verify())
            self.assertIsNone(self.verify())
        self.assertEqual(self.hash_file.call_count,2)
        self.assertEqual(self.receipts.writes,[])

    def test_symlink_cannot_supply_a_reusable_receipt(self):
        target=self.path.with_suffix('.original')
        self.path.rename(target)
        self.path.symlink_to(target)
        with self.assertRaisesRegex(ValueError,'regular file'):
            self.verify()
        self.assertEqual(self.receipts.writes,[])


class _HashReceipts:
    phase = WorkReceipts.phase
    yield_if_due = WorkReceipts.yield_if_due

    def __init__(self, saved, deadline):
        self.saved, self.deadline = saved, deadline

    def read(self, stage, key):
        return copy.deepcopy(self.saved.get(self.phase(stage, key)))

    def write(self, stage, key, result, *, progress_key=None):
        assert progress_key == f'bytes:{result["byteCount"]}'
        self.saved[self.phase(stage, key)] = copy.deepcopy(result)


class ResumableSourceVerificationTest(unittest.TestCase):
    def test_file_larger_than_allocation_finishes_without_rereading_prefix(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'immutable-source'
            path.write_bytes(bytes(range(256)) * (9 * 4096) + b'partial final block')
            job = IngestionJob('11111111-1111-4111-8111-111111111111',
                '22222222-2222-4222-8222-222222222222', str(path), 'application/zip', path.name,
                source_file_sha256(path))
            verified, saved, read_bytes = _Receipts(), {}, []
            clock = [0.0]
            budget = Mock()
            def account(size):
                read_bytes.append(size)
                clock[0] += 1
            budget.account.side_effect = account
            with patch('climbing_ingest_worker.source_verification.LARGE_SOURCE_BYTES', 1), \
                    patch('time.monotonic', side_effect=lambda: clock[0]):
                for _ in range(3):
                    receipts = _HashReceipts(saved, clock[0] + 3)
                    with self.assertRaises(WorkQuantumYield):
                        verify_ingestion_source(verified, job, path, source_file_sha256, budget, receipts=receipts)
                    self.assertEqual(verified.writes, [])
                identity = verify_ingestion_source(verified, job, path, source_file_sha256, budget,
                    receipts=_HashReceipts(saved, clock[0] + 3))
                self.assertEqual(sum(read_bytes), path.stat().st_size)
                self.assertEqual(len(verified.writes), 1)
                self.assertEqual(identity['size'], path.stat().st_size)
                budget.account.side_effect = AssertionError('verified source was reread')
                verify_ingestion_source(verified, job, path, source_file_sha256, budget,
                    receipts=_HashReceipts(saved, clock[0] + 3))

    def test_partial_receipt_cannot_verify_changed_bytes_or_a_different_run(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'immutable-source'
            path.write_bytes(b'x' * (2 * 1024 * 1024) + b'tail')
            job = IngestionJob('11111111-1111-4111-8111-111111111111',
                '22222222-2222-4222-8222-222222222222', str(path), 'application/zip', path.name,
                source_file_sha256(path))
            verified, saved = _Receipts(), {}
            clock = [0.0]
            budget = Mock()
            budget.account.side_effect = lambda _: clock.__setitem__(0, clock[0] + 1)
            with patch('climbing_ingest_worker.source_verification.LARGE_SOURCE_BYTES', 1), \
                    patch('time.monotonic', side_effect=lambda: clock[0]):
                with self.assertRaises(WorkQuantumYield):
                    verify_ingestion_source(verified, job, path, source_file_sha256, budget,
                        receipts=_HashReceipts(saved, 1))
                before = path.stat()
                path.write_bytes(b'z' * before.st_size)
                os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
                for current in (job, replace(job, run_id='33333333-3333-4333-8333-333333333333')):
                    budget.account.reset_mock()
                    with self.assertRaisesRegex(ValueError, 'hash mismatch'):
                        verify_ingestion_source(verified, current, path, source_file_sha256, budget,
                            receipts=_HashReceipts(saved, None))
                    self.assertEqual(sum(call.args[0] for call in budget.account.call_args_list), before.st_size)
                self.assertEqual(verified.writes, [])


if __name__=='__main__':
    unittest.main()
