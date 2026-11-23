"""Photos with their problem lines printed into them: remove the ink and draw the lines on layers.

Each traced line says where to look; the ink's own colour, read from the photo along that line,
says what to remove, so no guide's colours are assumed. Black or white ink shows no colour, so it is
told from the rock by standing out as a thin stroke. Where neither works, the original remains
evidence and display preparation stays unresolved. Editable lines follow the printed ink.

Usage: python -m rockingest_engine.topo_repair plan <version> <out> [page ...]
       python -m rockingest_engine.topo_repair queue <version> <out>
       python -m rockingest_engine.topo_repair work   (run by a timer, stops when there is nothing to do)
"""
import collections
import hashlib
import io
import json
import os
import sys

from psycopg.types.json import Jsonb

from . import blobs
from .operation_modes import unattended_sql
from .db import audit, connect, stable_id
from .source_topos import display_photo

MINIMUM_PHOTO_WIDTH = 300
ON_ONE_PHOTO = 0.8  # Share of a traced line that must fall on the photo it belongs to.
CORRIDOR_SHARE, CORRIDOR_SMALLEST = 0.035, 14  # How far printed ink can be from an AI trace.
INK_SATURATION, INK_VALUE = 90, 100
INK_TOP_PERCENT, INK_SMALLEST_SAMPLE = 15, 12
HUE_REACH, INK_CLOSENESS = 8, 0.72
WIDE_REACH, WIDE_CLOSENESS = 3, 0.88
WINDOW, WINDOW_OVERLAP = 512, 96  # What the model takes, and how far its windows overlap.
PAINT_RECIPE = 'masked-overlap-blend-v1'
STROKE_CONTRAST, STROKE_SHARE = 45, 0.6  # How much a colourless stroke stands out, and how much of its line must show it.
PLAIN_DARKEST, PLAIN_DARK_LIMIT, PLAIN_LIGHTEST, PLAIN_LIGHT_LIMIT, PLAIN_STEP = 20, 70, 245, 200, 5  # Brightness bars tried for black and white ink.
PATH_NARROWING = 4  # How much narrower than the corridor a line's own colour is measured, when the corridor's is not on the line.
OFF_INK_COST, FOLLOWS_INK_SHARE = 6, 0.25  # A path follows ink unless it must cross a gap, and only counts if it found some.
LINE_TRACING_RECIPE = 'printed-ink-pixel-v2'
LEFTOVER_PASSES = 3  # Numerals and specks a first pass leaves behind.
# A leftover is a speck of the ink's own colour right beside ink the first pass removed. The old
# looser test (60% of the ink's colour, anywhere near the line) took rock and the model's own fill for
# ink: on 2026-11-09 it repainted up to 5x the original ink area, smearing rock, never converged, and
# every photo paid for four full passes, three quarters of repair CPU. Specks are painted in windows
# centred on them rather than across the whole photo.
LEFTOVER_REACH, LEFTOVER_SPECK, LEFTOVER_MINIMUM, LEFTOVER_HOLE = 9, 6, 12, 15  # HOLE: paint a speck's soft edges too
WORK_LOAD_LIMIT, WORK_SECONDS = float(os.environ.get('TOPO_REPAIR_MAX_LOAD', '3.5')), 1500
# Background work runs, at a lower priority than people using the apps (user rule 2026-11-09):
# the host gives this container a low CPU weight, so it need not also wait for new sources.
YIELD_TO_NEW_SOURCES = os.environ.get('TOPO_REPAIR_YIELD_TO_NEW_SOURCES', '1') != '0'


def _new_source_waiting(db):
    from .source_lifecycle import initial_processing_waiting
    return YIELD_TO_NEW_SOURCES and initial_processing_waiting(db)
WORK_VERSION = 'topo-repair-v1'
MINIMUM_PAPER_SHARE = 0.15  # A page stored as one scan shows at least this much plain paper.
GUTTER_SHARE, PAPER_COLUMN_SHARE, MINIMUM_PANEL_SHARE = 0.6, 0.6, 0.12


def photo_points(points, box):
    """A page-fraction line in fractions of the photo at `box` (left, top, right, bottom)."""
    x0, y0, x1, y1 = box
    return [{'x': round(min(1, max(0, (p['x'] - x0) / (x1 - x0))), 5), 'y': round(min(1, max(0, (p['y'] - y0) / (y1 - y0))), 5)} for p in points]


def inside_share(points, box):
    return sum(box[0] <= p['x'] <= box[2] and box[1] <= p['y'] <= box[3] for p in points) / len(points) if points else 0


def best_photo(points, photos):
    """The photo holding the line, or None when it doesn't sit on one photo."""
    if not photos:
        return None
    best = max(photos, key=lambda photo: inside_share(points, photo['box']))
    return best if inside_share(points, best['box']) >= ON_ONE_PHOTO else None


def _trace(shape, points, thickness):
    import cv2
    import numpy as np
    h, w = shape[:2]
    pixels = np.array([[p['x'] * (w - 1), p['y'] * (h - 1)] for p in points], 'int32')
    band = np.zeros((h, w), 'uint8')
    cv2.polylines(band, [pixels], False, 1, thickness=max(1, thickness))
    return band, pixels


def ink_colour(hsv, points, reach):
    """The ink along a traced line as (hue, saturation, value), or None when it shows no colour.

    Printed ink is the most saturated thing along its own line, so it is measured from those pixels.
    """
    import numpy as np
    band, _ = _trace(hsv.shape, points, reach)
    sample = hsv[band > 0]
    if not len(sample):
        return None
    top = sample[sample[:, 1] >= np.percentile(sample[:, 1], 100 - INK_TOP_PERCENT)]
    top = top[(top[:, 1] > INK_SATURATION) & (top[:, 2] > INK_VALUE)]
    if len(top) < INK_SMALLEST_SAMPLE:
        return None
    # Hue wraps at 180, so reds are measured either side of zero.
    angles = top[:, 0].astype('float32') * 2 * np.pi / 180
    hue = int(round(np.arctan2(np.sin(angles).mean(), np.cos(angles).mean()) * 180 / (2 * np.pi))) % 180
    return hue, float(np.median(top[:, 1])), float(np.median(top[:, 2]))


