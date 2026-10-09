import dataclasses
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from climbing_ingest_worker.parsers import PageArtifact
from climbing_ingest_worker.pdf_stages import PIPELINE_VERSION, publish_stage, run_stage_process, staged_pdf_page
from test_work_receipts import MemoryReceipts


def hanging_phase(marker):
    os.setsid()
    child = os.fork()
    if child == 0:
        time.sleep(60)
        os._exit(0)
    Path(marker).write_text(str(child))
    time.sleep(60)


def completed_phase_with_descendant(marker):
    os.setsid()
    child = os.fork()
    if child == 0:
        time.sleep(60)
        os._exit(0)
    Path(marker).write_text(str(child))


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
            # Exercise real process-group cleanup without loading model
            # libraries for this deliberately hung synthetic child. Native
            # qualification separately kills the actual fork-server worker.
            with patch('climbing_ingest_worker.pdf_stages._stage_context',return_value=multiprocessing.get_context('fork')), \
                 patch('climbing_ingest_worker.pdf_stage_process.isolated_entrypoint',hanging_phase):
                with self.assertRaises(subprocess.TimeoutExpired):run_stage_process(marker,1)
            self.assert_descendant_stopped(marker)

    def test_completed_phase_cannot_leave_an_ocr_descendant_running(self):
        with tempfile.TemporaryDirectory() as directory:
            marker=Path(directory)/'descendant.pid'
            with patch('climbing_ingest_worker.pdf_stages._stage_context',return_value=multiprocessing.get_context('fork')), \
                 patch('climbing_ingest_worker.pdf_stage_process.isolated_entrypoint',completed_phase_with_descendant):
                run_stage_process(marker,5)
            self.assert_descendant_stopped(marker)

    def test_cold_start_consumes_the_same_phase_deadline(self):
        process=Mock(pid=12345,exitcode=0)
        process.is_alive.return_value=False
        context=Mock();context.Process.return_value=process
        with patch('climbing_ingest_worker.pdf_stages._stage_context',return_value=context), \
             patch('climbing_ingest_worker.pdf_stages.time.monotonic',side_effect=[10,17]), \
             patch('climbing_ingest_worker.pdf_stages.os.killpg'):
            run_stage_process(Path('request.json'),10)
        self.assertEqual(process.join.call_args_list[0].args,(3,))
        process.close.assert_called_once()

    def assert_descendant_stopped(self,marker):
        pid=int(marker.read_text())
        deadline=time.monotonic()+3
        while time.monotonic()<deadline:
            status=Path(f'/proc/{pid}/status')
            if not status.exists() or 'State:\tZ' in status.read_text():return
            time.sleep(.02)
        self.fail('OCR descendant survived the PDF phase boundary')
