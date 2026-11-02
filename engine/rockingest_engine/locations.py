"""Source glyph locations and separately verified visual-region citations."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from functools import lru_cache
from array import array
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


def image_regions(page):
    """Locate embedded photos/maps in the original rendered PDF coordinates."""
    left,bottom,right,top=page.get_bbox();w,h=right-left,top-bottom
    result=[]
    for obj in page.get_objects(filter=[raw.FPDF_PAGEOBJ_IMAGE]):
        points=list(obj.get_quad_points())
        parent=obj.container
        while parent is not None:
            a,b,c,d,e,f=parent.get_matrix().get()
            points=[(a*x+c*y+e,b*x+d*y+f) for x,y in points]
            parent=parent.container
        bounds=box([((x-left)/w,(top-y)/h) for x,y in points])
        if bounds:
            bounds=rotate(bounds,page.get_rotation())
            if bounds['width']*bounds['height']>=.01 and bounds not in result:
                result.append(bounds)
    return result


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


# A workspace locates tens of thousands of quotes on the same pages and with
# the same scopes; recomputing these took two thirds of Cabo's 70 s render.
@lru_cache(maxsize=256)
def normalized_offsets(text):
    """Use the verifier's whitespace equivalence while retaining source offsets."""
    chars, offsets = [], []
    for match in re.finditer(r'\S+', text):
        if chars:
            chars.append(' '); offsets.append(match.start()-1)
        chars.extend(match.group()); offsets.extend(range(match.start(), match.end()))
    return ''.join(chars), array('l', offsets)


def rotate(bounds, rotation):
    x, y, w, h = (bounds[k] for k in ('x', 'y', 'width', 'height'))
    if rotation == 90:
        return dict(x=1-y-h, y=x, width=h, height=w)
    if rotation == 180:
        return dict(x=1-x-w, y=1-y-h, width=w, height=h)
    if rotation == 270:
        return dict(x=y, y=1-x-w, width=h, height=w)
    return bounds


def line_boxes(spans, width, height):
    """Join adjacent words on one baseline; put the outline outside the ink.

    Work in the text's upright coordinates so quarter-turned PDF text gets the
    same line grouping and font-relative padding as ordinary text. Wide column
    gaps and separate lines are never joined into a large rectangle.
    """
    groups = []
    for span in spans:
        rotation = span.get('rotation', 0)
        w, h = (height, width) if rotation in (90, 270) else (width, height)
        b = rotate(span['box'], rotation)
        em = span.get('textHeight') or b['height']*h
        previous = groups[-1] if groups else None
        if previous and previous['rotation'] == rotation:
            p = previous['last']
            same_line = abs((b['y']+b['height']/2)-(p['y']+p['height']/2))*h <= max(em, previous['em'])*.4
            gap = (b['x']-p['x']-p['width'])*w
            if same_line and -.3*em <= gap <= 1.4*em:
                previous.update(bounds=union([previous['bounds'], b]), last=b, em=max(previous['em'], em))
                continue
        groups.append(dict(bounds=b, last=b, rotation=rotation, em=em, width=w, height=h))
    blocks = []
    for group in groups:
        b = group['bounds']
        px, py = max(1.5, .16*group['em'])/group['width'], max(1.5, .24*group['em'])/group['height']
        padded = box([(b['x']-px, b['y']-py), (b['x']+b['width']+px, b['y']+b['height']+py)])
        previous = blocks[-1] if blocks else None
        if previous and previous['rotation'] == group['rotation']:
            p = previous['box']
            overlap = min(p['x']+p['width'], padded['x']+padded['width'])-max(p['x'], padded['x'])
            # Adjacent padded lines can overlap. One outline around their
            # passage avoids putting either line's border through its neighbour.
            if p['y'] <= padded['y'] <= p['y']+p['height']+2/group['height'] and overlap >= .3*min(p['width'],padded['width']):
                previous['box'] = union([p, padded])
                continue
        blocks.append({'box': padded, 'rotation': group['rotation']})
    return [rotate(b['box'], (-b['rotation']) % 360) for b in blocks]


def review_citation(citation, field, value):
    """Focus a linked overview entry within its immutable supporting passage."""
    if field != 'climb_reference' or not isinstance(value, dict):
        return citation
    if citation.get('locator', {}).get('evidenceKind') == 'visual':
        return citation
    summary = value.get('summary')
    if not isinstance(summary, str):
        return citation
    quote = ' '.join(summary.split())
    passage = ' '.join(citation['sourceText'].split())
    if not quote or quote == passage or quote not in passage:
        return citation
    locator = citation.get('locator', {})
    return {**citation, 'sourceText': quote, 'locator': {**locator,
        'contextCitations': [*locator.get('contextCitations', []), citation]}}


