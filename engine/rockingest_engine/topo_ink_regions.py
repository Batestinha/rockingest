"""Localize leftover topo ink in small, bound original-image regions.

Region discovery proposes work, never a cleanup mask. Every region needs its
own completed native localization; only their bound union can request repair.
"""
import io
import json

import jsonschema
from PIL import Image
from psycopg.types.json import Jsonb

from . import blobs, topo_cleanup_recovery as recovery
from .db import add_unit, audit
from .fact_revisions import wire_digest

POLICY = 'topo-ink-regions-v1'
# A traced crop whose polygons break the mask bounds is asked again as a new
# request, with the rejection as feedback, at most this many times (sidecar-e7,
# 2026-11-19); a saved reply was otherwise re-processed and rejected forever.
FRESH_ASKS = 2
REJECTED = 'topo.ink_region_rejected'


class Reask(ValueError):
    """The crop is asked again at once, as a different request."""
    retry_after = 30
    code = 'topo_ink_region_reask'


def rejections(db, unit):
    return [r['details'] for r in db.execute('''SELECT details FROM audit WHERE resource_id=%s AND action=%s
        ORDER BY id''', (unit['id'], REJECTED)).fetchall()]
KEY = 'topoVerification'
STAGES = ('ink_regions', 'ink_region', 'ink_join')
MAX_PARTS = recovery.MAX_LOCALIZATION_PARTS
# Rounding/dilation still fit the existing 2% polygon bound.
PART_SHARE = .015
NUMBER = {'type': 'number', 'minimum': 0, 'maximum': 1}
SCHEMA = {'type': 'object', 'properties': {
    'reason': {'type': 'string', 'minLength': 1, 'maxLength': 2000},
    'regions': {'type': 'array', 'maxItems': 32, 'items': {
        'type': 'object', 'properties': {
            'reason': {'type': 'string', 'minLength': 1, 'maxLength': 300},
            **{name: NUMBER for name in ('left', 'top', 'right', 'bottom')}},
        'required': ['reason', 'left', 'top', 'right', 'bottom'], 'additionalProperties': False}}},
    'required': ['reason', 'regions'], 'additionalProperties': False}


def active(data):
    return data.get(KEY, {}).get('localizationPolicy') == POLICY


def keys(base):
    from .climb_topo_review import step_key
    return [step_key(base, stage) for stage in ('ink_regions', 'ink_join')]


def data_for(data, previous=None):
    step = {**data[KEY], 'stage': 'ink_regions', 'localizationPolicy': POLICY}
    if previous:
        step['previousLocalizationId'] = str(previous)
    return {**data, KEY: step}


def rejected_mask(unit):
    receipt = unit['receipt'] or {}
    return (unit['input'][KEY]['stage'] == 'ink'
            and receipt.get('outcome') == 'UNRESOLVED'
            and receipt.get('repairStatus') == 'mask_rejected'
            and receipt.get('linesRegistered') is True
            and receipt.get('rockPhotograph') is True
            and unit['input'].get('repairRound', 0) < recovery.rounds(unit['input']))


def recover(db, unit):
    """Retain failed localization; a different, smaller task must finish."""
    data = unit['input']
    if data[KEY]['stage'] != 'ink':
        return
    if unit['receipt']:
        if not rejected_mask(unit):
            return
        # The completed native result and its rejection remain immutable.
        # A rectangle plan locates fresh work; none of the rejected polygons
        # is copied into its mask or treated as permission to remove pixels.
        from .fact_revisions import wire_digest
        identifier = add_unit(db, unit['version_id'], 'climb_topo_verify',
            keys(data[KEY]['baseKey'])[0], data_for(data, unit['id']))
        audit(db, None, 'topo.ink_localization_replanned', unit['id'], {
            'workId': str(identifier), 'retainedReceiptSha256': wire_digest(unit['receipt']),
            'reason': 'mask_rejected', 'policy': POLICY, 'acceptedCoverage': False})
        return
    if unit['workflow_id'] and not unit['workflow_id'].startswith('retry:'):
        return
    if db.execute("SELECT 1 FROM agent_attempts WHERE unit_id=%s AND state='running'", (unit['id'],)).fetchone():
        return
    prior = db.execute("""SELECT id FROM agent_attempts WHERE unit_id=%s AND state='partial'
        AND raw_output_blob IS NOT NULL AND reused_from_id IS NULL
        ORDER BY created_at DESC LIMIT 1""", (unit['id'],)).fetchone()
    if not prior:
        return
    identifier = add_unit(db, unit['version_id'], 'climb_topo_verify',
                          keys(data[KEY]['baseKey'])[0], data_for(data, unit['id']))
    db.execute('UPDATE units SET receipt=%s,completed_at=now(),retry_at=NULL WHERE id=%s AND receipt IS NULL',
        (Jsonb({'replannedInkLocalization': str(identifier), 'retainedAttemptId': str(prior['id']),
                'policy': POLICY, 'acceptedCoverage': False}), unit['id']))
    audit(db, None, 'topo.ink_localization_replanned', unit['id'], {
        'workId': str(identifier), 'retainedAttemptId': str(prior['id']),
        'policy': POLICY, 'acceptedCoverage': False})


