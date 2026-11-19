"""Bounded image repair from independently observed leftover topo ink.

Every pass starts from the immutable original. Verification supplies small ink
polygons, never replacement source facts; another verification must accept the
result. Exhausting the budget leaves the photo unresolved, unless the person has
chosen a topo escalation model: that model reviews the last result again and may
run its own bounded rounds (user, 2026-11-16: "when the budget is exhausted
(3 rounds) escalate to more intelligent model if one exists").
"""
import copy
import time

import jsonschema

from .db import add_unit, audit
from .fact_revisions import wire_digest

RECIPE = 'topo-cleanup-recovery-v1'
MASK_RECIPE = 'topo-native-ink-margin-v2'
MASK_RECIPES = ('topo-native-ink-margin-v1', MASK_RECIPE)
CANVAS_RECIPE = 'topo-native-ink-display-canvas-v1'
MAX_ROUNDS = 2
ESCALATION_POLICY = 'topo-escalation-v1'
ESCALATION_TASK = 'topo_escalation'
ESCALATION_ROUNDS = 2
SWEEP_SECONDS = 600
MAX_REGION_SHARE = .02
MAX_MASK_SHARE = .12
MAX_LOCALIZATION_PARTS = 64
REGIONS_SCHEMA = {'type': 'array', 'maxItems': 96, 'items': {
    'type': 'object', 'properties': {
        'reason': {'type': 'string', 'minLength': 1, 'maxLength': 300},
        'points': {'type': 'array', 'minItems': 3, 'maxItems': 40, 'items': {
            'type': 'object', 'properties': {
                'x': {'type': 'number', 'minimum': 0, 'maximum': 1},
                'y': {'type': 'number', 'minimum': 0, 'maximum': 1}},
            'required': ['x', 'y'], 'additionalProperties': False}}},
    'required': ['reason', 'points'], 'additionalProperties': False}}


def repair_key(root, number):
    from .topo_repair import PAINT_RECIPE
    return wire_digest([root, RECIPE, PAINT_RECIPE, number])


def escalation_key(root, number):
    return wire_digest([root, ESCALATION_POLICY, number])


def escalated(data):
    return (data.get('escalation') or {}).get('policy') == ESCALATION_POLICY


def task(data):
    """Escalated work answers on its own configured route, never the ordinary verifiers'."""
    return ESCALATION_TASK if escalated(data) else 'topo_verification'


def call_limits(data):
    """The escalation model gets the quality-first call window; ordinary verification is unchanged."""
    return {'quality_first': True} if escalated(data) else {}


def rounds(data):
    return MAX_ROUNDS + (ESCALATION_ROUNDS if escalated(data) else 0)


def spent(data, verdict):
    """Correctable leftover ink on a registered rock photograph, with no repair round left."""
    return (verdict.get('outcome') == 'UNRESOLVED' and verdict.get('linesRegistered') is True
            and verdict.get('rockPhotograph') is True and data.get('repairRound', 0) >= rounds(data))


def verification_keys(root):
    from .topo_line_registration import key as registration_key
    from .topo_pixel_cleanup import key as repaint_key
    from .topo_clean_reuse import key as clean_reuse_key
    return [root, repair_key(root, 'review'), *[repair_key(root, n) for n in range(1, MAX_ROUNDS + ESCALATION_ROUNDS + 1)],
            *[wire_digest([root, RECIPE, n]) for n in ('review', *range(1, MAX_ROUNDS + ESCALATION_ROUNDS + 1))],
            *[repaint_key(root, n) for n in range(MAX_ROUNDS + ESCALATION_ROUNDS + 1)],
            *[mask_key(root, n, recipe) for recipe in MASK_RECIPES for n in range(1, MAX_ROUNDS + 1)], registration_key(root),
            *[escalation_key(root, n) for n in range(MAX_ROUNDS + 1)], clean_reuse_key(root)]