@lru_cache(maxsize=2048)
def quote_pattern(quote):
    """Match unchanged source words across a rendered break after a hyphen."""
    quote = ' '.join(quote.split())
    return ''.join(re.escape(char) + (r'\s*' if char == '-' and 0 < index < len(quote)-1
                   and quote[index-1].isalpha() and quote[index+1].isalpha() else '')
                   for index,char in enumerate(quote))


def _source_block(citation, page, *, whole_quote=False):
    """Locate a whole captured block after faithful HTML layout changes.

    Rendered tables omit the capture's textual column separators, and a block
    can continue on another page. The immutable block binding, rather than a
    whole-page substring search, identifies its actual rendered text. A shorter
    quote or partial source anchor cannot authorize highlighting the whole block.
    """
    layout = page.get('geometry') or {}
    if not page.get('image_blob') or layout.get('imageSha256') != page['image_blob']:
        return None
    original = citation.get('locator', {}).get('originalCitation', citation)
    locator = original.get('locator', {})
    block_id = locator.get('sourceBlock')
    block = next((b for b in (page.get('web_evidence') or {}).get('sourceBlocks', [])
                  if b['id'] == block_id), None)
    if not block or block.get('captureId') != original.get('pageId') or \
            block.get('sourceSha256') != locator.get('sourceSha256'):
        return None
    text = block.get('text', '')
    quote = ' '.join(original.get('sourceText', '').split())
    normalized = ' '.join(text.split())
    if not quote or locator.get('sourcePart') != f'span:0:{len(text)}' or \
            (quote != normalized if whole_quote else quote.casefold() not in normalized.casefold()):
        return None
    if whole_quote and ' '.join(citation.get('sourceText', '').split()) != quote:
        # A sentence projected from a block that continues onto another page
        # (2026-10-31: Cabo page 1625) is not the whole block on this page.
        return None
    return block


def source_block_spans(citation, page):
    block = _source_block(citation, page, whole_quote=True)
    if not block:
        return []
    block_id = block['id']
    layout = page['geometry']
    return [span for layer in layout.get('layers', []) for span in layer.get('spans', [])
            if span.get('blockId') == block_id and 0 <= span['start'] < span['end'] <= len(layer['text'])
            and layer['text'][span['start']:span['end']].strip()]


def source_block_images(citation, page):
    """Image metadata cites its own rendered image, never invented text ink."""
    block = _source_block(citation, page, whole_quote=True)
    if not block or block.get('kind') != 'image':
        return []
    return [item['boundingBox'] for item in page['web_evidence'].get('imageRegions', [])
            if item.get('blockId') == block['id'] and item.get('url') in block.get('assets', [])]


def cell_heading(field):
    """The catalogue heading a field's value sits under, normalized."""
    if field in ('source_label', 'label'):
        return '#'
    return re.sub(r'[^a-z]', '', (field or '').removeprefix('source_').casefold())


def heading_before(layer, span, block_id):
    spans = [s for s in layer['spans'] if s.get('blockId') == block_id and s['end'] <= span['start']]
    if not spans:
        return None
    text = layer['text'][max(spans, key=lambda s: s['start'])['start']:max(s['end'] for s in spans)]
    return '#' if text.strip() == '#' else re.sub(r'[^a-z]', '', text.casefold())


def row_cell_spans(layer, block, field):
    """The heading and value spans of one field's cell in a rendered catalogue row."""
    keys = [re.sub(r'[^a-z#]', '', part.split(':', 1)[0].casefold()) for part in block['text'].split(' | ') if ':' in part]
    want = cell_heading(field)
    exact = [k for k in keys if k == want]
    loose = [k for k in keys if want and (k.startswith(want) or want.startswith(k))]
    key = exact[0] if exact else loose[0] if len(loose) == 1 else None
    if not key:
        return []
    spans = sorted((s for s in layer['spans'] if s.get('blockId') == block['id']), key=lambda s: s['start'])
    label = lambda s: re.sub(r'[^a-z#]', '', layer['text'][s['start']:s['end']].casefold())
    cell = []
    for span in spans:
        if cell and label(span) in keys and label(span) != key:
            break
        if cell or label(span) == key:
            cell.append(span)
    return cell


