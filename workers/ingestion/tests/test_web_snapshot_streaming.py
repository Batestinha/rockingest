from __future__ import annotations

import copy
import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from climbing_ingest_worker.io_budget import EvidenceIoBudget
from climbing_ingest_worker.main import source_file_sha256
from climbing_ingest_worker.parsers import (
    WEB_SNAPSHOT_MEDIA_TYPE, WebSnapshotParser, iter_document_pages,
    web_snapshot_evidence_sha256, web_snapshot_page_count,
)
import test_parsers


def two_pages(root: Path, *, corrupt_second: bool = False, unreferenced: bool = False) -> Path:
    original = test_parsers.WebSnapshotParserTest()._write_snapshot(root)
    with zipfile.ZipFile(original) as archive:
        entries = {info.filename: archive.read(info) for info in archive.infolist()}
    manifest = json.loads(entries['manifest.json'])
    second = copy.deepcopy(manifest['pages'][0])
    second['pageNumber'] = 2
    second['pageKey'] = 'second-page'
    html = b'<main>Independent second page original</main>'
    digest = hashlib.sha256(html).hexdigest()
    entry = f'blobs/sha256/{digest[:2]}/{digest}'
    second['rawHtml'] = {'storagePath': entry, 'sha256': digest, 'sizeBytes': len(html)}
    manifest['pages'].append(second)
    manifest['snapshotSha256'] = web_snapshot_evidence_sha256(manifest)
    entries['manifest.json'] = json.dumps(manifest).encode()
    entries[entry] = b'x' * len(html) if corrupt_second else html
    if unreferenced:
        entries['unreferenced.bin'] = b'not in the reference graph'
    result = root / 'two.web-snapshot.zip'
    with zipfile.ZipFile(result, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return result


class WebSnapshotStreamingTest(unittest.TestCase):
    def arguments(self, root: Path, source: Path) -> tuple:
        return (WEB_SNAPSHOT_MEDIA_TYPE, source, root / 'storage', 'document', 'run')

    def test_capture_manifest_over_16_mib_still_resumes_individual_pages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = test_parsers.WebSnapshotParserTest()._write_snapshot(root)
            with zipfile.ZipFile(source) as archive:
                entries = {info.filename: archive.read(info) for info in archive.infolist()}
            manifest = json.loads(entries['manifest.json'])
            template = manifest['pages'][0]
            manifest['pages'] = []
            for number in range(1, 122):
                page = copy.deepcopy(template)
                page.update(pageNumber=number, pageKey=f'page-{number}')
                page['textBlocks'].append({'blockKey': f'page-{number}:long-text',
                    'kind': 'html_text', 'text': 'Retained capture text. ' * 8000})
                manifest['pages'].append(page)
            manifest['snapshotSha256'] = web_snapshot_evidence_sha256(manifest)
            entries['manifest.json'] = json.dumps(manifest).encode()
            self.assertGreater(len(entries['manifest.json']), 16 * 1024 * 1024)
            with zipfile.ZipFile(source, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
                for name, data in entries.items():
                    archive.writestr(name, data)
            self.assertEqual(web_snapshot_page_count(source), 121)
            first = list(iter_document_pages(*self.arguments(root, source), page_range=(1, 1)))
            last = list(iter_document_pages(*self.arguments(root, source), page_range=(121, 121)))
            self.assertEqual([page.page_number for page in first + last], [1, 121])
            self.assertEqual(last[0].artifact['webSnapshot']['pageIndex'], 120)
            self.assertEqual(last[0].text_content, first[0].text_content)
            self.assertIn('Força na Verga', last[0].text_content)

    def test_manifest_limit_rejects_before_reading_compressed_contents(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = two_pages(root)
            with zipfile.ZipFile(source) as archive:
                size = archive.getinfo('manifest.json').file_size
            with patch('climbing_ingest_worker.parsers.MAX_WEB_SNAPSHOT_MANIFEST_BYTES', size - 1), \
                    patch.object(zipfile.ZipFile, 'open', side_effect=AssertionError('must not decompress')):
                with self.assertRaisesRegex(ValueError, 'manifest is too large'):
                    web_snapshot_page_count(source)
                with self.assertRaisesRegex(ValueError, 'manifest is too large'):
                    next(iter_document_pages(*self.arguments(root, source), page_range=(1, 1)))

    def test_first_page_is_available_before_second_page_bytes_are_read(self) -> None:
        from climbing_ingest_worker import parsers
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = two_pages(root)
            labels: list[str] = []
            verify = parsers._verify_web_evidence_entry

            def observed(*args, **kwargs):
                labels.append(kwargs['label'])
                return verify(*args, **kwargs)

            with patch.object(parsers, '_verify_web_evidence_entry', side_effect=observed):
                iterator = iter_document_pages(*self.arguments(root, source))
                self.assertEqual(next(iterator).page_number, 1)
                self.assertFalse(any(label.startswith('page 2 ') for label in labels))
                self.assertEqual(next(iterator).page_number, 2)
                self.assertTrue(any(label.startswith('page 2 ') for label in labels))
                self.assertEqual(list(iterator), [])

    def test_resume_returns_identical_original_page_artifact_and_provenance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = two_pages(root)
            arguments = self.arguments(root, source)
            complete = WebSnapshotParser().parse(*arguments)
            resumed = list(iter_document_pages(*arguments, page_range=(2, 2)))
            self.assertEqual(web_snapshot_page_count(source), 2)
            self.assertEqual(resumed, [complete[1]])
            self.assertEqual(resumed[0].artifact['webSnapshot']['pageIndex'], 1)
            self.assertEqual(list(iter_document_pages(*arguments, page_range=(3, 2))), [])

    def test_corrupt_later_bytes_block_completion_without_losing_the_first_page(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = two_pages(root, corrupt_second=True)
            iterator = iter_document_pages(*self.arguments(root, source))
            self.assertEqual(next(iterator).page_number, 1)
            with self.assertRaisesRegex(ValueError, 'hash mismatch'):
                next(iterator)
            with self.assertRaisesRegex(ValueError, 'hash mismatch'):
                list(iter_document_pages(*self.arguments(root, source), page_range=(2, 2)))

    def test_entire_reference_graph_is_checked_before_any_page_is_yielded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = two_pages(root, unreferenced=True)
            with self.assertRaisesRegex(ValueError, 'unreferenced evidence'):
                next(iter_document_pages(*self.arguments(root, source), page_range=(1, 1)))
            with zipfile.ZipFile(source) as archive:
                entries = {info.filename: archive.read(info) for info in archive.infolist()}
            manifest = json.loads(entries['manifest.json'])
            manifest['pages'][1]['rawHtml']['sizeBytes'] += 1
            entries['manifest.json'] = json.dumps(manifest).encode()
            with zipfile.ZipFile(source, 'w') as archive:
                for name, data in entries.items():
                    if name != 'unreferenced.bin':
                        archive.writestr(name, data)
            with self.assertRaisesRegex(ValueError, 'size mismatch'):
                next(iter_document_pages(*self.arguments(root, source), page_range=(1, 1)))

    def test_checkpoint_count_rejects_duplicate_or_noncontiguous_page_identity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = two_pages(root)
            with zipfile.ZipFile(source) as archive:
                entries = {info.filename: archive.read(info) for info in archive.infolist()}
            for number in (1, 3):
                manifest = json.loads(entries['manifest.json'])
                manifest['pages'][1]['pageNumber'] = number
                with zipfile.ZipFile(source, 'w') as archive:
                    for name, data in entries.items():
                        archive.writestr(name, json.dumps(manifest).encode() if name == 'manifest.json' else data)
                with self.assertRaisesRegex(ValueError, 'contiguous unique'):
                    web_snapshot_page_count(source)


class EvidenceIoBudgetTest(unittest.TestCase):
    def test_paced_lossless_image_writes_keep_identical_png_bytes(self) -> None:
        from PIL import Image
        from climbing_ingest_worker.source_asset_storage import _store_lossless_pixel_crop
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = Image.new('RGB', (200, 160), color=(123, 22, 56))
            unpaced = _store_lossless_pixel_crop(image, pixels=(0, 0, 200, 160), storage_dir=root / 'unpaced')
            chunks: list[int] = []
            budget = type('Budget', (), {'account': lambda _, count: chunks.append(count)})()
            paced = _store_lossless_pixel_crop(image, pixels=(0, 0, 200, 160), storage_dir=root / 'paced', io_budget=budget)
            self.assertEqual(paced['sha256'], unpaced['sha256'])
            self.assertEqual(Path(paced['storagePath']).read_bytes(), Path(unpaced['storagePath']).read_bytes())
            self.assertEqual(sum(chunks), 2 * paced['byteSize'])

    def test_pacing_keeps_every_original_byte_in_the_hash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'source'
            data = b'original' * 300000
            source.write_bytes(data)
            chunks: list[int] = []
            self.assertEqual(source_file_sha256(source, type('Budget', (), {'account': lambda _, count: chunks.append(count)})()),
                             hashlib.sha256(data).hexdigest())
            self.assertEqual(sum(chunks), len(data))
            self.assertLessEqual(max(chunks), 1024 * 1024)

    def test_idle_time_cannot_accumulate_a_read_burst(self) -> None:
        with patch('climbing_ingest_worker.io_budget.time.monotonic', side_effect=[0, 0, 100]), \
             patch('climbing_ingest_worker.io_budget.time.sleep') as sleep:
            budget = EvidenceIoBudget(1024)
            budget.account(1024)
            budget.account(1024)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 1])


if __name__ == '__main__':
    unittest.main()