def mask_key(root, number, recipe=MASK_RECIPE):
    return wire_digest([root, recipe, number])


def localization_limit(result):
    """A bound union has one single-response allowance per validated part.

    The join resolver verifies the exact retained parts before this result reaches
    commit. Ordinary native responses retain their original 96-polygon bound.
    """
    parts = result.get('localization', {}).get('assembledNativeLocalizations')
    if parts is None:
        return REGIONS_SCHEMA['maxItems']
    if not isinstance(parts, list) or len(parts) > MAX_LOCALIZATION_PARTS or len(set(parts)) != len(parts):
        raise ValueError('topo_ink_parts_bound')
    return len(parts) * REGIONS_SCHEMA['maxItems']


def mask(shape, regions, *, max_regions=REGIONS_SCHEMA['maxItems']):
    """Reject wide/degenerate masks instead of repainting a rock face."""
    import cv2
    import numpy as np
    if (type(max_regions) is not int or not 0 <= max_regions <=
            MAX_LOCALIZATION_PARTS * REGIONS_SCHEMA['maxItems'] * (MAX_ROUNDS + ESCALATION_ROUNDS)):
        raise ValueError('topo_repair_regions_bound')
    jsonschema.validate(regions, {**REGIONS_SCHEMA, 'maxItems': max_regions})
    h, w = shape[:2]
    output = np.zeros((h, w), 'uint8')
    for region in regions:
        points = np.array([[round(p['x'] * (w - 1)), round(p['y'] * (h - 1))]
                           for p in region['points']], 'int32')
        area = cv2.contourArea(points)
        if area < 1 or area / (h * w) > MAX_REGION_SHARE:
            raise ValueError('topo_repair_region_bound')
        cv2.fillPoly(output, [points], 1)
    # A traced glyph still has a faint antialiased fringe. Leaving that fringe
    # visible makes inpainting reconstruct the label inside its native mask.
    # Cover four to eight canvas pixels on each side, never a whole corridor.
    edge = max(9, min(17, round(max(h, w) * .008) | 1))
    # Keep every native polygon and at least the four-pixel fringe. A wider
    # optional fringe must not reject otherwise bounded ink: choose the widest
    # permitted margin that still fits the same total removal limit.
    for size in range(edge, 8, -2):
        padded = cv2.dilate(output, np.ones((size, size), 'uint8'))
        if padded.mean() <= MAX_MASK_SHARE:
            return padded
    raise ValueError('topo_repair_mask_bound')


def paint_size(width, height):
    """The native polygons and painter use one bounded display-size canvas.

    Every repair resamples the immutable original, never the last inpainted
    result. The pixel margin and area bounds must describe the same pixels in
    admission and painting; small originals otherwise fail after admission.
    """
    from .source_topos import display_size
    size = display_size(width, height)
    if width * height > 12_000_000 or size[0] * size[1] > 12_000_000:
        raise ValueError('topo_cleanup_pixel_bound')
    return size


def paint_shape(data):
    import io
    from PIL import Image
    from . import blobs
    with Image.open(io.BytesIO(blobs.read(data['imageBlob']))) as image:
        width, height = paint_size(*image.size)
    return height, width


