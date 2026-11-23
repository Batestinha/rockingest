"""Locate source subjects on the map from printed coordinates and sketch maps.

A sketch's scale bar and north arrow fix its scale and rotation, and its printed
coordinates fix where it sits. Results are approximate and say so; a person can
correct them in Rockdev. Calculated positions are delivered without a review
decision, on the user's instruction (2026-11-03), once their subject has an
approved fact.
"""
import hashlib
import json
import logging
import math
import re
import time

import jsonschema
from psycopg.types.json import Jsonb

from . import blobs, fact_revisions, human_positions, spatial
from .db import add_unit, audit, enqueue, stable_id

RECIPE = 'source-sketch-georeference-v1'
MINIMUM_UNCERTAINTY_METRES = 10.0
INCONSISTENT_METRES = 50.0
# A sketch position less sure than this says which place a boulder is in, not where in it: no point is delivered for
# it, and one delivered earlier is withdrawn. The owner then lists the boulder unplaced instead of drawing it somewhere.
PLACEABLE_METRES = 500.0
# Rougher than that but within this, the sketch still says which place a sector is in: that is delivered as the
# sector's whereabouts (an area reference the owner draws as a search area), never as a position.
WHEREABOUTS_METRES = 5000.0
WHEREABOUTS = 'whereabouts_only'
BATCH = 400
_NUMBER = {'type': 'number', 'minimum': 0, 'maximum': 1}
_SEGMENT = {'type': ['object', 'null'], 'additionalProperties': False, 'required': ['x1', 'y1', 'x2', 'y2'],
            'properties': {key: _NUMBER for key in ('x1', 'y1', 'x2', 'y2')}}
SCHEMA = {'type': 'object', 'additionalProperties': False,
          'required': ['isMap', 'controls', 'scaleBar', 'scaleBarMetres', 'north', 'continuesFacingPage', 'distanceLabels', 'notes'],
          'properties': {
              'isMap': {'type': 'boolean'},
              'controls': {'type': 'array', 'maxItems': 32, 'items': {
                  'type': 'object', 'additionalProperties': False, 'required': ['coordinateText', 'x', 'y', 'beside'],
                  'properties': {'coordinateText': {'type': 'string', 'minLength': 3, 'maxLength': 200},
                                 'x': _NUMBER, 'y': _NUMBER, 'beside': {'type': ['string', 'null'], 'maxLength': 120}}}},
              'scaleBar': _SEGMENT,
              'scaleBarMetres': {'type': ['number', 'null'], 'exclusiveMinimum': 0},
              'north': _SEGMENT,
              'continuesFacingPage': {'type': 'boolean'},
              'distanceLabels': {'type': 'array', 'maxItems': 16, 'items': {
                  'type': 'object', 'additionalProperties': False, 'required': ['text', 'target', 'metres', 'x', 'y'],
                  'properties': {'text': {'type': 'string', 'minLength': 1, 'maxLength': 120}, 'target': {'type': 'string', 'minLength': 1, 'maxLength': 120},
                                 'metres': {'type': 'number', 'exclusiveMinimum': 0}, 'x': _NUMBER, 'y': _NUMBER}}},
              'notes': {'type': 'string', 'maxLength': 2000}}}
CALIBRATION_VERSION = 'v3'
PROMPT = '''This image is one page of a climbing guidebook. Report what it prints for placing it on a real map.
All positions are fractions of the image size: x from the left edge, y from the top edge.
Magenta grid lines were added to this copy, labelled with their fraction every 0.1 and drawn every 0.05. They are not
part of the page. Read each position against the nearest grid lines, to three decimal places.
controls: every printed geographic coordinate pair, copied exactly, with the position of the coordinate text, including
pairs printed beside a boulder's or a place's name. beside: that name, exactly as printed, or null when none is printed
with the pair.
scaleBar: the two ends of the printed scale bar. scaleBarMetres: the length it states, in metres.
north: the direction of the north arrow, from its tail (x1,y1) to its head (x2,y2).
continuesFacingPage: true only when this page is one half of a drawing that continues on the facing page, so that the
drawing runs off the page's inner edge and its scale bar and north arrow are on the other half.
distanceLabels: each printed label that states how far something is from a point on the drawing, such as "< Éden (350m)"
or "P1 (550m) >" or "Purgatório 80m": text as printed, target = the place it names, metres = the distance it states,
and the position of the label.
Use null or an empty list for anything not printed. Never estimate a scale or direction that the page does not show.
isMap: true only if the page shows a map or aerial sketch with positions marked on it.
Return only the required structured result.'''


def _degrees(text):
    """Each degree-minute-second group in a text, ignoring how its symbols were recognised."""
    return [(int(d), int(m), float(sec.replace(',', '.'))) for d, m, sec in
            re.findall(r'(\d{1,3})\s*[°º*]\s*(\d{1,2})\s*[\'’′]\s*(\d{1,2}(?:[.,]\d+)?)', text)]


def anchored(control, page):
    """The exact position of a printed coordinate from the page's text layer, if it has one.

    A model places labels less exactly than it reads them, by up to a tenth of a rotated page.
    """
    wanted = _degrees(control['coordinateText'])
    if len(wanted) != 2:
        return None
    layers = (page.get('geometry') or {}).get('layers') or []
    for layer in layers:
        found = {}
        for span in layer.get('spans', []):
            for group in _degrees(layer['text'][span['start']:span['end']]):
                if group in wanted:
                    found.setdefault(group, span['box'])
        if len(found) == 2:
            boxes = list(found.values())
            return {'x': sum(b['x'] + b['width'] / 2 for b in boxes) / 2, 'y': sum(b['y'] + b['height'] / 2 for b in boxes) / 2}
    return None


def spread(longitude, latitude, index, spacing=30.0):
    """Separate points for boulders whose place within a sector the source does not fix."""
    radius, angle = spacing * math.sqrt(index), index * 2.39996
    return (longitude + radius * math.cos(angle) / (111320 * math.cos(math.radians(latitude))),
            latitude + radius * math.sin(angle) / 110540)


# How far off a page hung on one boulder a person placed may be, as a share of the distance from that boulder.
# Measured 2026-11-10 by re-hanging the rough sketch pages that print coordinates on each printed boulder in turn
# (30 pages, 68 trials): 1.0 covered 94% of the true errors (0.35: 59%, 0.5: 68%, 0.75: 74%); the median error fell
# from 50 to 16 m and the median stated doubt from 1,039 to 49 m.
REHUNG_SCALE_ERROR = 1.0


def reanchored(located, page, ground, metres):
    """The page's fit moved so that one boulder a person placed lands on that point.

    A rough sketch is mostly off by where it hangs, not by its arrangement: hung on the person's point, the other
    boulders are as sure as that point plus the fit's scale doubt over their distance from it, and never less sure
    than before. They stay sketch positions.
    """
    base = located['locate']
    here = base(*page)
    shift = (ground[0] - here[0], ground[1] - here[1])
    moved = {**located, 'locate': lambda x, y: (base(x, y)[0] + shift[0], base(x, y)[1] + shift[1]),
             'anchorPage': {'x': page[0], 'y': page[1]}, 'scaleError': max(located.get('scaleError') or 0.0, REHUNG_SCALE_ERROR),
             'uncertainty': round(max(metres, MINIMUM_UNCERTAINTY_METRES), 1), 'before': located,
             'method': located['method'] + '; hung on a boulder placed by hand'}
    return moved


def sketch_located(found):
    """What a stored sketch fit gives: where the page is, and how sure that is at each point of it.

    A fit hung on the sector the guide locates, stored before its doubt was bounded honestly, is bounded the same way now:
    without the page's own frame and a known extent, it is unknown-frame (sketch_inference.honest_sector_bound)."""
    from .sketch_inference import SECTOR_SKETCH_METHOD, UNKNOWN_FRAME_METRES, framed, locator
    if found.get('level') == 'rough' and 'bound' not in found and str(found.get('method') or '').endswith(SECTOR_SKETCH_METHOD) \
            and not framed(found):
        found = {**found, 'uncertainty': max(float(found.get('uncertainty') or 0.0), UNKNOWN_FRAME_METRES), 'bound': 'unknown_frame'}
    located = {'locate': locator(found), 'residual': found['residual'], 'method': found['method'],
               'controls': len(found['matched']), 'textAnchors': 0, 'uncertainty': found['uncertainty'], 'level': found.get('level', 'fitted')}
    if found.get('anchorPage') and found.get('scaleError'):
        anchor = found['anchorPage']
        located['anchorPage'], located['scaleError'] = anchor, found['scaleError']
    return located


def uncertainty_at(located, x, y):
    """How far off a point of the page may be: a rough sketch grows less sure away from its anchor."""
    if located.get('before'):
        return min(uncertainty_at({**located, 'before': None}, x, y), uncertainty_at(located['before'], x, y))
    anchor, error = located.get('anchorPage'), located.get('scaleError') or 0.0
    if not anchor or not error:
        return located['uncertainty']
    here, there = located['locate'](x, y), located['locate'](anchor['x'], anchor['y'])
    return round(located['uncertainty'] + error * _metres(here, there), 1)


def borrowed(calibration, width, height, facing):
    """A page that is half of a drawing takes the scale bar and north arrow printed on the other half."""
    if not facing or not calibration.get('continuesFacingPage'):
        return calibration
    other, other_width, other_height = facing['calibration'], facing['width'] or width, facing['height'] or height
    taken = dict(calibration)
    bar, metres = other.get('scaleBar'), other.get('scaleBarMetres')
    if not (taken.get('scaleBar') and taken.get('scaleBarMetres')) and bar and metres:
        # The same bar, as it would be drawn on this page: pages of one scan share their pixel size.
        ratio = (width / other_width + height / other_height) / 2
        taken['scaleBar'] = {'x1': 0.0, 'y1': 0.0, 'x2': (bar['x2'] - bar['x1']) * ratio, 'y2': (bar['y2'] - bar['y1']) * ratio}
        taken['scaleBarMetres'] = metres
    if not taken.get('north') and other.get('north'):
        taken['north'] = other['north']
    if taken is not calibration:
        taken['borrowedFrom'] = str(facing.get('page_id') or '')
    return taken


def _distance_scale(point, ground, labels, north, width, height):
    """The scale at which the printed distances from a known point come out right, given the page's north.

    One coordinate and one north arrow leave only the scale unknown; a label such as "Éden (350m)" at a
    point of the drawing, with Éden's position known, measures it. Returns metres per pixel, or None.
    """
    if not labels:
        return None
    latitude = ground[1]
    east = lambda lon: (lon - ground[0]) * 111320 * math.cos(math.radians(latitude))
    up = lambda lat: (lat - latitude) * 110540
    nx, ny = north
    ex, ey = -ny, nx
    def error(scale):
        total = 0.0
        for label in labels:
            dx, dy = (label['x'] * width - point[0]), (label['y'] * height - point[1])
            e, n = (dx * ex + dy * ey) * scale, (dx * nx + dy * ny) * scale
            te, tn = east(label['ground'][0]), up(label['ground'][1])
            # The label sits at the drawing's edge and the place lies beyond it, not back towards the coordinate,
            # which rules out the scale at which the label would sit on the coordinate itself.
            if e * (te - e) + n * (tn - n) <= 0 or math.hypot(e, n) < 10:
                total += (4 * label['metres']) ** 2
            total += (math.hypot(te - e, tn - n) - label['metres']) ** 2
        return math.sqrt(total / len(labels))
    scales = [0.01 * 1.05 ** step for step in range(130)]  # 1 cm to 5 m per pixel.
    best = min(scales, key=error)
    for _ in range(40):
        finer = [best * 0.99, best, best * 1.01]
        best = min(finer, key=error)
    return best if error(best) <= 0.2 * max(label['metres'] for label in labels) else None


def fit(calibration, width, height, page=None, *, facing=None, targets=None):
    """Return a page-to-lon/lat function and its measured error, or (None, reason).

    Printed coordinates with a scale bar and north arrow, this page's own or its facing page's, place
    the page exactly. A sketch fit stored by inference is the fallback for a page without them.
    """
    located, reason = fit_printed(borrowed(calibration, width, height, facing), width, height, page, targets=targets)
    if located:
        return located, None
    if calibration.get('sketchFit'):
        return sketch_located(calibration['sketchFit']), None
    if calibration.get('unplacedReason'):
        return None, calibration['unplacedReason']
    return None, reason