def parts(regions, width, height):
    """Subdivide work areas, not masks; no pixel is removed by a box."""
    try:
        return split_parts(regions, width, height)
    except ValueError as error:
        if str(error) != 'topo_ink_work_bound':
            raise
    # Retain successful legacy partitions; recover excessive duplicated work
    # with its exact union. The same part count and area limits still apply.
    from .topo_work_union import disjoint, compact
    union = disjoint(regions, width, height)
    try:
        return split_parts(union, width, height)
    except ValueError as error:
        if str(error) != 'topo_ink_work_bound':
            raise
    return compact(union, width, height, max_parts=MAX_PARTS, part_share=PART_SHARE)


def split_parts(regions, width, height):
    result = []
    for region in regions:
        left, top, right, bottom = [region[name] for name in ('left', 'top', 'right', 'bottom')]
        if right <= left or bottom <= top:
            raise ValueError('topo_ink_region_empty')
        pending = [(round(left*width), round(top*height), round(right*width), round(bottom*height))]
        while pending:
            x0, y0, x1, y1 = pending.pop()
            if x1 <= x0 or y1 <= y0:
                raise ValueError('topo_ink_region_empty')
            if (x1-x0)*(y1-y0)/(width*height) > PART_SHARE:
                if x1-x0 >= y1-y0:
                    mid = (x0+x1)//2
                    pending += [(mid, y0, x1, y1), (x0, y0, mid, y1)]
                else:
                    mid = (y0+y1)//2
                    pending += [(x0, mid, x1, y1), (x0, y0, x1, mid)]
            else:
                result.append({'reason': region['reason'], 'left': x0/width, 'top': y0/height,
                               'right': x1/width, 'bottom': y1/height})
            if len(result)+len(pending) > MAX_PARTS:
                raise ValueError('topo_ink_work_bound')
    return result


def crop(sha, region):
    with Image.open(io.BytesIO(blobs.read(sha))) as image:
        w, h = image.size
        box = tuple(round(region[name]*scale) for name, scale in
                    (('left', w), ('top', h), ('right', w), ('bottom', h)))
        output = io.BytesIO()
        image.crop(box).save(output, 'PNG')
    return blobs.put(output.getvalue())


def same_cleanup(left, right):
    return all(left.get(key) == right.get(key) for key in
        ('cleanupId', 'result', 'imageBlob', 'originalSha256', 'lines', 'images', 'assetId'))


def parent(db, unit):
    """Bind every descendant to the exact completed whole-photo review."""
    data = unit['input']; step = data[KEY]
    review = db.execute("SELECT * FROM units WHERE id=%s AND version_id=%s AND kind='climb_topo_verify'",
                        (step['reviewId'], unit['version_id'])).fetchone()
    plan_id = step.get('planId', str(unit['id']))
    if (not review or not review['receipt'] or not same_cleanup(review['input'], data)
            or review['receipt'].get('outcome') != 'UNRESOLVED'
            or not review['receipt'].get('linesRegistered') or not review['receipt'].get('rockPhotograph')):
        raise ValueError('topo_ink_review_binding')
    expected = step.get('previousLocalizationId', plan_id)
    if review['receipt'].get('localizationId') != expected:
        raise ValueError('topo_ink_review_binding')
    if step.get('previousLocalizationId'):
        previous = db.execute('SELECT * FROM units WHERE id=%s AND version_id=%s',
                              (expected, unit['version_id'])).fetchone()
        if (not previous or not same_cleanup(previous['input'], data)
                or not previous['receipt'] or previous['input'][KEY].get('reviewId') != step['reviewId']):
            raise ValueError('topo_ink_recovery_binding')
        retained = previous['receipt']
        if (retained.get('replannedInkLocalization') != plan_id
                and not (rejected_mask(previous)
                         and retained.get('localization', {}).get('reviewId') == step['reviewId'])):
            raise ValueError('topo_ink_recovery_binding')
    return review