def recover_mask(db, version_id, root):
    """Recompute an old renderer's exact native mask once, keeping its round.

    This supplies no new polygons and spends no additional corrective pass.
    The original, failed output and paid verdict stay immutable; the corrected
    renderer creates a new output needing another independent full-photo check.
    """
    from .climb_topo_review import keys
    row = db.execute("""SELECT * FROM units WHERE version_id=%s AND kind='climb_topo_verify'
        AND input_key=ANY(%s) AND receipt IS NOT NULL
        AND (input#>>'{topoVerification,stage}'='review' OR NOT input ? 'topoVerification')
        ORDER BY ordinal DESC LIMIT 1""", (version_id, keys(root))).fetchone()
    if not row:
        return
    data = row['input']; verdict = row['receipt']; number = data.get('repairRound', 0)
    if (verdict.get('outcome') != 'UNRESOLVED' or not verdict.get('linesRegistered')
            or not verdict.get('rockPhotograph') or not data.get('repairRegions')
            or not 1 <= number <= MAX_ROUNDS
            or data['result'].get('repairMaskRecipe') in MASK_RECIPES
            or data.get('repairMaskRecipe') in MASK_RECIPES):
        return
    key = mask_key(root, number)
    if db.execute("SELECT 1 FROM units WHERE version_id=%s AND kind='climb_topo_cleanup' AND input_key=%s",
                  (version_id, key)).fetchone():
        return
    cleaned = db.execute("SELECT receipt FROM units WHERE id=%s AND version_id=%s AND kind='climb_topo_cleanup'",
                         (data['cleanupId'], version_id)).fetchone()
    if not cleaned or cleaned['receipt'] != data['result']:
        raise ValueError('topo_cleanup_receipt_binding')
    # Bounds still apply with the corrected margin. Never turn a rejected
    # native mask into permission to paint a larger part of the photograph.
    try:
        mask(paint_shape(data), data['repairRegions'],
             max_regions=data.get('repairRegionLimit', REGIONS_SCHEMA['maxItems']))
    except (ValueError, jsonschema.ValidationError):
        return
    next_data = {k: copy.deepcopy(v) for k, v in data.items()
                 if k not in ('result', 'cleanupId', 'images', 'topoVerification', 'sourceLineRegistration')}
    next_data.update(cleanupRootKey=root, repairMaskRecipe=MASK_RECIPE,
                     repairReason='mask_margin_recipe_changed', previousVerificationId=str(row['id']))
    next_data.pop('reusePreparationId', None)
    add_unit(db, version_id, 'climb_topo_cleanup', key, next_data)


def queue(db, unit, result):
    """One immutable, idempotent cleanup unit per bounded corrective pass."""
    data = unit['input']
    number = data.get('repairRound', 0)
    regions = result.get('remainingInk', [])
    from .topo_repair import LINE_TRACING_RECIPE
    from .topo_line_registration import POLICY as REGISTRATION_POLICY
    retrace = (result['rockPhotograph'] and not result['linesRegistered']
               and data.get('lineRegistrationPolicy') != REGISTRATION_POLICY
               and data['result'].get('lineTracingRecipe') != LINE_TRACING_RECIPE)
    if not result['rockPhotograph'] or not retrace and (not regions or not result['linesRegistered']):
        return None
    if number >= rounds(data):
        return 'escalation_exhausted' if escalated(data) else 'budget_exhausted'
    accumulated = [*data.get('repairRegions', []), *(regions if result['linesRegistered'] else [])]
    # Enforce geometric bounds before admitting expensive image work. The
    # normalized polygons are rasterized on the exact canvas used by clean().
    try:
        limit = localization_limit(result)
        jsonschema.validate(regions, {**REGIONS_SCHEMA, 'maxItems': limit})
        limit = (data.get('repairRegionLimit', REGIONS_SCHEMA['maxItems']) if data.get('repairRegions') else 0) + limit
        if accumulated:
            mask(paint_shape(data), accumulated, max_regions=limit)
    except (ValueError, jsonschema.ValidationError):
        return 'mask_rejected'
    root = data.get('cleanupRootKey', unit['input_key'])
    next_data = {k: copy.deepcopy(v) for k, v in data.items()
                 if k not in ('result', 'cleanupId', 'images', 'topoVerification', 'sourceLineRegistration')}
    next_data.update({'cleanupRootKey': root, 'repairRecipe': RECIPE,
                     'repairRound': number + 1, 'repairRegions': accumulated, 'repairRegionLimit': limit,
                     'repairReason': 'line_tracing_recipe_changed' if retrace else 'remaining_ink',
                     'previousVerificationId': str(unit['id'])})
    # A review can reject shared pixels. A corrective paint pass must then
    # process its actual mask instead of reusing the rejected image again.
    next_data.pop('reusePreparationId', None)
    add_unit(db, unit['version_id'], 'climb_topo_cleanup', repair_key(root, number + 1), next_data)
    return 'queued'


