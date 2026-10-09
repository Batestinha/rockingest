"""The assembler must not share a process with freshly loaded OCR models."""
from contextlib import chdir
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from climbing_ingest_worker import capture_process


class PreparationProcessTests(unittest.TestCase):
    def test_last_ocr_page_yields_before_assembly_and_cached_replay_finishes(self):
        for last_ocr_page in (2, 5):
            with self.subTest(last_ocr_page=last_ocr_page), tempfile.TemporaryDirectory() as directory:
                scratch = Path(directory)
                source = scratch / 'source.pdf'
                source.write_bytes(b'%PDF-fixture')
                (scratch / 'request.json').write_text(json.dumps({'source': str(source),
                    'mediaType': 'application/pdf', 'quantumSeconds': 780}))
                completed = {'completedPages': last_ocr_page, 'totalPages': 5,
                    'completedOcrPages': 2, 'totalOcrPages': 2, 'regionSet': {'regions': []}}
                def fresh(_source, _scratch, checkpoint):
                    checkpoint('cleaning_existing_ocr', {**completed, 'reused': False})
                    self.fail('Assembly started while the OCR models were still loaded')
                with chdir(scratch), patch.object(capture_process.signal, 'signal'), \
                        patch.object(capture_process, 'signature'), \
                        patch.object(capture_process, 'clean_pdf', side_effect=fresh):
                    capture_process.main()
                self.assertEqual(json.loads((scratch / 'result.json').read_text()), {'yielded': True})
                event = json.loads((scratch / 'progress.ndjson').read_text())
                self.assertEqual(event['data']['regionSet'], completed['regionSet'])
                def replay(_source, _scratch, checkpoint):
                    checkpoint('cleaning_existing_ocr', {**completed, 'reused': True})
                    return source, {'validation': {'passed': True}}
                with chdir(scratch), patch.object(capture_process.signal, 'signal'), \
                        patch.object(capture_process, 'signature'), \
                        patch.object(capture_process, 'clean_pdf', side_effect=replay):
                    capture_process.main()
                result = json.loads((scratch / 'result.json').read_text())
                self.assertNotIn('yielded', result)
                self.assertTrue(result['evidence']['validation']['passed'])


if __name__ == '__main__':
    unittest.main()
