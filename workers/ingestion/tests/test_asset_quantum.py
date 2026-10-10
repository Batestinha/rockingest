"""Many-image pages must survive bounded native evidence-promotion attempts."""
import hashlib
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4
import zipfile

from PIL import Image
from climbing_ingest_worker.db import Database, IngestionJob
from climbing_ingest_worker.evidence import file_sha256
from climbing_ingest_worker.parsers import PageArtifact, WEB_SNAPSHOT_MEDIA_TYPE
from climbing_ingest_worker.source_asset_storage import AssetPromotionYield, promote_captured_assets
from climbing_ingest_worker.work_receipts import WorkReceipts


@unittest.skipUnless(os.environ.get('ASSET_QUANTUM_TEST_DATABASE_URL'), 'isolated PostgreSQL required')
class AssetQuantumDatabaseTest(unittest.TestCase):
    def test_sixty_image_page_yields_and_resumes_from_immutable_database_evidence(self):
        url = os.environ['ASSET_QUANTUM_TEST_DATABASE_URL']
        self.assertEqual(urlsplit(url).path, '/rockingest_unattended_final')
        self.assertEqual(os.environ.get('TOPO_QA_DISPOSABLE'), '1')

        admin = Database(url)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / 'many-images.web-snapshot.zip'
            regions = []
            with zipfile.ZipFile(archive, 'w') as output:
                for number in range(60):
                    buffer = io.BytesIO()
                    Image.new('RGB', (64, 64), (number * 4, 80, 160)).save(buffer, format='JPEG')
                    data = buffer.getvalue()
                    digest = hashlib.sha256(data).hexdigest()
                    entry = f'blobs/sha256/{digest[:2]}/{digest}'
                    output.writestr(entry, data)
                    regions.append({'archiveStoragePath': entry, 'sha256': digest, 'mediaType': 'image/jpeg'})
            document, run, page_id = [str(uuid4()) for _ in range(3)]
            digest = file_sha256(archive)
            job = IngestionJob(run, document, str(archive), WEB_SNAPSHOT_MEDIA_TYPE, archive.name, digest)
            page = PageArtifact(1, 1200, 10200, None, '', {'imageRegions': regions}, page_id)
            with admin.connect() as conn:
                conn.execute("INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path,status) VALUES(%s,%s,%s,%s,%s,'processing')",
                    [document, archive.name, job.media_type, digest, str(archive)])
                conn.execute("INSERT INTO ingestion_runs(id,source_document_id,status,page_count) VALUES(%s,%s,'processing',1)", [run, document])
                conn.execute("INSERT INTO source_pages(id,ingestion_run_id,source_document_id,page_number) VALUES(%s,%s,%s,1)", [page_id, run, document])
            database=Database(url.replace('climbing@','climbing_runtime@'))
            claimed=database.claim_next_job('foreground',300,'all')
            self.assertIsNotNone(claimed);self.assertEqual(claimed.run_id,run)
            self.addCleanup(database._release_workflow_claim)
            from climbing_ingest_worker import workflow
            def retire():
                database._release_workflow_claim()
                with admin.connect() as conn:
                    binding=conn.execute('SELECT workflow_run_id FROM ingestion_runs WHERE id=%s',[run]).fetchone()
                    workflow.transition(conn,'supersede',runId=str(binding['workflow_run_id']),reason='isolated_fixture_finished')
            self.addCleanup(retire)
            first_identity = None
            original_open = zipfile.ZipFile.open
            reads = []
            def counted_open(archive, entry, *args, **kwargs):
                reads.append(entry.filename if isinstance(entry, zipfile.ZipInfo) else entry)
                return original_open(archive, entry, *args, **kwargs)
            for expected in range(1, 61):
                # An expired allocation must still retain one new atomic image
                # after checking earlier immutable evidence, never restart it.
                with self.assertRaises(AssetPromotionYield) as yielded, patch.object(zipfile.ZipFile, 'open', counted_open):
                    promote_captured_assets(database, job=job, page=page, storage_dir=root, deadline=0,
                        receipts=WorkReceipts(database, job))
                self.assertEqual(yielded.exception.completed_assets, expected)
                self.assertEqual(len(reads), expected, 'completed prefix must not consume the next quantum')
                with admin.connect() as conn:
                    rows = conn.execute("SELECT source_asset_id,sha256 FROM source_asset_evidence WHERE source_page_id=%s ORDER BY created_at,id", [page_id]).fetchall()
                self.assertEqual(len(rows), expected)
                if first_identity is None:
                    first_identity = rows[0]
                self.assertEqual(rows[0], first_identity)
            with patch.object(zipfile.ZipFile, 'open', side_effect=AssertionError('saved images must not be reread')):
                result = promote_captured_assets(database, job=job, page=page, storage_dir=root, deadline=0,
                    receipts=WorkReceipts(database, job))
            self.assertEqual(len(result), 60)
            self.assertEqual(len({row['assetId'] for row in result}), 60)
            self.assertEqual(file_sha256(archive), digest)
            retained = Path(result[0]['storagePath'])
            retained.chmod(0o600)
            retained.write_bytes(b'x' * retained.stat().st_size)
            retained.chmod(0o400)
            with self.assertRaisesRegex(ValueError, 'hash mismatch'):
                promote_captured_assets(database, job=job, page=page, storage_dir=root, deadline=0,
                    receipts=WorkReceipts(database, job))