def fit_printed(calibration, width, height, page=None, *, targets=None):
    if not calibration.get('isMap'):
        return None, 'not_a_map'
    from climbing_ingest_worker.source_coordinates import parse_printed_coordinates
    controls = []
    anchors = 0
    for control in calibration.get('controls') or []:
        parsed = parse_printed_coordinates(' '.join(control['coordinateText'].split()), datum='WGS84')
        if parsed['status'] == 'coordinate_candidate':
            position = anchored(control, page) if page else None
            anchors += bool(position)
            position = position or control
            controls.append(((position['x'] * width, position['y'] * height), parsed['coordinates']))
    if not controls:
        return None, 'no_readable_coordinates'
    latitude = sum(c[1][1] for c in controls) / len(controls)
    longitude = sum(c[1][0] for c in controls) / len(controls)
    to_metres = lambda lon, lat: ((lon - longitude) * 111320 * math.cos(math.radians(latitude)), (lat - latitude) * 110540)
    to_degrees = lambda east, north: (longitude + east / (111320 * math.cos(math.radians(latitude))), latitude + north / 110540)
    targets_m = [to_metres(*c[1]) for c in controls]
    points = [c[0] for c in controls]
    bar, arrow, metres = calibration.get('scaleBar'), calibration.get('north'), calibration.get('scaleBarMetres')
    length = lambda s: math.hypot((s['x2'] - s['x1']) * width, (s['y2'] - s['y1']) * height)
    scale = None
    if arrow and length(arrow) > 0 and not (bar and metres and length(bar) > 0) and len(controls) == 1:
        # No bar, but the page says how far the drawing's edges are from places the guide has located.
        nx, ny = (arrow['x2'] - arrow['x1']) * width / length(arrow), (arrow['y2'] - arrow['y1']) * height / length(arrow)
        labels = [{**label, 'ground': (targets or {}).get(_plain(label['target']))} for label in calibration.get('distanceLabels') or []]
        measured = _distance_scale(points[0], controls[0][1], [label for label in labels if label['ground']], (nx, ny), width, height)
        if measured:
            scale = measured
            ex, ey = -ny, nx
            linear = lambda x, y: ((x * ex + y * ey) * scale, (x * nx + y * ny) * scale)
            method = 'north arrow and printed distances, placed by a printed coordinate'
    if scale:
        pass
    elif bar and arrow and metres and length(bar) > 0 and length(arrow) > 0:
        scale = metres / length(bar)
        nx, ny = (arrow['x2'] - arrow['x1']) * width / length(arrow), (arrow['y2'] - arrow['y1']) * height / length(arrow)
        ex, ey = -ny, nx  # Clockwise from north on a page whose y axis points down.
        linear = lambda x, y: ((x * ex + y * ey) * scale, (x * nx + y * ny) * scale)
        method = 'scale bar and north arrow, placed by printed coordinates'
        if calibration.get('borrowedFrom'):
            method = 'the facing page\'s scale bar and north arrow, placed by printed coordinates'
    elif len(controls) >= 2:
        # Without a bar and arrow, two or more coordinates fix scale and rotation.
        cx, cy = sum(p[0] for p in points) / len(points), sum(p[1] for p in points) / len(points)
        tx, ty = sum(t[0] for t in targets_m) / len(targets_m), sum(t[1] for t in targets_m) / len(targets_m)
        a = b = d = 0.0
        for (x, y), (e, n) in zip(points, targets_m):
            u, v = x - cx, -(y - cy)
            a += u * (e - tx) + v * (n - ty)
            b += u * (n - ty) - v * (e - tx)
            d += u * u + v * v
        if d == 0:
            return None, 'coordinates_at_one_point'
        a, b = a / d, b / d
        linear = lambda x, y: (a * x + b * y, b * x - a * y)
        method = 'printed coordinates only'
    else:
        return None, 'needs_scale_bar_and_north_arrow_or_two_coordinates'
    mapped = [linear(*p) for p in points]
    east = sum(t[0] - m[0] for t, m in zip(targets_m, mapped)) / len(points)
    north = sum(t[1] - m[1] for t, m in zip(targets_m, mapped)) / len(points)
    residual = max(math.hypot(t[0] - m[0] - east, t[1] - m[1] - north) for t, m in zip(targets_m, mapped))
    if residual > INCONSISTENT_METRES:
        # Guides are rarely perfectly to scale. Their coordinates alone still beat knowing only which place a map is of.
        anchors = [((p[0] / width, p[1] / height), coordinates) for p, (_, coordinates) in zip(points, controls)]
        tolerant = fit_from_anchors(anchors, width, height, scale)
        if tolerant:
            return {**tolerant, 'method': f'{len(anchors)} printed coordinates on this map, which is not quite to scale'}, None
        return None, f'printed_coordinates_disagree_by_{round(residual)}_metres'
    def locate(x, y):
        e, n = linear(x * width, y * height)
        return to_degrees(e + east, n + north)
    return {'locate': locate, 'residual': residual, 'method': method, 'controls': len(controls), 'textAnchors': anchors,
            'uncertainty': round(max(residual, MINIMUM_UNCERTAINTY_METRES), 1), 'level': 'exact'}, None


def _plain(text):
    import unicodedata
    plain = unicodedata.normalize('NFD', text or '')
    return ''.join(char for char in plain if char.isalnum()).lower()


def facing_page(db, page):
    """The other half of a drawing: the neighbouring page whose calibration prints a scale bar or north arrow."""
    for neighbour in db.execute('''SELECT c.calibration,p.id AS page_id,p.width,p.height,p.number FROM pages p JOIN source_map_calibrations c ON c.page_id=p.id
        WHERE p.version_id=%s AND p.number IN (%s,%s) ORDER BY abs(p.number-%s),p.number''',
                                (page['version_id'], page['number'] - 1, page['number'] + 1, page['number'])).fetchall():
        calibration = neighbour['calibration'] or {}
        if calibration.get('scaleBar') or calibration.get('north'):
            return neighbour
    return None


def known_targets(db, version_id):
    """Places the guide has located, by plain name, for reading printed distances to them."""
    from .sketch_inference import _guide_positions, shared_names
    rows = _guide_positions(db, version_id)
    shared = shared_names(rows)
    found = {}
    for row in rows:
        name = _plain(row['subject_name'])
        if name and _plain(row['subject_name']) not in shared:
            found.setdefault(name, row['geometry']['coordinates'])
    for row in db.execute("""SELECT e.source_label,f.value#>'{normalized,geometry,coordinates}' AS point FROM facts f JOIN entities e ON e.key=f.subject_key
        WHERE f.version_id=%s AND f.field='spatial_observation' AND NOT f.superseded AND NOT f.removed AND e.kind='place' AND e.source_label<>''
        AND f.value#>>'{normalized,geometry,type}'='Point' AND coalesce((f.value#>>'{positionalUncertainty,horizontalMetres}')::float8,0)<=60""", (version_id,)).fetchall():
        found.setdefault(_plain(row['source_label']), row['point'])  # Parkings by their printed label, P1.
    return found


def page_fit(db, row):
    """The fit of a calibrated page row, with its facing page and the guide's known places to hand."""
    if row['status'] != 'fitted' and not row['calibration'].get('controls'):
        return None, 'unusable'
    page = {'version_id': row['version_id'], 'number': row['number'], 'geometry': row.get('geometry')}
    return fit(row['calibration'], row['width'], row['height'], row, facing=facing_page(db, page), targets=known_targets(db, row['version_id']))


SKETCH_ONLY = 'sketch_arrangement_only'


def observation(subject_id, kind, parent_id, longitude, latitude, uncertainty, method, *, extent=None, level='fitted', role='subject_position'):
    geometry = {'type': 'Point', 'coordinates': [round(longitude, 7), round(latitude, 7)]}
    warnings = ['approximate_position_from_sketch', 'wgs84_datum_assumed'] + ([SKETCH_ONLY] if level == 'rough' else [])
    how = ('Sketch arrangement around ' if level == 'rough' else 'Approximate, calculated from ') + method
    if role == 'area_reference':
        warnings.append(WHEREABOUTS)
        how = 'Whereabouts only: ' + method
    return {'schemaVersion': 1, 'contract': 'source.spatial-observation.v1',
            'subject': {'sourceSubjectId': subject_id, 'kind': kind, 'parentSourceSubjectId': parent_id},
            'role': role,
            'raw': {'basis': 'source_geometry', 'coordinateText': None, 'geometryText': None, 'precisionText': None,
                    'uncertaintyText': None, 'extentText': None, 'relativeLocation': 'Calculated from the source sketch map.',
                    'crs': 'EPSG:4326', 'datum': 'WGS84', 'axisOrder': 'longitude_latitude'},
            'normalized': {'crs': 'EPSG:4326', 'geometry': geometry}, 'sourcePrecision': None,
            'positionalUncertainty': {'horizontalMetres': uncertainty, 'confidenceLevel': None, 'method': how},
            'extent': extent,
            'normalization': {'recipeVersion': RECIPE, 'software': 'rockingest', 'softwareVersion': '1',
                              'operation': method, 'grids': [], 'warnings': warnings},
            'unknownReasons': {'crs': None, 'datum': None, 'axisOrder': None,
                               'sourcePrecision': 'A sketch map states no measurement precision.',
                               'positionalUncertainty': None, 'normalization': None,
                               'extent': None if extent else 'A point does not establish an area.'}}


_GRIDDED = {}


def gridded(blob):
    """A copy of a page with a labelled grid, so positions are read rather than estimated.

    The copy is deterministic and content-addressed, and calibration, sketch and problem-home
    readings (with their retries) ask for the same page again and again: render it once per process.
    """
    import os
    known = _GRIDDED.get(blob)
    if known and os.path.exists(blobs.path(known)):
        return known
    result = _render_gridded(blob)
    if len(_GRIDDED) >= 512:
        _GRIDDED.pop(next(iter(_GRIDDED)))
    _GRIDDED[blob] = result
    return result


def _render_gridded(blob):
    import io
    from PIL import Image, ImageDraw
    with Image.open(blobs.path(blob)) as source:
        image = source.convert('RGB')
    draw = ImageDraw.Draw(image)
    width, height = image.size
    for step in range(1, 20):
        fraction = step / 20
        major = step % 2 == 0
        colour, line = (255, 0, 200), 2 if major else 1
        draw.line([(fraction * width, 0), (fraction * width, height)], fill=colour, width=line)
        draw.line([(0, fraction * height), (width, fraction * height)], fill=colour, width=line)
        if major:
            draw.text((fraction * width + 2, 2), f'{fraction:.1f}', fill=colour)
            draw.text((2, fraction * height + 2), f'{fraction:.1f}', fill=colour)
    output = io.BytesIO()
    image.save(output, 'PNG')
    return blobs.put(output.getvalue())


_LABELLED = {}
REFERENCE_COLOUR = (0, 190, 255)


def labelled(blob, refs, version):
    """The gridded page with each reading reference drawn as a dashed cyan box and its name (P1, B7).

    Guides print solid marks and the grid is solid magenta, so a dashed cyan box is recognisably ours; the
    prompt says so. Content-addressed, cached per reading version, page and references."""
    import os
    key = hashlib.sha256(json.dumps([version, blob, sorted(refs.items())], sort_keys=True).encode()).hexdigest()
    known = _LABELLED.get(key)
    if known and os.path.exists(blobs.path(known)):
        return known
    result = _render_labelled(gridded(blob), refs) if refs else gridded(blob)
    if len(_LABELLED) >= 512:
        _LABELLED.pop(next(iter(_LABELLED)))
    _LABELLED[key] = result
    return result


def _dashed(draw, start, end, dash=7, gap=5, width=2):
    (x0, y0), (x1, y1) = start, end
    length = ((x1 - x0) ** 2 + (y1 - y0) ** 2) ** .5 or 1
    step, position = dash + gap, 0.0
    while position < length:
        a, b = position / length, min(position + dash, length) / length
        draw.line([(x0 + (x1 - x0) * a, y0 + (y1 - y0) * a), (x0 + (x1 - x0) * b, y0 + (y1 - y0) * b)], fill=REFERENCE_COLOUR, width=width)
        position += step


def _render_labelled(blob, refs):
    import io
    from PIL import Image, ImageDraw
    with Image.open(blobs.path(blob)) as source:
        image = source.convert('RGB')
    draw = ImageDraw.Draw(image)
    width, height = image.size
    for ref, (x, y, w, h) in sorted(refs.items()):
        left, top, right, bottom = x * width - 2, y * height - 2, (x + w) * width + 2, (y + h) * height + 2
        for edge in (((left, top), (right, top)), ((right, top), (right, bottom)), ((right, bottom), (left, bottom)), ((left, bottom), (left, top))):
            _dashed(draw, *edge)
        draw.text((left, max(0, top - 11)), ref, fill=REFERENCE_COLOUR)
    output = io.BytesIO()
    image.save(output, 'PNG')
    return blobs.put(output.getvalue())


def perform(unit, settings):
    if unit['input'].get('stage') == 'source_map_inventory':
        from .source_map_figures import perform as read_inventory
        return read_inventory(unit, settings)
    if unit['input'].get('stage') == 'source_map_spread':
        from .source_map_spreads import perform as read_spread
        return read_spread(unit, settings)
    from . import book_region_review
    if unit['input'].get('stage') in book_region_review.STAGES:
        return book_region_review.perform(unit, settings)
    if unit['input'].get('stage') == 'book':
        from .book_reading import perform as read_book
        return read_book(unit, settings)
    if unit['input'].get('stage') == 'sketch':
        from .sketch_inference import perform as infer
        return infer(unit, settings)
    if unit['input'].get('stage') == 'label_nature':
        from .label_nature import perform as read_labels
        return read_labels(unit, settings)
    if unit['input'].get('stage') == 'coordinate_check':
        from .printed_coordinates import perform as check_coordinate
        return check_coordinate(unit, settings)
    if unit['input'].get('stage') == 'linked_map':
        from .linked_maps import perform as read_linked_map
        return read_linked_map(unit, settings)
    if unit['input'].get('stage') == 'map_links':
        from .source_map_links import perform as read_map_links
        return read_map_links(unit, settings)
    if unit['input'].get('stage') == 'map_qr':
        from .source_qr import perform as read_qr_codes
        return read_qr_codes(unit, settings)
    if unit['input'].get('stage') == 'access_reading':
        from .access_reading import perform as read_access
        return read_access(unit, settings)
    if unit['input'].get('stage') == 'sector_access':
        from .sector_access import perform as read_sector_access
        return read_sector_access(unit, settings)
    if unit['input'].get('stage') == 'sector_access_verify':
        from .sector_access import perform_verify
        return perform_verify(unit, settings)
    if unit['input'].get('stage') == 'sector_access_geocode':
        from .sector_access import perform_geocode
        return perform_geocode(unit)
    if unit['input'].get('stage') == 'problem_homes':
        from .problem_homes import perform as read_homes
        return read_homes(unit, settings)
    if unit['input'].get('stage') == 'reanchor':
        from .sketch_inference import reanchor_perform
        return reanchor_perform(unit, settings)
    from . import position_contradictions
    if unit['input'].get('stage') == position_contradictions.STAGE:
        return position_contradictions.perform(unit, settings)
    return read_page(unit, settings)