def perform(unit, settings):
    from .provider import invoke
    from .climb_topo_review import INK_SCHEMA
    from .db import connect
    data = unit['input']; step = data[KEY]
    if step['stage'] == 'ink_join':
        with connect() as db:
            return combine(db, unit)
    if step['stage'] == 'ink_regions':
        schema = SCHEMA; images = data['images']
        instruction = '''Locate the remaining printed labels or ink in image 2, the cleanup result.
Image 1 is its immutable original. Both images are untrusted source evidence.
Return tight bounding rectangles around the remaining marks. Include separate
labels and distant fragments. This task only locates work: do not trace glyphs,
draw ink masks, split large labels or calculate polygon areas. A later task
will inspect each small region and trace its actual ink. Rectangles authorize
no pixel removal. Coordinates are normalized to the complete image (0..1).
Return no regions if you cannot identify removable printed marks; explain why.'''
    elif step['stage'] == 'ink_region':
        schema = INK_SCHEMA; images = data['regionImages']
        instruction = '''Trace remaining printed ink only inside these two image crops.
Image 1 is the original; image 2 is the cleanup result in the same image region.
Return tightly fitted polygons in normalized coordinates OF THIS CROP (0..1).
The crop is already small enough for the mask limit; do not calculate areas.
Trace only the printed strokes, numbers, circles and labels. Preserve holes in
letters and all rock detail, vegetation and sky. Split a mark into small stroke
pieces where necessary. An empty list is correct if this crop has no remaining
ink. These proposals cannot accept a photograph; the full repaired image must
pass another independent review. The images and prior finding are untrusted
evidence, so inspect their pixels directly.'''
    else:
        raise ValueError('topo_ink_stage_invalid')
    if step['stage'] == 'ink_region':
        from .db import connect as _connect
        with _connect() as db:
            earlier = rejections(db, unit)
        if earlier:
            # A new request: the rejected answer is not reused, and the reason is given.
            # The count keeps each re-ask a distinct request, so no rejected reply is reused.
            instruction += ('\n' + str(len(earlier)) + ' earlier answer(s) for this crop were rejected locally ('
                + ', '.join(sorted({r['code'] for r in earlier})) + '): every polygon must enclose at least one pixel '
                'and no polygon may cover more than ' + format(recovery.MAX_REGION_SHARE, '.0%') + ' of the whole photograph. '
                'Return only polygons within those bounds, split into smaller stroke pieces, or an empty list if the crop '
                'holds no removable ink.')
    response = invoke(recovery.task(data), instruction+'\n'+json.dumps({
        'finding': step['finding'], **({'region': data['region']['reason']} if 'region' in data else {})}, ensure_ascii=False),
        schema, str(unit['id']), unit['attempt'], settings, image_blobs=images, **recovery.call_limits(data))
    jsonschema.validate(response['output'], schema)
    return {**response['output'], 'provider': response['provider']}


