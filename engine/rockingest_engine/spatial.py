"""Source coordinate normalization, before review and exact human approval.

The native interpretation chooses the subject and the meaning of a location.
This module only parses cited source values and performs reproducible transforms.
An unavailable datum, transform or accuracy is a retained limitation, not a job
failure and never permission to invent a location or repeat an AI call forever.
"""
from __future__ import annotations

import json
import math
import re

from climbing_ingest_worker.source_coordinates import parse_map_payload, parse_printed_coordinates

RECIPE = 'source-spatial-normalization-v1'
ROLES = ('subject_position', 'area_reference', 'entrance', 'parking', 'trailhead',
         'approach', 'boundary', 'unknown')
AXES = ('longitude_latitude', 'latitude_longitude', 'easting_northing', 'northing_easting')
TEXT = {'type': ['string', 'null'], 'maxLength': 8192}
RAW_PROPERTIES = {
    'basis': {'type': 'string', 'enum': ['printed_coordinates', 'map_link', 'source_geometry', 'relative_description']},
    'role': {'type': 'string', 'enum': list(ROLES)},
    'coordinateText': TEXT, 'sourceCrs': TEXT, 'sourceDatum': TEXT,
    'sourceAxisOrder': {'type': ['string', 'null'], 'enum': [*AXES, None]},
    'geometryText': TEXT, 'precisionText': TEXT, 'uncertaintyText': TEXT,
    'extentText': TEXT, 'relativeLocation': TEXT,
}
for _key in ('sourceCrs','sourceDatum'):
    RAW_PROPERTIES[_key]={'type':['string','null'],'maxLength':240}
for _key in ('precisionText','uncertaintyText'):
    RAW_PROPERTIES[_key]={'type':['string','null'],'maxLength':1900}
RAW_SCHEMA = {'type': 'object', 'properties': RAW_PROPERTIES,
              'required': list(RAW_PROPERTIES), 'additionalProperties': False}
NULLABLE_RAW_SCHEMA = {'anyOf': [RAW_SCHEMA, {'type': 'null'}]}
RULES = '''
For a geographic location use field=location and spatial with the EXACT source
coordinateText (or geometryText for an explicitly geographic JSON geometry), raw
sourceCrs/sourceDatum when stated, and sourceAxisOrder only when established by
axis labels, hemispheres or the source format. Copy precisionText, uncertaintyText,
extentText and relativeLocation when stated; use null when absent. The ordinary
value retains the source wording. Supply spatial=null for other claims.
Bind coordinates to the explicitly described area, sector, boulder or place.
A named group of boulders with its own label on a map is a sector, not a place. Use place
only for somewhere that is not climbing, such as parking or a landmark.
Distinguish a subject position, area reference, entrance, parking, trailhead,
approach and boundary; use role=unknown when the source does not establish it.
A sector coordinate is never inherited by its boulders. A map camera centre is
not a destination or subject location. Do not infer a CRS/datum, geographic point,
radius, precision or accuracy from image positions, decimal places or proximity.
Retain relative descriptions even without coordinates using relative_description.
Image x/y remains in features; it is never source_geometry. Keep printed or linked
coordinate evidence complete, including its role, CRS and accuracy qualifications.
Source-supported discipline is a separate discipline claim; retain bouldering
associations through cited subjects/parents/climb references without inventing
physical boulders for a sector's problem list. Unknown geography is valid source
information: review its honest scope and limitations, do not demand guessed data.
Each discipline claim has one canonical value: bouldering, sport, trad, multipitch,
ice or mixed. Preserve the source wording in its citation and any qualifications.
Reuse existingSourceSubjectId/existingObservationId only when the supplied cited
sourceIdentities/sourceObservations establish continuity across source versions.
Names alone do not establish continuity; otherwise use null. These are source
identities, separate from the current-version existingKey used within this capture.
'''


def literal_issues(raw, text, *, visual=False):
    """Reject invented raw metadata; images require independent visual review."""
    if visual:
        return []
    normalized = re.sub(r'\s+', ' ', text).casefold()
    return [key for key in ('coordinateText', 'sourceCrs', 'sourceDatum', 'geometryText',
                           'precisionText', 'uncertaintyText', 'extentText', 'relativeLocation')
            if raw.get(key) and re.sub(r'\s+', ' ', raw[key]).casefold() not in normalized]


def metres(text):
    if not text:
        return None
    match = re.fullmatch(r'\s*(?:[±~≈]|about|approximately|cerca de)?\s*(\d+(?:[.,]\d+)?)\s*'
                         r'(km|m|cm|mm|metres?|meters?|metros?)\s*', text, re.I)
    if not match:
        return None
    value = float(match[1].replace(',', '.')) * {'km': 1000, 'cm': .01, 'mm': .001}.get(match[2].lower(), 1)
    return value if math.isfinite(value) else None


