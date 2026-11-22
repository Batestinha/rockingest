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


class Resumable(unittest.TestCase):
    """A cut run continues where it stopped; between entries it waits out I/O pressure (sidecar-e7)."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        patcher = patch.dict(os.environ, {'ENGINE_EVIDENCE_DIR': self.root})
        patcher.start()
        self.addCleanup(patcher.stop)
        buffer = io.BytesIO()
        self.files = {f'guide-{n}.pdf': (b'%%PDF-1.7 page %d ' % n) * 2000 for n in range(5)}
        with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
            for name, data in self.files.items():
                archive.writestr(name, data)
        self.blob = blobs.put(buffer.getvalue())
        self.clear = patch.object(capture, 'io_pressure', return_value=(0.0, 0))
        self.clear.start()
        self.addCleanup(self.clear.stop)

    def counted(self):
        calls = []
        real = blobs.put_stream

        def put_stream(stream, limit, sync=True):
            calls.append(limit)
            return real(stream, limit, sync)
        return calls, patch.object(blobs, 'put_stream', side_effect=put_stream)

    def test_a_run_stopped_at_its_deadline_after_n_entries_resumes_at_n_plus_one(self):
        ticks = iter([0.0, 0.0, 1.0, 2.0, capture.ARCHIVE_RUN_SECONDS + 1] + [capture.ARCHIVE_RUN_SECONDS + 2] * 10)
        calls, counting = self.counted()
        with counting, self.assertRaises(capture.CaptureError) as cut:
            capture.archive_members(self.blob, 'application/zip', upload=True, clock=lambda: next(ticks))
        self.assertEqual(cut.exception.code, 'archive_in_progress')
        self.assertEqual(cut.exception.details, {'stored': 3, 'of': 5})
        self.assertEqual(cut.exception.retry_after, 30, 'retried in seconds, not settled')
        calls2, counting = self.counted()
        with counting:
            members = capture.archive_members(self.blob, 'application/zip', upload=True)
        self.assertEqual(len(calls2), 2, 'the next run stores only entries 4 and 5')
        self.assertEqual({m['name']: m['blob'] for m in members},
                         {name: hashlib.sha256(data).hexdigest() for name, data in self.files.items()})

    def test_a_run_killed_mid_way_keeps_every_entry_synced_before_it(self):
        real = blobs.put_stream
        calls = []

        def dies_on_the_fourth(stream, limit, sync=True):
            calls.append(1)
            if len(calls) == 4:
                raise RuntimeError('worker stopped')
            return real(stream, limit, sync)
        with patch.object(capture, 'SYNC_BYTES', 1), patch.object(blobs, 'put_stream', side_effect=dies_on_the_fourth):
            with self.assertRaises(RuntimeError):
                capture.archive_members(self.blob, 'application/zip', upload=True)
        calls2, counting = self.counted()
        with counting:
            capture.archive_members(self.blob, 'application/zip', upload=True)
        self.assertEqual(len(calls2), 2, 'entries 1-3 were synced and recorded; the run resumes at the 4th')

    def test_io_pressure_pauses_between_entries_and_fsyncs_are_batched(self):
        self.clear.stop()
        levels = iter([(6.0, 0), (1.0, 1), (0.5, 0)] + [(0.5, 0)] * 10)
        naps, syncs = [], []
        real = blobs.sync_blobs
        with patch.object(capture, 'io_pressure', side_effect=lambda: next(levels)), \
                patch.object(blobs, 'sync_blobs', side_effect=lambda shas: (syncs.append(len(shas)), real(shas))):
            members = capture.archive_members(self.blob, 'application/zip', upload=True, sleep=naps.append)
        self.clear.start()
        self.assertEqual(len(members), 5)
        self.assertEqual(naps, [capture.IO_WAIT_SECONDS] * 2, 'waited out ioFullAvg10 6 and a streak')
        self.assertEqual(syncs, [5], 'five small entries: one batched fsync')

    def throttle(self, level, *, age=5):
        import datetime, json
        observed = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=age)
        path = capture.Path(self.root) / 'background-throttle.json'
        path.write_text(json.dumps({'schemaVersion': 'topomare.background-throttle.v1',
                                    'observedAt': observed.isoformat().replace('+00:00', 'Z'),
                                    'signals': {'protectedIo': level}, 'thresholds': {'protectedIoFullAvg10': 10}}))
        return path

    def test_the_engine_reads_the_mounted_background_throttle_before_its_own_cgroup(self):
        self.clear.stop()
        self.addCleanup(self.clear.start)
        own = capture.Path(self.root) / 'own'
        own.write_text('some avg10=1.00 avg60=0 avg300=0 total=1\nfull avg10=0.50 avg60=0 avg300=0 total=1\n')
        with patch.object(capture, 'PRESSURE_STATE', capture.Path(self.root) / 'missing.json'), \
                patch.object(capture, 'OWN_IO_PRESSURE', own):
            with patch.object(capture, 'THROTTLE_STATE', self.throttle(6.25)):
                self.assertEqual(capture.io_pressure(), (6.25, 0))
            with patch.object(capture, 'THROTTLE_STATE', self.throttle(12.0)):
                self.assertEqual(capture.io_pressure(), (12.0, 1), 'over its own threshold counts as a guard sample')
            with patch.object(capture, 'THROTTLE_STATE', self.throttle(9.0, age=capture.THROTTLE_FRESH_SECONDS + 30)), \
                    self.assertLogs(capture.__name__, 'WARNING'):
                capture._fallback_warned[0] = float('-inf')
                self.assertEqual(capture.io_pressure(), (0.5, 0), 'a stale summary falls back to the cgroup, warned')

    def test_the_host_guards_state_still_wins_when_mounted(self):
        self.clear.stop()
        self.addCleanup(self.clear.start)
        import json
        state = capture.Path(self.root) / 'pressure-state.json'
        state.write_text(json.dumps({'ioFullAvg10': 3.5, 'consecutiveIoSamples': 2}))
        with patch.object(capture, 'PRESSURE_STATE', state), patch.object(capture, 'THROTTLE_STATE', self.throttle(9.0)):
            self.assertEqual(capture.io_pressure(), (3.5, 2))

    def test_the_pressure_state_falls_back_to_the_containers_own_io_pressure(self):
        self.clear.stop()
        own = os.path.join(self.root, 'io.pressure')
        with open(own, 'w') as handle:
            handle.write('some avg10=9.00 avg60=1.00 avg300=0.50 total=1\nfull avg10=7.25 avg60=0.80 avg300=0.40 total=1\n')
        with patch.object(capture, 'PRESSURE_STATE', capture.Path(self.root) / 'missing.json'), \
                patch.object(capture, 'THROTTLE_STATE', capture.Path(self.root) / 'missing-throttle.json'), \
                patch.object(capture, 'OWN_IO_PRESSURE', capture.Path(own)):
            self.assertEqual(capture.io_pressure(), (7.25, 0))
        self.clear.start()


class AWordDocumentIsReadAsAnArchive(unittest.TestCase):
    """Train 18: docx_pages read every part into memory under the web limits (1,000 parts, 512 MiB)."""
    XML = (b'<?xml version="1.0"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
           b'<w:body><w:p><w:r><w:t>Sector Norte: 12 vias</w:t></w:r></w:p></w:body></w:document>')

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        patcher = patch.dict(os.environ, {'ENGINE_EVIDENCE_DIR': self.root})
        patcher.start()
        self.addCleanup(patcher.stop)

    def docx(self, parts):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
            for name, data in parts:
                archive.writestr(name, data)
        return blobs.put(buffer.getvalue())

    def test_text_and_streamed_images_and_a_text_only_page_read(self):
        photo = os.urandom(300_000)
        blob = self.docx([('word/document.xml', self.XML), ('word/media/image1.png', photo), ('word/styles.xml', b'<x/>')])
        pages, images = capture.docx_pages(blob)
        self.assertEqual(pages, ['Sector Norte: 12 vias'])
        self.assertEqual([(i['name'], i['media']) for i in images], [('word/media/image1.png', 'image/png')])
        self.assertEqual(blobs.read(images[0]['blob']), photo, 'streamed into the store intact')
        self.assertEqual(capture.docx_pages(blob, images=False)[1], [], 'a page read stores no images')

    def test_an_upload_gets_upload_scale_limits_and_a_website_file_keeps_the_small_ones(self):
        parts = [('word/document.xml', self.XML)] + [(f'customXml/item{n}.xml', b'<x/>') for n in range(1001)]
        blob = self.docx(parts)
        self.assertEqual(capture.docx_pages(blob, upload=True)[0], ['Sector Norte: 12 vias'])
        with self.assertRaises(capture.CaptureError) as refused:
            capture.docx_pages(blob, upload=False)
        self.assertEqual(refused.exception.code, 'archive_too_large')

    def test_a_document_without_its_text_part_is_invalid(self):
        with self.assertRaises(capture.CaptureError) as invalid:
            capture.docx_pages(self.docx([('word/styles.xml', b'<x/>')]))
        self.assertEqual(invalid.exception.code, 'invalid_docx_document')