def recover_tracing(db, version_id, root):
    """Retry old simplification failures once through the existing bounded loop.

    Keep the source lines and old verdict immutable. A new cleanup and new
    independent verification are mandatory; a current tracer failure goes back
    to native source review instead of being retried indefinitely.
    """
    row=db.execute("""SELECT * FROM units WHERE version_id=%s AND kind='climb_topo_verify'
        AND input_key=ANY(%s) ORDER BY ordinal DESC LIMIT 1""",(version_id,verification_keys(root))).fetchone()
    if not row or not row['receipt'] or row['receipt'].get('preparation'):
        return
    result=row['receipt']
    if result.get('outcome')=='UNRESOLVED' and result.get('rockPhotograph') and not result.get('linesRegistered'):
        queue(db,row,result)


def recover_legacy(db, version_id, root):
    """Revisit old unresolved verdicts once, retaining the original receipts.

    Old verification could describe leftover ink but could not localize it for
    cleanup. Pending old jobs already use the current verifier after rollout.
    """
    row = db.execute("SELECT input,receipt FROM units WHERE version_id=%s AND kind='climb_topo_verify' AND input_key=%s",
                     (version_id, root)).fetchone()
    if (not row or not row['receipt'] or row['receipt'].get('repairRecipe')
            or row['receipt'].get('preparation') or row['receipt'].get('replannedTopoVerification')):
        return
    add_unit(db, version_id, 'climb_topo_verify', repair_key(root, 'review'),
             {**row['input'], 'cleanupRootKey': root, 'repairRecipe': RECIPE})


def escalation_route(db):
    row = db.execute('SELECT configuration FROM settings WHERE id=1').fetchone()
    policy = (row['configuration'].get('routing') or {}).get('tasks', {}).get(ESCALATION_TASK) if row else None
    return bool(policy and policy.get('primary'))


# An escalated review whose route has no enabled account waits without polling
# (sidecar-e7, 2026-11-19): it asked again every ~80 s, 102 times for one Cabo
# photo with Claude disabled. The escalation sweep wakes it once an account of
# the route's kind is enabled again; the code says why it waits.
PARKED = 'topo_escalation_route_unavailable'
PARK_SECONDS = 30 * 86400


def escalation_available(db):
    """A chosen escalation route with at least one enabled account of its kind."""
    from .provider import configured_accounts
    row = db.execute('SELECT configuration FROM settings WHERE id=1').fetchone()
    if not row or not row['configuration'].get('connections'):
        return False
    policy = (row['configuration'].get('routing') or {}).get('tasks', {}).get(ESCALATION_TASK) or {}
    return any(choice and configured_accounts(row['configuration'], choice)
               for choice in [policy.get('primary'), *policy.get('fallbacks', [])])


def park_escalation(db, unit, code):
    """Park an escalated review that no account can take; True when parked."""
    from .recovery import NO_ROUTE
    if (unit['kind'] != 'climb_topo_verify' or not escalated(unit['input'])
            or code not in ('provider_account_unavailable', NO_ROUTE) or escalation_available(db)):
        return False
    db.execute('''UPDATE units SET attempt=attempt+1,workflow_id=NULL,error_code=%s,
        retry_at=now()+make_interval(secs=>%s) WHERE id=%s''', (PARKED, PARK_SECONDS, unit['id']))
    if unit.get('error_code') != PARKED:
        audit(db, None, 'topo.escalation_parked', unit['id'], {'reason': code, 'task': ESCALATION_TASK})
    return True


