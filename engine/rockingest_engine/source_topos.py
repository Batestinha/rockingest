"""Find guidebook photos whose problem lines are vector drawings over a clean image.

No repair is needed for these: the embedded photo has no line on it, and each line
comes straight from the PDF. A line reaches Rockdev only when it matches one
problem's traced topo line on the same page. Burned-in lines are not handled here.
"""
import base64
import ctypes
import hashlib
import io
import math
import os

import httpx
import pypdfium2
import pypdfium2.raw as pdfium
from PIL import Image, ImageFilter
from psycopg.types.json import Jsonb

from . import blobs
from .db import audit, connect, stable_id

MINIMUM_PHOTO_WIDTH = 300
MATCH_LIMIT = 0.03  # Mean distance in page fractions between a drawn line and a traced one.
BATCH = 3
DISPLAY_SHORT_SIDE = 1000  # Guide photos are small; the line width and dashes are drawn for photos about this size.


def _colours(path):
    values = [ctypes.c_uint() for _ in range(4)]
    pdfium.FPDFPageObj_GetFillColor(path.raw, *values)
    return tuple(value.value for value in values[:3])


def coloured(rgb):
    """A problem line is saturated. Black, white and grey paths are labels and frames."""
    return max(rgb) - min(rgb) >= 80


def _subpaths(path):
    matrix = path.get_matrix()
    found, current = [], []
    for index in range(pdfium.FPDFPath_CountSegments(path.raw)):
        segment = pdfium.FPDFPath_GetPathSegment(path.raw, index)
        x, y = ctypes.c_float(), ctypes.c_float()
        pdfium.FPDFPathSegment_GetPoint(segment, x, y)
        if pdfium.FPDFPathSegment_GetType(segment) == pdfium.FPDF_SEGMENT_MOVETO and current:
            found.append(current)
            current = []
        current.append((matrix.a * x.value + matrix.c * y.value + matrix.e, matrix.b * x.value + matrix.d * y.value + matrix.f))
    if current:
        found.append(current)
    return found


def chain(points):
    """Order a dashed line's dashes from one end to the other."""
    if len(points) < 2:
        return list(points)
    cx, cy = sum(p[0] for p in points) / len(points), sum(p[1] for p in points) / len(points)
    first = max(points, key=lambda p: (p[0] - cx) ** 2 + (p[1] - cy) ** 2)
    left, ordered = [p for p in points if p is not first], [first]
    while left:
        nearest = min(left, key=lambda p: (p[0] - ordered[-1][0]) ** 2 + (p[1] - ordered[-1][1]) ** 2)
        left.remove(nearest)
        ordered.append(nearest)
    return ordered


def _image_bytes(image):
    size = pdfium.FPDFImageObj_GetImageDataRaw(image.raw, None, 0)
    buffer = ctypes.create_string_buffer(size)
    pdfium.FPDFImageObj_GetImageDataRaw(image.raw, buffer, size)
    return bytes(buffer)


def page_lines(page):
    """Each JPEG photo on a page with the dashed lines drawn over it, in photo and page fractions."""
    objects = list(page.get_objects(max_depth=4))
    width, height = page.get_size()
    results = []
    for image in objects:
        if image.type != pypdfium2.raw.FPDF_PAGEOBJ_IMAGE or image.get_px_size()[0] < MINIMUM_PHOTO_WIDTH:
            continue
        data = _image_bytes(image)
        if data[:3] != b'\xff\xd8\xff':
            continue
        left, bottom, right, top = image.get_bounds()
        lines = []
        for path in objects:
            if path.type != pypdfium2.raw.FPDF_PAGEOBJ_PATH or not coloured(_colours(path)):
                continue
            box = path.get_bounds()
            if not (left <= (box[0] + box[2]) / 2 <= right and bottom <= (box[1] + box[3]) / 2 <= top):
                continue
            dashes = [(sum(x for x, _ in sub) / len(sub), sum(y for _, y in sub) / len(sub)) for sub in _subpaths(path) if len(sub) > 2]
            if len(dashes) < 2:
                continue
            ordered = chain(dashes)
            lines.append({'photo': [{'x': round((x - left) / (right - left), 5), 'y': round((top - y) / (top - bottom), 5)} for x, y in ordered],
                          'page': [{'x': x / width, 'y': 1 - y / height} for x, y in ordered]})
        if lines:
            results.append({'data': data, 'lines': lines})
    return results


