"""A person's uploaded archive is read at upload scale, streamed entry by entry; 7z is read too (16k, 2026-11-21).

The user uploaded "Albarracín Bouldering Guide.zip" (1.19 GB): refused hourly as archive_expansion_limit (1,000 entries /
512 MB, entries read whole into memory). A .7z guide could not be uploaded at all."""
import hashlib
import io
import os
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from unittest.mock import patch

from rockingest_engine import blobs, capture

MIB = 1024 * 1024


class Limits(unittest.TestCase):
    def test_uploads_get_upload_scale_limits_and_web_archives_keep_theirs(self):
        big = [(f'p{n}.jpg', 400 * 1024, 300 * 1024) for n in range(1500)]  # 1,500 entries, ~586 MiB
        capture.check_archive(big, 500 * MIB, upload=True)
        with self.assertRaises(capture.CaptureError) as refused:
            capture.check_archive(big, 500 * MIB, upload=False)
        self.assertEqual(refused.exception.code, 'archive_too_large')
        self.assertEqual(refused.exception.details['entries'], 1500, 'the numbers travel with the refusal')
        self.assertEqual(refused.exception.retry_after, capture.BLOCKED_PROBE_SECONDS, 'never an hourly retry')
        with self.assertRaises(capture.CaptureError):
            capture.check_archive([('x.jpg', 10, 10)] * 10_001, MIB, upload=True)

    def test_the_compression_ratio_guard_holds_for_uploads_too(self):
        with self.assertRaises(capture.CaptureError) as bomb:
            capture.check_archive([('bomb.pdf', 300 * MIB, MIB)], 2 * MIB, upload=True)
        self.assertEqual(bomb.exception.details['entry'], 'bomb.pdf')
        with self.assertRaises(capture.CaptureError):  # a solid 7z block: the whole archive's ratio
            capture.check_archive([('a.pdf', 600 * MIB, None)], 2 * MIB, upload=True)

    def test_a_file_answer_settles_at_once(self):
        for code in ('archive_too_large', 'unsupported_file_format', 'archive_has_no_supported_files', 'archive_unreadable'):
            self.assertEqual(capture.blocked_retry(code, None, 1), capture.BLOCKED_PROBE_SECONDS)


class SevenZipMemory(unittest.TestCase):
    """Captures run in the light job (768 MiB); 7zz is capped so it can never take the job down (sidecar-e7)."""

    def test_the_cap_keeps_worker_and_7zz_within_the_job_container(self):
        self.assertLessEqual(160 * MIB + capture.SEVEN_ZIP_MEMORY, 0.8 * 768 * MIB)

    def test_a_7z_needing_more_memory_settles_as_unreadable_with_the_reason(self):
        class Process:
            stdout = io.BytesIO(b'')

            def __init__(self, *args, **kwargs):
                kwargs['stderr'].write(b'ERROR: Can not allocate memory\n')

            def wait(self, timeout=None):
                return capture.SEVEN_ZIP_OUT_OF_MEMORY

            def poll(self):
                return capture.SEVEN_ZIP_OUT_OF_MEMORY
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        with patch.dict(os.environ, {'ENGINE_EVIDENCE_DIR': root}):
            blob = blobs.put(b"7z\xbc\xaf'\x1c" + b'0' * 64)
            with patch.object(capture, 'archive_listing', return_value=[('guide.pdf', 1000, 500)]), \
                    patch.object(capture.subprocess, 'Popen', Process):
                with self.assertRaises(capture.CaptureError) as refused:
                    capture.file_info(blob, capture.SEVEN_ZIP, upload=True)
        self.assertEqual(refused.exception.code, 'archive_unreadable')
        self.assertEqual(refused.exception.details['reason'], capture.TOO_MUCH_MEMORY)
        self.assertEqual(refused.exception.retry_after, capture.BLOCKED_PROBE_SECONDS)
        self.assertEqual(capture.blocked_retry('archive_unreadable', None, 1), capture.BLOCKED_PROBE_SECONDS)


class SevenZipListing(unittest.TestCase):
    def test_entries_are_parsed_and_folders_left_out(self):
        listing = ('Path = guides\nFolder = +\nSize = 0\nPacked Size = 0\nAttributes = D....\n\n'
                   'Path = guides/topo.pdf\nFolder = -\nSize = 2048\nPacked Size = 1000\nAttributes = A....\n\n'
                   'Path = guides/map.jpg\nFolder = -\nSize = 4096\nPacked Size = \nAttributes = A....\n')
        self.assertEqual(capture.seven_zip_entries(listing), [('guides/topo.pdf', 2048, 1000), ('guides/map.jpg', 4096, None)])


class Streaming(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        patcher = patch.dict(os.environ, {'ENGINE_EVIDENCE_DIR': self.root})
        patcher.start()
        self.addCleanup(patcher.stop)

    def zip_blob(self, files):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
            for name, data in files.items():
                archive.writestr(name, data)
        return blobs.put(buffer.getvalue())

    def test_zip_members_are_streamed_and_nested_archives_ignored(self):
        pdf = b'%PDF-1.7 guide ' * 5000
        blob = self.zip_blob({'Albarracin/guide.pdf': pdf, 'Albarracin/inner.zip': b'PK\x03\x04', 'readme.txt': b'hi'})
        with patch.object(blobs, 'put', side_effect=AssertionError('an entry must be streamed, never put whole')):
            info = capture.file_info(blob, 'application/zip', upload=True)
        self.assertEqual([m['name'] for m in info['members']], ['Albarracin/guide.pdf'])
        self.assertEqual(info['members'][0]['blob'], hashlib.sha256(pdf).hexdigest())

    def test_a_stream_past_its_limit_is_refused_and_leaves_nothing(self):
        with self.assertRaises(ValueError):
            blobs.put_stream(io.BytesIO(b'x' * (3 * MIB)), 2 * MIB)
        self.assertEqual(list((blobs.root() / 'staging').iterdir()), [])

    @unittest.skipUnless(shutil.which('7zz'), '7zz not installed here (the engine image has it)')
    def test_a_7z_upload_yields_its_documents(self):
        work = tempfile.mkdtemp(dir=self.root)
        pdf = b'%PDF-1.7 7z guide ' * 3000
        with open(os.path.join(work, 'guide.pdf'), 'wb') as handle:
            handle.write(pdf)
        with open(os.path.join(work, 'inner.7z'), 'wb') as handle:
            handle.write(b"7z\xbc\xaf'\x1c")
        archive = os.path.join(work, 'guides.7z')
        subprocess.run(['7zz', 'a', '-bd', archive, 'guide.pdf', 'inner.7z'], cwd=work, check=True, capture_output=True)
        with open(archive, 'rb') as handle:
            blob = blobs.put(handle.read())
        info = capture.file_info(blob, capture.SEVEN_ZIP, upload=True)
        self.assertEqual([m['name'] for m in info['members']], ['guide.pdf'], 'the nested archive is never opened')
        self.assertEqual(info['members'][0]['blob'], hashlib.sha256(pdf).hexdigest())


if __name__ == '__main__':
    unittest.main()
