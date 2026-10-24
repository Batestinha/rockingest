"""Image learning contracts and trusted output judging, without candidate imports.

The v1 evaluator remains a legacy reader. New visual promotions require v2,
which separates the failed input, independent expectations and runtime output.
"""
from __future__ import annotations

import hashlib
import json
import math
import unicodedata

from .component_registry import COMPONENTS, INPUT_KEYS, PIXEL_COMPONENTS, affected_components
from .evidence import MAX_ARTIFACT_BYTES, MAX_REGION_PIXELS, valid_sha256, validate_bbox

INPUT_SCHEMA = 'extraction-component-input.v2'
OUTPUT_SCHEMA = 'extraction-component-output.v2'
FIXTURE_SCHEMA = 'extraction-component-fixture.v2'
ASSESSMENT_POLICY = 'source-component-assessment-v2'
MAX_RECORDS = 4096


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def validate_input(value):
    if not isinstance(value, dict) or set(value) != {'schemaVersion', 'component', 'evidence', 'input'}:
        raise ValueError('parser_component_input_invalid')
    if value['schemaVersion'] != INPUT_SCHEMA or value['component'] not in COMPONENTS:
        raise ValueError('parser_component_input_invalid')
    data, evidence = value['input'], value['evidence']
    if not isinstance(data, dict) or set(data) - INPUT_KEYS[value['component']]:
        raise ValueError('parser_component_input_fields')
    required = {'sourceDocumentId', 'versionId', 'sourcePageId', 'sourceSha256', 'imageSha256',
                'cropSha256', 'sourcePixelBox', 'sourceWidth', 'sourceHeight', 'transform', 'anchorId', 'sourcePageNumber'}
    if not isinstance(evidence, dict) or set(evidence) != required:
        raise ValueError('parser_component_evidence_invalid')
    for key in ('sourceSha256', 'imageSha256', 'cropSha256'):
        valid_sha256(evidence[key])
    for key in ('sourceDocumentId', 'versionId', 'sourcePageId', 'anchorId'):
        if not isinstance(evidence[key], str) or not 1 <= len(evidence[key]) <= 256:
            raise ValueError('parser_component_source_invalid')
    if type(evidence['sourcePageNumber']) is not int or evidence['sourcePageNumber'] < 1:
        raise ValueError('parser_component_source_invalid')
    width, height = evidence['sourceWidth'], evidence['sourceHeight']
    box = evidence['sourcePixelBox']
    if (type(width) is not int or type(height) is not int or min(width, height) < 1 or width * height > 40_000_000
            or not isinstance(box, list) or len(box) != 4 or any(type(x) is not int for x in box)
            or not 0 <= box[0] < box[2] <= width or not 0 <= box[1] < box[3] <= height
            or (box[2]-box[0]) * (box[3]-box[1]) > MAX_REGION_PIXELS):
        raise ValueError('parser_component_crop_bounds')
    # Normalized crop coordinates -> normalized original rendered-image coordinates.
    expected = [(box[2]-box[0])/width, 0, box[0]/width, 0, (box[3]-box[1])/height, box[1]/height]
    if evidence['transform'] != expected:
        raise ValueError('parser_component_transform_invalid')
    if len(canonical(value)) > MAX_ARTIFACT_BYTES:
        raise ValueError('parser_component_input_bound')
    return value


