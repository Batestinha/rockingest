import dataclasses
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from climbing_ingest_worker.parsers import PageArtifact
from climbing_ingest_worker.pdf_stages import PIPELINE_VERSION, publish_stage, run_stage_process, staged_pdf_page
from test_work_receipts import MemoryReceipts


class PdfStageRecoveryTests(unittest.TestCase):
    def test_process_loss_resumes_at_first_unfinished_stage_and_rejects_damaged_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/'source.pdf';source.write_bytes(b'isolated protocol fixture')
            saved={};calls=[];fail=[True]
            page=PageArtifact(1,100,100,None,'immutable source text',{})
            def child(request_path, timeout):
                request=json.loads(request_path.read_text());stage=request['stage'];calls.append(stage)
                if stage=='tables' and fail[0]:
                    raise subprocess.TimeoutExpired('isolated PDF child',timeout)
                payload={'pipelineVersion':PIPELINE_VERSION,'pageNumber':1}
                if stage!='layout':payload['page']=dataclasses.asdict(page)
                receipt=publish_stage(payload,root,'document','run')
                Path(request['outputPath']).write_text(json.dumps(receipt))
            with patch('climbing_ingest_worker.pdf_stages.run_stage_process',side_effect=child):
                with self.assertRaises(subprocess.TimeoutExpired):
                    staged_pdf_page(source,root,'document','run',1,MemoryReceipts(saved))
                self.assertEqual(len(saved),1,'only complete immutable phases are checkpointed')
                fail[0]=False
                self.assertEqual(staged_pdf_page(source,root,'document','run',1,MemoryReceipts(saved)),page)
                self.assertEqual(calls,['layout','tables','tables','ocr'])
                self.assertEqual(len(saved),3)
                first=Path(next(iter(saved.values()))['storagePath']);first.chmod(0o600);first.write_text('{}')
                with self.assertRaisesRegex(ValueError,'hash mismatch'):
                    staged_pdf_page(source,root,'document','run',1,MemoryReceipts(saved))
                self.assertEqual(len(calls),4,'corruption cannot be hidden by rerunning a model')

    def test_foreign_page_cannot_publish_a_verified_checkpoint(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);saved={}
            def child(request_path, timeout):
                request=json.loads(request_path.read_text())
                receipt=publish_stage({'pipelineVersion':PIPELINE_VERSION,'pageNumber':2},root,'document','run')
                Path(request['outputPath']).write_text(json.dumps(receipt))
            with patch('climbing_ingest_worker.pdf_stages.run_stage_process',side_effect=child):
                with self.assertRaisesRegex(ValueError,'different page'):
                    staged_pdf_page(root/'source.pdf',root,'document','run',1,MemoryReceipts(saved))
            self.assertEqual(saved,{})

    def test_timeout_reaps_the_phase_and_its_ocr_descendants(self):
        with tempfile.TemporaryDirectory() as directory:
            marker=Path(directory)/'descendant.pid'
            script="import pathlib,subprocess,sys,time; p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']); pathlib.Path(sys.argv[1]).write_text(str(p.pid)); time.sleep(60)"
            original=subprocess.Popen
            def spawn(*args, **kwargs):
                return original([sys.executable,'-c',script,str(marker)],**kwargs)
            with patch('climbing_ingest_worker.pdf_stages.subprocess.Popen',side_effect=spawn):
                with self.assertRaises(subprocess.TimeoutExpired):run_stage_process(Path('request.json'),1)
            pid=int(marker.read_text())
            deadline=time.monotonic()+3
            while time.monotonic()<deadline:
                status=Path(f'/proc/{pid}/status')
                if not status.exists() or 'State:\tZ' in status.read_text():break
                time.sleep(.02)
            else:self.fail('OCR descendant survived the PDF phase deadline')
