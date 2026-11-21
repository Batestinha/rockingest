"""QR codes a source prints, decoded from its own page images.

A guide prints a QR code beside a parking, a crag or an approach. Its payload is usually a map
link, often a short one. This is the bounded OpenCV decoder the retired ingestion worker used
(map_extraction.decode_qr_codes, "opencv-qr-bounded-v2"), brought back into the engine. It reads
a PDF's rendered pages and a website's captured images, never a page render built from them.

Decoding is deterministic for one image and one OpenCV version. A payload is data: this module
never requests what it decodes. The map-links reading resolves short map links, once, under its
own bounded policy. Images are read in fixed chunks so no unit holds a worker for long.
"""
import hashlib

from .fact_revisions import wire_digest

DETECTOR = 'opencv-qr-bounded-v2'
STAGE = 'map_qr'
UNIT_KIND = 'map_calibration'
UNIT_VERSION = 'map-qr-v1'
CHUNK = 40  # images per unit: about a minute of decoding
MOST_IMAGES = 6000  # images one source version may have scanned
MOST_IMAGE_BYTES = 64 * 1024 * 1024
MAX_IMAGE_PIXELS = 40_000_000  # as the retired decoder (climbing_ingest_worker.evidence)
DECODE_DIMENSION = 2048  # larger images are decoded downscaled to this longest side
SCALE_PIXELS = 4_000_000  # a 2x nearest-neighbour variant finds small codes in images up to this size
SAME_CODE_OVERLAP = .7  # two variants' detections of one code overlap at least this much


def _box(polygon, width, height):
    x1, y1 = polygon.min(axis=0)
    x2, y2 = polygon.max(axis=0)
    return {'x': max(0.0, float(x1) / width), 'y': max(0.0, float(y1) / height),
            'width': float(x2 - x1) / width, 'height': float(y2 - y1) / height}


def _overlap(a, b):
    width = max(0.0, min(a['x'] + a['width'], b['x'] + b['width']) - max(a['x'], b['x']))
    height = max(0.0, min(a['y'] + a['height'], b['y'] + b['height']) - max(a['y'], b['y']))
    union = a['width'] * a['height'] + b['width'] * b['height'] - width * height
    return width * height / union if union > 0 else 0.0


def decode(image):
    """Every QR code in one image: where it is, as fractions of the image, and what it says.

    The image is tried as it is, with its contrast equalised, turned a quarter each way and, when
    small enough, doubled, so that faint, turned and small codes are found. Detections of one code
    by several variants are one code, keeping a decoded payload over an undecoded one."""
    import cv2
    import numpy as np
    from climbing_ingest_worker.source_coordinates import MAX_QR_CODES, MAX_QR_PAYLOAD_BYTES
    if image.width * image.height > MAX_IMAGE_PIXELS:
        raise ValueError('qr_image_pixel_bound')
    scale = min(1.0, DECODE_DIMENSION / max(image.size))
    base = image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale)))) if scale < 1 else image
    gray = cv2.cvtColor(np.asarray(base.convert('RGB')), cv2.COLOR_RGB2GRAY)
    variants = [('original', gray, 0, 1), ('contrast', cv2.createCLAHE(2, (8, 8)).apply(gray), 0, 1),
                ('rotate90', cv2.rotate(gray, cv2.ROTATE_90_CLOCKWISE), 90, 1),
                ('rotate270', cv2.rotate(gray, cv2.ROTATE_90_COUNTERCLOCKWISE), 270, 1)]
    if base.width * base.height <= SCALE_PIXELS:
        variants.append(('scale2', cv2.resize(gray, None, fx=2, fy=2, interpolation=cv2.INTER_NEAREST), 0, 2))
    found = []
    for recipe, pixels, rotation, factor in variants:
        detector = cv2.QRCodeDetector()
        issue = None
        try:
            _, texts, points, _ = detector.detectAndDecodeMulti(pixels)
        except UnicodeDecodeError:
            _, points = detector.detectMulti(pixels)
            texts, issue = [], 'unsupported_non_utf8_payload'
        if points is None:
            continue
        if len(points) > MAX_QR_CODES:
            raise ValueError('qr_code_count_bound')
        for index, polygon in enumerate(points):
            payload = texts[index] if index < len(texts) else ''
            if len(payload.encode('utf-8')) > MAX_QR_PAYLOAD_BYTES:
                raise ValueError('qr_payload_bound')
            polygon = polygon.astype(float) / factor
            if rotation == 90:
                polygon = np.column_stack((polygon[:, 1], base.height - 1 - polygon[:, 0]))
            elif rotation == 270:
                polygon = np.column_stack((base.width - 1 - polygon[:, 1], polygon[:, 0]))
            polygon[:, 0] = np.clip(polygon[:, 0] * image.width / base.width, 0, image.width)
            polygon[:, 1] = np.clip(polygon[:, 1] * image.height / base.height, 0, image.height)
            box = _box(polygon, image.width, image.height)
            if box['width'] <= 0 or box['height'] <= 0:
                continue
            code = {'region': box, 'polygon': [[float(x) / image.width, float(y) / image.height] for x, y in polygon],
                    'recipe': recipe, 'decoded': bool(payload), 'payload': payload or None,
                    'payloadSha256': hashlib.sha256(payload.encode('utf-8')).hexdigest() if payload else None,
                    'issues': [] if payload else [issue or 'undecodable_qr']}
            same = next((number for number, prior in enumerate(found) if _overlap(prior['region'], box) >= SAME_CODE_OVERLAP), None)
            if same is None:
                found.append(code)
            elif payload and not found[same]['decoded']:
                found[same] = code
            if len(found) > MAX_QR_CODES:
                raise ValueError('qr_code_count_bound')
    return sorted(found, key=lambda c: (round(c['region']['y'], 4), round(c['region']['x'], 4)))