def validate_expectations(component, expected, polarity):
    """Validate an observation before paying for independent semantic review."""
    if (not isinstance(expected, dict) or set(expected) != {'mustInclude', 'mustNotInclude', 'complete'}
            or type(expected['complete']) is not bool
            or any(not isinstance(expected[k], list) or len(expected[k]) > MAX_RECORDS
                   or any(not isinstance(r, dict) or not r for r in expected[k]) for k in ('mustInclude', 'mustNotInclude'))
            or not expected['mustInclude'] and not expected['mustNotInclude']):
        raise ValueError('parser_component_expectations_invalid')
    if polarity not in ('positive', 'negative'):
        raise ValueError('parser_component_polarity_invalid')
    if not expected['mustInclude' if polarity=='positive' else 'mustNotInclude']:
        raise ValueError('parser_component_polarity_evidence_required')
    substantive = {'role', 'admittedText', 'ordinaryProse', 'text', 'geometry', 'polylines', 'kind',
        'coordinates', 'status', 'sourceCandidateId', 'matches', 'words', 'excluded', 'observations',
        'numerator', 'denominator', 'values', 'symbol', 'label', 'criterion', 'value', 'latitude', 'longitude'}
    if any(not substantive.intersection(record) for key in ('mustInclude', 'mustNotInclude') for record in expected[key]):
        raise ValueError('parser_component_vacuous_expectation')
    for record in expected['mustInclude']:
        if component in PIXEL_COMPONENTS and not any(k in record for k in ('boundingBox', 'geometry', 'polylines')):
            raise ValueError('parser_component_location_required')
        if component == 'table_reconstruction' and not {'rowIndex', 'columnIndex'} <= set(record):
            raise ValueError('parser_component_cell_identity_required')
        if component == 'topo_matching' and 'featureId' not in record:
            raise ValueError('parser_component_feature_identity_required')
        if component == 'topo_detection' and record.get('kind') == 'route_line' and not record.get('geometryPaths'):
            raise ValueError('parser_component_topology_required')
    for record in [*expected['mustInclude'], *expected['mustNotInclude']]:
        if 'boundingBox' in record:
            try:
                validate_bbox(record['boundingBox'])
            except ValueError:
                raise ValueError('parser_component_bbox_invalid') from None
    return expected


def validate_fixture(fixture):
    if not isinstance(fixture, dict) or fixture.get('schemaVersion') != FIXTURE_SCHEMA:
        raise ValueError('parser_component_fixture_invalid')
    value = validate_input(fixture['request'])
    if fixture.get('component') != value['component'] or fixture.get('partition') not in ('trigger', 'held_out', 'regression'):
        raise ValueError('parser_component_fixture_binding')
    validate_expectations(value['component'], fixture.get('expected'), fixture.get('polarity'))
    verification = fixture.get('verification', {})
    if verification.get('state') not in ('machine_verified', 'human_confirmed'):
        raise ValueError('parser_component_expectation_unverified')
    for key in ('observationBlob', 'reviewBlob', 'evidenceBlob'):
        valid_sha256(verification.get(key))
    if verification['observationBlob'] == verification['reviewBlob']:
        raise ValueError('parser_component_independent_review_required')
    if verification['evidenceBlob'] != value['evidence']['cropSha256']:
        raise ValueError('parser_component_review_evidence_mismatch')
    if fixture.get('tolerancePixels', 2) != 2 and not (
            verification.get('strokeWidthVerified') is True and type(fixture['tolerancePixels']) in (int, float)
            and 2 <= fixture['tolerancePixels'] <= 8):
        raise ValueError('parser_component_tolerance_invalid')
    return fixture


def require_protected(fixtures, component, *, affected=None):
    """Different work, not merely different PDF/edition; every affected family."""
    visual = [validate_fixture(f) for f in fixtures if f.get('schemaVersion') == FIXTURE_SCHEMA]
    triggers = [f for f in visual if f['partition'] == 'trigger']
    if not triggers:
        raise ValueError('parser_component_trigger_required')
    for f in visual:
        if f['partition'] != 'regression' and not all(isinstance(f.get(k), str) and f[k].strip() for k in ('sourceWorkId', 'editionAssertionId')):
            raise ValueError('parser_component_work_context_required')
    works = {f['sourceWorkId'] for f in triggers}
    images = {f['request']['evidence']['cropSha256'] for f in triggers}
    protected = [f for f in visual if f['partition'] == 'held_out' and f['sourceWorkId'] not in works]
    # A patch can change a family shared by several component entry points.
    # Each changed entry point's corpus is required by the controller.
    for name in affected or [component]:
        if {f['polarity'] for f in protected if f['component'] == name} != {'positive', 'negative'}:
            raise ValueError('parser_component_protected_polarities_required')
    if any(f['sourceWorkId'] in works for f in visual if f['partition'] == 'held_out'):
        raise ValueError('parser_component_protected_work_overlap')
    if any(f['request']['evidence']['cropSha256'] in images for f in protected):
        raise ValueError('parser_component_protected_pixel_overlap')


