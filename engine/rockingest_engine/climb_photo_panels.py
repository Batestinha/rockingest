"""Conservative placement of an approved page trace on one PDF photograph."""
from contextlib import closing
from math import isfinite

from PIL import Image

from . import blobs

POLICY = 'rocksuite-pdf-photo-panel-v1'
MARGIN = 0.005
MAX_GROWTH = 0.25


def _overlaps(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _contains(box, point):
    return box[0] <= point['x'] <= box[2] and box[1] <= point['y'] <= box[3]


def crop(points, boxes, size):
    """Return an applied pixel rectangle only when one panel safely holds the whole line."""
    if len(points) < 2 or not boxes:
        return None
    if any(not (isfinite(p['x']) and isfinite(p['y']) and 0 <= p['x'] <= 1 and 0 <= p['y'] <= 1) for p in points):
        return None
    if any(not (0 <= l < r <= 1 and 0 <= t < b <= 1) for l, t, r, b in boxes):
        return None
    counts = [sum(_contains(box, p) for p in points) for box in boxes]
    count = max(counts)
    if count * 2 < len(points) or counts.count(count) != 1:
        return None
    index = counts.index(count)
    left, top, right, bottom = original = boxes[index]
    dims = (*size, *size)
    pixels = lambda bounds: tuple(round(v * d) for v, d in zip(bounds, dims))
    base = pixels(original)
    scaled = lambda bounds: tuple(v / d for v, d in zip(bounds, dims))
    neighbors = [b for i, b in enumerate(boxes) if i != index]
    if any(_overlaps(original, b) for b in neighbors):
        return None

    if all(_contains(scaled(base), p) for p in points):
        proposed = original
    else:
        xs, ys = [p['x'] for p in points], [p['y'] for p in points]
        proposed = [max(0, min(left, min(xs) - MARGIN)), max(0, min(top, min(ys) - MARGIN)),
                    min(1, max(right, max(xs) + MARGIN)), min(1, max(bottom, max(ys) + MARGIN))]
        for other in neighbors:
            if not _overlaps(proposed, other):
                continue
            if other[2] <= left:
                proposed[0] = max(proposed[0], other[2])
            if other[0] >= right:
                proposed[2] = min(proposed[2], other[0])
            if other[3] <= top:
                proposed[1] = max(proposed[1], other[3])
            if other[1] >= bottom:
                proposed[3] = min(proposed[3], other[1])

    bounds = pixels(proposed)
    actual = scaled(bounds)
    if bounds == (0, 0, *size) or bounds[2] <= bounds[0] or bounds[3] <= bounds[1]:
        return None
    if any(box[i + 2] - box[i] > (original[i + 2] - original[i]) * (1 + MAX_GROWTH)
           for box in (proposed, actual) for i in (0, 1)):
        return None
    if any(_overlaps(bounds, pixels(other)) for other in neighbors):
        return None
    return bounds if all(_contains(actual, p) for p in points) else None


def detect(pdf, number, image_blob):
    import pypdfium2
    from .topo_repair import _photos

    size = None
    try:
        with Image.open(blobs.path(image_blob)) as raster:
            size = raster.size
        with pypdfium2.PdfDocument(blobs.path(pdf)) as document, closing(document[number - 1]) as page:
            width, height = page.get_size()
            # The trace and the rendered page must be in the same orientation.
            if page.get_rotation() or height <= 0 or abs(size[0] - width * size[1] / height) > 2:
                return size, ()
            return size, tuple(photo['box'] for photo in _photos(page, bounded=True))
    except (OSError, ValueError, IndexError, Image.DecompressionBombError, pypdfium2.PdfiumError):
        # Let a later preparation retry if the original could not be read.
        return size, None