def distance(line, traced):
    """Mean distance from a drawn line's points to the nearest point of a traced line."""
    total = 0.0
    for point in line:
        total += min(math.hypot(point['x'] - other['x'], point['y'] - other['y']) for other in traced)
    return total / len(line)


def match(lines, traced):
    """Pair each drawn line with one problem, nearest first. Doubtful lines stay unmatched."""
    pairs = sorted((distance(line['page'], item['points']), lines_index, traced_index)
                   for lines_index, line in enumerate(lines) for traced_index, item in enumerate(traced))
    drawn, used, matched = set(), set(), {}
    for score, lines_index, traced_index in pairs:
        if score > MATCH_LIMIT or lines_index in drawn or traced_index in used:
            continue
        drawn.add(lines_index)
        used.add(traced_index)
        matched[lines_index] = traced[traced_index]
    return matched


def _traced(db, version_id, number):
    rows = db.execute('''SELECT f.subject_key,f.value,b.source_subject_id,f.citation FROM facts f
        JOIN pages p ON p.id=f.page_id JOIN source_entity_bindings b ON b.entity_key=f.subject_key
        WHERE f.version_id=%s AND p.number=%s AND f.field='topo_line' AND f.subject_kind='problem'
        AND NOT f.superseded AND NOT f.removed''', (version_id, number)).fetchall()
    return [{'subject': str(row['source_subject_id']), 'label': row['value'].get('label') or '',
             'points': (row['value'].get('geometry') or {}).get('points') or []}
            for row in rows if (row['value'].get('geometry') or {}).get('points')]


def display_photo(data):
    """Enlarge a small guide photo so its drawn lines look like those on a person's photo."""
    with Image.open(io.BytesIO(data)) as image:
        width, height = image.size
        factor = math.ceil(DISPLAY_SHORT_SIDE / min(width, height))
        if factor < 2:
            return data
        factor = min(factor, 4)
        larger = image.convert('RGB').resize((width * factor, height * factor), Image.LANCZOS)
    output = io.BytesIO()
    larger.filter(ImageFilter.UnsharpMask(radius=2, percent=60, threshold=2)).save(output, 'JPEG', quality=90, optimize=True)
    return output.getvalue()


def scan(db, version):
    """Collect one topo per distinct photo; a reused photo gathers all its lines."""
    document = pypdfium2.PdfDocument(blobs.path(version['original_blob']))
    photos, unmatched = {}, 0
    try:
        for index in range(len(document)):
            page = document[index]
            try:
                found = page_lines(page)
                if not found:
                    continue
                traced = _traced(db, version['id'], index + 1)
                for photo in found:
                    matched = match(photo['lines'], traced)
                    unmatched += len(photo['lines']) - len(matched)
                    if not matched:
                        continue
                    sha = hashlib.sha256(photo['data']).hexdigest()
                    entry = photos.setdefault(sha, {'data': photo['data'], 'page': index + 1, 'lines': {}})
                    for line_index, problem in matched.items():
                        entry['lines'].setdefault(problem['subject'], {'sourceSubjectId': problem['subject'], 'label': problem['label'][:100] or '?',
                                                                       'points': photo['lines'][line_index]['photo'][:1024]})
            finally:
                page.close()
    finally:
        document.close()
    title = db.execute('SELECT display_name FROM sources WHERE id=%s', (version['source_id'],)).fetchone()['display_name']
    for entry in photos.values():
        data = display_photo(entry['data'])
        sha = hashlib.sha256(data).hexdigest()
        with Image.open(io.BytesIO(data)) as image:
            width, height = image.size
        payload = {'schemaVersion': 1, 'contract': 'rockingest.source-topo.v1', 'sourceId': str(version['source_id']),
                   'sourceDocumentId': str(version['id']), 'imageSha256': sha, 'mimeType': 'image/jpeg', 'width': width, 'height': height,
                   'page': entry['page'], 'citation': f"{title}, p. {entry['page']}"[:2000], 'lines': list(entry['lines'].values())}
        db.execute('''INSERT INTO source_topos(id,version_id,image_sha256,image_blob,payload) VALUES(%s,%s,%s,%s,%s)
            ON CONFLICT (version_id,image_sha256,revision) DO NOTHING''',
            (stable_id(version['id'], 'source-topo', sha), version['id'], sha, blobs.put(data), Jsonb(payload)))
    detail = {'topos': len(photos), 'lines': sum(len(entry['lines']) for entry in photos.values()), 'unmatchedLines': unmatched}
    db.execute('INSERT INTO source_topo_scans(version_id,detail) VALUES(%s,%s) ON CONFLICT DO NOTHING', (version['id'], Jsonb(detail)))
    audit(db, None, 'source.topos_scanned', version['source_id'], detail)
    return detail