def text(value):
    return ' '.join(unicodedata.normalize('NFC', value).split())


def point_distance(p, a, b):
    dx, dy = b[0]-a[0], b[1]-a[1]
    t = max(0, min(1, ((p[0]-a[0])*dx+(p[1]-a[1])*dy)/(dx*dx+dy*dy))) if dx or dy else 0
    return math.hypot(p[0]-a[0]-t*dx, p[1]-a[1]-t*dy)


def geometry_equal(actual, expected, width, height, tolerance):
    if not isinstance(actual, dict) or actual.get('type') != expected.get('type'):
        return False
    def points(g):
        values = g.get('points', [])
        if not 1 <= len(values) <= 512:
            raise ValueError('parser_component_geometry_invalid')
        result = []
        for p in values:
            if not isinstance(p, dict) or set(p) != {'x', 'y'} or any(type(p[k]) not in (int, float)
                    or not math.isfinite(p[k]) or not 0 <= p[k] <= 1 for k in p):
                raise ValueError('parser_component_geometry_invalid')
            result.append((p['x']*width, p['y']*height))
        return result
    try:
        a, b = points(actual), points(expected)
        if expected['type'] in ('point', 'box'):
            return len(a) == len(b) and all(math.dist(x, y) <= tolerance for x, y in zip(a, b))
        if expected['type'] == 'polygon':
            a, b = a+[a[0]], b+[b[0]]
        elif expected['type'] == 'polyline':
            if not ((math.dist(a[0], b[0]) <= tolerance and math.dist(a[-1], b[-1]) <= tolerance)
                    or (math.dist(a[0], b[-1]) <= tolerance and math.dist(a[-1], b[0]) <= tolerance)):
                return False
        else:
            return False
        if min(len(a), len(b)) < 2:
            return False
        # Densify segments: matching vertices alone misses a shortcut across a bend.
        def samples(path):
            total = 0
            for x, y in zip(path, path[1:]):
                n = max(1, math.ceil(math.dist(x, y)/max(1, tolerance)))
                total += n+1
                if total > 8192:
                    raise ValueError('parser_component_geometry_bound')
                for i in range(n+1):
                    yield (x[0]+(y[0]-x[0])*i/n, x[1]+(y[1]-x[1])*i/n)
        return all(min(point_distance(p, x, y) for x, y in zip(dst, dst[1:])) <= tolerance
                   for src, dst in ((a, b), (b, a)) for p in samples(src))
    except (ValueError, TypeError, KeyError, OverflowError):
        return False


def subset(actual, expected, *, width, height, tolerance=2):
    if isinstance(expected, dict):
        if set(expected) == {'type', 'points'}:
            return geometry_equal(actual, expected, width, height, tolerance)
        if set(expected) == {'x', 'y', 'width', 'height'}:
            return isinstance(actual, dict) and all(type(actual.get(k)) in (int, float)
                and abs(actual[k]-expected[k]) * (width if k in ('x', 'width') else height) <= tolerance for k in expected)
        return isinstance(actual, dict) and all(k in actual and
            (path_set_equal(actual[k], v, width, height, tolerance) if k == 'geometryPaths' else
             subset(actual[k], v, width=width, height=height, tolerance=tolerance))
                                               for k, v in expected.items())
    if isinstance(expected, list):
        return isinstance(actual, list) and len(actual) == len(expected) and all(
            subset(a, b, width=width, height=height, tolerance=tolerance) for a, b in zip(actual, expected))
    if isinstance(expected, str):
        return isinstance(actual, str) and text(actual) == text(expected)
    if isinstance(expected, bool) or expected is None:
        return type(actual) is type(expected) and actual == expected
    return type(actual) in (int, float) and type(expected) in (int, float) and math.isfinite(actual) and actual == expected