def wake_parked(db):
    return db.execute("""UPDATE units SET retry_at=NULL WHERE kind='climb_topo_verify' AND error_code=%s
        AND receipt IS NULL AND workflow_id IS NULL AND input ? 'escalation' RETURNING id,version_id""", (PARKED,)).fetchall()


def root_of(unit):
    data = unit['input']
    return (data.get('topoVerification') or {}).get('rootKey') or data.get('cleanupRootKey', unit['input_key'])


def escalate(db, unit):
    """Queue one escalated review of the same completed cleanup.

    The spent verdict and its paid receipts stay immutable. Without a chosen
    escalation route nothing changes and the photo keeps waiting. The escalated
    review inspects the originals independently; its own verdict alone can
    accept the photo or plan the escalation's bounded rounds.
    """
    data = unit['input']
    if escalated(data) or not data.get('images') or not data.get('result') or not data.get('cleanupId'):
        return None
    if not escalation_route(db):
        return None
    from .climb_topo_review import KEY, POLICY
    root = root_of(unit); number = data.get('repairRound', 0)
    key = escalation_key(root, number)
    if not db.execute("SELECT 1 FROM units WHERE version_id=%s AND kind='climb_topo_verify' AND input_key=%s",
                      (unit['version_id'], key)).fetchone():
        next_data = {k: copy.deepcopy(v) for k, v in data.items() if k not in (KEY, 'region', 'regionImages')}
        next_data.update(cleanupRootKey=root, escalation={
            'policy': ESCALATION_POLICY, 'task': ESCALATION_TASK, 'fromVerificationId': str(unit['id'])})
        next_data[KEY] = {'policy': POLICY, 'stage': 'review', 'rootKey': root, 'baseKey': key}
        add_unit(db, unit['version_id'], 'climb_topo_verify', key, next_data)
        audit(db, None, 'topo.verification_escalated', unit['id'], {
            'policy': ESCALATION_POLICY, 'task': ESCALATION_TASK, 'repairRound': number,
            'reason': 'repair_budget_exhausted', 'acceptedCoverage': False})
    return 'escalation_queued'


_swept = [float('-inf')]


def sweep(db, *, clock=time.monotonic):
    """Escalate photos that spent their budget before an escalation model was chosen."""
    if clock() - _swept[0] < SWEEP_SECONDS or not escalation_route(db):
        return 0
    _swept[0] = clock()
    if escalation_available(db):
        woken = wake_parked(db)
        if woken:
            audit(db, None, 'topo.escalation_woken', None, {'units': len(woken)})
            from .climb_execution import hand_off
            for version_id in sorted({str(r['version_id']) for r in woken}):
                hand_off(version_id)
    from .climb_topo_review import keys
    # Before escalation existed, a spent review step was recorded as an unresolved localization.
    rows = db.execute("""SELECT u.* FROM units u JOIN versions v ON v.id=u.version_id AND v.current
        JOIN sources s ON s.id=v.source_id AND s.retired_at IS NULL
        WHERE u.kind='climb_topo_verify' AND u.receipt->>'outcome'='UNRESOLVED'
        AND u.receipt->>'repairStatus' IN ('budget_exhausted','repair_localization_unresolved')
        AND COALESCE((u.input->>'repairRound')::int,0)>=%s AND NOT u.input ? 'escalation'
        ORDER BY u.ordinal""", (MAX_ROUNDS,)).fetchall()
    queued = 0
    for row in rows:
        if not spent(row['input'], row['receipt']):
            continue
        latest = db.execute("""SELECT id FROM units WHERE version_id=%s AND kind='climb_topo_verify'
            AND input_key=ANY(%s) ORDER BY ordinal DESC LIMIT 1""", (row['version_id'], keys(root_of(row)))).fetchone()
        # Only the photo's current verdict; a newer review or repair already supersedes it.
        if latest and latest['id'] == row['id'] and escalate(db, row):
            queued += 1
    return queued
