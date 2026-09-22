"""OCRmyPDF redo plugin: admit only source-located, corroborated OCR words."""
from collections import Counter
import json
import os
from pathlib import Path
import re
import unicodedata
from lxml import etree
from ocrmypdf import hookimpl
from ocrmypdf.builtin_plugins.tesseract_ocr import TesseractOcrEngine
from .ocr_regions import normalize_ocr_text


def restrict_hocr(tree, regions, width: int, height: int, excluded=None):
    remaining = [(r['boundingBox'], Counter(normalize_ocr_text(r['admittedText']).split()),
        {normalize_ocr_text(word):word for word in r['admittedText'].split()}) for r in regions if r.get('admittedText')]
    def letters(value):
        return ''.join(c for c in unicodedata.normalize('NFD',value) if unicodedata.category(c) != 'Mn')
    for word in tree.xpath('//*[contains(concat(" ", normalize-space(@class), " "), " ocrx_word ")]'):
        match = re.search(r'\bbbox (\d+) (\d+) (\d+) (\d+)', word.get('title', ''))
        admitted = False
        if match:
            x1, y1, x2, y2 = map(int, match.groups())
            x, y = (x1+x2)/2/width, (y1+y2)/2/height
            text = normalize_ocr_text(''.join(word.itertext())).strip()
            for box, words, spellings in remaining:
                if not (box['x'] <= x <= box['x']+box['width'] and box['y'] <= y <= box['y']+box['height']):
                    continue
                selected = text if words[text] > 0 else None
                if selected is None:
                    # The corroborated region is the text authority. A second
                    # rasterization may lose an accent; keep its exact admitted
                    # spelling only when the same letters identify one word.
                    # No dictionary, guessed word, or new wording is permitted.
                    matches = [key for key,count in words.items() if count > 0 and letters(key)==letters(text)]
                    if len(matches)==1:
                        selected=matches[0]
                        for child in list(word):
                            word.remove(child)
                        word.text=spellings[selected]
                if selected is not None:
                    words[selected] -= 1
                    admitted = True
                    break
        if not admitted:
            if excluded is not None and match:
                excluded.append({'sourceText':''.join(word.itertext()),'boundingBox':{'x':x1/width,'y':y1/height,'width':(x2-x1)/width,'height':(y2-y1)/height},'code':'unsupported_rebuilt_ocr_excluded'})
            word.getparent().remove(word)
    return tree


class AdmittedEngine(TesseractOcrEngine):
    @staticmethod
    def generate_hocr(input_file, output_hocr, output_text, options):
        from PIL import Image
        TesseractOcrEngine.generate_hocr(input_file, output_hocr, output_text, options)
        with Image.open(input_file) as image:
            width, height = image.size
        # OCRmyPDF's pinned filename convention carries the original page
        # number. Reject an unrecognised convention instead of admitting text.
        number = re.match(r'^(\d+)', Path(input_file).name)
        if not number:
            raise ValueError('cleanup_page_identity_unavailable')
        manifest = json.loads(Path(os.environ['ROCKINGEST_CLEANUP_REGIONS']).read_text())
        regions = manifest[str(int(number.group(1)))]['regions']
        parser = etree.XMLParser(resolve_entities=False, no_network=True)
        excluded = []
        tree = restrict_hocr(etree.parse(str(output_hocr), parser), regions, width, height, excluded)
        (Path(os.environ['ROCKINGEST_CLEANUP_REGIONS']).parent/f'ocr-exclusions-{int(number.group(1))}.json').write_text(json.dumps(excluded))
        tree.write(str(output_hocr), encoding='utf-8', xml_declaration=True)
        output_text.write_text('\n'.join(''.join(w.itertext()) for w in tree.xpath('//*[contains(@class,"ocrx_word")]')), encoding='utf-8')


@hookimpl
def get_ocr_engine(options):
    return AdmittedEngine()