def read_page(unit, settings, *, hint=None):
    """What the page prints for placing it, read by a model; a hint says what an earlier reading got wrong."""
    from . import provider
    from .db import connect
    from .position_contradictions import hinted
    with connect() as db:
        page = db.execute('SELECT * FROM pages WHERE id=%s', (unit['input']['pageId'],)).fetchone()
    result = provider.invoke('topo_extraction', hinted(PROMPT, hint), SCHEMA, str(unit['id']), unit['attempt'], settings,
                             image_blobs=[gridded(page['image_blob'])], quality_first=True)
    jsonschema.validate(result['output'], SCHEMA)
    return {'calibration': result['output'], 'provider': result['provider']}


def commit(db, unit, result):
    if unit['input'].get('stage') == 'source_map_inventory':
        from .source_map_figures import commit as commit_inventory
        return commit_inventory(db, unit, result)
    if unit['input'].get('stage') == 'source_map_spread':
        from .source_map_spreads import commit as commit_spread
        return commit_spread(db, unit, result)
    from . import book_region_review
    if unit['input'].get('stage') in book_region_review.STAGES:
        return book_region_review.complete(db, unit, result)
    if unit['input'].get('stage') == 'book':
        from .book_reading import commit as commit_book
        return commit_book(db, unit, result)
    if unit['input'].get('stage') == 'label_nature':
        from .label_nature import commit as commit_labels
        return commit_labels(db, unit, result)
    if unit['input'].get('stage') == 'coordinate_check':
        from .printed_coordinates import commit as commit_coordinate
        return commit_coordinate(db, unit, result)
    if unit['input'].get('stage') == 'linked_map':
        from .linked_maps import commit as commit_linked_map
        return commit_linked_map(db, unit, result)
    if unit['input'].get('stage') == 'map_links':
        from .source_map_links import commit as commit_map_links
        return commit_map_links(db, unit, result)
    if unit['input'].get('stage') == 'map_qr':
        from .source_qr import commit as commit_qr_codes
        return commit_qr_codes(db, unit, result)
    if unit['input'].get('stage') == 'access_reading':
        from .access_reading import commit as commit_access
        return commit_access(db, unit, result)
    if unit['input'].get('stage') == 'sector_access':
        from .sector_access import commit as commit_sector_access
        return commit_sector_access(db, unit, result)
    if unit['input'].get('stage') == 'sector_access_verify':
        from .sector_access import commit_verify
        return commit_verify(db, unit, result)
    if unit['input'].get('stage') == 'sector_access_geocode':
        from .sector_access import commit_geocode
        return commit_geocode(db, unit, result)
    if unit['input'].get('stage') == 'problem_homes':
        from .problem_homes import commit as commit_homes
        return commit_homes(db, unit, result)
    if unit['input'].get('stage') == 'reanchor':
        from .sketch_inference import reanchor_commit
        return reanchor_commit(db, unit, result)
    from . import position_contradictions
    if unit['input'].get('stage') == position_contradictions.STAGE:
        return position_contradictions.commit(db, unit, result)
    page = db.execute('SELECT * FROM pages WHERE id=%s', (unit['input']['pageId'],)).fetchone()
    current = db.execute('SELECT * FROM source_map_calibrations WHERE page_id=%s', (page['id'],)).fetchone()
    if result['calibration'].get('sketchFit') is not None or 'landmarksRead' in result['calibration']:
        # A sketch reading places the page; what the page prints was read before and stays with it.
        printed = {key: (current['calibration'] or {}).get(key) for key in PRINTED_KEYS} if current else {}
        result['calibration'] = {**result['calibration'], **{key: value for key, value in printed.items() if value}}
    located, reason = fit(result['calibration'], page['width'], page['height'], page, facing=facing_page(db, page), targets=known_targets(db, unit['version_id']))
    if unit['input'].get('stage') == REREAD_STAGE and not reread_is_better(db, page, located):
        receipt = {'calibrated': False, 'reason': 'not better than what the page has', 'provider': result['provider']}
        db.execute('UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL WHERE id=%s', (Jsonb(receipt), unit['id']))
        return receipt
    if not located and current and current['status'] == 'fitted':
        # A reading that cannot place the page never replaces one that did: a later printed-only reading
        # (no scale bar, one coordinate) once wiped working sketch fits, and every boulder on them lost its place.
        # But the frame it read stays with a page whose fit is only rough, whichever reading committed first (frame_kept).
        frame = frame_kept(current['calibration'], result['calibration'])
        if frame:
            db.execute('UPDATE source_map_calibrations SET calibration=calibration || %s WHERE page_id=%s', (Jsonb(frame), page['id']))
        receipt = {'calibrated': False, 'reason': reason, 'kept': 'the earlier fit of this page', 'provider': result['provider'],
                   **({'frameKept': sorted(frame)} if frame else {})}
        db.execute('UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL WHERE id=%s', (Jsonb(receipt), unit['id']))
        return receipt
    db.execute('''INSERT INTO source_map_calibrations(page_id,version_id,work_id,calibration,status,detail)
        VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT(page_id) DO UPDATE SET work_id=excluded.work_id,calibration=excluded.calibration,
        status=excluded.status,detail=excluded.detail,created_at=now()''',
        (page['id'], unit['version_id'], unit['id'], Jsonb(result['calibration']), 'fitted' if located else 'unusable',
         Jsonb({'reason': reason} if reason else {'method': located['method'], 'residualMetres': round(located['residual'], 1),
                                                  'controls': located['controls'], 'textAnchors': located['textAnchors']})))
    version = db.execute('SELECT * FROM versions WHERE id=%s', (unit['version_id'],)).fetchone()
    beside = printed_beside(db, version, page, result['calibration'])
    receipt = {'calibrated': bool(located), 'reason': reason, 'provider': result['provider'], 'printedBeside': len(beside)}
    db.execute('UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL WHERE id=%s', (Jsonb(receipt), unit['id']))
    return receipt


PRINTED_KEYS = ('controls', 'scaleBar', 'scaleBarMetres', 'north', 'continuesFacingPage', 'distanceLabels')
FRAME_KEYS = ('scaleBar', 'scaleBarMetres', 'north')


def frame_kept(current, reading):
    """The printed frame (scale bar, its metres, north arrow) a reading brings to a page whose fit is only rough: kept on the
    page whatever the commit order, the fit itself unchanged until a better one exists (sidecar-e7, 2026-11-22: a sketch's
    rough fit committed first made a later calibration reading's bar and north be dropped with it). {} when nothing to keep."""
    if ((current or {}).get('sketchFit') or {}).get('level') != 'rough':
        return {}
    return {key: reading[key] for key in FRAME_KEYS if (reading or {}).get(key) and not (current or {}).get(key)}


BESIDE_NOTE = 'Coordinates the guide prints beside this name.'


def printed_beside(db, version, page, calibration):
    """A coordinate pair printed with a boulder's name is that boulder's own position.

    The text layer misses most of them, so the page reading carries the name. It names the boulder
    drawn on this page with that name or label, or the one boulder of the source so named.
    """
    from climbing_ingest_worker.source_coordinates import parse_printed_coordinates
    from . import spatial
    stored = []
    for control in calibration.get('controls') or []:
        name = control.get('beside')
        if not name:
            continue
        parsed = parse_printed_coordinates(' '.join(control['coordinateText'].split()), datum='WGS84')
        if parsed['status'] != 'coordinate_candidate':
            continue
        found = db.execute("""SELECT e.key,e.kind FROM entities e WHERE e.version_id=%(version)s AND e.kind='boulder'
            AND EXISTS(SELECT 1 FROM facts n WHERE n.subject_key=e.key AND NOT n.superseded AND NOT n.removed
                AND ((n.field='name' AND jsonb_typeof(n.value)='string' AND regexp_replace(lower(n.value#>>'{}'),'[^a-z0-9]','','g')=%(plain)s)
                  OR (n.field='source_label' AND n.page_id=%(page)s AND lower(n.value#>>'{}')=lower(%(name)s))))
            ORDER BY EXISTS(SELECT 1 FROM facts m WHERE m.subject_key=e.key AND m.page_id=%(page)s AND m.field='map_position' AND NOT m.superseded AND NOT m.removed) DESC""",
            {'version': version['id'], 'plain': _plain(name), 'page': page['id'], 'name': name}).fetchall()
        on_page = [row for row in found if db.execute("SELECT 1 FROM facts WHERE subject_key=%s AND page_id=%s AND field='map_position' AND NOT superseded AND NOT removed LIMIT 1", (row['key'], page['id'])).fetchone()]
        target = on_page[0]['key'] if len(on_page) == 1 else (found[0]['key'] if len(found) == 1 else None)
        if not target or not db.execute('SELECT 1 FROM source_entity_bindings WHERE entity_key=%s', (target,)).fetchone():
            continue
        if db.execute("""SELECT 1 FROM facts WHERE subject_key=%s AND field='spatial_observation' AND value#>>'{raw,basis}'='printed_coordinates'
            AND value->>'role'='subject_position' AND NOT superseded AND NOT removed LIMIT 1""", (target,)).fetchone():
            continue
        raw = {'basis': 'printed_coordinates', 'role': 'subject_position', 'coordinateText': control['coordinateText'], 'sourceCrs': None, 'sourceDatum': None,
               'sourceAxisOrder': None, 'geometryText': None, 'precisionText': None, 'uncertaintyText': None, 'extentText': None, 'relativeLocation': None}
        subject = _subject(db, target)
        value = spatial.observation(raw, str(subject['source_subject_id']), 'boulder', str(subject['parent_subject_id']) if subject['parent_subject_id'] else None)
        if not (value.get('normalized') or {}).get('geometry'):
            continue
        citation = db.execute("""SELECT * FROM facts WHERE version_id=%s AND subject_key=%s AND NOT superseded AND NOT removed ORDER BY page_id=%s DESC,field='name' DESC LIMIT 1""",
                              (version['id'], target, page['id'])).fetchone()
        if citation:
            stored.append(_store(db, version, target, value, str(version['source_id']), citation, None, 'printed-beside:' + str(page['id']), note=BESIDE_NOTE))
    return stored


def reread_is_better(db, page, located):
    """A second reading replaces a page's fit only if it is more exact, so nothing can get worse."""
    if not located:
        return False
    current = db.execute('SELECT * FROM source_map_calibrations WHERE page_id=%s', (page['id'],)).fetchone()
    if not current or current['status'] != 'fitted':
        return True
    existing, _ = fit(current['calibration'], page['width'], page['height'], page, facing=facing_page(db, page), targets=known_targets(db, page['version_id']))
    return not existing or located['uncertainty'] < existing['uncertainty']


def reread_pages(db, version_id):
    """Pages known only roughly where the guide prints a coordinate: their scale bar and direction can place them."""
    return db.execute("""SELECT DISTINCT p.id AS page_id FROM pages p JOIN facts printed ON printed.page_id=p.id AND printed.version_id=p.version_id
            AND printed.field='spatial_observation' AND printed.value#>>'{raw,basis}'='printed_coordinates' AND NOT printed.superseded AND NOT printed.removed
        LEFT JOIN source_map_calibrations c ON c.page_id=p.id
        WHERE p.version_id=%(version)s AND (c.page_id IS NULL OR c.status<>'fitted' OR c.calibration#>>'{sketchFit,level}'='rough')
          AND EXISTS(SELECT 1 FROM facts m WHERE m.page_id=p.id AND m.field='map_position' AND m.subject_kind='boulder' AND NOT m.superseded AND NOT m.removed)
          AND NOT EXISTS(SELECT 1 FROM units u WHERE u.version_id=p.version_id AND u.input_key=%(key)s||':'||p.id::text)""",
        {'version': version_id, 'key': REREAD_VERSION}).fetchall()


def _subject(db, entity_key):
    return db.execute('''SELECT e.*,b.source_subject_id,parent.source_subject_id AS parent_subject_id FROM entities e
        JOIN source_entity_bindings b ON b.entity_key=e.key
        LEFT JOIN source_entity_bindings parent ON parent.entity_key=e.parent_key WHERE e.key=%s''', (entity_key,)).fetchone()


def _approved(db, version_id, subject_key):
    """Whether the subject's CURRENT reading carries an approval: on a current fact itself, or inherited by a re-read fact
    (inherited_decision_id). A superseded or removed fact's approval does not vouch for the current reading (ingestion
    quality, 2026-11-22: ~340 subjects lost approval by this, all retired identities: 0 person approvals, 0 current facts,
    0 inheritance gaps; sidecar-e7 approved). The current facts are read through facts_subject_current; the old join of
    any fact to its decisions was a seq scan of the whole facts heap whenever the subject had none (LIMIT-1 trap)."""
    return bool(db.execute('''SELECT 1 FROM facts f WHERE f.subject_key=%s AND f.version_id=%s AND NOT f.superseded AND NOT f.removed
        AND EXISTS(SELECT 1 FROM decisions d WHERE d.decision='approved' AND (d.fact_id=f.id OR d.id=f.inherited_decision_id))
        LIMIT 1''', (subject_key, version_id)).fetchone())


