"""Display coordinates derived from source glyphs, never from model guesses."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
import csv
import ctypes
import io
import math
import re
import statistics
import subprocess

import pypdfium2 as pdfium
import pypdfium2.raw as raw

from . import blobs

VERSION = 'source-text-locations-v1'


def box(points):
    x, y = max(0, min(p[0] for p in points)), max(0, min(p[1] for p in points))
    right, bottom = min(1, max(p[0] for p in points)), min(1, max(p[1] for p in points))
    if all(math.isfinite(v) for v in (x, y, right, bottom)) and right > x and bottom > y:
        return dict(x=x, y=y, width=right-x, height=bottom-y)


def union(boxes):
    return box([(b['x'], b['y']) for b in boxes] + [(b['x']+b['width'], b['y']+b['height']) for b in boxes])


def native(page, textpage, width, height):
    left, bottom, right, top = page.get_bbox()
    w, h = right-left, top-bottom
    matrices = {0: (1/w, 0, -left/w, 0, -1/h, top/h),
                90: (0, 1/h, -bottom/h, 1/w, 0, -left/w),
                180: (-1/w, 0, right/w, 0, 1/h, -bottom/h),
                270: (0, -1/h, top/h, -1/w, 0, right/w)}
    a, b, c, d, e, f = matrices[page.get_rotation()]
    chars, glyphs = [], []
    for index in range(min(textpage.count_chars(), 100000)):
        char = chr(raw.FPDFText_GetUnicode(textpage, index))
        chars.append(char if char != '\x00' else '')
        glyph = None
        if char.strip() and char != '\x00':
            l, bot, r, t = textpage.get_charbox(index)
            bounds = box([(a*x+b*y+c, d*x+e*y+f) for x, y in ((l,bot),(l,t),(r,bot),(r,t))])
            if bounds:
                angle = -float(raw.FPDFText_GetCharAngle(textpage, index))
                direction = math.degrees(math.atan2((d*math.cos(angle)+e*math.sin(angle))*height,
                                                     (a*math.cos(angle)+b*math.sin(angle))*width)) % 360
                rotation = (-round(direction/90)*90) % 360
                matrix = raw.FS_MATRIX()
                font_size = float(raw.FPDFText_GetFontSize(textpage, index))
                has_matrix = raw.FPDFText_GetMatrix(textpage, index, ctypes.byref(matrix))
                size = font_size*math.hypot((a*matrix.c+b*matrix.d)*width, (d*matrix.c+e*matrix.d)*height) if has_matrix else 0
                if not 0 < size < 1000:
                    size = bounds['width']*width if rotation in (90,270) else bounds['height']*height
                glyph = {'box': bounds, 'rotation': rotation, 'textHeight': size}
        glyphs.extend([glyph]*len(chars[-1]))
    text = ''.join(chars)
    spans = []
    for match in re.finditer(r'\S+', text):
        samples = [g for g in glyphs[match.start():match.end()] if g]
        if samples:
            spans.append({'start': match.start(), 'end': match.end(), 'box': union([g['box'] for g in samples]),
                          'rotation': Counter(g['rotation'] for g in samples).most_common(1)[0][0],
                          'textHeight': statistics.median(g['textHeight'] for g in samples)})
    return {'text': text, 'spans': spans}


def ocr(image_blob, width, height):
    completed = subprocess.run(['tesseract', str(blobs.path(image_blob)), 'stdout', '-l', 'eng+por', 'tsv'],
                               capture_output=True, timeout=90, check=True, text=True)
    parts, spans, length, previous_line = [], [], 0, None
    for row in csv.DictReader(io.StringIO(completed.stdout), delimiter='\t', quoting=csv.QUOTE_NONE):
        word = (row.get('text') or '').strip()
        if row.get('level') != '5' or not word:
            continue
        line = tuple(row[k] for k in ('page_num','block_num','par_num','line_num'))
        separator = ('\n' if line != previous_line else ' ') if parts else ''
        parts.extend([separator, word]); length += len(separator)
        x, y, w, h = (int(row[k]) for k in ('left','top','width','height'))
        bounds = box([(x/width, y/height), ((x+w)/width, (y+h)/height)])
        if bounds:
            spans.append({'start': length, 'end': length+len(word), 'box': bounds, 'rotation': 0, 'textHeight': h})
        length += len(word); previous_line = line
    return {'text': ''.join(parts), 'spans': spans}


def geometry(layers, image_blob):
    # Supplemental OCR must not outvote the native glyph orientation (OCR can
    # segment a sideways label without knowing which way it should be read).
    samples = next((layer['spans'] for layer in layers if layer['spans']), [])
    votes = Counter(s['rotation'] for s in samples)
    rotation, count = votes.most_common(1)[0] if votes else (None, 0)
    rotation = rotation if count >= len(samples)*.8 else None
    heights = [s['textHeight'] for s in samples if rotation is None or s['rotation'] == rotation]
    return {'version': VERSION, 'imageSha256': image_blob, 'layers': layers,
            'presentation': {'version': 'review-page-presentation-v1', 'rotation': rotation,
                             'textHeight': statistics.median(heights) if heights else None,
                             'regions': [{k: s[k] for k in ('box','rotation','textHeight')} for s in samples[:1024]]}}


def backfill(page, unit, version):
    layers = []
    if unit['kind'] == 'page' and version['media_type'] == 'application/pdf':
        with pdfium.PdfDocument(str(blobs.path(page['blob']))) as document:
            with closing(document[unit['input']['number']-1]) as pdf_page, closing(pdf_page.get_textpage()) as textpage:
                layers.append(native(pdf_page, textpage, page['width'], page['height']))
    if not layers or len(layers[0]['text'].strip()) < 40:
        layers.append(ocr(page['image_blob'], page['width'], page['height']))
    return geometry(layers, page['image_blob'])


def normalized_offsets(text):
    """Use the verifier's whitespace equivalence while retaining source offsets."""
    chars, offsets = [], []
    for match in re.finditer(r'\S+', text):
        if chars:
            chars.append(' '); offsets.append(match.start()-1)
        chars.extend(match.group()); offsets.extend(range(match.start(), match.end()))
    return ''.join(chars), offsets


def locate(citation, page):
    result = {'pageId': str(page['id']), 'pageNumber': page['number'], 'boxes': [], 'order': [1, 0]}
    layout = page.get('geometry') or {}
    if layout.get('imageSha256') != page.get('image_blob'):
        return result
    quote = ' '.join(citation['sourceText'].split())
    for layer in layout.get('layers', []):
        text, offsets = normalized_offsets(layer['text'])
        start = text.find(quote) if quote else -1
        boxes = []
        while start >= 0 and len(boxes) < 2048:
            lower, upper = offsets[start], offsets[start+len(quote)-1]+1
            boxes.extend(s['box'] for s in layer['spans'] if s['end'] > lower and s['start'] < upper)
            start = text.find(quote, start+len(quote))
        if boxes:
            result['boxes'] = boxes
            result['order'] = [boxes[0]['y'], boxes[0]['x']]
            break
    return result
