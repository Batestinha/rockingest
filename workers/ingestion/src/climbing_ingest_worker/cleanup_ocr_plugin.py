"""OCRmyPDF engine that inserts already-admitted positioned words.

This module deliberately does not run an OCR engine. Recognition happens once
in :mod:`ocr_regions`; this plugin only translates that immutable evidence to
hOCR so OCRmyPDF can replace a conventional invisible text layer without
changing visible page content.
"""
from __future__ import annotations

from collections import Counter
from html import escape
import json
import os
from pathlib import Path
import re
import unicodedata
from typing import Any, Mapping

from ocrmypdf import hookimpl
from ocrmypdf.builtin_plugins.tesseract_ocr import TesseractOcrEngine
from ocrmypdf.hocrtransform.hocr_parser import HocrParser
from ocrmypdf.fpdf_renderer.renderer import Fpdf2PdfRenderer
from ocrmypdf.models.ocr_element import OcrElement

from .ocr_regions import normalize_ocr_text
from .capture_cleanup import TEXT_LAYER_ASSEMBLY_VERSION

HOCR_SYSTEM = "rockingest admitted-positioned-words-v1"


class AdmittedOcrPage(OcrElement):
    """A page parsed from this engine's already-admitted positioned words."""


class AdmittedHocrParser(HocrParser):
    def __init__(self, hocr_file):
        super().__init__(hocr_file)
        self._preserve_admitted_text = any(
            marker.get('name') == 'ocr-system' and marker.get('content') == HOCR_SYSTEM
            for marker in self._tree.findall('.//{*}meta'))

    def _normalize_text(self, text: str) -> str:
        # OCRmyPDF 17.12.1 normalizes hOCR with NFKC, which changes admitted
        # characters such as 3º to 3o, ½ to 1⁄2, and ² to 2. Bypass only that
        # normalization, only for this plugin's immutable positioned output.
        if self._preserve_admitted_text:
            return text.strip()
        return super()._normalize_text(text)


    def parse(self):
        page = super().parse()
        return AdmittedOcrPage(**vars(page)) if self._preserve_admitted_text else page


class AdmittedPdfRenderer(Fpdf2PdfRenderer):
    def _check_aspect_ratio_plausible(self, pdf, words, *args, **kwargs):
        # The native heuristic rejects a real one-pixel-wide "|" in the
        # retained topo. Recognition and admission have already happened;
        # assembly must preserve every accepted character at its recorded
        # position. Do not enlarge boxes or silently discard accepted text.
        # Other OCR producers and visible rendering retain the native check.
        if isinstance(self.page, AdmittedOcrPage) and self.invisible_text and len(words) == 1:
            return True
        return super()._check_aspect_ratio_plausible(pdf, words, *args, **kwargs)


@hookimpl
def initialize(plugin_manager):
    # The pinned renderer has no text-normalization option or hook. Install
    # these narrow adapters inside its offline plugin process; retain
    # native DPI handling, font fallback, placement, and PDF grafting.
    from ocrmypdf.hocrtransform import hocr_parser
    from ocrmypdf import fpdf_renderer
    from ocrmypdf.fpdf_renderer import renderer
    hocr_parser.HocrParser = AdmittedHocrParser
    renderer.Fpdf2PdfRenderer = AdmittedPdfRenderer
    fpdf_renderer.Fpdf2PdfRenderer = AdmittedPdfRenderer


