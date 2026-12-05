"""Focused cold worker dependency/renderer invariant regression."""
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'workers/ingestion/src'))
from climbing_ingest_worker.capture_cleanup import convert_docx
from climbing_ingest_worker.capture_formats import PreparationError

spec = importlib.util.spec_from_file_location('fixture', ROOT / 'ops/images/check-docx-renderer.py')
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)


class RendererPinTest(unittest.TestCase):
    def test_same_signed_apt_family_and_version_in_both_workers(self):
        pref = ROOT / 'ops/images/rockingest-docx-renderer.pref'
        policy = [line for line in pref.read_text().splitlines() if line and not line.startswith('#')]
        self.assertEqual(policy, ['Package: libreoffice-* libuno-* uno-libs-private ure',
                                  'Pin: version 4:25.2.3-2+deb13u9', 'Pin-Priority: 990'])
        for role in ('auto_patch', 'ingestion'):
            text = (ROOT / 'workers' / role / 'Dockerfile').read_text()
            self.assertIn('COPY ops/images/rockingest-docx-renderer.pref /etc/apt/preferences.d/', text)
            self.assertIn('libreoffice-writer=4:25.2.3-2+deb13u9', text)
            self.assertIn("= '4:25.2.3-2+deb13u9'", text)
            self.assertIn("libreoffice --version | grep -E '^LibreOffice 25\\.2\\.3\\.2 '", text)
            self.assertIn('apt-get dist-upgrade -y', text)
            self.assertIn('check-docx-renderer.py', text)
            self.assertNotIn('--allow-unauthenticated', text)
            self.assertNotIn('deb13u7', text)

    def test_unqualified_new_major_renderer_still_refused(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            source = root / 'fixture.docx'
            with ZipFile(source, 'w') as z:
                z.writestr('[Content_Types].xml', fixture.TYPE)
                z.writestr('_rels/.rels', fixture.REL)
                z.writestr('word/document.xml', fixture.DOCUMENT)
            scratch = root / 'scratch'
            scratch.mkdir()
            def unsupported(command, *, scratch, **unused):
                self.assertEqual(command, ['libreoffice', '--version'])
                (scratch / 'preparation.log').write_text('LibreOffice 26.8.3.1 780(Build:1)\n')
            with patch('climbing_ingest_worker.capture_cleanup.run_offline', side_effect=unsupported):
                with self.assertRaisesRegex(PreparationError, 'conversion_tool_version_mismatch'):
                    convert_docx(source, scratch)
            self.assertTrue(source.is_file())
            self.assertFalse((scratch / 'document.pdf').exists())


if __name__ == '__main__':
    unittest.main()