def _colour_strokes(hsv, line, reach, colour, closeness=1.0):
    """Pixels of the line's colour close to it, and near-exact ones further out."""
    import cv2
    import numpy as np
    hue, saturation, value = colour
    distance = np.abs(hsv[..., 0].astype('int16') - hue)
    near_hue = np.minimum(distance, 180 - distance)
    same = (near_hue <= HUE_REACH) & (hsv[..., 1] >= saturation * INK_CLOSENESS * closeness) & (hsv[..., 2] >= value * INK_CLOSENESS * closeness)
    band, pixels = _trace(hsv.shape, line['points'], reach)
    for end in (pixels[0], pixels[-1]):
        cv2.circle(band, tuple(int(v) for v in end), reach * 2, 1, -1)
    # A trace can wander off the printed line, and numerals sit beside it. Further out, only a near-exact match counts.
    wide, _ = _trace(hsv.shape, line['points'], reach * WIDE_REACH)
    exact = (near_hue <= HUE_REACH * 0.75) & (hsv[..., 1] >= saturation * WIDE_CLOSENESS * closeness) & (hsv[..., 2] >= value * WIDE_CLOSENESS * closeness)
    return (same & (band > 0)) | (exact & (wide > 0))


def plain_strokes(rgb, line, reach):
    """A black or white line, told from rock by standing out as a thin stroke along its own trace. None when it doesn't.

    Printed black or white ink is the darkest or lightest thing in its corridor: the least extreme brightness that
    still follows the trace is the ink's, and only pixels at least that extreme go. Rock as dark as the ink, away
    from the line, is not reached by that bar. Where no brightness follows the trace, a thin stroke standing out
    from its surroundings is the ink."""
    import cv2
    import numpy as np
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    band, pixels = _trace(gray.shape, line['points'], reach)
    path, _ = _trace(gray.shape, line['points'], 1)
    if not (path > 0).any():
        return None
    grow = np.ones((reach // 2 | 1, reach // 2 | 1), 'uint8')

    def share(strokes):
        return cv2.dilate(strokes.astype('uint8'), grow)[path > 0].mean()

    for bars in (range(PLAIN_DARKEST, PLAIN_DARK_LIMIT + 1, PLAIN_STEP), range(PLAIN_LIGHTEST, PLAIN_LIGHT_LIMIT - 1, -PLAIN_STEP)):
        dark = bars.step > 0
        for bar in bars:
            strokes = ((gray <= bar) if dark else (gray >= bar)) & (band > 0)
            if share(strokes) >= STROKE_SHARE:
                return strokes
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (max(9, reach // 2 | 1), max(9, reach // 2 | 1)))
    best = None
    for strength in (cv2.morphologyEx(gray, cv2.MORPH_BLACKHAT, kernel), cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, kernel)):
        strokes = (strength >= STROKE_CONTRAST) & (band > 0)
        found = share(strokes)
        if found >= STROKE_SHARE and (best is None or found > best[0]):
            best = (found, strokes)
    return best[1] if best else None


def _path_share(strokes, shape, line, reach):
    """How much of the traced line itself the strokes run along."""
    import cv2
    import numpy as np
    found = cv2.dilate(strokes.astype('uint8'), np.ones((reach // 2 | 1, reach // 2 | 1), 'uint8'))
    path, _ = _trace(shape, line['points'], 1)
    return found[path > 0].mean() if (path > 0).any() else 0


def line_strokes(rgb, hsv, line, reach):
    """What this line's printed ink is, whichever way it can be told, with the colour when it has one.

    The most saturated pixels along a black or white line are moss, lichen or sky beside it, so a colour counts as the
    ink only when it runs along the line itself. Otherwise a thin black or white stroke is the ink; the colour is the
    last resort."""
    colour = ink_colour(hsv, line['points'], reach)
    if colour is None:
        return plain_strokes(rgb, line, reach), None
    strokes = _colour_strokes(hsv, line, reach, colour)
    if _path_share(strokes, hsv.shape, line, reach) >= STROKE_SHARE:
        return strokes, colour
    # The band's most saturated colour can be foliage or moss beside the line; measured on the trace itself it is the ink.
    narrow = ink_colour(hsv, line['points'], max(3, reach // PATH_NARROWING))
    if narrow is not None and narrow != colour:
        own = _colour_strokes(hsv, line, reach, narrow)
        if _path_share(own, hsv.shape, line, reach) >= STROKE_SHARE:
            return own, narrow
    plain = plain_strokes(rgb, line, reach)
    if plain is not None:
        return plain, None
    return strokes, colour


def ink_mask(rgb, lines):
    """Printed line ink: pixels of each line's own colour, close to that line.

    Colour alone would take rock and lichen, so only what lies near a traced line goes, plus the
    line's numeral just beyond its ends. Returns None when a line's ink can't be told.
    """
    import cv2
    import numpy as np
    h, w = rgb.shape[:2]
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    reach = max(CORRIDOR_SMALLEST, round(max(h, w) * CORRIDOR_SHARE))
    mask = np.zeros((h, w), 'uint8')
    for line in lines:
        strokes, colour = line_strokes(rgb, hsv, line, reach)
        if strokes is None:
            return None
        if colour is not None:
            strokes = marker_interiors(strokes, line, reach)
        mask |= strokes.astype('uint8')
    # A colour threshold omits dark outlines and low-saturation antialiasing.
    # Leaving those pixels outside the mask lets inpainting copy the marker
    # back into its centre. Scale this narrow edge margin to the source photo,
    # bounded to eight pixels on either side rather than widening corridors.
    edge = max(9, min(17, round(max(h, w) * .006) | 1))
    return cv2.dilate(mask, np.ones((edge, edge), 'uint8'))


def marker_interiors(strokes, line, reach):
    """Include the white centres/black numbers enclosed by coloured end rings.

    Restrict filling to small, compact holes at the traced endpoints. A route
    loop around a rock feature is not a printed marker.
    """
    import cv2
    import numpy as np
    mask = strokes.astype('uint8').copy()
    _, ends = _trace(mask.shape, line['points'], 1)
    contours, hierarchy = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    if hierarchy is None: return strokes
    for contour, entry in zip(contours, hierarchy[0]):
        if entry[3] < 0: continue
        x, y, w, h = cv2.boundingRect(contour)
        area = cv2.contourArea(contour)
        # The enclosed white part can be a round centre or a narrow numeral.
        if not (3 <= w <= reach and 3 <= h <= reach and area >= 3): continue
        centre = np.array([x + w / 2, y + h / 2])
        if min(np.linalg.norm(centre - end) for end in (ends[0], ends[-1])) <= reach:
            cv2.drawContours(mask, [contour], -1, 1, -1)
    return mask > 0


def leftover_specks(original, painted, mask, lines):
    """Specks of the lines' own ink still showing right beside what the first pass removed (raw pixels)."""
    import cv2
    import numpy as np
    h, w = original.shape[:2]
    before, after = cv2.cvtColor(original, cv2.COLOR_RGB2HSV), cv2.cvtColor(painted, cv2.COLOR_RGB2HSV)
    reach = max(CORRIDOR_SMALLEST, round(max(h, w) * CORRIDOR_SHARE))
    near = cv2.dilate((mask > 0).astype('uint8'), np.ones((2 * LEFTOVER_REACH + 1,) * 2, 'uint8'))
    found = np.zeros((h, w), 'uint8')
    for line in lines:
        # The same reading of the line's ink as the first pass: a black line has no colour to look for.
        _, colour = line_strokes(original, before, line, reach)
        if colour is not None:
            found |= _colour_strokes(after, line, reach, colour).astype('uint8')
    found &= near
    count, labels, stats, _ = cv2.connectedComponentsWithStats(found, 8)
    keep = np.zeros(count, bool)
    keep[1:] = stats[1:, cv2.CC_STAT_AREA] >= LEFTOVER_SPECK
    return keep[labels].astype('uint8')


def speck_windows(specks, size=WINDOW):
    """Top-left corners of model windows centred on the specks, one window for each cluster that fits in it."""
    import cv2
    h, w = specks.shape[:2]
    count, _, stats, centres = cv2.connectedComponentsWithStats(specks, 8)
    corners, covered = [], set()
    for index in range(1, count):
        if index in covered:
            continue
        cx, cy = centres[index]
        x = int(min(max(0, round(cx - size / 2)), max(0, w - size)))
        y = int(min(max(0, round(cy - size / 2)), max(0, h - size)))
        corners.append((x, y))
        margin = WINDOW_OVERLAP // 2
        for other in range(index, count):
            left, top, width, height = (int(v) for v in stats[other, :4])
            if left >= x + margin and top >= y + margin and left + width <= x + size - margin and top + height <= y + size - margin:
                covered.add(other)
        covered.add(index)
    return corners


def clear_leftovers(session, original, fixed, mask, lines, checkpoint=None):
    """Paint out specks of ink the first pass left beside what it removed, while they keep shrinking."""
    import cv2
    import numpy as np
    previous = None
    for _ in range(LEFTOVER_PASSES):
        specks = leftover_specks(original, fixed, mask, lines)
        count = int(np.count_nonzero(specks))
        if count < LEFTOVER_MINIMUM or (previous is not None and count >= previous):
            break
        previous = count
        hole = cv2.dilate(specks, np.ones((LEFTOVER_HOLE, LEFTOVER_HOLE), 'uint8'))
        fixed = paint_out(session, fixed, hole, checkpoint, corners=speck_windows(specks))
    return fixed


def follow_ink(rgb, line, reach):
    """The line along its printed ink: the cheapest path between its ends, within reach of the trace, that keeps to the ink.

    The trace is only a reading of where the line goes. Where no ink can be found, it stands as read.
    """
    import heapq
    import cv2
    import numpy as np
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    strokes, _ = line_strokes(rgb, hsv, line, reach)
    if strokes is None or not strokes.any():
        return line['points']
    h, w = strokes.shape
    band, pixels = _trace(strokes.shape, line['points'], reach)
    ink = strokes & (band > 0)
    if not ink.any():
        return line['points']
    cost = np.where(ink, 1, OFF_INK_COST)
    distances, labels = cv2.distanceTransformWithLabels((~ink).astype('uint8'), cv2.DIST_L2, 5, labelType=cv2.DIST_LABEL_PIXEL)
    ys, xs = np.nonzero(ink)
    nearest = {int(label): (int(y), int(x)) for label, y, x in zip(labels[ys, xs], ys, xs)}
    def snapped(pixel):
        x, y = int(pixel[0]), int(pixel[1])
        return nearest.get(int(labels[y, x]), (y, x)) if distances[y, x] <= reach else (y, x)
    start, goal = snapped(pixels[0]), snapped(pixels[-1])
    band[start] = band[goal] = 1
    best, came, queue_ = {start: 0}, {}, [(0, start)]
    while queue_:
        spent, here = heapq.heappop(queue_)
        if here == goal:
            break
        if spent > best.get(here, 1e18):
            continue
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                y, x = here[0] + dy, here[1] + dx
                if (dy or dx) and 0 <= y < h and 0 <= x < w and band[y, x]:
                    next_cost = spent + cost[y, x] * (1.414 if dy and dx else 1)
                    if next_cost < best.get((y, x), 1e18):
                        best[(y, x)] = next_cost
                        came[(y, x)] = here
                        heapq.heappush(queue_, (next_cost, (y, x)))
    if goal not in best:
        return line['points']
    path = [goal]
    while path[-1] != start:
        path.append(came[path[-1]])
    path.reverse()
    if sum(bool(ink[y, x]) for y, x in path) / len(path) < FOLLOWS_INK_SHARE:
        return line['points']
    # Search reach expresses uncertainty in the initial reading, not permission
    # to cut corners in the recovered printed line. At guidebook resolution the
    # previous reach-scaled tolerance erased bends tens of pixels wide.
    curve = cv2.approxPolyDP(np.array([[x, y] for y, x in path], 'int32').reshape(-1, 1, 2), 1.0, False)
    if len(curve)>4096:raise ValueError('topo_line_point_bound')
    return [{'x': round(float(x) / max(1, w - 1), 5), 'y': round(float(y) / max(1, h - 1), 5)} for [[x, y]] in curve] if len(curve) >= 2 else line['points']


_SESSIONS = {}


def session_options(ort):
    options = ort.SessionOptions()
    options.intra_op_num_threads = int(os.environ.get('TOPO_REPAIR_THREADS', '2'))
    # Idle worker threads would otherwise busy-wait between operators. Measured on the
    # LaMa model (2026-11-09): 11.9 s of CPU per window with spinning, 8.4 s without,
    # with identical output. Repair is background work; spun cycles are pure waste.
    options.add_session_config_entry('session.intra_op.allow_spinning', '0')
    options.add_session_config_entry('session.inter_op.allow_spinning', '0')
    return options


def _session(model):
    """One model session per process: building it costs seconds and ~200 MB for every page otherwise."""
    if model not in _SESSIONS:
        import onnxruntime as ort
        _SESSIONS[model] = ort.InferenceSession(model, providers=['CPUExecutionProvider'], sess_options=session_options(ort))
    return _SESSIONS[model]


def windows(mask, size=WINDOW, overlap=WINDOW_OVERLAP):
    """Top-left corners of the windows covering the masked pixels, at the photo's own resolution."""
    import numpy as np
    h, w = mask.shape[:2]
    step = size - overlap
    corners = []
    for y in sorted({min(y, max(0, h - size)) for y in range(0, max(1, h), step)}):
        for x in sorted({min(x, max(0, w - size)) for x in range(0, max(1, w), step)}):
            if np.any(mask[y:y + size, x:x + size]):
                corners.append((x, y))
    return corners


def paint_out(session, rgb, mask, checkpoint=None, corners=None):
    """Blend masked predictions from unchanged source windows.

    Feeding an earlier tile's fill into the next prediction compounded damage;
    replacing overlaps with the last tile also cut hard seams across the rock.
    Interior tile edges now fade into neighbouring predictions. Only the mask
    and its two-pixel antialiased fringe can change.
    """
    import cv2
    import numpy as np
    names = [item.name for item in session.get_inputs()]
    h, w = rgb.shape[:2]
    total = np.zeros((h, w, 3), 'float32')
    weights = np.zeros((h, w), 'float32')
    soft = cv2.GaussianBlur((mask > 0).astype('float32'), (5, 5), 0)
    soft = np.maximum(soft, mask > 0)
    for x, y in sorted(set(windows(mask) if corners is None else corners)):
        if checkpoint:
            checkpoint()
        crop, hole = rgb[y:y + WINDOW, x:x + WINDOW], mask[y:y + WINDOW, x:x + WINDOW]
        ch, cw = crop.shape[:2]
        image = cv2.resize(crop, (WINDOW, WINDOW), interpolation=cv2.INTER_CUBIC).astype('float32') / 255
        small = (cv2.resize(hole, (WINDOW, WINDOW), interpolation=cv2.INTER_NEAREST) > 0).astype('float32')
        out = session.run(None, {names[0]: image.transpose(2, 0, 1)[None], names[1]: small[None, None]})[0][0].transpose(1, 2, 0)
        out = out * 255 if out.max() <= 1.5 else out
        back = cv2.resize(np.clip(out, 0, 255), (cw, ch), interpolation=cv2.INTER_CUBIC)
        wx, wy = np.ones(cw, 'float32'), np.ones(ch, 'float32')
        if x > 0: wx = np.minimum(wx, (np.arange(cw) + .5) / WINDOW_OVERLAP)
        if x + cw < w: wx = np.minimum(wx, (np.arange(cw, 0, -1) - .5) / WINDOW_OVERLAP)
        if y > 0: wy = np.minimum(wy, (np.arange(ch) + .5) / WINDOW_OVERLAP)
        if y + ch < h: wy = np.minimum(wy, (np.arange(ch, 0, -1) - .5) / WINDOW_OVERLAP)
        weight = (wy[:, None] * wx[None, :]).astype('float32')
        weight *= soft[y:y + ch, x:x + cw] > 0
        total[y:y + ch, x:x + cw] += back * weight[..., None]
        weights[y:y + ch, x:x + cw] += weight
    result = rgb.copy()
    covered = weights > 0
    alpha = soft[covered, None]
    filled = total[covered] / weights[covered, None]
    result[covered] = np.rint(np.clip(filled * alpha + rgb[covered] * (1 - alpha), 0, 255)).astype('uint8')
    return result


PAPER_LIGHTNESS = 110  # Paper is lit; shadow in a photo can be the most common colour on a page.


def _paper(rgb, lit):
    """The most common lit colour, and where it shows (within a scanner's noise)."""
    import numpy as np
    quantised = (rgb // 16).astype('int32')
    codes = quantised[..., 0] * 256 + quantised[..., 1] * 16 + quantised[..., 2]
    if not lit.any():
        return np.zeros(rgb.shape[:2], bool)
    common = np.bincount(codes[lit].ravel(), minlength=4096).argmax()
    paper = np.array([common // 256, (common // 16) % 16, common % 16]) * 16 + 8
    return np.abs(rgb.astype('int16') - paper).max(axis=2) < 28


def panels(rgb):
    """The photos on a page stored as one scan, as (left, top, right, bottom) in pixels.

    Pale gutters separate the rows; within a row the flat paper holding the text is not photo.
    Paper is read row by row from lit pixels only: dark forest in a photo is often the commonest
    colour on a page, and a text box can be tinted differently from the page around it.
    An image with no such layout is one photo.
    """
    import cv2
    import numpy as np
    h, w = rgb.shape[:2]
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    lit = hsv[..., 2] >= PAPER_LIGHTNESS
    if _paper(rgb, lit).mean() < MINIMUM_PAPER_SHARE:
        return [(0, 0, w, h)]
    pale = (hsv[..., 2] > 170) & (hsv[..., 1] < 40)
    gutter_rows = pale.mean(axis=1) > GUTTER_SHARE
    found = []
    def runs(flags):
        start = None
        for index, flag in enumerate(list(flags) + [False]):
            if flag and start is None:
                start = index
            elif not flag and start is not None:
                yield start, index
                start = None
    for top, bottom in runs(~gutter_rows):
        if bottom - top < h * MINIMUM_PANEL_SHARE:
            continue
        is_paper = _paper(rgb[top:bottom], lit[top:bottom])
        columns = is_paper.mean(axis=0) < PAPER_COLUMN_SHARE
        columns &= pale[top:bottom].mean(axis=0) < GUTTER_SHARE
        for left, right in runs(columns):
            if right - left >= w * MINIMUM_PANEL_SHARE:
                found.append((left, top, right, bottom))
    return found or [(0, 0, w, h)]


def _traced(db, version_id):
    rows = db.execute("""SELECT p.number,f.subject_key,f.subject_name,f.value,b.source_subject_id FROM facts f JOIN pages p ON p.id=f.page_id
        JOIN source_entity_bindings b ON b.entity_key=f.subject_key WHERE f.version_id=%s AND f.field='topo_line' AND f.subject_kind='problem'
        AND NOT f.superseded AND NOT f.removed AND f.delivery_revision_id IS NOT NULL ORDER BY p.number,f.created_at DESC""", (version_id,)).fetchall()
    pages = collections.defaultdict(list)
    for row in rows:
        pages[row['number']].append(row)
    for row in _shared_numbers(db, version_id, rows):
        pages[row['number']].append(row)
    return pages


def _shared_numbers(db, version_id, rows):
    """Problems printed under the number of a line drawn for another problem of the same boulder.

    A guide draws one line for a sit start and its stand start ("2. Mito sit", "2. Mito"): both are that
    line. Numbers restart on every boulder, so only a problem of the same boulder, on the same page,
    with the same printed number and no line of its own, takes a copy of the line."""
    labelled = db.execute("""SELECT p.number,l.subject_key,l.subject_name,btrim(l.value #>> '{}') AS label,
            r.value->>'targetSourceSubjectId' AS parent,b.source_subject_id FROM facts l JOIN pages p ON p.id=l.page_id
        JOIN facts r ON r.version_id=l.version_id AND r.page_id=l.page_id AND r.subject_key=l.subject_key AND r.field='subject_relation'
            AND r.value->>'relation'='parent' AND NOT r.superseded AND NOT r.removed
        JOIN source_entity_bindings b ON b.entity_key=l.subject_key
        WHERE l.version_id=%s AND l.field='source_label' AND l.subject_kind='problem' AND NOT l.superseded AND NOT l.removed
            AND l.delivery_revision_id IS NOT NULL""", (version_id,)).fetchall()
    place = {(item['number'], item['subject_key']): (item['label'], item['parent']) for item in labelled}
    drawn = {row['subject_key'] for row in rows}
    lines = {}
    for row in rows:
        key = place.get((row['number'], row['subject_key']))
        if key and key[0] and key[1]:
            lines.setdefault((row['number'],) + key, row)
    shared, given = [], set()
    for item in labelled:
        line = lines.get((item['number'], item['label'], item['parent']))
        if not line or item['subject_key'] in drawn or item['subject_key'] in given:
            continue
        # The same name under the same number is one problem read twice: it needs merging, not a second line.
        if (item['subject_name'] or '').strip().casefold() == (line['subject_name'] or '').strip().casefold():
            continue
        given.add(item['subject_key'])
        shared.append({**line, 'subject_key': item['subject_key'], 'subject_name': item['subject_name'], 'source_subject_id': item['source_subject_id']})
    return shared


def _photos(page, *, bounded=False):
    import numpy as np
    import pypdfium2.raw as raw
    from PIL import Image
    from .source_topos import _image_bytes
    width, height = page.get_size()
    photos = []
    pixels = 0
    for index, item in enumerate(page.get_objects(max_depth=4)):
        if bounded and index == 4096:
            return []
        if item.type != raw.FPDF_PAGEOBJ_IMAGE:
            continue
        image_width, image_height = item.get_px_size()
        if image_width < MINIMUM_PHOTO_WIDTH:
            continue
        left, bottom, right, top = item.get_bounds()
        box = (left / width, 1 - top / height, right / width, 1 - bottom / height)
        if bounded:
            pixels += image_width * image_height
            if pixels > 12_000_000 or raw.FPDFImageObj_GetImageDataRaw(item.raw, None, 0) > 8_000_000:
                return []
            # A full-bleed image can be a scan of the page. Its pixels alone
            # do not establish an embedded photograph or safe neighbouring gaps.
            if box[0] <= .005 and box[1] <= .005 and box[2] >= .995 and box[3] >= .995:
                return []
        data = _image_bytes(item)
        try:
            rgb = np.array(Image.open(io.BytesIO(data)).convert('RGB'))
        except Exception:  # Offline repair may still inspect the other readable photos.
            if bounded:
                return []  # An unreadable neighbour makes automatic placement unsafe.
            continue
        h, w = rgb.shape[:2]
        for x0, y0, x1, y1 in panels(rgb):
            span_x, span_y = box[2] - box[0], box[3] - box[1]
            photos.append({'rgb': rgb[y0:y1, x0:x1], 'box': (box[0] + span_x * x0 / w, box[1] + span_y * y0 / h, box[0] + span_x * x1 / w, box[1] + span_y * y1 / h),
                           'lines': [], 'extra': []})
    return photos


def plan(version_id, out, model, only=(), checkpoint=None):
    """Repair every photo with traced lines into `out`, for inspection. Nothing is delivered."""
    import numpy as np
    import pypdfium2
    from PIL import Image, ImageDraw
    with connect() as db:
        version = db.execute('SELECT * FROM versions WHERE id=%s', (version_id,)).fetchone()
        pages = _traced(db, version_id)
    document = pypdfium2.PdfDocument(blobs.path(version['original_blob']))
    session = _session(model)
    seen, report = set(), {'photos': [], 'skipped': [], 'kept': []}
    for number in sorted(pages):
        if only and number not in only:
            continue
        page = document[number - 1]
        photos = _photos(page)
        for row in pages[number]:
            points = (row['value'].get('geometry') or {}).get('points') or []
            subject = str(row['source_subject_id'])
            photo = best_photo(points, photos) if len(points) >= 2 else None
            if not photo:
                report['skipped'].append({'page': number, 'name': row['subject_name'], 'reason': 'not on one photo' if len(points) >= 2 else 'no points'})
                continue
            line = {'points': photo_points(points, photo['box'])}
            if subject in seen:
                # A problem drawn twice gets one editable line, but both photos lose the printed one.
                photo['extra'].append(line)
                report['skipped'].append({'page': number, 'name': row['subject_name'], 'reason': 'second line for a problem'})
                continue
            seen.add(subject)
            photo['lines'].append({**line, 'sourceSubjectId': subject, 'label': (row['value'].get('label') or '?')[:100], 'name': row['subject_name']})
        for index, photo in enumerate(photos):
            if checkpoint:
                checkpoint()
            if not photo['lines']:
                continue
            rgb = photo['rgb']
            drawn_lines = photo['lines'] + photo['extra']
            mask = ink_mask(rgb, drawn_lines)
            reach = max(CORRIDOR_SMALLEST, round(max(rgb.shape[:2]) * CORRIDOR_SHARE))
            if mask is None:
                # The ink can't be told from the rock: the printed line stays, with the editable line on top.
                fixed, mask = rgb, np.zeros(rgb.shape[:2], 'uint8')
                report['kept'].append({'page': number, 'name': [line['name'] for line in photo['lines']]})
            else:
                for line in photo['lines']:
                    line['points'] = follow_ink(rgb, line, reach)
                fixed = paint_out(session, rgb, mask, checkpoint)
                fixed = clear_leftovers(session, rgb, fixed, mask, drawn_lines, checkpoint)
            buffer = io.BytesIO()
            Image.fromarray(fixed).save(buffer, 'JPEG', quality=92, optimize=True)
            data = display_photo(buffer.getvalue())
            folder = os.path.join(out, f'p{number:03d}-{index}')
            os.makedirs(folder, exist_ok=True)
            with open(folder + '/repaired.jpg', 'wb') as handle:
                handle.write(data)
            height, width = rgb.shape[:2]
            with Image.open(io.BytesIO(data)) as shown:
                shown_width, shown_height = shown.size
            topo = {'page': number, 'width': shown_width, 'height': shown_height, 'imageSha256': hashlib.sha256(data).hexdigest(), 'maskPercent': round(float(mask.mean()) * 100, 1),
                    'names': [line['name'] for line in photo['lines']],
                    'lines': [{key: line[key] for key in ('sourceSubjectId', 'label', 'points')} for line in photo['lines']]}
            with open(folder + '/topo.json', 'w') as handle:
                json.dump(topo, handle)
            drawn = Image.fromarray(fixed)
            pen = ImageDraw.Draw(drawn)
            for line in photo['lines']:
                pen.line([(p['x'] * width, p['y'] * height) for p in line['points']], fill=(255, 40, 40), width=2)
            sheet = Image.new('RGB', (width * 3 + 20, height), 'white')
            sheet.paste(Image.fromarray(rgb), (0, 0))
            sheet.paste(Image.fromarray(fixed), (width + 10, 0))
            sheet.paste(drawn, (2 * width + 20, 0))
            sheet.save(folder + '/sheet.jpg', quality=85)
            report['photos'].append({'folder': os.path.basename(folder), 'names': topo['names'], 'maskPercent': topo['maskPercent']})
            print('photo', number, index, topo['names'], topo['maskPercent'], flush=True)
        page.close()
    with open(os.path.join(out, 'report.json'), 'w') as handle:
        json.dump(report, handle, indent=1)
    return report


def deliver_provisional(version_id):
    """The guide's own photos, printed lines and all, for traced pages none of whose lines has gone out
    yet (user, 2026-11-09): Rockdev shows them read-only until each page's cleaned photo replaces them.
    Only cropping and line placement, no model: cheap enough to send for every page at once."""
    import numpy as np
    import pypdfium2
    from PIL import Image
    with connect() as db:
        version = db.execute('SELECT * FROM versions WHERE id=%s', (version_id,)).fetchone()
        title = db.execute('SELECT display_name FROM sources WHERE id=%s', (version['source_id'],)).fetchone()['display_name']
        pages = _traced(db, version_id)
        sent = {line['sourceSubjectId'] for row in db.execute('SELECT payload FROM source_topos WHERE version_id=%s', (version_id,)).fetchall()
                for line in row['payload']['lines']}
    waiting = {number: [row for row in rows if str(row['source_subject_id']) not in sent] for number, rows in pages.items()}
    waiting = {number: rows for number, rows in waiting.items() if rows}
    if not waiting:
        return 0
    document = pypdfium2.PdfDocument(blobs.path(version['original_blob']))
    queued = 0
    for number in sorted(waiting):
        page = document[number - 1]
        photos, seen = _photos(page), set()
        for row in waiting[number]:
            points = (row['value'].get('geometry') or {}).get('points') or []
            subject = str(row['source_subject_id'])
            photo = best_photo(points, photos) if len(points) >= 2 and subject not in seen else None
            if photo:
                seen.add(subject)
                photo['lines'].append({'sourceSubjectId': subject, 'label': (row['value'].get('label') or '?')[:100],
                                       'points': photo_points(points, photo['box'])})
        with connect() as db:
            for photo in photos:
                if not photo['lines']:
                    continue
                buffer = io.BytesIO()
                Image.fromarray(np.ascontiguousarray(photo['rgb'])).save(buffer, 'JPEG', quality=92, optimize=True)
                data = display_photo(buffer.getvalue())
                sha = hashlib.sha256(data).hexdigest()
                with Image.open(io.BytesIO(data)) as shown:
                    width, height = shown.size
                payload = {'schemaVersion': 1, 'contract': 'rockingest.source-topo.v1', 'sourceId': str(version['source_id']),
                           'sourceDocumentId': str(version_id), 'imageSha256': sha, 'mimeType': 'image/jpeg', 'width': width, 'height': height,
                           'page': number, 'citation': f"{title}, p. {number} (as printed, until its cleaned photo is ready)"[:2000],
                           'lines': photo['lines'], 'provisional': True}
                inserted = db.execute("""INSERT INTO source_topos(id,version_id,image_sha256,revision,image_blob,payload) VALUES(%s,%s,%s,1,%s,%s)
                    ON CONFLICT (version_id,image_sha256,revision) DO NOTHING RETURNING id""",
                    (stable_id(version_id, 'source-topo-provisional', sha), version_id, sha, blobs.put(data), Jsonb(payload))).fetchone()
                queued += bool(inserted)
        page.close()
    return queued


def queue(version_id, out):
    """Send a planned repair down the normal delivery chain, which brings it to RockDB and Rockdev."""
    with connect() as db:
        version = db.execute('SELECT * FROM versions WHERE id=%s', (version_id,)).fetchone()
        title = db.execute('SELECT display_name FROM sources WHERE id=%s', (version['source_id'],)).fetchone()['display_name']
        # A provisional original photo stands in only until its cleaned photo goes out.
        taken = {line['sourceSubjectId'] for row in db.execute("""SELECT payload FROM source_topos WHERE version_id=%s
            AND NOT coalesce((payload->>'provisional')::boolean,false)""", (version_id,)).fetchall() for line in row['payload']['lines']}
        queued = 0
        for name in sorted(os.listdir(out)):
            path = os.path.join(out, name, 'topo.json')
            if not os.path.exists(path):
                continue
            with open(path) as handle:
                topo = json.load(handle)
            sha = topo['imageSha256']
            # A problem can't take a second import, so a line already delivered stays as it is.
            fresh = [line for line in topo['lines'] if line['sourceSubjectId'] not in taken]
            earlier = db.execute('SELECT revision,payload FROM source_topos WHERE version_id=%s AND image_sha256=%s ORDER BY revision DESC LIMIT 1',
                                 (version_id, sha)).fetchone()
            if earlier:
                # The same photo went out before (a repair is deterministic): a later revision repeats
                # its lines exactly as delivered and adds the ones found since, which RockDB takes as
                # an update and Rockdev draws on the photo it already has.
                lines = earlier['payload']['lines'] + fresh
                revision, citation = earlier['revision'] + 1, earlier['payload']['citation']
            else:
                lines, revision = fresh, 1
                citation = f"{title}, p. {topo['page']} (printed lines removed from the photo)"[:2000]
            if not fresh:
                continue
            with open(os.path.join(out, name, 'repaired.jpg'), 'rb') as handle:
                data = handle.read()
            payload = {'schemaVersion': 1, 'contract': 'rockingest.source-topo.v1', 'sourceId': str(version['source_id']), 'sourceDocumentId': str(version_id),
                       'imageSha256': sha, 'mimeType': 'image/jpeg', 'width': topo['width'], 'height': topo['height'], 'page': topo['page'],
                       'citation': citation, 'lines': lines}
            key = sha if revision == 1 else f'{sha}:{revision}'
            inserted = db.execute("""INSERT INTO source_topos(id,version_id,image_sha256,revision,image_blob,payload) VALUES(%s,%s,%s,%s,%s,%s)
                ON CONFLICT (version_id,image_sha256,revision) DO NOTHING RETURNING id""",
                (stable_id(version_id, 'source-topo', key), version_id, sha, revision, blobs.put(data), Jsonb(payload))).fetchone()
            queued += bool(inserted)
        audit(db, None, 'source.printed_topos_queued', version['source_id'], {'count': queued})
    return queued


def next_page():
    """The smallest unfinished source first, so a whole one is done before a large one starts."""
    with connect() as db:
        if db.execute('SELECT paused FROM settings WHERE id=1').fetchone()['paused']:
            return None
        if _new_source_waiting(db):
            return None
        return db.execute("""SELECT f.version_id,p.number,count(*) OVER (PARTITION BY f.version_id) AS size FROM facts f
            JOIN pages p ON p.id=f.page_id JOIN versions v ON v.id=f.version_id AND v.current JOIN sources s ON s.id=v.source_id
            WHERE f.field='topo_line' AND NOT f.superseded AND NOT f.removed AND s.retired_at IS NULL AND """+unattended_sql()+"""
              -- A page that failed is tried again a day later: the failure may be ours and fixed since (undecodable photos on Penha).
              AND NOT EXISTS(SELECT 1 FROM units u WHERE u.version_id=f.version_id AND u.kind='topo_repair' AND u.input_key=%s||':'||p.number
                  AND (NOT u.receipt ? 'error' OR u.completed_at > now() - interval '1 day'))
              -- A problem can't take a second import, so a page whose lines are all delivered has nothing to do.
              AND f.subject_key NOT IN (SELECT b.entity_key FROM source_topos t CROSS JOIN LATERAL jsonb_array_elements(t.payload->'lines') line
                  JOIN source_entity_bindings b ON b.source_subject_id::text=line->>'sourceSubjectId' WHERE t.version_id=f.version_id
                  AND NOT coalesce((t.payload->>'provisional')::boolean,false))
            GROUP BY f.version_id,p.number ORDER BY size,f.version_id,p.number LIMIT 1""", (WORK_VERSION,)).fetchone()


class RepairYielded(Exception):
    """Leave the unfinished page pending for the next quiet period."""


def repair_checkpoint():
    # Admission checks load before each page. Its own bounded model execution
    # must not repeatedly abandon a page merely because it raises that load.
    # A newly added source or an explicit pause still takes precedence between
    # model windows, before any completion receipt is written.
    with connect() as db:
        if db.execute('SELECT paused FROM settings WHERE id=1').fetchone()['paused'] or _new_source_waiting(db):
            raise RepairYielded()


class _Progress:
    """The page being cleaned, shown in the apps while it runs: a row from start to finish, its step
    count refreshed at most every PROGRESS_SECONDS, removed however the page ends."""
    PROGRESS_SECONDS = 10

    def __init__(self, version, number):
        import time
        self.version, self.number, self.steps, self.written, self.clock = version, number, 0, 0.0, time.monotonic
        with connect() as db:
            db.execute("""INSERT INTO topo_repair_progress(version_id,page) VALUES(%s,%s) ON CONFLICT (version_id,page)
                DO UPDATE SET started_at=now(),updated_at=now(),steps=0""", (version, number))

    def step(self):
        self.steps += 1
        if self.clock() - self.written >= self.PROGRESS_SECONDS:
            self.written = self.clock()
            with connect() as db:
                db.execute('UPDATE topo_repair_progress SET steps=%s,updated_at=now() WHERE version_id=%s AND page=%s',
                           (self.steps, self.version, self.number))
        repair_checkpoint()

    def close(self):
        with connect() as db:
            db.execute('DELETE FROM topo_repair_progress WHERE version_id=%s AND page=%s', (self.version, self.number))


def work():
    """Repair one page at a time while the machine stays quiet, up to a time limit. A timer starts this again."""
    from .climb_topos import work as prepare_climb_topos
    import time
    return prepare_climb_topos(os.environ['TOPO_REPAIR_MODEL'],time.monotonic()+WORK_SECONDS)


def legacy_work():
    """Retained legacy operator implementation; never the live delivery worker."""
    import tempfile
    import time
    from .db import add_unit
    model = os.environ['TOPO_REPAIR_MODEL']
    deadline = time.monotonic() + WORK_SECONDS
    # Every traced page shows its original photo, read-only, while it waits for its turn here.
    with connect() as db:
        versions = [row['id'] for row in db.execute("""SELECT v.id FROM versions v JOIN sources s ON s.id=v.source_id
            WHERE v.current AND s.retired_at IS NULL AND """+unattended_sql()+"""
            AND EXISTS(SELECT 1 FROM facts f WHERE f.version_id=v.id AND f.field='topo_line' AND NOT f.superseded AND NOT f.removed)""").fetchall()]
    for version_id in versions:
        try:
            sent = deliver_provisional(version_id)
            if sent:
                print('provisional', version_id, sent, flush=True)
        except Exception as error:  # A source whose pages cannot be read still gets its cleanup below.
            print('provisional skipped', version_id, str(error)[:200], flush=True)
    while time.monotonic() < deadline and os.getloadavg()[0] < WORK_LOAD_LIMIT:
        target = next_page()
        if not target:
            return
        version, number = target['version_id'], target['number']
        receipt = {}
        progress = _Progress(version, number)
        try:
            with tempfile.TemporaryDirectory() as out:
                report = plan(version, out, model, {number}, checkpoint=progress.step)
                repair_checkpoint()
                receipt = {'photos': len(report['photos']), 'skipped': report['skipped'][:50], 'kept': report['kept'][:50], 'queued': queue(version, out)}
        except RepairYielded:
            print('photo cleanup yielded to primary work or pause; page remains pending', flush=True)
            return
        except Exception as error:  # One bad page must not stop the rest; its reason stays on the record.
            receipt = {'error': str(error)[:500]}
        finally:
            progress.close()
        with connect() as db:
            unit = add_unit(db, version, 'topo_repair', f'{WORK_VERSION}:{number}', {'page': number})
            db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s', (Jsonb(receipt), unit))
        print('page', version, number, receipt, flush=True)


if __name__ == '__main__':
    if sys.argv[1] == 'work':
        work()
    elif sys.argv[1] == 'plan':
        result = plan(sys.argv[2], sys.argv[3], os.environ['TOPO_REPAIR_MODEL'], {int(item) for item in sys.argv[4:]})
        print(len(result['photos']), 'photos', len(result['skipped']), 'skipped')
    else:
        print(queue(sys.argv[2], sys.argv[3]), 'queued')