def _store(db, version, entity, value, source, citation_fact, unit_id, origin, note='Approximate position calculated from the source sketch map.'):
    subject = _subject(db, entity)
    value['subject'].update(sourceSubjectId=str(subject['source_subject_id']), kind=subject['kind'],
                            parentSourceSubjectId=str(subject['parent_subject_id']) if subject['parent_subject_id'] else None)
    from .reviewed_contract import validate_spatial
    validate_spatial(value)
    identifier = stable_id(version['id'], entity, RECIPE, origin)
    observation_id = fact_revisions.observation_id(db, source, str(subject['source_subject_id']), 'sketch-position:' + origin)
    found = db.execute('SELECT * FROM facts WHERE id=%s', (identifier,)).fetchone()
    kind = (db.execute('SELECT kind FROM entities WHERE key=%s', (entity,)).fetchone() or {}).get('kind')
    withdrawn = withdrawal_note(db, entity, kind, value)
    if withdrawn and (not found or found['removed']):
        # Withdrawn before it was ever stated, or still withdrawn: nothing new to say.
        if not found:
            db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,citation,
                fact_sha256,evidence_sha256,uncertain,verification_note,ready,recipe,removed) VALUES(%s,%s,%s,%s,%s,%s,%s,'spatial_observation',%s,%s,%s,%s,false,%s,true,%s,true)''',
                (identifier, version['id'], citation_fact['page_id'], unit_id or citation_fact['unit_id'], entity, subject['kind'], citation_fact['subject_name'], Jsonb(value),
                 Jsonb(citation_fact['citation']), stable_id(identifier, 'draft').replace('-', '') * 2, citation_fact['evidence_sha256'], withdrawn, RECIPE))
        return identifier
    if withdrawn:
        # Stated before, and this reading withdraws it: one retraction, not an update and a retraction.
        db.execute('UPDATE facts SET value=%s,subject_kind=%s,removed=true,verification_note=%s WHERE id=%s',
                   (Jsonb(value), subject['kind'], withdrawn, identifier))
        found = db.execute('SELECT * FROM facts WHERE id=%s', (identifier,)).fetchone()
        fact_revisions.materialize(db, {**found, 'removed': True, 'verification_note': withdrawn},
                                   subject_id=str(subject['source_subject_id']), observation=str(observation_id),
                                   visibility='PUBLIC', successor=True)
        return identifier
    if not found:
        db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,citation,
            fact_sha256,evidence_sha256,uncertain,verification_note,ready,recipe) VALUES(%s,%s,%s,%s,%s,%s,%s,'spatial_observation',%s,%s,%s,%s,false,%s,true,%s)''',
            (identifier, version['id'], citation_fact['page_id'], unit_id or citation_fact['unit_id'], entity, subject['kind'], citation_fact['subject_name'], Jsonb(value),
             Jsonb(citation_fact['citation']), stable_id(identifier, 'draft').replace('-', '') * 2, citation_fact['evidence_sha256'], note, RECIPE))
        found = db.execute('SELECT * FROM facts WHERE id=%s', (identifier,)).fetchone()
        fact_revisions.materialize(db, found, subject_id=str(subject['source_subject_id']), observation=str(observation_id), visibility='PUBLIC')
    elif found['value'] != value or found['removed'] or found['subject_kind'] != subject['kind']:
        # A better fit becomes a new revision. Rockdev's merge still keeps any local edit.
        # Entity refinement can also identify a place as a sector or boulder.
        # The envelope and the embedded observation must describe that same
        # current kind; prior approved payloads remain immutable predecessors.
        db.execute('UPDATE facts SET value=%s,subject_kind=%s,removed=false WHERE id=%s', (Jsonb(value), subject['kind'], identifier))
        found = db.execute('SELECT * FROM facts WHERE id=%s', (identifier,)).fetchone()
        fact_revisions.materialize(db, found, subject_id=str(subject['source_subject_id']), observation=str(observation_id),
                                   visibility='PUBLIC', successor=True)
    return identifier


def anchors_on_page(db, version_id, page_id, human=None):
    """Boulders the guide gives coordinates for that the same page marks: a map's own anchors, in page fractions.

    A boulder a person placed in the owner anchors by that point instead, whatever the guide prints for it.
    """
    rows = db.execute("""SELECT DISTINCT ON(m.subject_key) m.subject_key,m.value#>'{geometry,points}' AS points,o.value#>'{normalized,geometry,coordinates}' AS coordinates
        FROM facts m JOIN entities e ON e.key=m.subject_key
        JOIN facts o ON o.subject_key=m.subject_key AND o.field='spatial_observation' AND NOT o.superseded AND NOT o.removed
            AND o.value#>>'{raw,basis}' IN ('printed_coordinates','map_link') AND coalesce((o.value#>>'{positionalUncertainty,horizontalMetres}')::float8,0)<=60 AND o.value#>>'{normalized,geometry,type}'='Point'
        WHERE m.version_id=%s AND m.page_id=%s AND m.field='map_position' AND m.subject_kind='boulder' AND NOT m.superseded AND NOT m.removed
            AND m.value->>'label'=e.source_label ORDER BY m.subject_key,o.created_at DESC""", (version_id, page_id)).fetchall()
    anchors = {}
    for row in rows:
        points = row['points'] or []
        if points and row['coordinates']:
            anchors[row['subject_key']] = ((sum(p['x'] for p in points) / len(points), sum(p['y'] for p in points) / len(points)), tuple(row['coordinates']))
    if human is None:
        human = human_positions.anchors_on_page(db, version_id, page_id)
    anchors.update(human)
    return [anchors[key] for key in sorted(anchors)]


def _similarity(anchors, width, height):
    """Scale, rotation and shift from page to ground that best fit the anchors, and how far off each is."""
    latitude = sum(a[1][1] for a in anchors) / len(anchors)
    longitude = sum(a[1][0] for a in anchors) / len(anchors)
    east = lambda lon: (lon - longitude) * 111320 * math.cos(math.radians(latitude))
    north = lambda lat: (lat - latitude) * 110540
    points = [(a[0][0] * width, a[0][1] * height) for a in anchors]
    targets = [(east(a[1][0]), north(a[1][1])) for a in anchors]
    cx, cy = sum(p[0] for p in points) / len(points), sum(p[1] for p in points) / len(points)
    tx, ty = sum(t[0] for t in targets) / len(targets), sum(t[1] for t in targets) / len(targets)
    a = b = d = 0.0
    for (x, y), (e, n) in zip(points, targets):
        u, v = x - cx, -(y - cy)
        a += u * (e - tx) + v * (n - ty)
        b += u * (n - ty) - v * (e - tx)
        d += u * u + v * v
    if d == 0:
        return None
    a, b = a / d, b / d
    def to_ground(x, y):
        u, v = x * width - cx, -(y * height - cy)
        e, n = a * u - b * v + tx, b * u + a * v + ty
        return longitude + e / (111320 * math.cos(math.radians(latitude))), latitude + n / 110540
    return to_ground


def fit_from_anchors(anchors, width, height, metres_per_pixel=None):
    """A page fitted to the boulders the guide locates on it. Its error is measured by leaving each anchor out in turn.

    Guides are rarely perfectly to scale, so a fit a little off is kept with that error stated: it is
    still far better than knowing only which place the map is of.
    """
    if len(anchors) < 2:
        return None
    to_ground = _similarity(anchors, width, height)
    if not to_ground:
        return None
    # Two anchors can't check each other, so a wrong one shows only as a scale no map could have.
    across = _metres(to_ground(0, 0), to_ground(1, 1))
    if metres_per_pixel and not ANCHOR_SCALE_RANGE[0] <= across / math.hypot(width, height) / metres_per_pixel <= ANCHOR_SCALE_RANGE[1]:
        return None
    if across > WIDEST_MAP_METRES:
        return None
    errors = []
    for index, anchor in enumerate(anchors):
        others = anchors[:index] + anchors[index + 1:]
        without = _similarity(others, width, height) if len(others) >= 2 else None
        if without:
            lon, lat = without(*anchor[0])
            errors.append(_metres((lon, lat), anchor[1]))
    uncertainty = max(errors) if errors else TWO_ANCHORS_METRES
    if uncertainty > ANCHORED_LIMIT_METRES:
        return None
    return {'locate': to_ground, 'residual': uncertainty, 'method': f'{len(anchors)} boulders the guide locates on this map',
            'controls': len(anchors), 'textAnchors': 0, 'uncertainty': round(max(uncertainty, MINIMUM_UNCERTAINTY_METRES), 1)}


def located_markers(db, version):
    """Each boulder marker on a fitted map page, with where the fit puts it."""
    for row in db.execute('''SELECT c.*,p.width,p.height,p.geometry,p.number FROM source_map_calibrations c JOIN pages p ON p.id=c.page_id
        WHERE c.version_id=%s ORDER BY p.number''', (version['id'],)).fetchall():
        located = page_fit(db, row)[0]
        # A map's own anchors beat a fit that only knows which place the map is of. Two or more boulders
        # a person placed are controls too: they re-fit even a page its printed coordinates placed exactly.
        placed_by_hand = human_positions.anchors_on_page(db, version['id'], row['page_id'], metres=True)
        human = {key: anchor[:2] for key, anchor in placed_by_hand.items()}
        if len(human) >= 2 or not located or located['uncertainty'] > ANCHORED_LIMIT_METRES:
            anchors = anchors_on_page(db, version['id'], row['page_id'], human=human)
            anchored = fit_from_anchors(anchors, row['width'], row['height'])
            if anchored and human:
                anchored['method'] = f"{anchored['controls']} boulders located on this map, {len(human)} of them placed by hand"
            if not anchored and located and len(human) == 1 and len(anchors) == 1:
                (page, ground, metres), = placed_by_hand.values()
                anchored = reanchored(located, page, ground, metres)
            located = anchored or located
        if not located:
            continue
        markers = db.execute('''SELECT f.*,e.source_label FROM facts f JOIN entities e ON e.key=f.subject_key
            WHERE f.version_id=%s AND f.page_id=%s AND f.field='map_position' AND f.subject_kind='boulder'
            AND NOT f.superseded AND NOT f.removed ORDER BY f.id''', (version['id'], row['page_id'])).fetchall()
        for marker in markers:
            if marker['value'].get('label') != marker['source_label']:
                continue  # Numbered dots mark problems on the boulder, not the boulder itself.
            if marker['subject_key'] in human:
                continue  # A boulder a person placed is an anchor here; the fit never moves it.
            points = (marker['value'].get('geometry') or {}).get('points') or []
            if not points:
                continue
            x, y = sum(p['x'] for p in points) / len(points), sum(p['y'] for p in points) / len(points)
            lon, lat = located['locate'](x, y)
            yield marker, lon, lat, {**located, 'uncertainty': uncertainty_at(located, x, y)}, row


def located_sectors(db, version):
    """Each sector marked on a sketch placed by inference."""
    for row in db.execute('''SELECT c.*,p.width,p.height,p.geometry,p.number FROM source_map_calibrations c JOIN pages p ON p.id=c.page_id
        WHERE c.version_id=%s AND c.status='fitted' AND c.calibration ? 'sketchFit' ''', (version['id'],)).fetchall():
        located, _ = page_fit(db, row)
        if not located:
            continue
        for marker in db.execute('''SELECT * FROM facts WHERE version_id=%s AND page_id=%s AND field='map_position'
            AND subject_kind='sector' AND NOT superseded AND NOT removed ORDER BY id''', (version['id'], row['page_id'])).fetchall():
            points = (marker['value'].get('geometry') or {}).get('points') or []
            if points:
                yield marker, *located['locate'](sum(p['x'] for p in points) / len(points), sum(p['y'] for p in points) / len(points)), located, row


def best_marks(marks):
    """One stable position per subject, or a subject drawn twice is rewritten on every pass.

    The most exact page wins, and several marks on that page give their middle.
    """
    by_subject = {}
    for mark in marks:
        by_subject.setdefault(mark[0]['subject_key'], []).append(mark)
    for subject_key, found in sorted(by_subject.items()):
        found.sort(key=lambda item: (item[3]['uncertainty'], str(item[4]['page_id']), str(item[0]['id'])))
        best = [item for item in found if item[4]['page_id'] == found[0][4]['page_id']]
        yield (subject_key, best[0][0], sum(item[1] for item in best) / len(best), sum(item[2] for item in best) / len(best), best[0][3], best[0][4])


def rough_among_exact(members):
    """Retired: a nearby measured rock cannot relocate another rock."""
    return {}


