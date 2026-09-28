import copy
import hashlib
import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5
from unittest.mock import patch

from PIL import Image
from climbing_ingest_worker.db import IngestionJob
from climbing_ingest_worker.evidence import canonical_json
from climbing_ingest_worker.parsers import PageArtifact, WEB_SNAPSHOT_MEDIA_TYPE
from climbing_ingest_worker.source_asset_storage import (
    _reused_captured_crop, promote_captured_assets, store_lossless_crop,
)


class ReadOnlyDatabase:
    def __init__(self, rows):
        self.rows = rows
        self.selects = []

    def connect(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def execute(self, statement, values):
        assert statement.lstrip().startswith('SELECT')
        self.selects.append(values)
        return self

    def fetchall(self):
        return self.rows


class CapturedAssetResumeTest(unittest.TestCase):
    def fixture(self, root):
        image = Image.new('RGB', (80, 60), 'blue')
        original = io.BytesIO()
        image.save(original, format='JPEG')
        data = original.getvalue()
        digest = hashlib.sha256(data).hexdigest()
        entry = f'blobs/sha256/{digest[:2]}/{digest}'
        archive = root / 'source.zip'
        with zipfile.ZipFile(archive, 'w') as handle:
            handle.writestr(entry, data)
        job = IngestionJob('run', 'document', str(archive), WEB_SNAPSHOT_MEDIA_TYPE, 'capture.zip', 'a' * 64)
        page = PageArtifact(1, 1200, 800, None, None, {'imageRegions': [{
            'archiveStoragePath': entry, 'sha256': digest, 'mediaType': 'image/jpeg',
        }]}, 'page')
        locator = {'documentId': 'document', 'sourcePageId': 'page', 'pageNumber': 1,
            'pixelSource': 'captured_asset', 'archiveStoragePath': entry,
            'originalAssetSha256': digest, 'sourceDocumentSha256': job.source_sha256}
        with Image.open(io.BytesIO(data)) as decoded:
            crop = store_lossless_crop(decoded, box={'x': 0, 'y': 0, 'width': 1, 'height': 1}, storage_dir=root)
        identity = {'run': job.run_id, 'page': page.source_page_id, 'sha256': crop['sha256'], 'sourceToCrop': crop['sourceToCrop']}
        asset_id = str(uuid5(NAMESPACE_URL, canonical_json(identity).decode()))
        evidence_id = str(uuid5(NAMESPACE_URL, asset_id + ':source-evidence:v1'))
        row = {'source_asset_id': asset_id, 'id': evidence_id, 'sha256': crop['sha256'],
            'byte_size': crop['byteSize'], 'width': 80, 'height': 60, 'orientation_degrees': 0,
            'source_to_crop': crop['sourceToCrop'], 'storage_path': crop['storagePath']}
        return job, page, locator, crop, row

    def lookup(self, db, root, job, locator, **kwargs):
        return _reused_captured_crop(db, job=job, page_id='page', original_sha256=locator['originalAssetSha256'],
            source_locator=locator, pixels=(0, 0, 80, 60), storage_dir=root, **kwargs)

    def test_exact_retry_rehashes_crop_and_preserves_every_identity_without_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            job, page, locator, crop, row = self.fixture(root)
            db = ReadOnlyDatabase([row])
            before = Path(crop['storagePath']).stat()
            paced = []
            class Budget:
                def account(self, amount):
                    paced.append(amount)
            result = self.lookup(db, root, job, locator, io_budget=Budget())
            self.assertEqual(result, {'assetId': row['source_asset_id'], 'evidenceId': row['id'], **crop,
                'originalSha256': locator['originalAssetSha256'], 'sourceLocator': locator})
            self.assertEqual(sum(paced), crop['byteSize'])
            self.assertEqual(db.selects[0][:4], [job.run_id, job.source_document_id, 'page', locator['originalAssetSha256']])
            self.assertEqual(db.selects[0][4].obj, locator)
            after = Path(crop['storagePath']).stat()
            self.assertEqual((before.st_ino, before.st_mtime_ns), (after.st_ino, after.st_mtime_ns))
            with patch('climbing_ingest_worker.source_asset_storage._store_lossless_pixel_crop', side_effect=AssertionError('must not re-encode')):
                self.assertEqual(promote_captured_assets(db, job=job, page=page, storage_dir=root), [result])

    def test_corrupt_retained_bytes_block_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            job, _, locator, crop, row = self.fixture(root)
            path = Path(crop['storagePath'])
            original = path.read_bytes()
            path.chmod(0o600)
            path.write_bytes(b'x' * len(original))
            path.chmod(0o400)
            with self.assertRaisesRegex(ValueError, 'hash mismatch'):
                self.lookup(ReadOnlyDatabase([row]), root, job, locator)

    def test_missing_symlink_writable_and_wrong_geometry_evidence_are_rejected(self):
        for variant in ('missing', 'symlink', 'writable', 'geometry', 'identity', 'ambiguous'):
            with self.subTest(variant=variant), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                job, _, locator, crop, row = self.fixture(root)
                path = Path(crop['storagePath'])
                rows = [copy.deepcopy(row)]
                if variant == 'missing':
                    path.unlink()
                elif variant == 'symlink':
                    other = root / 'elsewhere.png'
                    other.write_bytes(path.read_bytes())
                    path.unlink()
                    path.symlink_to(other)
                elif variant == 'writable':
                    path.chmod(0o600)
                elif variant == 'geometry':
                    rows[0]['width'] = 79
                elif variant == 'identity':
                    rows[0]['source_asset_id'] = str(uuid5(NAMESPACE_URL, 'wrong-run'))
                else:
                    rows.append(copy.deepcopy(row))
                with self.assertRaisesRegex(ValueError, 'Immutable captured promotion'):
                    self.lookup(ReadOnlyDatabase(rows), root, job, locator)

    def test_absent_promotion_returns_no_cached_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            job, _, locator, _, _ = self.fixture(root)
            self.assertIsNone(self.lookup(ReadOnlyDatabase([]), root, job, locator))

    def test_captured_original_is_still_hashed_before_any_cached_promotion_is_used(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            job, page, locator, _, row = self.fixture(root)
            archive = Path(job.storage_path)
            with zipfile.ZipFile(archive, 'w') as handle:
                handle.writestr(locator['archiveStoragePath'], b'corrupt original')
            db = ReadOnlyDatabase([row])
            with self.assertRaisesRegex(ValueError, 'Captured asset digest changed'):
                promote_captured_assets(db, job=job, page=page, storage_dir=root)
            self.assertEqual(db.selects, [])


if __name__ == '__main__':
    unittest.main()