def images(db, version_id):
    """The images a source prints on: a PDF's rendered pages and a website's captured images.

    A website's constructed page renders only repeat those images beside the text, so they are not
    read again. One image shown on several pages is read once. Returns (entries, more than bound)."""
    rows = db.execute('''SELECT p.id,p.number,p.image_blob,p.container_page_id FROM pages p
        WHERE p.version_id=%s AND p.image_blob IS NOT NULL AND p.web_evidence IS NULL
        ORDER BY p.number,p.id LIMIT %s''', (version_id, MOST_IMAGES + 1)).fetchall()
    entries = {}
    for row in rows[:MOST_IMAGES]:
        entries.setdefault(row['image_blob'], {'image': row['image_blob'], 'pages': []})['pages'].append(
            {'pageId': str(row['id']), 'number': row['number'],
             'containerPageId': str(row['container_page_id']) if row['container_page_id'] else None})
    return list(entries.values()), len(rows) > MOST_IMAGES


def plan(db, version_id):
    """The fixed chunks of a version's images, each one unit: [(input_key, input)], and whether images were left out."""
    entries, bounded = images(db, version_id)
    chunks = [entries[start:start + CHUNK] for start in range(0, len(entries), CHUNK)]
    return [(f'{UNIT_VERSION}:{number}:{wire_digest(chunk)[:16]}', {'stage': STAGE, 'chunk': number, 'images': chunk})
            for number, chunk in enumerate(chunks)], bounded


def due(db, version_id):
    """The chunk units a closed capture still needs; a version's images are read once."""
    planned, _ = plan(db, version_id)
    present = {row['input_key'] for row in db.execute('SELECT input_key FROM units WHERE version_id=%s AND input_key LIKE %s',
                                                     (version_id, UNIT_VERSION + ':%')).fetchall()}
    return [{'key': key, 'input': value} for key, value in planned if key not in present]


def pending(db, version_id):
    return bool(db.execute('SELECT 1 FROM units WHERE version_id=%s AND input_key LIKE %s AND receipt IS NULL LIMIT 1',
                           (version_id, UNIT_VERSION + ':%')).fetchone())


def results(db, version_id):
    """Every chunk's receipt for a version, in chunk order."""
    return [row['receipt'] for row in db.execute('''SELECT receipt FROM units WHERE version_id=%s AND input_key LIKE %s
        AND receipt IS NOT NULL ORDER BY (input->>'chunk')::int,input_key''', (version_id, UNIT_VERSION + ':%')).fetchall()]


def perform(unit, settings):
    """Decode one chunk's images. An image that cannot be read is recorded with its reason, the others still are."""
    from PIL import Image
    from . import blobs
    try:
        import cv2
    except ImportError as error:
        return {'receipt': {'policy': DETECTOR, 'complete': False, 'error': f'opencv_unavailable: {error}'[:300]}}
    read = []
    for entry in unit['input']['images']:
        result = {'image': entry['image'], 'pages': entry['pages'], 'codes': []}
        try:
            path = blobs.path(entry['image'])
            if path.stat().st_size > MOST_IMAGE_BYTES:
                raise ValueError('qr_image_byte_bound')
            with Image.open(path) as image:
                if image.width * image.height > MAX_IMAGE_PIXELS:
                    raise ValueError('qr_image_pixel_bound')
                image.load()
                result.update(width=image.width, height=image.height, codes=decode(image))
        except Exception as error:
            # An unreadable or undecodable image is that image's empty result, never the chunk's failure:
            # a corrupt image must not retry its whole chunk forever. One image is held at a time.
            result['issue'] = f'{type(error).__name__}: {error}'[:300]
        read.append(result)
    return {'receipt': {'policy': DETECTOR, 'complete': True, 'opencv': cv2.__version__, 'chunk': unit['input']['chunk'],
                        'images': read}}


def commit(db, unit, result):
    from psycopg.types.json import Jsonb
    from .place_positions import dispatch_calibration
    db.execute('UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL,retry_at=NULL WHERE id=%s',
               (Jsonb(result['receipt']), unit['id']))
    # Chunks run one at a time on the capture worker: the next waiting one, of any source, goes now.
    following = db.execute('''SELECT u.id FROM units u JOIN versions v ON v.id=u.version_id JOIN sources s ON s.id=v.source_id
        WHERE u.kind=%s AND u.input->>'stage'=%s AND u.receipt IS NULL AND u.workflow_id IS NULL
        AND (u.retry_at IS NULL OR u.retry_at<=now()) AND v.current AND s.retired_at IS NULL ORDER BY u.ordinal LIMIT 1''', (UNIT_KIND, STAGE)).fetchone()
    if following:
        dispatch_calibration(db, following['id'])
    return {'complete': result['receipt']['complete'],
            'codes': sum(len(image['codes']) for image in result['receipt'].get('images') or [])}