def derive(db, version, preferred=(), eligible_subjects=None):
    """Turn fitted sketches into positions for boulders, then their sector and area."""
    source = str(version['source_id'])
    # One position per subject in a pass: the last one worked out. Storing the others would
    # revive what retract_replaced withdraws, over and over.
    chosen = {}
    placed = {}
    rough = {}

    def whereabouts(sector, lon, lat, located, marker, row):
        """The tightest rough anchor for a sector: where its page's sketch is anchored, and how sure that is."""
        if not sector or located['uncertainty'] > WHEREABOUTS_METRES or eligible_subjects is not None and sector not in eligible_subjects:
            return
        anchor = located.get('anchorPage')
        where = located['locate'](anchor['x'], anchor['y']) if anchor else (lon, lat)
        if sector not in rough or located['uncertainty'] < rough[sector][2]['uncertainty']:
            rough[sector] = (where[0], where[1], located, marker, row)
    for sector, marker, lon, lat, located, row in best_marks(located_sectors(db, version)):
        if eligible_subjects is not None and sector not in eligible_subjects:
            continue
        if located['uncertainty'] > PLACEABLE_METRES:
            whereabouts(sector, lon, lat, located, marker, row)
            continue
        placed[sector] = (lon, lat, located, marker, row)
        if _approved(db, version['id'], sector):
            chosen[sector] = (observation('', '', None, lon, lat, located['uncertainty'], located['method'], level=located.get('level', 'fitted')), marker, row['work_id'], 'landmark-sector')
    roughly = set()
    for subject_key, marker, lon, lat, located, row in best_marks(located_markers(db, version)):
        if eligible_subjects is not None and subject_key not in eligible_subjects:
            continue
        if located['uncertainty'] > WHEREABOUTS_METRES:
            continue
        if located['uncertainty'] > PLACEABLE_METRES:
            # The sketch hangs on a place, not on the ground: the boulders are still drawn in their
            # arrangement there, as sketch positions as wide as the doubt, and the sector gets its
            # whereabouts so the owner draws it the size of that doubt. Nothing here is a real position.
            sector = _sector_of(db, subject_key)
            whereabouts(sector, lon, lat, located, marker, row)
            if sector:
                roughly.add(sector)
        placed[subject_key] = (lon, lat, located, marker, row)
        if _approved(db, version['id'], subject_key):
            value = observation('', '', None, lon, lat, located['uncertainty'], located['method'], level=located.get('level', 'fitted'))
            chosen[subject_key] = (value, marker, row['work_id'], 'boulder:' + str(row['page_id']))
    # A container sits at the middle of its located children, and a sector covers them.
    for level in ('sector', 'area'):
        groups = {}
        for key, item in list(placed.items()):
            entity = db.execute('SELECT parent_key FROM entities WHERE key=%s', (key,)).fetchone()
            parent = entity and entity['parent_key']
            if parent and (eligible_subjects is None or parent in eligible_subjects) and db.execute('SELECT kind FROM entities WHERE key=%s', (parent,)).fetchone()['kind'] == level:
                groups.setdefault(parent, []).append(item)
        for parent, items in groups.items():
            lon, lat = sum(i[0] for i in items) / len(items), sum(i[1] for i in items) / len(items)
            first = items[0]
            placed[parent] = (lon, lat, first[2], first[3], first[4])
            if not _approved(db, version['id'], parent):
                continue
            # A container's place comes from children placed exactly, when any are; rough ones only when nothing else is.
            exact = [i for i in items if i[2].get('level', 'fitted') != 'rough'] or items
            lon, lat = sum(i[0] for i in exact) / len(exact), sum(i[1] for i in exact) / len(exact)
            first = exact[0]
            placed[parent] = (lon, lat, first[2], first[3], first[4])
            # The owner draws a container's outline from its boulders itself; a hull delivered as evidence would outlive them.
            value = observation('', '', None, lon, lat, max(i[2]['uncertainty'] for i in exact), first[2]['method'], level=first[2].get('level', 'fitted'))
            citation = db.execute('''SELECT * FROM facts WHERE version_id=%s AND subject_key=%s AND NOT superseded AND NOT removed
                ORDER BY field='name' DESC LIMIT 1''', (version['id'], parent)).fetchone() or first[3]
            chosen[parent] = (value, citation, first[4]['work_id'], level)
    # A sector whose boulders the sketch cannot place still gets its whereabouts: the anchor the
    # sketch hangs from and how far that may be off, for the owner to draw as a search area.
    for sector, (lon, lat, located, marker, row) in sorted(rough.items()):
        if (sector in placed and sector not in roughly) or not _approved(db, version['id'], sector) or _placed_descendant(db, sector):
            continue
        chosen[sector] = (observation('', '', None, lon, lat, located['uncertainty'], located['method'], level='rough', role='area_reference'),
                          marker, row['work_id'], 'whereabouts')
    # Linked-map positions already won this pass. Do not materialize a losing
    # sketch only to retract it again: that would create an endless stream of
    # identical withdrawals and new canonical revisions.
    preferred_subjects = {row['subject_key'] for row in db.execute(
        'SELECT subject_key FROM facts WHERE version_id=%s AND id=ANY(%s::uuid[])',
        (version['id'], list(preferred))).fetchall()} if preferred else set()
    created = [_store(db, version, key, value, source, citation, unit, origin)
               for key, (value, citation, unit, origin) in chosen.items() if key not in preferred_subjects]
    return created


def _sector_of(db, key):
    """The sector a marked subject belongs to, up the producer's own index."""
    for _ in range(6):
        row = db.execute('SELECT kind,parent_key FROM entities WHERE key=%s', (key,)).fetchone()
        if not row:
            return None
        if row['kind'] == 'sector':
            return key
        key = row['parent_key']
        if not key:
            return None
    return None


def _placed_descendant(db, sector):
    return placed_boulder_under(db, sector)


REREAD_STAGE, REREAD_VERSION = 'reread', 'reread-v1'
# How far off a fit to a map's own anchors may be, and what two anchors alone are taken to be good to.
ANCHORED_LIMIT_METRES, TWO_ANCHORS_METRES = 150.0, 40.0
# A fit's scale may differ from a printed bar by this much, and no one map spans further than this.
ANCHOR_SCALE_RANGE, WIDEST_MAP_METRES = (0.5, 2.0), 5000.0
# A climb appears at its boulder, so it only needs its own position when it has no parent to appear at.
FOLLOWS_PARENT = ('problem', 'route', 'pitch')
FILLED_IN = 'its own place'
REPLACED = 'A better position replaced this one.'
UNPLACEABLE = 'The sketch hangs on nothing closer than a town; this position says nothing about where it is.'
STALE_CONTAINER = 'Nothing in this container is placed any more; its calculated position went with its boulders.'
STALE_WHEREABOUTS = 'A boulder of this sector is placed now; its rough whereabouts are no longer needed.'
from .position_contradictions import CORRECTED  # noqa: E402  A re-read printed coordinate replaced it.
EXACT_METRES, ROUGH_METRES, BESIDE_EXACT_METRES = 100.0, 1000.0, 300.0
LEFTOVER = 'Nothing in this source is in this sector.'
# A subject nothing ties to a place is taken to be in a sector this close.
NEAR_A_SECTOR_METRES = 300.0


def known_positions(db, version_id):
    """Every subject already placed in this source, with how exact that is."""
    # A position filled in from a parent is worked out again, so it follows a better parent.
    return {row['subject_key']: (*row['value']['normalized']['geometry']['coordinates'],
                                 (row['value'].get('positionalUncertainty') or {}).get('horizontalMetres') or 500.0)
            for row in db.execute("""SELECT subject_key,value FROM facts WHERE version_id=%s AND field='spatial_observation'
                AND NOT superseded AND NOT removed AND value#>>'{normalized,geometry,type}'='Point'
                AND coalesce(value#>>'{normalization,operation}','') NOT LIKE %s ORDER BY created_at,id""", (version_id, '%' + FILLED_IN + '%')).fetchall()}


def source_anchor(db, version, known):
    """Where this source is, however roughly, for a subject nothing else can place."""
    if known:
        points = list(known.values())
        lon, lat = sum(p[0] for p in points) / len(points), sum(p[1] for p in points) / len(points)
        reach = max(math.hypot((p[0] - lon) * 111320 * math.cos(math.radians(lat)), (p[1] - lat) * 110540) for p in points)
        return lon, lat, max(reach, 500.0), 'the other places this source locates'
    row = db.execute("""SELECT calibration->'localityPlace' AS place FROM source_map_calibrations WHERE version_id=%s
        AND calibration ? 'localityPlace' ORDER BY created_at DESC LIMIT 1""", (version['id'],)).fetchone()
    if row:
        place = row['place']
        return place['longitude'], place['latitude'], place['uncertainty'], 'the place the source names, ' + place['name']
    return None


def approved_here(alias):
    """SQL: this fact has an approval, read through decisions' fact index one fact at a time (OFFSET 0 keeps the probe).

    Joined to a version's facts, decisions was hashed whole: every per-version read of the positions pass did one seq
    scan of ~268k decisions, ~211 MB from disk (26,375 pages for Cabo's unplaced_subjects, 634 ms; 900 pages, 144 ms
    probed, same rows), and a pass over ~57 versions read ~12 GB: the 84-100 scans/min bursts of 2026-11-21 (b9, trapped
    by ingestion speed at 23:54 and 23:56, +57 scans in one 0.5 s sample, measured per function on live)."""
    return f"EXISTS(SELECT 1 FROM (SELECT 1 FROM decisions d WHERE d.fact_id={alias}.id AND d.decision='approved' OFFSET 0) approved)"


def unplaced_subjects(db, version_id, known):
    """Approved subjects that would otherwise be on the list and not on the map."""
    # Each fact's decisions by its index (APPROVED_HERE): joined, the planner read all ~268k decisions from disk per call.
    rows = db.execute(f"""SELECT DISTINCT e.key,e.kind,e.parent_key FROM facts f JOIN entities e ON e.key=f.subject_key
        WHERE f.version_id=%s AND NOT f.superseded AND NOT f.removed AND {approved_here('f')}
        ORDER BY e.key""", (version_id,)).fetchall()
    approved = {row['key']: row for row in rows}
    def appears_at(key):
        seen = set()
        while key in approved and key not in seen:
            if key in known:
                return known[key]
            seen.add(key)
            key = approved[key]['parent_key']
        return None
    out = []
    for row in rows:
        if row['key'] in known:
            continue
        parent = appears_at(row['parent_key']) if row['parent_key'] else None
        if row['kind'] in FOLLOWS_PARENT and row['parent_key'] in approved:
            continue
        out.append((row, parent))
    return out


def settled(db, version, entity, longitude, latitude, uncertainty):
    """A filled-in position stays put unless its anchor has really moved.

    It is only known to within its uncertainty, so a small change is not news, and
    writing it would send a new revision through RockDB and Rockdev on every pass.
    """
    found = db.execute('''SELECT value FROM facts WHERE id=%s AND NOT superseded AND NOT removed''',
                       (stable_id(version['id'], entity, RECIPE, 'inferred'),)).fetchone()
    point = (found and found['value'].get('normalized') or {}).get('geometry', {}).get('coordinates') if found else None
    if not point:
        return False
    moved = math.hypot((point[0] - longitude) * 111320 * math.cos(math.radians(latitude)), (point[1] - latitude) * 110540)
    return moved <= max(float(uncertainty) * 0.25, 50.0)


def fill_unplaced(db, version, placed):
    """Retired: unknown positions stay unknown, including after processing completes."""
    return []


def retract_replaced(db, version, stored, eligible_subjects=None):
    """A subject has one calculated position: the one this pass chose.

    A position worked out from another page, or from an earlier reading of the map, otherwise
    stays current everywhere and can sit kilometres from where the subject now is.
    Returns the retractions still to be delivered.
    """
    if stored:
        keys = {str(row['id']): row['subject_key'] for row in db.execute('SELECT id,subject_key FROM facts WHERE id=ANY(%s::uuid[])', (stored,)).fetchall()}
        chosen = {keys[str(identifier)]: str(identifier) for identifier in stored}
        for fact in db.execute('''SELECT f.*,r.observation_id,r.payload->>'sourceSubjectId' AS source_subject_id FROM facts f
            JOIN source_fact_revisions r ON r.id=f.delivery_revision_id
            WHERE f.version_id=%s AND f.field='spatial_observation' AND f.recipe=%s AND NOT f.removed AND NOT f.superseded
            AND f.subject_key=ANY(%s) AND NOT f.id=ANY(%s::uuid[])''',
                (version['id'], RECIPE, list(chosen), list(chosen.values()))).fetchall():
            db.execute('UPDATE facts SET removed=true,verification_note=%s WHERE id=%s', (REPLACED, fact['id']))
            fact_revisions.materialize(db, {**fact, 'removed': True, 'verification_note': REPLACED}, subject_id=fact['source_subject_id'],
                                       observation=str(fact['observation_id']), visibility='PUBLIC', successor=True)
    return db.execute('''SELECT f.* FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id AND r.sha256=f.fact_sha256
        WHERE f.version_id=%s AND f.removed AND f.verification_note=ANY(%s) AND r.previous_revision_id IS NOT NULL
        AND (%s::text[] IS NULL OR f.subject_key=ANY(%s::text[]))
        AND EXISTS(SELECT 1 FROM source_fact_revisions prior JOIN decisions d ON d.fact_id=prior.fact_id
            AND d.fact_sha256=prior.sha256 AND d.decision='approved'
            WHERE prior.observation_id=r.observation_id AND prior.revision<r.revision)
        AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id AND d.fact_sha256=f.fact_sha256) ORDER BY f.id LIMIT %s''',
        (version['id'], [REPLACED, LEFTOVER, UNPLACEABLE, STALE_CONTAINER, STALE_WHEREABOUTS, CORRECTED],
         list(eligible_subjects) if eligible_subjects is not None else None, list(eligible_subjects) if eligible_subjects is not None else None, BATCH)).fetchall()


def placed_boulder_under(db, container_key, within=PLACEABLE_METRES):
    """Whether any boulder under this container, at any depth, has a current position good to within the limit."""
    return bool(db.execute('''WITH RECURSIVE under(key) AS (SELECT key FROM entities WHERE parent_key=%s
            UNION SELECT e.key FROM entities e JOIN under u ON e.parent_key=u.key)
        SELECT 1 FROM under u JOIN entities e ON e.key=u.key AND e.kind='boulder'
        JOIN facts o ON o.subject_key=e.key AND o.field='spatial_observation' AND NOT o.removed AND NOT o.superseded
            AND o.value#>>'{normalized,geometry,type}'='Point'
            AND coalesce((o.value#>>'{positionalUncertainty,horizontalMetres}')::float8,0)<=%s LIMIT 1''',
        (container_key, within)).fetchone())


def withdrawal_note(db, subject_key, entity_kind, value):
    """Why a calculated position cannot stand, or None. One rule for storing and withdrawing:
    a position stored only to be withdrawn in the same pass forked its revision history every
    pass (two revisions of one number) and stuck the source's deliveries (2026-11-08)."""
    metres = ((value.get('positionalUncertainty') or {}).get('horizontalMetres')) or 0.0
    if WHEREABOUTS in ((value.get('normalization') or {}).get('warnings') or []):
        return STALE_WHEREABOUTS if placed_boulder_under(db, subject_key) else None
    if metres > WHEREABOUTS_METRES:
        return UNPLACEABLE
    if entity_kind in ('sector', 'area') and not placed_boulder_under(db, subject_key, WHEREABOUTS_METRES):
        return STALE_CONTAINER
    return None