def _letters(value: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", value) if unicodedata.category(c) != "Mn")


def restrict_hocr(tree, regions, width: int, height: int, excluded=None):
    """Compatibility verifier for historical tests and imported hOCR."""
    remaining = [(r["boundingBox"], Counter(normalize_ocr_text(r["admittedText"]).split()),
        {normalize_ocr_text(word): word for word in r["admittedText"].split()}) for r in regions if r.get("admittedText")]
    for word in tree.xpath('//*[contains(concat(" ", normalize-space(@class), " "), " ocrx_word ")]'):
        match = re.search(r"\bbbox (\d+) (\d+) (\d+) (\d+)", word.get("title", ""))
        admitted = False
        if match:
            x1, y1, x2, y2 = map(int, match.groups())
            x, y = (x1 + x2) / 2 / width, (y1 + y2) / 2 / height
            value = normalize_ocr_text("".join(word.itertext())).strip()
            for box, words, spellings in remaining:
                if not (box["x"] <= x <= box["x"] + box["width"] and box["y"] <= y <= box["y"] + box["height"]):
                    continue
                selected = value if words[value] > 0 else None
                if selected is None:
                    matches = [key for key, count in words.items() if count > 0 and _letters(key) == _letters(value)]
                    if len(matches) == 1:
                        selected = matches[0]
                        for child in list(word):
                            word.remove(child)
                        word.text = spellings[selected]
                if selected is not None:
                    words[selected] -= 1
                    admitted = True
                    break
        if not admitted:
            if excluded is not None and match:
                excluded.append({"sourceText": "".join(word.itertext()), "boundingBox": {
                    "x": x1 / width, "y": y1 / height, "width": (x2 - x1) / width, "height": (y2 - y1) / height},
                    "code": "unsupported_rebuilt_ocr_excluded"})
            word.getparent().remove(word)
    return tree


from .text_layer import _selected_hypothesis, _word_box, positioned_words


def positioned_hocr(regions: list[dict[str, Any]], width: int, height: int,
                    dpi: tuple[int, int] | None = None) -> tuple[str, list[dict[str, Any]]]:
    words, excluded = positioned_words(regions, width, height)
    lines = []
    for index, word in enumerate(words, 1):
        x1, y1, x2, y2 = word["box"]
        # OCRmyPDF 17's fpdf2 renderer derives the font size and baseline from
        # the enclosing line rather than from the individual word.  A page-
        # sized synthetic line therefore turns correctly positioned word
        # boxes into page-height text objects.  Each immutable accepted word
        # is an independent tight line so its rendered text remains inside
        # the exact evidence box even when admitted regions contain multiple
        # visual lines.
        lines.append(f'<span class="ocr_line" id="line_1_{index}" title="bbox {x1} {y1} {x2} {y2}">'
            f'<span class="ocrx_word" id="word_1_{index}" title="bbox {x1} {y1} {x2} {y2}; '
            f'x_wconf {word["confidence"]}">{escape(word["text"])}</span></span>')
    body = " ".join(lines)
    resolution = f'; scan_res {dpi[0]} {dpi[1]}' if dpi else ''
    return (f'<?xml version="1.0" encoding="UTF-8"?><html xmlns="http://www.w3.org/1999/xhtml"><head>'
            f'<meta name="ocr-system" content="{HOCR_SYSTEM}"/></head><body>'
            f'<div class="ocr_page" id="page_1" title="bbox 0 0 {width} {height}{resolution}"><p class="ocr_par">'
            f'{body}</p></div></body></html>', excluded)


class AdmittedEngine(TesseractOcrEngine):
    @staticmethod
    def generate_hocr(input_file, output_hocr, output_text, options):
        from PIL import Image
        with Image.open(input_file) as image:
            width, height = image.size
            raw_dpi = image.info.get("dpi")
        if (not isinstance(raw_dpi, tuple) or len(raw_dpi) != 2 or
                not all(isinstance(value, (int, float)) and 1 <= value <= 2400 for value in raw_dpi)):
            raise ValueError("cleanup_input_resolution_unavailable")
        dpi = round(raw_dpi[0]), round(raw_dpi[1])
        number = re.match(r"^(\d+)", Path(input_file).name)
        if not number:
            raise ValueError("cleanup_page_identity_unavailable")
        manifest_path = Path(os.environ["ROCKINGEST_CLEANUP_REGIONS"])
        regions = json.loads(manifest_path.read_text())[str(int(number.group(1)))]["regions"]
        hocr, excluded = positioned_hocr(regions, width, height, dpi)
        words, _ = positioned_words(regions, width, height)
        Path(output_hocr).write_text(hocr, encoding="utf-8")
        Path(output_text).write_text("\n".join(word["text"] for word in words), encoding="utf-8")
        (manifest_path.parent / f"ocr-exclusions-{int(number.group(1))}.json").write_text(json.dumps(excluded))


@hookimpl
def get_ocr_engine(options):
    return AdmittedEngine()
