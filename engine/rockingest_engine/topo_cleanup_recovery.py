"""Bounded image repair from independently observed leftover topo ink.

Every pass starts from the immutable original. Verification supplies small ink
polygons, never replacement source facts; another verification must accept the
result. Exhausting the budget leaves the photo unresolved.
"""
import copy

import jsonschema

from .db import add_unit
from .fact_revisions import wire_digest

RECIPE = 'topo-cleanup-recovery-v1'
MASK_RECIPE = 'topo-native-ink-margin-v1'
MAX_ROUNDS = 2
MAX_REGION_SHARE = .02
MAX_MASK_SHARE = .12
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
    return wire_digest([root, RECIPE, number])


def verification_keys(root):
    from .topo_line_registration import key as registration_key
    return [root, repair_key(root, 'review'), *[repair_key(root, n) for n in range(1, MAX_ROUNDS + 1)],
            *[mask_key(root, n) for n in range(1, MAX_ROUNDS + 1)], registration_key(root)]


def mask_key(root, number):
    return wire_digest([root, MASK_RECIPE, number])


def mask(shape, regions):
    """Reject wide/degenerate masks instead of repainting a rock face."""
    import cv2
    import numpy as np
    jsonschema.validate(regions, REGIONS_SCHEMA)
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
    # Cover four to eight source pixels on each side, never a whole corridor.
    edge = max(9, min(17, round(max(h, w) * .008) | 1))
    output = cv2.dilate(output, np.ones((edge, edge), 'uint8'))
    if output.mean() > MAX_MASK_SHARE:
        raise ValueError('topo_repair_mask_bound')
    return output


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
            or data['result'].get('repairMaskRecipe') == MASK_RECIPE
            or data.get('repairMaskRecipe') == MASK_RECIPE):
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
        mask((data['result']['height'], data['result']['width']), data['repairRegions'])
    except (ValueError, jsonschema.ValidationError):
        return
    next_data = {k: copy.deepcopy(v) for k, v in data.items()
                 if k not in ('result', 'cleanupId', 'images', 'topoVerification', 'sourceLineRegistration')}
    next_data.update(cleanupRootKey=root, repairMaskRecipe=MASK_RECIPE,
                     repairReason='mask_margin_recipe_changed', previousVerificationId=str(row['id']))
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
    if number >= MAX_ROUNDS:
        return 'budget_exhausted'
    accumulated = [*data.get('repairRegions', []), *(regions if result['linesRegistered'] else [])]
    # Enforce geometric bounds before admitting expensive image work. The
    # normalized polygons also bind correctly when display_photo upscales.
    try:
        if accumulated:mask((data['result']['height'], data['result']['width']), accumulated)
    except (ValueError, jsonschema.ValidationError):
        return 'mask_rejected'
    root = data.get('cleanupRootKey', unit['input_key'])
    next_data = {k: copy.deepcopy(v) for k, v in data.items()
                 if k not in ('result', 'cleanupId', 'images', 'topoVerification', 'sourceLineRegistration')}
    next_data.update({'cleanupRootKey': root, 'repairRecipe': RECIPE,
                     'repairRound': number + 1, 'repairRegions': accumulated,
                     'repairReason': 'line_tracing_recipe_changed' if retrace else 'remaining_ink',
                     'previousVerificationId': str(unit['id'])})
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