def retract_unplaceable(db, version):
    """Withdraw calculated positions the sketch cannot vouch for.

    A sketch anchored no closer than WHEREABOUTS_METRES says nothing about where a boulder is, so
    such a position is withdrawn and the boulder is listed unplaced. Rougher-than-PLACEABLE_METRES
    positions stay as sketch positions the size of their doubt: drawn, never trusted. A sector or
    area placed only from its boulders loses that position when none of them is placed any more,
    so a calculated marker never outlives the boulders it was worked out from.
    """
    withdrawn = []
    for fact in db.execute('''SELECT f.*,r.observation_id,r.payload->>'sourceSubjectId' AS source_subject_id,e.kind AS entity_kind FROM facts f
        JOIN source_fact_revisions r ON r.id=f.delivery_revision_id JOIN entities e ON e.key=f.subject_key
        WHERE f.version_id=%s AND f.field='spatial_observation' AND f.recipe=%s AND NOT f.removed AND NOT f.superseded
        ORDER BY f.id''', (version['id'], RECIPE)).fetchall():
        note = withdrawal_note(db, fact['subject_key'], fact['entity_kind'], fact['value'])
        if note is None:
            continue
        db.execute('UPDATE facts SET removed=true,verification_note=%s WHERE id=%s', (note, fact['id']))
        fact_revisions.materialize(db, {**fact, 'removed': True, 'verification_note': note}, subject_id=fact['source_subject_id'],
                                   observation=str(fact['observation_id']), visibility='PUBLIC', successor=True)
        withdrawn.append(str(fact['id']))
    return withdrawn


def adopt_into_sectors(db, version):
    """Retired: distance cannot establish a source parent."""
    return []


def state_current_parents(db, version):
    """Retired: the mutable display index is not new source evidence."""
    return []


def keep_marked_boulders(db, version):
    """What the map marks as a boulder stays one, even if a reading grouped its rocks into a sector.

    Rockdev cannot change what a record is, so a change like that left the two apps disagreeing.
    A record with a named boulder or a sector inside it really is a group, and stays as it is.
    """
    rows = db.execute("""SELECT e.*,o.id AS subject_id FROM entities e JOIN source_entity_bindings b ON b.entity_key=e.key
        JOIN source_subject_identities o ON o.id=b.source_subject_id
        WHERE e.version_id=%(version)s AND e.kind='sector'
        AND EXISTS(SELECT 1 FROM facts f WHERE f.subject_key=e.key AND f.field='map_position' AND f.subject_kind='boulder' AND NOT f.superseded AND NOT f.removed)
        AND NOT EXISTS(SELECT 1 FROM facts f WHERE f.subject_key=e.key AND f.field='map_position' AND f.subject_kind='sector' AND NOT f.superseded AND NOT f.removed)
        AND NOT EXISTS(SELECT 1 FROM entities child WHERE child.parent_key=e.key AND (child.kind='sector' OR (child.kind='boulder' AND EXISTS(
            SELECT 1 FROM facts named WHERE named.subject_key=child.key AND named.field='name' AND NOT named.superseded AND NOT named.removed))))""",
        {'version': version['id']}).fetchall()
    changed = []
    for entity in rows:
        db.execute("UPDATE entities SET kind='boulder' WHERE key=%s", (entity['key'],))
        for fact in db.execute("""SELECT f.*,r.observation_id FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id
            WHERE f.subject_key=%s AND f.subject_kind<>'boulder' AND NOT f.superseded AND NOT f.removed""", (entity['key'],)).fetchall():
            value = fact['value']
            if isinstance(value, dict) and isinstance(value.get('subject'), dict):
                value = {**value, 'subject': {**value['subject'], 'kind': 'boulder'}}
            db.execute('UPDATE facts SET subject_kind=%s,value=%s WHERE id=%s', ('boulder', Jsonb(value), fact['id']))
            fact_revisions.materialize(db, {**fact, 'subject_kind': 'boulder', 'value': value}, subject_id=str(entity['subject_id']),
                                       observation=str(fact['observation_id']), visibility='PUBLIC', successor=True, reason='the map marks a boulder')
            changed.append(str(fact['id']))
    return changed


def adopt_orphans(db, version):
    """Retired: organizational context belongs to RockExplorer, not source facts."""
    return []


def _metres(a, b):
    return math.hypot((a[0] - b[0]) * 111320 * math.cos(math.radians(a[1])), (a[1] - b[1]) * 110540)


def withdraw_empty_sectors(db, version):
    """A sector left with no name of its own and nothing in it is a leftover of an earlier reading, not a place."""
    for fact in db.execute("""SELECT f.*,r.observation_id,r.payload->>'sourceSubjectId' AS source_subject_id FROM facts f
        JOIN source_fact_revisions r ON r.id=f.delivery_revision_id JOIN entities e ON e.key=f.subject_key
        WHERE f.version_id=%(version)s AND e.kind='sector' AND NOT f.superseded AND NOT f.removed
        AND NOT EXISTS(SELECT 1 FROM entities child WHERE child.parent_key=e.key)
        AND NOT EXISTS(SELECT 1 FROM facts other WHERE other.version_id=f.version_id AND other.subject_key=e.key AND NOT other.superseded AND NOT other.removed
            AND other.field NOT IN ('spatial_observation','subject_relation'))""", {'version': version['id']}).fetchall():
        db.execute('UPDATE facts SET removed=true,verification_note=%s WHERE id=%s', (LEFTOVER, fact['id']))
        fact_revisions.materialize(db, {**fact, 'removed': True, 'verification_note': LEFTOVER}, subject_id=fact['source_subject_id'],
                                   observation=str(fact['observation_id']), visibility='PUBLIC', successor=True)


def open_placement_work(db, version_id):
    return bool(db.execute("""SELECT 1 FROM units WHERE version_id=%s AND kind='map_calibration' AND receipt IS NULL LIMIT 1""", (version_id,)).fetchone())


def sketch_pages(db, version_id):
    """Map pages whose markers have no position because the page prints no usable coordinates."""
    from .sketch_inference import READING_VERSION, UNIT_VERSION, _guide_positions, _name, shared_names
    # A map placed by a name the guide shares between places was placed nowhere in particular.
    rows = _guide_positions(db, version_id)
    shared = shared_names(rows)
    ambiguous = sorted({row['subject_name'] for row in rows if row['subject_name'] and _name(row['subject_name']) in shared})
    return db.execute("""SELECT DISTINCT f.page_id FROM facts f LEFT JOIN source_map_calibrations c ON c.page_id=f.page_id
        WHERE f.version_id=%(version)s AND f.field='map_position' AND f.subject_kind IN ('boulder','sector') AND NOT f.superseded AND NOT f.removed
        AND (c.page_id IS NULL AND f.subject_kind='sector' OR c.status='unusable' AND c.detail->>'reason'<>'not_a_map' OR c.calibration ? 'landmarks'
             OR c.calibration ? 'sketchFit' AND coalesce((c.calibration->>'readingVersion')::int,1)<%(reading)s
             OR c.calibration#>'{sketchFit,matched}' ?| %(ambiguous)s)
        AND NOT EXISTS(SELECT 1 FROM units u WHERE u.version_id=f.version_id AND u.kind='map_calibration' AND u.receipt IS NULL AND u.input->>'pageId'=f.page_id::text)
        AND NOT EXISTS(SELECT 1 FROM units u WHERE u.version_id=f.version_id AND u.input_key=%(version_key)s||':'||f.page_id::text)
        AND (c.calibration ? 'sketchFit' OR NOT EXISTS(SELECT 1 FROM facts placed WHERE placed.version_id=f.version_id AND placed.subject_key=f.subject_key
            AND placed.field='spatial_observation' AND NOT placed.superseded AND NOT placed.removed AND placed.value#>>'{normalized,geometry,type}'='Point'))""",
        {'version': version_id, 'version_key': UNIT_VERSION, 'reading': READING_VERSION, 'ambiguous': ambiguous}).fetchall()


RESTORE_VERSION = 'sketch-restore-v1'


def lost_sketch_pages(db, version_id):
    """Pages a sketch reading had placed, whose fit a later printed-only reading replaced with nothing.

    The fit itself was not kept, so the page is read as a sketch once more, anchored on what it prints."""
    return db.execute("""SELECT c.page_id FROM source_map_calibrations c WHERE c.version_id=%(version)s AND c.status='unusable'
        AND NOT c.calibration ? 'sketchFit'
        AND EXISTS(SELECT 1 FROM units u WHERE u.version_id=c.version_id AND u.kind='map_calibration' AND u.input->>'pageId'=c.page_id::text
            AND u.input->>'stage'='sketch' AND (u.receipt->>'calibrated')::boolean)
        AND NOT EXISTS(SELECT 1 FROM units u WHERE u.version_id=c.version_id AND u.kind='map_calibration' AND u.receipt IS NULL
            AND u.input->>'pageId'=c.page_id::text)
        AND NOT EXISTS(SELECT 1 FROM units u WHERE u.version_id=c.version_id AND u.input_key=%(key)s||':'||c.page_id::text)
        ORDER BY c.page_id""", {'version': version_id, 'key': RESTORE_VERSION}).fetchall()


def locality_page(db, version):
    """A page for working out where a source is, when subjects need it and nothing says yet."""
    known = known_positions(db, version['id'])
    if known or not unplaced_subjects(db, version['id'], known) or source_anchor(db, version, known):
        return None
    if db.execute("""SELECT 1 FROM units WHERE version_id=%s AND kind='map_calibration' AND (input_key LIKE 'sketch-%%' OR receipt IS NULL) LIMIT 1""",
                  (version['id'],)).fetchone():
        return None
    return db.execute('SELECT id AS page_id FROM pages WHERE version_id=%s ORDER BY number LIMIT 1', (version['id'],)).fetchone()


def pending_system_facts(db, version_id, eligible_subjects=None):
    """Located facts with no decision whose subject a person has already approved something for."""
    return db.execute('''SELECT f.* FROM facts f WHERE f.version_id=%s AND f.field='spatial_observation' AND f.ready
        AND (%s::text[] IS NULL OR f.subject_key=ANY(%s::text[]))
        AND NOT f.superseded AND NOT f.removed AND f.delivery_revision_id IS NOT NULL AND f.value->'normalized'<>'null'::jsonb
        AND NOT EXISTS(SELECT 1 FROM (SELECT 1 FROM decisions d WHERE d.fact_id=f.id AND d.fact_sha256=f.fact_sha256 OFFSET 0) decided)
        AND EXISTS(SELECT 1 FROM facts other WHERE other.version_id=f.version_id
            AND other.subject_key=f.subject_key AND '''+approved_here('other')+''') ORDER BY f.id LIMIT %s''', (version_id, list(eligible_subjects) if eligible_subjects is not None else None,
            list(eligible_subjects) if eligible_subjects is not None else None, BATCH)).fetchall()


def deliver(db, version, facts, reason):
    """Record and queue one automatic delivery. No person approved these exact revisions."""
    if not facts:
        return None
    from .reviewed_contract import validate_envelope
    # Older sources record no uploader; the person who approved its facts stands in. A reviewer whose authority ended
    # (retired_reviewers) stands in only when no current decider and no uploader exists: Cabo da Roca's every human
    # decision came from six retired cohort accounts and it records no uploader (2026-11-20), and its deliveries never
    # stop for that. That case is audited once per version and actor; the real fix is a service submitter (contract).
    stand_in = db.execute('''SELECT coalesce((SELECT d.actor_id FROM facts f CROSS JOIN LATERAL (SELECT d.actor_id,d.created_at
            FROM decisions d WHERE d.fact_id=f.id AND d.note NOT LIKE 'Automatic:%%'
            AND NOT EXISTS(SELECT 1 FROM retired_reviewers rr WHERE rr.user_id=d.actor_id) OFFSET 0) d
            WHERE f.version_id=%(version)s ORDER BY d.created_at DESC LIMIT 1),
        (SELECT actor_id FROM sources WHERE id=%(source)s)) AS actor''',
        {'version': version['id'], 'source': version['source_id']}).fetchone()
    actor = stand_in['actor']
    # The newest decider, retired or not, is read only when no current one or uploader exists (a second scan of the
    # version's decisions on every automatic delivery otherwise, ingestion speed 2026-11-20).
    newest = db.execute('''SELECT d.actor_id FROM facts f CROSS JOIN LATERAL (SELECT d.actor_id,d.created_at FROM decisions d
            WHERE d.fact_id=f.id AND d.note NOT LIKE 'Automatic:%%' OFFSET 0) d
            WHERE f.version_id=%s ORDER BY d.created_at DESC LIMIT 1''',
        (version['id'],)).fetchone() if actor is None else None
    if actor is None and newest and newest.get('actor_id') is not None:
        actor = newest['actor_id']
        if not db.execute('''SELECT 1 FROM audit WHERE resource_id=%s AND action='facts.stand_in_retired'
                AND details->>'actor'=%s LIMIT 1''', (version['id'], str(actor))).fetchone():
            audit(db, None, 'facts.stand_in_retired', version['id'],
                  {'actor': str(actor), 'reason': 'stand-in: no current decider or uploader'})
    if actor is None:
        # Nobody has uploaded or approved this source, so nothing of it has left: its current facts go when it is published.
        return None
    actor = str(actor)
    source = str(version['source_id'])
    request_id = stable_id(version['id'], 'system-delivery', reason, *sorted(str(f['fact_sha256']) for f in facts))
    if db.execute('SELECT 1 FROM decision_requests WHERE id=%s', (request_id,)).fetchone():
        return request_id
    facts = fact_revisions.chain_system_facts(db, facts)
    request_id = stable_id(version['id'], 'system-delivery', reason, *sorted(str(f['fact_sha256']) for f in facts))
    if db.execute('SELECT 1 FROM decision_requests WHERE id=%s', (request_id,)).fetchone():
        return request_id
    items = []
    for fact in facts:
        revision = fact_revisions.exact_revision(db, fact)
        items.append({**revision['payload'], 'factSha256': revision['sha256'],
                      'approval': {'id': stable_id(request_id, str(fact['id'])), 'actorUserId': actor, 'documentId': str(version['id']),
                                   'factSha256': revision['sha256'], 'evidenceSha256': fact['evidence_sha256'], 'kind': 'system_derivation'}})
    payload = {'schemaVersion': 2, 'contract': 'rockingest.approved-facts.v2', 'sourceSystem': 'CLIMBING_INGEST', 'sourceId': source,
               'sourceDocumentId': str(version['id']), 'ingestionRunId': str(version['id']), 'sourceSha256': version['sha256'],
               'idempotencyKey': request_id, 'submittedByUserId': actor, 'facts': items}
    validate_envelope(payload)
    sha = fact_revisions.wire_digest(payload)
    authorization = stable_id(request_id, 'system-authorization')
    db.execute('''INSERT INTO decision_requests(id,source_id,actor_id,input_sha256,input,payload,payload_sha256,state,authorization_id)
        VALUES(%s,%s,%s,%s,%s,%s,%s,'committed',%s)''',
        (request_id, source, actor, sha, Jsonb({'system': reason}), Jsonb(payload), sha, authorization))
    db.execute("INSERT INTO deliveries(id,version_id,payload,payload_sha256,authorization_id,workflow_id,state) VALUES(%s,%s,%s,%s,%s,%s,'reviewed')",
               (request_id, version['id'], Jsonb(payload), sha, authorization, f'deliver:{request_id}:0'))

    for fact, item in zip(facts, items, strict=True):
        db.execute('''INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value,note)
            VALUES(%s,%s,%s,%s,'approved',%s,%s,%s,%s) ON CONFLICT DO NOTHING''',
            (stable_id(request_id, str(fact['id'])), request_id, fact['id'], actor, fact['fact_sha256'], fact['evidence_sha256'],
             Jsonb(item['value']), 'Automatic: ' + reason))
    from .climb_assembly import request as request_assembly
    request_assembly(db, version['id'],subjects=sorted({item['sourceSubjectId'] for item in items}))
    audit(db, None, 'facts.system_reviewed', version['source_id'], {'requestId': request_id, 'count': len(facts), 'reason': reason,
                                                                     'humanApprovalCreated': False})
    return request_id