def path_set_equal(actual, expected, width, height, tolerance):
    # Detector traversal order is not source topology. Every branch must still
    # match exactly once; repeated or omitted paths cannot satisfy this oracle.
    if not isinstance(actual, list) or not isinstance(expected, list) or not 1 <= len(actual) == len(expected) <= 64:
        return False
    edges = [[i for i, path in enumerate(actual) if geometry_equal(path, wanted, width, height, tolerance)] for wanted in expected]
    assigned = {}
    def match(index, visited):
        for i in edges[index]:
            if i in visited:continue
            visited.add(i)
            if i not in assigned or match(assigned[i], visited):
                assigned[i] = index
                return True
        return False
    return all(match(index, set()) for index in range(len(expected)))


def judge(fixture, output):
    validate_fixture(fixture)
    request = fixture['request']
    evidence = request['evidence']
    report = {'ok': False, 'missed': 0, 'unexpected': 0, 'duplicates': 0, 'citationFailure': False,
              'component': fixture['component'], 'counts': dict(unchanged=0, corrected=0, rejected=0, missed=0, unresolved=0)}
    if (not isinstance(output, dict) or output.get('schemaVersion') != OUTPUT_SCHEMA
            or output.get('inputSha256') != digest(request) or output.get('component') != fixture['component']
            or output.get('evidence') != evidence):
        report['citationFailure'] = True
        return report
    if output.get('error'):
        report['parserError'] = output['error']
        return report
    for candidate in output.get('downstream', []):
        citations = candidate.get('source_citations', [])
        if not citations or any(c.get('sourceDocumentId') != evidence['sourceDocumentId']
                or c.get('sourcePageId') != evidence['sourcePageId']
                or c.get('pageNumber') != evidence['sourcePageNumber'] for c in citations):
            report['citationFailure'] = True
            return report
    rows = output.get('records')
    if not isinstance(rows, list) or len(rows) > MAX_RECORDS or any(not isinstance(r, dict) for r in rows):
        raise ValueError('parser_component_output_invalid')
    if len(canonical(output)) > MAX_ARTIFACT_BYTES:
        raise ValueError('parser_component_output_bound')
    box = evidence['sourcePixelBox']
    kwargs = dict(width=box[2]-box[0], height=box[3]-box[1], tolerance=fixture.get('tolerancePixels', 2))
    patterns = fixture['expected']['mustInclude']
    edges = [[i for i, r in enumerate(rows) if subset(r, p, **kwargs)] for p in patterns]
    assigned = {}
    def match(index, visited):
        for i in edges[index]:
            if i in visited:
                continue
            visited.add(i)
            if i not in assigned or match(assigned[i], visited):
                assigned[i] = index
                return True
        return False
    matched = sum(match(i, set()) for i in range(len(patterns)))
    forbidden = {i for i, r in enumerate(rows) if any(subset(r, p, **kwargs) for p in fixture['expected']['mustNotInclude'])}
    extra = set(range(len(rows))) - set(assigned)
    report.update(missed=len(patterns)-matched, unexpected=len(forbidden | (extra if fixture['expected']['complete'] else set())))
    # Corrections require a unique spatial/cell/feature identity, never a name
    # or number that can recur elsewhere on the page.
    corrected = set()
    for index, pattern in enumerate(patterns):
        if index in assigned.values():
            continue
        location = {k: pattern[k] for k in ('boundingBox', 'rowIndex', 'columnIndex', 'featureId') if k in pattern}
        if not ('boundingBox' in location or 'featureId' in location):
            continue
        candidates = [i for i in extra-corrected if subset(rows[i], location, **kwargs)]
        if len(candidates) == 1:
            corrected.add(candidates[0])
    report['counts'].update(unchanged=matched, corrected=len(corrected), rejected=len(forbidden-corrected),
                            missed=report['missed']-len(corrected),
                            unresolved=len(extra-forbidden-corrected) if not fixture['expected']['complete'] else 0)
    report['ok'] = not report['missed'] and not report['unexpected']
    return report