def crs_identifier(raw):
    value = raw.get('sourceCrs') or ''
    if re.fullmatch(r'EPSG\s*:\s*\d{4,6}', value, re.I):
        return 'EPSG:' + value.split(':')[1].strip()
    datum = raw.get('sourceDatum') or ''
    if re.fullmatch(r'WGS\s*84', value, re.I):
        return 'EPSG:4326'
    utm = re.fullmatch(r'(?:WGS\s*84\s*[/,-]?\s*)?UTM\s*(?:zone|zona)?\s*(\d{1,2})\s*([NS])', value, re.I)
    if utm and 1 <= int(utm[1]) <= 60 and (re.search(r'WGS\s*84', value, re.I) or re.fullmatch(r'WGS\s*84', datum, re.I)):
        return f"EPSG:{(32600 if utm[2].upper() == 'N' else 32700) + int(utm[1])}"
    if not value and re.fullmatch(r'WGS\s*84', datum, re.I):
        return 'EPSG:4326'
    return None


def geometry_points(geometry):
    if not isinstance(geometry, dict) or set(geometry) != {'type', 'coordinates'}:
        raise ValueError('invalid_source_geometry')
    kind, coordinates = geometry['type'], geometry['coordinates']
    paths = [[coordinates]] if kind == 'Point' else [coordinates] if kind == 'LineString' else coordinates if kind == 'Polygon' else None
    if not isinstance(paths, list) or not paths or len(paths) > 32:
        raise ValueError('invalid_source_geometry')
    points = []
    for path in paths:
        minimum = 1 if kind == 'Point' else 2 if kind == 'LineString' else 4
        if not isinstance(path, list) or not minimum <= len(path) <= 1000:
            raise ValueError('invalid_source_geometry')
        for point in path:
            if not isinstance(point, list) or len(point) != 2 or any(type(x) not in (float, int) or not math.isfinite(x) for x in point):
                raise ValueError('invalid_source_geometry')
            points.append(point)
        if kind == 'Polygon' and (path[0] != path[-1] or len(set(map(tuple, path))) < 3):
            raise ValueError('invalid_source_geometry')
    if len(points) > 2048:
        raise ValueError('source_geometry_too_large')
    return points


def _point(raw, geographic):
    text = raw.get('coordinateText') or ''
    axis = raw.get('sourceAxisOrder')
    if geographic:
        # Datum is handled by the CRS resolver, not by the syntactic DMS parser.
        parsed = parse_printed_coordinates(text, datum='WGS84', axis_order=axis)
        if parsed['status'] != 'coordinate_candidate':
            raise ValueError('; '.join(parsed['issues']))
        return parsed['coordinates']
    match = re.fullmatch(r'\s*([+-]?\d+(?:\.\d+)?)\s*[,;]\s*([+-]?\d+(?:\.\d+)?)\s*', text)
    if not match or axis not in ('easting_northing', 'northing_easting'):
        raise ValueError('unknown_projected_axis_order_or_format')
    first, second = float(match[1]), float(match[2])
    return [first, second] if axis == 'easting_northing' else [second, first]


def earth_view(text):
    """A saved Google Earth view looks at the place a guide links to: usable as an
    approximate area reference, and marked as such where it is used."""
    match = re.match(r'https://earth\.google\.com/web/@([+-]?\d+(?:\.\d+)?),([+-]?\d+(?:\.\d+)?)', text.strip())
    if not match:
        return None
    latitude, longitude = float(match[1]), float(match[2])
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        return None
    return {'status': 'coordinate_candidate', 'semantics': 'earth_view_center', 'coordinates': [longitude, latitude], 'issues': []}


TYPESET_MARKS = str.maketrans({'’': "'", '‘': "'", '”': '"', '“': '"'})


def first_printed_coordinates(text):
    """The first alternative stating both hemispheres; a source may print a pair of forms."""
    from climbing_ingest_worker.source_coordinates import parse_printed_coordinates
    for part in re.split(r'[|]', text or ''):
        # Typeset guides print ’ and ” for minutes and seconds, and may run "N9°" together;
        # the pinned parser (source_coordinates.py is part of the parser hash) reads only ' and ".
        part = ' '.join(part.translate(TYPESET_MARKS).split())
        if re.search(r'\d\s*\S*\s*[NS](?![A-Za-z])', part, re.I) and re.search(r'\d\s*\S*\s*[EWO](?![A-Za-z])', part, re.I):
            if parse_printed_coordinates(part, datum='WGS84')['status'] == 'coordinate_candidate':
                return part
    return None