def nearest_subject(found, text, subject, field=None):
    """Of a value printed several times, the occurrences beside its subject's name.

    A problem's label "2" or grade also appears in other entries on the page
    (2026-10-31: Quasar's "2" lit up "2. Anti-Pasta"). Occurrences equally near
    the name, or none near it, stay as they are rather than being guessed.
    """
    name = ' '.join((subject or '').split())
    if len(found) < 2 or not name:
        return found
    names = [m.span() for m in re.finditer(r'(?<!\w)'+quote_pattern(name)+r'(?!\w)', text, re.IGNORECASE)]
    if not names:
        return found
    candidates = found
    if field not in ('name', 'source_label', 'label'):
        # "Proj." inside "Projecto tritão (proj.)" is the name, not its status cell.
        outside = [m for m in found if not any(lo <= m[0] and m[1] <= hi for lo, hi in names)]
        candidates = outside or found
    distance = [min(max(0, lo-end, start-hi) for lo, hi in names) for start, end, _ in candidates]
    best = min(distance)
    nearest = [item for item, d in zip(candidates, distance) if d == best]
    return nearest if best <= 40 and len(nearest) < len(found) else found


def value_text(value):
    if isinstance(value, dict):
        value = value.get('summary')
    return value if isinstance(value, str) else None


def region_text(regions, page, quote):
    """Words printed inside a drawn region, as tight lines.

    A region drawn around a printed entry is often looser than its text
    (2026-10-31: Baía's "3 minutes from the parking" box also covered two
    lines of classic problems).
    """
    layout = page.get('geometry') or {}
    if layout.get('imageSha256') != page.get('image_blob'):
        return []
    def inside(span):
        b = span['box']; cx, cy = b['x']+b['width']/2, b['y']+b['height']/2
        return any(r['x'] <= cx <= r['x']+r['width'] and r['y'] <= cy <= r['y']+r['height'] for r in regions)
    quote = ' '.join((quote or '').split())
    if not quote:
        return []
    for layer in layout.get('layers', []):
        text, offsets = normalized_offsets(layer['text'])
        spans = []
        for match in re.finditer(r'(?<![\w+*])'+quote_pattern(quote)+r'(?![\w+*])', text, re.IGNORECASE):
            lower, upper = offsets[match.start()], offsets[match.end()-1]+1
            matched = [s for s in layer['spans'] if s['end'] > lower and s['start'] < upper]
            if matched and all(inside(s) for s in matched):
                spans.extend(matched)
        if spans:
            return line_boxes(spans, page.get('width') or 1000, page.get('height') or 1000)
    return []


def verified_regions(locator, page):
    """A citation's drawn regions, only on the exact image they were drawn on."""
    if locator.get('imageSha256') != page.get('image_blob') or not locator.get('region'):
        return []
    px, py = 3/(page.get('width') or 1000), 3/(page.get('height') or 1000)
    return [bounds for b in locator.get('regions') or [locator['region']]
            if (bounds := box([(b['x']-px, b['y']-py), (b['x']+b['width']+px, b['y']+b['height']+py)]))]


def sole_printing(page, quote):
    """Tight lines around words printed exactly once on this page, in one passage.

    Fewer than three letters or digits identify nothing: the parking's "P" is not
    boulder P, and "1 #" is any entry's number. Repeated words need their cell or subject to choose among them, which this
    does not attempt ("Boulder" under Type, not in "Boulder Cabo da Roca"). Words
    scattered across the page are not a passage: stored quotes can run from a page
    footer to a heading ("DRAFT / NOT FOR DISTRIBUTION [10] Boulder P").
    """
    layout = page.get('geometry') or {}
    quote = ' '.join((quote or '').split())
    if sum(c.isalnum() for c in quote) < 3 or layout.get('imageSha256') != page.get('image_blob'):
        return []
    for layer in layout.get('layers', []):
        text, offsets = normalized_offsets(layer['text'])
        found = []
        for match in re.finditer(r'(?<![\w+*])'+quote_pattern(quote)+r'(?![\w+*])', text, re.IGNORECASE):
            lower, upper = offsets[match.start()], offsets[match.end()-1]+1
            found.append([s for s in layer['spans'] if s['end'] > lower and s['start'] < upper])
        found = [spans for spans in found if spans]
        if found:
            boxes = line_boxes(found[0], page.get('width') or 1000, page.get('height') or 1000) if len(found) == 1 else []
            return boxes if len(boxes) == 1 else []
    return []


