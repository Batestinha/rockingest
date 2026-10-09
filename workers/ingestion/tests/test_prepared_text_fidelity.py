"""Preparation must preserve the exact characters admitted from source pixels."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pikepdf
from PIL import Image

from climbing_ingest_worker.capture_cleanup import clean_pdf, pdf_snapshot, validate_pdf
from climbing_ingest_worker.capture_formats import PreparationError
from climbing_ingest_worker.cleanup_ocr_plugin import AdmittedEngine, TEXT_LAYER_ASSEMBLY_VERSION
from climbing_ingest_worker.evidence import file_sha256


def region_set(text):
    words = text.split()
    return {'width': 800, 'height': 1000, 'regions': [{
        'regionId': 'route-description', 'role': 'text',
        'boundingBox': {'x': .05, 'y': .4, 'width': .9, 'height': .2},
        'admittedText': text, 'admissionBasis': 'ocr_variant_agreement',
        'hypotheses': [{'hypothesisId': 'accepted', 'text': text,
            'imageWidth': 720, 'imageHeight': 200,
            'preprocessing': {'rotation': 0, 'deskewDegrees': 0},
            'words': [{'text': word, 'confidence': 95,
                       'pixelBox': [i * 720 / len(words), 20, 600 / len(words), 70]}
                      for i, word in enumerate(words)]}]}]}


class PreparedTextFidelityTests(unittest.TestCase):
    def test_native_conversion_preserves_ordinals_fractions_and_superscripts(self):
        # Actual failing guide spellings plus other characters changed by NFKC.
        texts = ['3º reunião da Kamikáze', '1º reunião da Normal',
                 'um Camalot Nº2', '1ª via ½ metro ² São João 6b+ ?', '|']
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'topo.pdf'
            with pikepdf.Pdf.new() as pdf:
                for index, _ in enumerate(texts):
                    page = pdf.add_blank_page(page_size=(400, 500))
                    if index == 2:
                        page.Rotate = 90
                    page.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=pdf.make_indirect(
                        pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1,
                                           BaseFont=pikepdf.Name.Helvetica))))
                    page.Contents = pdf.make_stream(
                        b'BT /F1 14 Tf 20 450 Td (Climbing topo 6a+) Tj ET\n'
                        b'20 40 120 100 re S\n'
                        b'BT /F1 14 Tf 3 Tr 25 200 Td (UNSUPPORTED OLD OCR) Tj ET\n')
                pdf.save(source)
            allowed = {str(i): region_set(text) for i, text in enumerate(texts, 1)}
            # Retained topo page 15 contains an admitted one-pixel-wide bar.
            # OCRmyPDF's generic aspect-ratio heuristic silently removed it.
            allowed['5']['regions'][0]['hypotheses'][0]['words'][0]['pixelBox'] = [360, 20, 1, 27]
            for number, regions in allowed.items():
                (root / f'regions-{number}.json').write_text(json.dumps(regions))
            original_hash = file_sha256(source)
            try:
                output, receipt = clean_pdf(source, root)
            except PreparationError as error:
                self.fail(f'{error.code}: {error.diagnostics}')
            before, after = pdf_snapshot(source), pdf_snapshot(output)
            self.assertEqual(file_sha256(source), original_hash)
            self.assertEqual(receipt['textLayerAssembly'], TEXT_LAYER_ASSEMBLY_VERSION)
            self.assertTrue(receipt['validation']['passed'])
            for expected, page in zip(texts, after['pages']):
                self.assertEqual(' '.join(span['text'] for span in page['hiddenText']), expected)
            # Native conversion still has to satisfy pixel, visible text, order,
            # placement and multiplicity checks; normalized substitutes fail.
            for replacement, code in [('3o', 'pdf_unsupported_text_layer'),
                                       ('3', 'pdf_adopted_text_missing')]:
                altered = copy.deepcopy(after)
                altered['pages'][0]['hiddenText'][0]['text'] = replacement
                with self.assertRaisesRegex(PreparationError, code):
                    validate_pdf(before, altered, allowed, rebuilt_text_layer=True)
            altered = copy.deepcopy(after)
            altered['pages'][0]['renderSha256'] = 'changed'
            with self.assertRaisesRegex(PreparationError, 'pdf_visual_mismatch'):
                validate_pdf(before, altered, allowed, rebuilt_text_layer=True)

    def test_admitted_hocr_keeps_characters_positions_and_other_inputs_use_native_normalization(self):
        from climbing_ingest_worker.cleanup_ocr_plugin import AdmittedHocrParser, HOCR_SYSTEM
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / '000002_ocr.png'
            Image.new('RGB', (800, 1000), 'white').save(source, dpi=(144, 144))
            manifest = root / 'regions.json'
            manifest.write_text(json.dumps({'2': region_set('3º reunião')}))
            output, sidecar = root / 'text.hocr', root / 'text.txt'
            with patch.dict('os.environ', {'ROCKINGEST_CLEANUP_REGIONS': str(manifest)}):
                AdmittedEngine.generate_hocr(source, output, sidecar, None)
                with self.assertRaisesRegex(KeyError, '3'):
                    other_page = root / '000003_ocr.png'
                    source.rename(other_page)
                    AdmittedEngine.generate_hocr(other_page, output, sidecar, None)
            self.assertEqual(sidecar.read_text(), '3º\nreunião')
            page = AdmittedHocrParser(output).parse()
            self.assertEqual(page.dpi, 144)
            self.assertEqual([word.text for word in page.words], ['3º', 'reunião'])
            self.assertEqual(page.words[0].bbox.left, 40)
            self.assertEqual(page.words[0].bbox.top, 420)
            self.assertEqual(json.loads((root / 'ocr-exclusions-2.json').read_text()), [])
            output.write_text(output.read_text().replace(HOCR_SYSTEM, 'another OCR producer'))
            self.assertEqual(AdmittedHocrParser(output).parse().words[0].text, '3o')

    def test_generic_hocr_and_visible_rendering_retain_native_aspect_ratio_guard(self):
        from ocrmypdf.font import MultiFontManager
        from climbing_ingest_worker.cleanup_ocr_plugin import (
            AdmittedHocrParser, AdmittedPdfRenderer, HOCR_SYSTEM, positioned_hocr)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            regions = region_set('|')['regions']
            regions[0]['hypotheses'][0]['words'][0]['pixelBox'] = [360, 20, 1, 27]
            hocr, _ = positioned_hocr(regions, 800, 1000, (144, 144))
            for admitted, invisible in [(True, True), (False, True), (True, False)]:
                with self.subTest(admitted=admitted, invisible=invisible):
                    path = root / 'word.hocr'
                    path.write_text(hocr if admitted else hocr.replace(HOCR_SYSTEM, 'another OCR producer'))
                    output = root / 'word.pdf'
                    AdmittedPdfRenderer(AdmittedHocrParser(path).parse(), 144, MultiFontManager(),
                                        invisible_text=invisible).render(output)
                    page = pdf_snapshot(output)['pages'][0]
                    text = ''.join(span['text'] for span in page['hiddenText'] + page['visibleText'])
                    self.assertEqual(text, '|' if admitted and invisible else '')

    def test_inspection_resolves_nested_forms_before_validating_text_positions(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'nested.pdf'
            with pikepdf.Pdf.new() as pdf:
                font = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Font,
                    Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica))
                inner = pdf.make_stream(b'BT /F1 14 Tf 3 Tr 10 10 Td (6a+) Tj ET\n')
                inner.Type, inner.Subtype = pikepdf.Name.XObject, pikepdf.Name.Form
                inner.BBox = pikepdf.Array([0, 0, 100, 100])
                inner.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font))
                outer = pdf.make_stream(b'q 1 0 0 1 20 30 cm /Inner Do Q\n')
                outer.Type, outer.Subtype = pikepdf.Name.XObject, pikepdf.Name.Form
                outer.BBox = pikepdf.Array([0, 0, 200, 200])
                outer.Resources = pikepdf.Dictionary(XObject=pikepdf.Dictionary(Inner=inner))
                page = pdf.add_blank_page(page_size=(400, 500))
                page.Resources = pikepdf.Dictionary(XObject=pikepdf.Dictionary(Outer=outer))
                page.Contents = pdf.make_stream(b'q 1 0 0 1 50 100 cm /Outer Do Q\n'
                                                b'q 1 0 0 1 150 100 cm /Outer Do Q\n')
                pdf.save(source)
            first, second = pdf_snapshot(source)['pages'][0]['hiddenText']
            self.assertEqual(first['text'], '6a+')
            self.assertEqual(second['text'], '6a+')
            self.assertAlmostEqual(second['box'][0] - first['box'][0], 100)
            self.assertAlmostEqual(second['boundingBox']['x'] - first['boundingBox']['x'], .25)
            self.assertAlmostEqual(second['boundingBox']['y'], first['boundingBox']['y'])


if __name__ == '__main__':
    unittest.main()