def decimal_pair_text(text):
    """A bare decimal pair such as '(38.758312, -9.433285)', without its brackets, or None.
    Its axis order is never guessed: the caller must establish it (see coordinate_axes)."""
    from climbing_ingest_worker.source_coordinates import DECIMAL_PAIR
    for part in re.split(r'[|]', text or ''):
        part = ' '.join(part.split()).strip().strip('()[]').strip()
        if DECIMAL_PAIR.fullmatch(part):
            return part
    return None


def normalize(raw):
    """Return deterministic normalization details; no subject inference or I/O."""
    result = {'recipe': RECIPE, 'raw': dict(raw), 'status': 'unresolved', 'geometry': None,
              'crs': None, 'axisOrder': None, 'sourceCrs': None, 'issues': [],
              'sourcePrecisionMeters': metres(raw.get('precisionText')),
              'uncertaintyMeters': metres(raw.get('uncertaintyText')), 'transform': None}
    if raw['basis'] == 'relative_description':
        result['issues'] = ['relative_location_without_geographic_coordinates']
        return result
    identifier = crs_identifier(raw)
    geometry = None
    if identifier is None and raw['basis'] == 'printed_coordinates':
        text = first_printed_coordinates(raw.get('coordinateText'))
        # A guidebook's explicit latitude and longitude mean WGS84 in practice. The
        # result says this was assumed, and the original text is kept beside it.
        decimal = None if text else decimal_pair_text(raw.get('coordinateText'))
        if text:
            raw = {**raw, 'coordinateText': text}
            identifier = 'EPSG:4326'
            result['raw'] = dict(raw)
            result['assumptions'] = ['wgs84_datum_assumed']
        elif decimal and raw.get('sourceAxisOrder') in ('latitude_longitude', 'longitude_latitude'):
            # Bare decimal degrees are read only in an axis order the source has established.
            raw = {**raw, 'coordinateText': decimal}
            identifier = 'EPSG:4326'
            result['raw'] = dict(raw)
            result['assumptions'] = ['wgs84_datum_assumed']
    if raw['basis'] == 'map_link':
        parsed = earth_view(raw.get('coordinateText') or '') or parse_map_payload(raw.get('coordinateText') or '')
        result['linkSemantics'] = parsed['semantics']
        if parsed['status'] != 'coordinate_candidate':
            result['issues'] = parsed['issues'] or ['unresolved_map_link']
            return result
        identifier = 'EPSG:4326'
        geometry = {'type': 'Point', 'coordinates': parsed['coordinates']}
        if parsed['semantics'] == 'earth_view_center':
            result['assumptions'] = ['approximate_center_of_saved_map_view']
    if identifier is None:
        result['issues'] = ['unknown_or_unsupported_source_crs']
        return result
    import pyproj
    from pyproj import CRS, Transformer, network
    from pyproj.exceptions import ProjError
    network.set_network_enabled(False)
    try:
        source = CRS.from_user_input(identifier)
        stated_datum=raw.get('sourceDatum')
        if stated_datum:
            datum_id={'WGS84':'EPSG:4326','ETRS89':'EPSG:4258'}.get(re.sub(r'\s+','',stated_datum).upper())
            if datum_id and not source.geodetic_crs.equals(CRS.from_user_input(datum_id),ignore_axis_order=True):
                raise ValueError('source_crs_and_datum_conflict')
        if not (source.is_geographic or source.is_projected):
            raise ValueError('unsupported_source_coordinate_system')
        result['sourceCrs'] = identifier
        if geometry is None:
            geometry = json.loads(raw['geometryText']) if raw['basis'] == 'source_geometry' else {
                'type': 'Point', 'coordinates': _point(raw, source.is_geographic)}
        points = geometry_points(geometry)
        if raw['basis'] == 'source_geometry':
            axis = raw.get('sourceAxisOrder')
            if axis not in AXES:
                raise ValueError('unknown_source_geometry_axis_order')
            if axis in ('latitude_longitude', 'northing_easting'):
                for point in points:
                    point.reverse()
        if source.is_geographic and any(not -180 <= p[0] <= 180 or not -90 <= p[1] <= 90 for p in points):
            raise ValueError('source_coordinates_out_of_range')
        transformer = Transformer.from_crs(source, 'EPSG:4326', always_xy=True, allow_ballpark=False, only_best=True)
        for point in points:
            x, y = transformer.transform(*point, errcheck=True)
            if not math.isfinite(x) or not math.isfinite(y) or not -180 <= x <= 180 or not -90 <= y <= 90:
                raise ValueError('normalized_coordinates_out_of_range')
            point[:] = [x, y]
        operation = transformer
        try:
            operation = transformer.get_last_used_operation()
        except ProjError:
            pass  # Identity transforms do not necessarily select an operation.
        grids = sorted({grid.short_name for step in operation.operations for grid in step.grids})
        result['issues'] = list(result.get('assumptions', []))
        result.update(status='normalized', geometry=geometry, crs='EPSG:4326', axisOrder='longitude_latitude',
                      transform={'operation': operation.definition, 'description': operation.description, 'grids': grids,
                                 'accuracyMeters': transformer.accuracy if transformer.accuracy >= 0 else None,
                                 'pyprojVersion': pyproj.__version__, 'projVersion': pyproj.proj_version_str})
    except (ValueError, TypeError, KeyError) as error:
        result['issues'] = [str(error)[:500] or 'source_normalization_unavailable']
    except ProjError as error:
        # PROJ errors include unsupported definitions/missing grids. They are
        # retained source limitations, never fabricated geographic coordinates.
        result['issues'] = ['coordinate_transform_unavailable: ' + str(error)[:400]]
    return result