# A finished source's positions are derived again once something of its own changed or a person's
# corrected point in the owner did, or at the latest after this many seconds; that safety net covers
# sibling sources, guides and time-based dues (calibration retries are dispatched on every pass). 2026-11-08: every pass re-derived every finished source (~20 s of database
# work every 25 s) because any fact written by a source still being read woke the whole pass.
POSITIONS_RECHECK_SECONDS = 1800
# Every version's forced recheck fell due in the same minute after a restart: the whole catalogue re-derived at once every
# 30 min (2026-11-22 11:18 and 11:47, the database reading ~7 GB/min). Each version's clock is offset by up to
# RECHECK_SPREAD_SECONDS (fixed per version), and at most RECHECKS_PER_PASS rechecks that only their age forces run per pass.
RECHECK_SPREAD_SECONDS = 900
RECHECKS_PER_PASS = 3
# A restart empties _positions_checked and the token cache, so the first pass re-derived every current version at once
# (2026-11-22 12:02-12:09 after 19e's deploy: ~7 min at slice io avg60 ~5, as after each of the day's deploys). At most
# FIRST_CHECKS_PER_PASS versions get their first full pass (and their token) per pass, sources still being read first; the
# rest keep their stored positions and their calibration dispatch until their turn (sidecar-e7, 19f, 2026-11-22).
FIRST_CHECKS_PER_PASS = 20
_seen = set()  # versions given a full pass since this process started; a re-read (wake_more, a failure) is not a first


def recheck_offset(key, seconds=RECHECK_SPREAD_SECONDS):
    """A fixed per-version offset in [0, seconds): the same version always gets the same one."""
    import zlib
    return zlib.crc32(str(key).encode()) % max(1, int(seconds))
# People's corrected points live in the owner, outside the token: they are read again at most this often
# (one request per source, as the old five-minute re-derive made), and a change derives the source at once.
HUMAN_RECHECK_SECONDS = 300
_positions_checked = {}
_human_seen = {}


def _human_digest(db, version_id):
    """A digest of the corrected points the owner holds for this source, refreshed at most every HUMAN_RECHECK_SECONDS."""
    import hashlib
    import json
    from . import human_positions
    key, now = str(version_id), time.monotonic()
    seen = _human_seen.get(key)
    if seen and now - seen[0] < HUMAN_RECHECK_SECONDS:
        return seen[1]
    found = human_positions.corrected(db, version_id)
    digest = hashlib.sha256(json.dumps(found, sort_keys=True, default=str).encode()).hexdigest()
    _human_seen[key] = (now, digest)
    return digest


# Map stages that call no model, and the queue each runs on instead of the paid inference slots.
# QR decoding is CPU work for the heavy capture worker, which runs the same engine image. A facility's address
# lookup is network work at Nominatim's one request a second (facility_reading.geocode): it must not hold one of
# the two inference slots for minutes (ingestion speed, train 2).
# Reading a version's map links (source_map_links) parses its captured originals: no model either. Gated as AI
# work, 32 of 34 such units waited undispatched behind the source order after train 1 (2026-11-19).
NO_MODEL_STAGES = {'map_qr': 'capture', 'facility_geocode': 'capture', 'map_links': 'capture', 'sector_access_geocode': 'capture'}


def calls_a_model(unit):
    """Whether a unit's work is a model call, so that the AI fences (source order, host admission) apply to it."""
    return not (unit['kind'] == 'map_calibration' and (unit.get('input') or {}).get('stage') in NO_MODEL_STAGES)


def dispatch_calibration(db, unit_id):
    """Apply source order before map work occupies the inference queue.

    Otherwise later maps occupy the inference queue only to defer at the paid
    call fence, repeatedly hiding free slots from the older source's scheduler.
    A deferred unit remains ready with its original input and attempt. Map work
    that calls no model takes no inference slot and waits for no source's turn.
    """
    from .source_inference_order import blocked
    if db.execute('SELECT paused FROM settings WHERE id=1').fetchone()['paused']:
        return False
    unit = db.execute('''SELECT u.id,u.version_id,u.kind,u.attempt,u.input FROM units u
        JOIN versions v ON v.id=u.version_id JOIN sources s ON s.id=v.source_id
        WHERE u.id=%s AND u.kind='map_calibration' AND v.current AND s.retired_at IS NULL
        AND u.receipt IS NULL AND u.workflow_id IS NULL AND (u.retry_at IS NULL OR u.retry_at<=now())
        FOR UPDATE OF u SKIP LOCKED''', (unit_id,)).fetchone()
    model = bool(unit) and calls_a_model(unit)
    from .inference_admission import dispatch_paused
    if not unit or model and (dispatch_paused() or blocked(db, unit)):
        return False
    if not model:
        # One such unit at a time on its worker queue, which has a single slot and no priority:
        # a website capture then waits at most one chunk. The next goes when this one commits.
        stage = unit['input']['stage']
        db.execute('SELECT pg_advisory_xact_lock(hashtext(%s))', ('map-calibration-dispatch:' + stage,))
        if db.execute('''SELECT 1 FROM units u JOIN dbos.workflow_status w ON w.workflow_uuid=u.workflow_id
                WHERE u.kind='map_calibration' AND u.input->>'stage'=%s AND u.receipt IS NULL AND u.id<>%s
                AND w.queue_name=%s AND w.status IN ('ENQUEUED','PENDING') LIMIT 1''',
                (stage, unit['id'], NO_MODEL_STAGES[stage])).fetchone():
            return False
    workflow = f"map-calibration:{unit['id']}:{unit['attempt']}"
    db.execute('UPDATE units SET workflow_id=%s WHERE id=%s', (workflow, unit['id']))
    from .inference_lanes import map_priority
    enqueue(db, 'unit', workflow, [str(unit['id']), unit['attempt']],
            queue='inference' if model else NO_MODEL_STAGES[unit['input']['stage']],
            priority=map_priority(db, unit) if model else None)
    return True


def dispatch_ready_calibrations(db, version_id, paused):
    """A failed attempt returns here after its delay: the source scheduler has no turn for this work.
    Checked on every pass, also for a source whose positions are otherwise at rest."""
    for unit in [] if paused else db.execute('''SELECT id FROM units WHERE version_id=%s AND kind='map_calibration'
        AND receipt IS NULL AND workflow_id IS NULL AND (retry_at IS NULL OR retry_at<=now()) ORDER BY ordinal''', (version_id,)).fetchall():
        dispatch_calibration(db, unit['id'])


# One catalogue pass asks for the same sources' tokens more than once (positions, then
# auto-publish); a token this fresh is reused rather than read again.
TOKEN_REUSE_SECONDS = 10
_token_cache = {}


# A token kept by its change marker is still read again after this long, whatever the marker says (a safety net).
FULL_REHASH_SECONDS = 1800


def version_tokens(db, version_ids, reuse=False):
    """What one source's positions pass reads of its own, summarised (~15 ms per source).
    With reuse, a token the positions pass read moments ago in the same pass is taken as is.
    A token read before is kept while no write touched that version since (token_changes, 19f): under live ingestion the
    global write counter below moved on every pass, so every pass hashed every current version's facts (2026-11-22: the
    largest reader in the database). Without the change log (before migration_069) the global counter still applies."""
    from . import token_changes
    now = time.monotonic()
    wanted = [str(version_id) for version_id in version_ids]
    stale = [key for key in wanted if not reuse or key not in _token_cache or now - _token_cache[key][0] >= TOKEN_REUSE_SECONDS]
    marks = token_changes.markers(db, stale) if stale else {}
    if marks is not None:
        moved = {key for key in stale if key not in _token_cache or _token_cache[key][2] != ('marker', marks.get(key))}
        stale = [key for key in stale if key in moved or now - _token_cache[key][3] >= FULL_REHASH_SECONDS + recheck_offset(key)]
        for key, token in _read_version_tokens(db, stale).items():
            # The full rehash doubles as a standing parity check: a token that changed while its marker stood still is an
            # input the change log does not see. Counted and audited, never silent.
            if key not in moved and key in _token_cache and _token_cache[key][1] != token:
                _marker_missed(db, key)
            _token_cache[key] = (now, token, ('marker', marks.get(key)), now)
        for key in wanted:
            if key in _token_cache and key not in stale:
                cached = _token_cache[key]
                _token_cache[key] = (now, cached[1], cached[2], cached[3])
        return {key: _token_cache[key][1] for key in wanted if key in _token_cache}
    writes = _token_writes(db) if stale else None
    if writes is not None:
        stale = [key for key in stale if key not in _token_cache or _token_cache[key][2] != writes]
    for key, token in _read_version_tokens(db, stale).items():
        _token_cache[key] = (now, token, writes, now)
    return {key: _token_cache[key][1] for key in wanted if key in _token_cache}


MARKER_MISSED = 'positions.token_marker_missed'
marker_misses = {'count': 0}


def _marker_missed(db, version_id):
    """A token whose inputs changed while its change marker stood still (19f parity): an unlogged input."""
    marker_misses['count'] += 1
    logging.getLogger(__name__).error('positions token changed without its change marker for version %s', version_id)
    try:
        from .db import audit
        with db.transaction():
            audit(db, None, MARKER_MISSED, str(version_id), {'policy': 'token-changes-v1'})
    except Exception:
        logging.getLogger(__name__).exception('token marker miss audit failed')


# Every table a token reads: while none of them took a write, no token can have changed.
TOKEN_TABLES = ('facts', 'entities', 'source_map_calibrations', 'decisions', 'decision_requests', 'source_entity_bindings',
                'source_subject_identities', 'deliveries', 'units', 'interpretation_units', 'interpretation_runs')


def _token_writes(db):
    """Rows written to the token's tables, as Postgres counts them: one catalog read instead of hashing
    every source (~390 ms a minute while nothing happens). Postgres publishes these counts within about a
    minute of a commit, so a change is seen on that pass or a following one. None when unknown."""
    row = db.execute("""SELECT sum(t.n_tup_ins+t.n_tup_upd+t.n_tup_del)::bigint AS writes, count(*) AS tables,
            (SELECT stats_reset::text FROM pg_stat_database WHERE datname=current_database()) AS reset
        FROM pg_stat_user_tables t WHERE t.relname=ANY(%s) AND t.schemaname=current_schema()""", (list(TOKEN_TABLES),)).fetchone()
    return (row['writes'], row['reset']) if row and row.get('tables') == len(TOKEN_TABLES) else None


def _read_version_tokens(db, version_ids):
    if not version_ids:
        return {}
    return {str(row['id']): row.get('token') for row in db.execute('''SELECT v.id, concat_ws('|',
        (SELECT concat_ws('/',count(*),sum(hashtext(concat_ws(':',f.fact_sha256,f.subject_kind,f.ready,f.superseded,f.removed,
            f.inherited_decision_id,f.value::text,f.verification_note))::bigint)) FROM facts f WHERE f.version_id=v.id),
        (SELECT concat_ws('/',count(*),sum(hashtext(e::text)::bigint)) FROM entities e WHERE e.version_id=v.id),
        (SELECT concat_ws('/',count(*),sum(hashtext(c::text)::bigint)) FROM source_map_calibrations c WHERE c.version_id=v.id),
        -- Every decision belongs to a request of its fact's source (0 exceptions on 2026-11-20), and facts are never deleted, so the
        -- source's requests find them through indexes alone. Joined through facts, the planner read all 261k decisions and
        -- probed a fact for each: 1.7 s and 2.4 GB of buffers per Cabo token, the largest reader in the database.
        (SELECT concat_ws('/',count(*),sum(hashtext(d.request_id::text||d.fact_id::text))::bigint) FROM decision_requests q
            JOIN decisions d ON d.request_id=q.id WHERE q.source_id=v.source_id),
        (SELECT concat_ws('/',count(*),sum(hashtext(b::text)::bigint)) FROM source_entity_bindings b
            JOIN entities e ON e.key=b.entity_key WHERE e.version_id=v.id),
        (SELECT count(*) FROM source_subject_identities i WHERE i.source_id=v.source_id),
        (SELECT concat_ws('/',count(*),count(*) FILTER(WHERE d.state NOT IN ('delivered','revoked'))) FROM deliveries d WHERE d.version_id=v.id),
        (SELECT concat_ws('/',count(*),count(receipt),max(completed_at)) FROM units u WHERE u.version_id=v.id),
        (SELECT concat_ws('/',count(*),sum(hashtext(concat_ws(':',i.id,i.state,i.revision_id))::bigint)) FROM interpretation_units i WHERE i.version_id=v.id),
        (SELECT r.state FROM interpretation_runs r WHERE r.version_id=v.id)) AS token
        FROM versions v WHERE v.id=ANY(%s::uuid[])''', ([str(version_id) for version_id in version_ids],)).fetchall()}