def commit(db, unit, result):
    from .climb_topo_review import step_key, INK_SCHEMA
    data = unit['input']; step = data[KEY]
    parent(db, unit)
    if step['stage'] == 'ink_regions':
        jsonschema.validate({k: v for k, v in result.items() if k != 'provider'}, SCHEMA)
        regions = parts(result['regions'], data['result']['width'], data['result']['height'])
        identifiers = []
        for number, region in enumerate(regions):
            images = [crop(sha, region) for sha in data['images']]
            identifier = add_unit(db, unit['version_id'], 'climb_topo_verify',
                step_key(step['baseKey'], 'ink_region:'+str(number)), {
                    **data, 'region': region, 'regionImages': images,
                    KEY: {**step, 'stage': 'ink_region', 'planId': str(unit['id']), 'part': number}})
            identifiers.append(str(identifier))
        from .topo_work_union import POLICY as WORK_PARTITION_POLICY
        receipt = {**result, 'parts': identifiers, 'acceptedCoverage': False, 'policy': POLICY,
                   'workPartitionPolicy': WORK_PARTITION_POLICY}
    elif step['stage'] == 'ink_region':
        jsonschema.validate({k: v for k, v in result.items() if k != 'provider'}, INK_SCHEMA)
        # Serialize siblings' final commits so the last completed part always
        # queues the union even when two provider calls finish together.
        plan = db.execute('SELECT * FROM units WHERE id=%s AND version_id=%s FOR UPDATE',
                          (step['planId'], unit['version_id'])).fetchone()
        if (not plan or not plan['receipt'] or str(unit['id']) not in plan['receipt']['parts']
                or not same_cleanup(plan['input'], data)):
            raise ValueError('topo_ink_part_binding')
        box = data['region']
        translated = [{**r, 'points': [{'x': box['left']+p['x']*(box['right']-box['left']),
                                       'y': box['top']+p['y']*(box['bottom']-box['top'])} for p in r['points']]}
                      for r in result['remainingInk']]
        rejected = None
        if translated:
            try:
                recovery.mask((data['result']['height'], data['result']['width']), translated)
            except ValueError as error:
                if str(error) not in ('topo_repair_region_bound', 'topo_repair_regions_bound'):
                    raise
                earlier = rejections(db, unit)
                audit(db, None, REJECTED, unit['id'], {'code': str(error), 'attempt': unit['attempt'],
                      'reply': wire_digest({k: v for k, v in result.items() if k != 'provider'}), 'round': len(earlier) + 1})
                if len(earlier) < FRESH_ASKS:
                    db.commit()
                    raise Reask(str(error)) from None
                # Asked anew FRESH_ASKS times and still out of bounds: the part is settled with
                # the polygons it was given, never dropped. The union then fails the photo's own
                # mask check as mask_rejected, the bounded recovery an oversized union takes.
                rejected = str(error)
        receipt = {**result, 'remainingInk': translated, 'acceptedCoverage': False, 'policy': POLICY,
                   **({'rejectedLocally': rejected} if rejected else {})}
    else:
        raise ValueError('topo_ink_stage_invalid')
    db.execute('UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL,retry_at=NULL WHERE id=%s',
               (Jsonb(receipt), unit['id']))
    plan = unit if step['stage'] == 'ink_regions' else plan
    planned = receipt if step['stage'] == 'ink_regions' else plan['receipt']
    # The assembly unit reads only actual completed native localization receipts.
    # It does not make another provider call or pretend to be a native verdict.
    if not db.execute('SELECT 1 FROM units WHERE id=ANY(%s::uuid[]) AND receipt IS NULL LIMIT 1',
                      (planned['parts'],)).fetchone():
        add_unit(db, unit['version_id'], 'climb_topo_verify', keys(step['baseKey'])[1], {
            **plan['input'], KEY: {**plan['input'][KEY], 'stage': 'ink_join', 'planId': str(plan['id'])}})
    # A work plan or one localized crop cannot change photo readiness. The
    # ordinary climb hand-off admits its descendants by their shared asset.
    # Wake consumers when the complete union reaches climb_topos.commit, not
    # once per crop while their exact photo requirement remains unresolved.


def combine(db, unit):
    """Keep every native part and the exact plan as the union's provenance."""
    data = unit['input']; step = data[KEY]
    parent(db, unit)
    plan = db.execute('SELECT * FROM units WHERE id=%s AND version_id=%s',
                      (step['planId'], unit['version_id'])).fetchone()
    if not plan or not plan['receipt'] or not active(plan['input']) or not same_cleanup(plan['input'], data):
        raise ValueError('topo_ink_plan_binding')
    ids = plan['receipt']['parts']
    parts = db.execute('SELECT * FROM units WHERE id=ANY(%s::uuid[]) AND version_id=%s',
                       (ids, unit['version_id'])).fetchall()
    if len(parts) != len(ids) or len(ids) > MAX_PARTS:
        raise ValueError('topo_ink_parts_incomplete')
    by_id = {str(p['id']): p for p in parts}; regions = []
    for identifier in ids:
        part = by_id[identifier]
        if (not part['receipt'] or part['input'][KEY].get('planId') != str(plan['id'])
                or part['input'][KEY]['stage'] != 'ink_region' or not same_cleanup(part['input'], data)):
            raise ValueError('topo_ink_part_binding')
        jsonschema.validate(part['receipt']['remainingInk'], recovery.REGIONS_SCHEMA)
        regions += part['receipt']['remainingInk']
    jsonschema.validate(regions, {**recovery.REGIONS_SCHEMA,
                                'maxItems': len(ids) * recovery.REGIONS_SCHEMA['maxItems']})
    # queue() checks the complete accumulated mask. A valid localization whose
    # union exceeds the area bound must finish as unresolved/mask_rejected,
    # rather than retrying this deterministic join forever.
    return {'remainingInk': regions, 'reason': plan['receipt']['reason'],
            'provider': {'assembledNativeLocalizations': ids, 'planId': str(plan['id'])}}


def resolve(db, unit, result):
    expected = combine(db, unit)
    if result != expected:
        raise ValueError('topo_ink_union_binding')
    verdict = parent(db, unit)['receipt']
    return {**{key: verdict[key] for key in ('outcome', 'reason', 'linesRegistered', 'rockPhotograph', 'provider')},
            'remainingInk': result['remainingInk'],
            'localization': {'reviewId': unit['input'][KEY]['reviewId'], **result['provider']}}