def locate(citation, page, field=None, subject=None, value=None):
    """Where the reviewer should look, from the most trustworthy evidence available.

    Words printed on the page have exact glyph positions, so they always win.
    A drawn region is only an approximation: it selects among repeated words and
    locates what has no text (symbols, lines, photos), but it never overrides a
    printed fact (2026-11-02: Baía's "Mostly good on the flat terraces" was drawn
    two rows down, over "DRYING TIME 2 days", with its exact words on the page).
    """
    locator = citation.get('locator', {})
    drawn = False
    if locator.get('evidenceKind') == 'visual':
        boxes = visual_boxes(citation, page, field, subject, value)
        # A marked topo feature is a drawing by nature; anything else shown only
        # by its region is the reviewer's rough pointer, and is labelled as such.
        drawn = bool(boxes) and boxes == verified_regions(locator, page) and \
            not (isinstance(value, dict) and value.get('type') == 'topo_feature')
    else:
        # A fact's own words, printed once, are more exact than the passage citing them
        # (a heading, or a whole paragraph). Short values stay within their passage.
        printed = value_text(value)
        boxes = (sole_printing(page, printed) if printed and len(printed.strip()) >= 6 else []) or \
            text_boxes(citation, page, field, subject)
    result = {'pageId': str(page['id']), 'pageNumber': page['number'], 'boxes': boxes, 'order': [1, 0]}
    if boxes:
        result['order'] = [boxes[0]['y'], boxes[0]['x']]
    if drawn:
        result['approximate'] = True
    return result


def visual_boxes(citation, page, field, subject, value):
    locator = citation['locator']
    regions = verified_regions(locator, page)
    printed = value_text(value)
    if tight := (region_text(regions, page, printed) if regions else []):
        return tight
    if tight := sole_printing(page, printed):
        return tight
    quote = citation.get('sourceText')
    inside = region_text(regions, page, quote) if regions else []
    if locator.get('printedQuote'):
        # A text citation given a region only to choose among repeated words.
        return inside or sole_printing(page, quote) or regions
    # A label printed elsewhere shows this region was drawn in the wrong place.
    # Inside its region the quote is often just an entry number: keep the region.
    return (not inside and regions and sole_printing(page, quote)) or regions


def text_boxes(citation, page, field, subject):
    layout = page.get('geometry') or {}
    if layout.get('imageSha256') != page.get('image_blob'):
        return []
    quote = ' '.join(citation['sourceText'].split())
    bound_block = _source_block(citation, page)
    for layer in layout.get('layers', []):
        text, offsets = normalized_offsets(layer['text'])
        scopes = [c for c in citation.get('locator', {}).get('contextCitations', [])
                  if c['pageId'] == str(page['id']) and quote.casefold() in ' '.join(c['sourceText'].split()).casefold()
                  and len(c['sourceText']) > len(citation['sourceText'])]
        scope = ' '.join(scopes[0]['sourceText'].split()) if scopes else ''
        scope_ranges = [m.span() for m in re.finditer(quote_pattern(scope), text, re.IGNORECASE)] if scope else []
        if scopes and not scope_ranges and not bound_block:
            continue  # Never widen a missing scoped passage to the whole page.
        found = []
        # Literal grades and ratings are tokens: V is not V+ or Viva, and a
        # single star is not an occurrence within a three-star rating.
        matches = re.finditer(r'(?<![\w+*])'+quote_pattern(quote)+r'(?![\w+*])', text, re.IGNORECASE) if quote else []
        for match in matches:
            start = match.start()
            lower, upper = offsets[start], offsets[match.end()-1]+1
            if bound_block or not scope_ranges or any(lo <= start and match.end() <= hi for lo,hi in scope_ranges):
                matched = [s for s in layer['spans'] if s['end'] > lower and s['start'] < upper]
                if matched and (not bound_block or all(s.get('blockId') == bound_block['id'] for s in matched)):
                    found.append((match.start(), match.end(), matched))
            if sum(len(m[2]) for m in found) >= 2048:
                break
        if bound_block and field and len(found) > 1:
            # A short value can repeat within its own catalogue row ("#: 2 |
            # Quality: 2"). Prefer the cell under the fact's own heading.
            own = [m for m in found if heading_before(layer, m[2][0], bound_block['id']) == cell_heading(field)]
            if len(own) == 1:
                found = own
        found = nearest_subject(found, text, subject, field)
        spans = [s for *_, matched in found for s in matched]
        if (bound_block and field and spans and ' '.join(bound_block.get('text', '').split()) == quote
                and ' | ' in bound_block.get('text', '')):
            # A whole-row citation (the cell holds "?", "Proj." or nothing) still
            # belongs to one field: show that cell, not every cell in the row.
            spans = row_cell_spans(layer, bound_block, field) or spans
        if spans:
            return line_boxes(spans, page.get('width') or 1000, page.get('height') or 1000)
    spans = source_block_spans(citation, page)
    block = _source_block(citation, page, whole_quote=True) if spans and field else None
    if block and ' | ' in block.get('text', ''):
        # Whole-row citations of one field show that field's cell.
        layer = next((l for l in layout.get('layers', []) if any(s in l.get('spans', []) for s in spans)), None)
        spans = (row_cell_spans(layer, block, field) if layer else []) or spans
    if spans:
        return line_boxes(spans, page.get('width') or 1000, page.get('height') or 1000)
    return source_block_images(citation, page)