def observation(raw, source_subject_id, subject_kind, parent_source_subject_id=None):
    """Build the shared review value, retaining source strings and limitations."""
    result = normalize(raw)
    source_crs, datum, axis = raw.get('sourceCrs'), raw.get('sourceDatum'), raw.get('sourceAxisOrder')
    if result.get('assumptions'):
        datum = datum or 'WGS84'
    if result['status'] == 'normalized':
        # These are source-established reference properties, not geographic
        # guesses: a named datum or a documented pin format fixes the CRS.
        source_crs = source_crs or datum or result['sourceCrs']
        if raw['basis'] == 'map_link':
            datum = datum or 'WGS84'
            axis = 'latitude_longitude'
        elif axis is None:
            hemisphere = re.search(r'([NSEWO])\b', raw.get('coordinateText') or '', re.I)
            if hemisphere:
                axis = 'latitude_longitude' if hemisphere[1].upper() in 'NS' else 'longitude_latitude'
    geometry = result['geometry']
    extent = geometry if geometry and geometry['type'] == 'Polygon' and raw['role'] in ('boundary', 'area_reference') else None
    transform = result['transform']
    precision={'value':result['sourcePrecisionMeters'],'unit':'metre','description':raw['precisionText']} if result['sourcePrecisionMeters'] is not None else None
    if precision is None and raw.get('precisionText'):
        places=re.fullmatch(r'\s*(\d{1,2})\s*(?:decimal places|casas decimais)\s*',raw['precisionText'],re.I)
        if places:precision={'value':int(places[1]),'unit':'decimal_places','description':raw['precisionText']}
    unknowns = {
        'crs': None if source_crs else 'The source does not establish a supported coordinate reference system.',
        'datum': None if datum else 'The source does not state a separate datum; an explicit CRS may define it.',
        'axisOrder': None if axis else 'The source does not establish the coordinate axis order.',
        'sourcePrecision': None if precision is not None else 'Source precision is not stated in a supported measurement.',
        'positionalUncertainty': None if result['uncertaintyMeters'] is not None else 'Positional accuracy is not stated; decimal places do not establish accuracy.',
        'normalization': None if geometry else '; '.join(result['issues']) or 'No source geographic geometry is available.',
        'extent': None if extent else 'No geographic boundary is supplied; a point does not establish an area radius.',
    }
    return {
        'schemaVersion': 1, 'contract': 'source.spatial-observation.v1',
        'subject': {'sourceSubjectId': source_subject_id, 'kind': subject_kind,
                    'parentSourceSubjectId': parent_source_subject_id},
        'role': raw['role'],
        'raw': {'basis': raw['basis'], 'coordinateText': raw.get('coordinateText'),
                'crs': source_crs, 'datum': datum, 'axisOrder': axis,
                **{key: raw.get(key) for key in ('geometryText', 'precisionText', 'uncertaintyText', 'extentText', 'relativeLocation')}},
        'normalized': {'crs': 'EPSG:4326', 'geometry': geometry} if geometry else None,
        'sourcePrecision': precision,
        'positionalUncertainty': {'horizontalMetres': result['uncertaintyMeters'], 'confidenceLevel': None,
                                 'method': 'Source-stated: ' + raw['uncertaintyText']} if result['uncertaintyMeters'] is not None else None,
        'extent': extent,
        'normalization': {'recipeVersion': RECIPE, 'software': 'pyproj/PROJ',
                          'softwareVersion': transform['pyprojVersion'] + '/' + transform['projVersion'],
                          'operation': transform['operation'][:2000], 'grids': transform['grids'],
                          'warnings': result['issues']} if transform else None,
        'unknownReasons': unknowns,
    }