def maintain(db):
    """Scan one finished PDF per pass. A failure is recorded and never holds up the source."""
    version = db.execute('''SELECT v.* FROM versions v JOIN sources s ON s.id=v.source_id JOIN interpretation_runs r ON r.version_id=v.id
        WHERE v.current AND s.retired_at IS NULL AND s.kind='file' AND r.state='complete'
        AND NOT EXISTS(SELECT 1 FROM source_topo_scans x WHERE x.version_id=v.id) ORDER BY v.id LIMIT 1''').fetchone()
    if not version:
        return None
    try:
        with db.transaction():
            return scan(db, version)
    except Exception as error:
        db.execute('INSERT INTO source_topo_scans(version_id,detail) VALUES(%s,%s) ON CONFLICT DO NOTHING',
                   (version['id'], Jsonb({'failed': type(error).__name__})))
        return None


def deliver_pending(send=None):
    """Send waiting topos, each in its own short step, with no transaction held over the network."""
    origin, token_file = os.environ.get('ROCKDB_APPROVED_DELIVERY_ORIGIN'), os.environ.get('ROCKDB_APPROVED_DELIVERY_TOKEN_FILE')
    if send is None and not (origin and token_file):
        return 0
    with connect() as db:
        rows = db.execute('''SELECT id,image_blob,payload FROM source_topos WHERE state='pending' AND (retry_at IS NULL OR retry_at<=now())
            ORDER BY created_at LIMIT %s''', (BATCH,)).fetchall()
    sent = 0
    for row in rows:
        body = {**row['payload'], 'imageBase64': base64.b64encode(blobs.path(row['image_blob']).read_bytes()).decode()}
        try:
            if send:
                send(body)
            else:
                with open(token_file) as handle:
                    token = handle.read().strip()
                response = httpx.post(origin + '/v2/catalog/source-topos', headers={'authorization': 'Bearer ' + token}, json=body,
                                      timeout=60, follow_redirects=False)
                if response.status_code in (400, 409, 413):
                    with connect() as db:
                        db.execute("UPDATE source_topos SET state='failed',error_code=%s,attempts=attempts+1 WHERE id=%s",
                                   (f'rockdb_{response.status_code}', row['id']))
                    continue
                response.raise_for_status()
        except Exception as error:
            with connect() as db:
                db.execute("""UPDATE source_topos SET attempts=attempts+1,error_code=%s,
                    retry_at=now()+least(interval '6 hours',interval '5 minutes'*power(2,attempts)) WHERE id=%s""", (type(error).__name__[:100], row['id']))
            continue
        with connect() as db:
            db.execute("UPDATE source_topos SET state='delivered',delivered_at=now(),error_code=NULL WHERE id=%s", (row['id'],))
        sent += 1
    return sent
