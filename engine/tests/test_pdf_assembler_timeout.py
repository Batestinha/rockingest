from contextlib import redirect_stdout
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from rockingest_engine import blobs, climb_assembly, source_pdf_reader


class AssemblerTimeoutTests(unittest.TestCase):
    def test_only_a_process_deadline_gets_the_typed_operation(self):
        from rockingest_engine.climb_assembly import AssemblerTimeout

        raw = subprocess.TimeoutExpired(['fixture-local-process'],90,output=b'private context')
        with patch.object(climb_assembly.subprocess,'run',side_effect=raw):
            with self.assertRaises(AssemblerTimeout) as caught:
                climb_assembly.compiler('validateGraph',{})
        self.assertIs(caught.exception.__cause__,raw)
        self.assertEqual(caught.exception.evidence('assemble'),{
            'phase':'assemble','type':'TimeoutExpired','code':'climb_assembler_timeout','reason':'climb_assembler_timeout',
            'operation':'validateGraph','timeoutSeconds':90})

        for result,expected in (
                (subprocess.CompletedProcess([],1,b'',b'invalid geometry'),climb_assembly.CompilerFailure),
                (subprocess.CompletedProcess([],0,b'{truncated',b''),json.JSONDecodeError)):
            with self.subTest(expected=expected), patch.object(climb_assembly.subprocess,'run',return_value=result):
                with self.assertRaises(expected):
                    climb_assembly.compiler('validate',{})
        with patch.object(climb_assembly.subprocess,'run',side_effect=OSError('assembler unavailable')):
            with self.assertRaises(OSError):
                climb_assembly.compiler('validate',{})

    def test_pdf_reader_keeps_ocr_timeouts_and_source_holds_distinct(self):
        import foreground_boulder_guide as guide

        for error in (
                subprocess.TimeoutExpired(['ocr fixture'],90),
                ValueError('unsupported_numbered_pdf_layout'),
                ValueError('invalid_geometry'),
                RuntimeError('climb_assembler_timeout'),
                json.JSONDecodeError('truncated assembler output','{',0)):
            with self.subTest(error=type(error).__name__), TemporaryDirectory() as work:
                directory=Path(work)
                path=directory/'fixture.pdf'
                path.write_bytes(b'local reader boundary fixture')
                args=SimpleNamespace(source_id='source',version_id='edition',sha256=sha256(path.read_bytes()).hexdigest())
                with (patch.dict(os.environ,ENGINE_EVIDENCE_DIR=work), redirect_stdout(StringIO()),
                      patch.object(climb_assembly,'snapshot',return_value={'imports':[]}),
                      patch.object(guide,'register',return_value={}),
                      patch.object(guide,'capture_source',return_value={}),
                      patch.object(guide,'read_source',side_effect=error),
                      patch.object(guide,'publication_outcome',side_effect=RuntimeError('test readback unavailable'))):
                    status,outcome=source_pdf_reader.read({'id':'edition'},args,path,directory)
                self.assertEqual(status,'blocked')
                self.assertEqual(outcome['retryOn'],'source_reader_or_publication_change')
                self.assertNotIn('code',outcome['errors'])
                with patch.dict(os.environ,ENGINE_EVIDENCE_DIR=work):
                    report=json.loads(blobs.read(outcome['artifacts']['run.json']))
                self.assertEqual((report['error']['type'],report['error']['phase']),(type(error).__name__,'read original'))

    def test_legacy_receipt_basis_needs_the_bound_delivery_phase_and_sealed_report(self):
        from rockingest_engine.climb_pdf_resume import LegacyTimeoutBasis

        row={'id':'edition','source_id':'source','sha256':'a'*64}
        error={'phase':source_pdf_reader.LEGACY_DELIVERY_PHASE,'type':'TimeoutExpired','reason':'old process timeout'}
        report={'versionId':'edition','sourceId':'source','originalSha256':row['sha256'],'status':'incomplete','error':error}
        with TemporaryDirectory() as work, patch.dict(os.environ,ENGINE_EVIDENCE_DIR=work):
            db=Mock()

            def retained(observed,old_error):
                artifact=blobs.put(json.dumps(observed).encode())
                db.execute.return_value.fetchone.return_value={
                    'basis':'previous','outcome':{'retryOn':'source_reader_or_publication_change',
                        'errors':old_error,'artifacts':{'run.json':artifact}}}
                return source_pdf_reader.legacy_timeout_basis(db,row,'current')

            self.assertEqual(retained(report,error),LegacyTimeoutBasis('current','previous'))
            ocr={'phase':'read original','type':'TimeoutExpired','reason':'old process timeout'}
            self.assertEqual(retained({**report,'error':ocr},ocr),'current')
            self.assertEqual(retained({**report,'error':ocr},error),'current')
            self.assertEqual(retained({**report,'originalSha256':'b'*64},error),'current')