def schedule_unread_map_links(db):
    """Read the map links of closed captures no interpretation run visits (facility feeds have none).

    Every other version's reading is due in its own positions pass below. A reading that waits for
    its turn is dispatched again on a later pass."""
    from . import source_map_links
    for row in source_map_links.unvisited(db):
        for wanted in source_map_links.due(db, row['version_id']):
            add_unit(db, row['version_id'], source_map_links.UNIT_KIND, wanted['key'], wanted['input'])
        for unit in source_map_links.undispatched(db, row['version_id']):
            dispatch_calibration(db, unit)


def schedule(db):
    """Publish settled positions while other branches reconcile; finish source-wide repairs once complete."""
    paused = db.execute('SELECT paused FROM settings WHERE id=1').fetchone()['paused']
    try:
        from . import token_changes
        with db.transaction():
            token_changes.prune(db)
    except Exception:
        logging.getLogger(__name__).exception('token change log prune failed')
    if not paused:
        try:
            with db.transaction():
                schedule_unread_map_links(db)
            db.commit()
        except Exception:
            db.rollback()
            logging.getLogger(__name__).exception('map links scheduling failed')
    versions = db.execute('''SELECT v.*,r.state AS interpretation_state FROM versions v JOIN sources s ON s.id=v.source_id JOIN interpretation_runs r ON r.version_id=v.id
        WHERE v.current AND s.retired_at IS NULL ''').fetchall()
    unseen = sorted((v for v in versions if str(v['id']) not in _seen),
                    key=lambda v: (v.get('interpretation_state', 'complete') == 'complete', str(v['id'])))
    first = {str(v['id']) for v in unseen[:FIRST_CHECKS_PER_PASS]}
    waiting = {str(v['id']) for v in unseen} - first
    tokens = version_tokens(db, [version['id'] for version in versions if str(version['id']) not in waiting])
    aged_rechecks = 0
    for version in versions:
        key = str(version['id'])
        checked = _positions_checked.get(key)
        try:
            human = _human_digest(db, version['id'])
        except human_positions.Unreachable:
            # Never a pass without the people's corrections (its positions are stored and delivered): asked again next pass.
            continue
        unchanged = bool(checked) and checked[1:] == (tokens.get(key), paused, human)
        aged = unchanged and time.monotonic() - checked[0] >= POSITIONS_RECHECK_SECONDS + recheck_offset(key)
        if aged and aged_rechecks >= RECHECKS_PER_PASS:
            aged = False  # its turn comes on a following pass
        if aged:
            aged_rechecks += 1
        if (unchanged and not aged) or key in waiting:
            # Calibration retries waiting on a provider come back ready on their own schedule.
            try:
                with db.transaction():
                    dispatch_ready_calibrations(db, version['id'], paused)
            except Exception:
                logging.getLogger(__name__).exception('calibration dispatch failed for source version %s', version['id'])
            db.commit()
            continue
        _seen.add(key)
        # One source's trouble is that source's: the other sources carry on and this one is tried again next pass.
        try:
            with db.transaction():
                if version.get('interpretation_state', 'complete') == 'complete':
                    _schedule_version(db, version, paused)
                else:
                    _schedule_settled_version(db, version, paused)
            # Position publication wakes dependent climbs and locks their work
            # rows. Release this source before reading another guide's maps;
            # those reads can take minutes and otherwise starve completion.
            db.commit()
            # The token from before this pass: its own writes bring one more pass, which then writes nothing.
            _positions_checked[key] = (time.monotonic(), tokens.get(key), paused, human)
            from .sector_access import wake_more
            if key in wake_more:
                _positions_checked.pop(key, None)  # More settled sectors to wake: read again next round.
        except human_positions.Unreachable:
            # The owner went away during the pass: nothing it derived is kept; the next pass fits with the corrections.
            db.rollback()
            _positions_checked.pop(key, None)
        except Exception:
            db.rollback()
            _positions_checked.pop(key, None)
            logging.getLogger(__name__).exception('positions pass failed for source version %s', version['id'])


def _schedule_settled_version(db, version, paused):
    """A bounded branch pass, without source-wide identity or hierarchy repairs.

    All names participate in map matching so an unfinished duplicate cannot make
    another name appear unique. Only settled subjects and ancestors may supply
    positions or receive them. Full-source cleanup still waits for completion.
    """
    from . import linked_maps
    from .publication_readiness import settled_subjects
    # Original map ownership is independent of positioning every climb. A
    # connected climb needs its guide maps before the whole source can finish.
    _schedule_map_inventory(db,version,paused)
    from . import map_access, printed_coordinates
    for wanted in [] if paused else [linked_maps.due(db, version['id']), *map_access.due(db, version['id']),
                                     *printed_coordinates.due(db, version['id'])]:
        if wanted:
            unit = add_unit(db, version['id'], 'map_calibration', wanted['key'], wanted['input'])
            dispatch_calibration(db, unit)
    dispatch_ready_calibrations(db, version['id'], paused)
    # A coordinate its cited page does not print is never a position (printed_coordinates).
    printed_coordinates.apply(db, version)
    # Include any calibration just scheduled by this pass before selecting facts.
    eligible = settled_subjects(db, version['id'])
    if not eligible:
        return
    linked = linked_maps.apply(db, version, eligible_subjects=eligible)
    # The parking pins and trails the guide's own maps draw, for its settled sectors.
    map_access.apply(db, version, eligible_subjects=eligible)
    # What the guide says about reaching each settled sector, read from that sector's own evidence and verified.
    from . import sector_access
    if not paused:
        # Readings made after the outline was adopted are assigned in verified follow-up rounds, never orphaned.
        from .guide_outline import maintain_followup
        maintain_followup(db, version)
        # At the REGION level the book reading governs, once switched on (book_reading.govern_outline_region).
        from .book_reading import maintain_outline_regions
        maintain_outline_regions(db, version)
    for wanted in [] if paused else sector_access.due(db, version, eligible_subjects=eligible):
        unit = add_unit(db, version['id'], 'map_calibration', wanted['key'], wanted['input'])
        dispatch_calibration(db, unit)
    sector_access.apply(db, version, eligible_subjects=eligible)
    stored = derive(db, version, preferred=linked, eligible_subjects=eligible) + linked
    replaced = retract_replaced(db, version, stored, eligible_subjects=eligible)
    facts = pending_system_facts(db, version['id'], eligible_subjects=eligible)
    if facts:
        deliver(db, version, facts, 'calculated map positions')
    if replaced:
        deliver(db, version, replaced, REPLACED)


def calibration_pages(db, version_id):
    """Map pages to read for what they print: every page once, and again with this reading for any page
    an earlier reading did not place exactly by its printed coordinates."""
    return db.execute('''SELECT DISTINCT f.page_id FROM facts f LEFT JOIN source_map_calibrations c ON c.page_id=f.page_id
        WHERE f.version_id=%s AND f.field='map_position' AND f.subject_kind='boulder' AND NOT f.superseded AND NOT f.removed
        AND NOT EXISTS(SELECT 1 FROM units u WHERE u.version_id=f.version_id AND u.kind='map_calibration'
            AND u.input->>'pageId'=f.page_id::text AND u.input_key=%s||':'||f.page_id::text)
        AND NOT (c.status='fitted' AND NOT c.calibration ? 'sketchFit' AND jsonb_array_length(coalesce(c.calibration->'controls','[]'::jsonb))>=1
                 AND coalesce((c.detail->>'residualMetres')::float8,0)<=%s)''',
        (version_id, CALIBRATION_VERSION, INCONSISTENT_METRES)).fetchall()


def _schedule_map_inventory(db,version,paused):
    from . import source_map_figures
    for wanted in [] if paused else source_map_figures.due(db,version):
        unit=add_unit(db,version['id'],'map_calibration',wanted['key'],wanted['input'])
        dispatch_calibration(db, unit)


def _schedule_version(db, version, paused):
    pages = calibration_pages(db, version['id'])
    for page in [] if paused else pages:
        unit = add_unit(db, version['id'], 'map_calibration', CALIBRATION_VERSION + ':' + str(page['page_id']), {'pageId': str(page['page_id'])})
        dispatch_calibration(db, unit)
    from .sketch_inference import UNIT_VERSION, STAGE, refit_from_siblings, refit_from_roads, reanchor_due
    # A guide whose sketches hang on a town (too wide for whereabouts) is looked up by its own area name once.
    wanted = None if paused else reanchor_due(db, version)
    if wanted:
        unit = add_unit(db, version['id'], 'map_calibration', wanted['key'], wanted['input'])
        dispatch_calibration(db, unit)
    extra = [] if paused else sketch_pages(db, version['id'])
    if not paused and not extra:
        single = locality_page(db, version)
        extra = [single] if single else []
    for page in extra:
        unit = add_unit(db, version['id'], 'map_calibration', UNIT_VERSION + ':' + str(page['page_id']),
                        {'pageId': str(page['page_id']), 'stage': STAGE})
        dispatch_calibration(db, unit)
    for page in [] if paused else lost_sketch_pages(db, version['id']):
        unit = add_unit(db, version['id'], 'map_calibration', RESTORE_VERSION + ':' + str(page['page_id']),
                        {'pageId': str(page['page_id']), 'stage': STAGE})
        dispatch_calibration(db, unit)
    from . import label_nature
    for due in [] if paused else label_nature.pages_due(db, version['id']):
        unit = add_unit(db, version['id'], 'map_calibration', due['key'], due['input'])
        dispatch_calibration(db, unit)
    for page in [] if paused else reread_pages(db, version['id']):
        unit = add_unit(db, version['id'], 'map_calibration', REREAD_VERSION + ':' + str(page['page_id']), {'pageId': str(page['page_id']), 'stage': REREAD_STAGE})
        dispatch_calibration(db, unit)
    refit_from_siblings(db, version)
    # A sheet with its own scale bar and north arrow that draws a road is fitted to that road (train 20).
    refit_from_roads(db, version)
    dispatch_ready_calibrations(db, version['id'], paused)
    from . import linked_maps, source_integrity
    source_integrity.repair(db, version)
    from . import map_access
    from . import printed_coordinates
    for wanted in [] if paused else [linked_maps.due(db, version['id']), *map_access.due(db, version['id']),
                                     *printed_coordinates.due(db, version['id'])]:
        if wanted:
            unit = add_unit(db, version['id'], 'map_calibration', wanted['key'], wanted['input'])
            dispatch_calibration(db, unit)
    printed_coordinates.apply(db, version)
    # Bare decimal pairs the source's own paired forms let us read, before access is read from the parking points.
    from . import coordinate_axes
    coordinate_axes.apply(db, version)
    from . import access_reading
    wanted = None if paused else access_reading.due(db, version)
    if wanted:
        unit = add_unit(db, version['id'], 'map_calibration', wanted['key'], wanted['input'])
        dispatch_calibration(db, unit)
    access_reading.apply(db, version)
    # What the guide's linked maps draw; the access reading leaves drawn trails to it.
    map_access.apply(db, version)
    # What the guide says about reaching each sector, read from that sector's own evidence and verified.
    from . import sector_access
    if not paused:
        from .guide_outline import maintain_followup
        maintain_followup(db, version)
        from .book_reading import maintain_outline_regions
        maintain_outline_regions(db, version)
    for wanted in [] if paused else sector_access.due(db, version):
        unit = add_unit(db, version['id'], 'map_calibration', wanted['key'], wanted['input'])
        dispatch_calibration(db, unit)
    sector_access.apply(db, version)
    # A problem filed under a sector or area is read again from its page, one question: which boulder is it on?
    from . import problem_homes
    for wanted in [] if paused else problem_homes.due(db, version['id']):
        unit = add_unit(db, version['id'], 'map_calibration', wanted['key'], wanted['input'])
        dispatch_calibration(db, unit)
    problem_homes.apply(db, version)
    _schedule_map_inventory(db,version,paused)
    linked = linked_maps.apply(db, version)
    stored = derive(db, version, preferred=linked) + linked
    keep_marked_boulders(db, version)
    label_nature.apply(db, version)
    withdraw_empty_sectors(db, version)
    retract_unplaceable(db, version)
    # A position its own sector cannot hold is a bad reading: its page is read again, told why, once.
    from . import position_contradictions
    if not open_placement_work(db, version['id']):
        position_contradictions.schedule(db, version, paused)
    position_contradictions.apply(db, version)
    replaced = retract_replaced(db, version, stored)
    # A boulder with no problem and no printed name is kept back from the owner until it has one (user decision 2026-11-10).
    from . import empty_boulders
    empty_boulders.apply(db, version)
    facts = pending_system_facts(db, version['id'])
    if facts:
        deliver(db, version, facts, 'calculated map positions')
    if replaced:
        deliver(db, version, replaced, REPLACED)
