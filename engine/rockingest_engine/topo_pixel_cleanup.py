"""Recover old preserved photographs without resetting their corrective budget.

The former renderer overwrote overlapping predictions and reused its own fill
as context. Its preserved-source verdicts are immutable evidence, not clean
display proofs. One versioned rerender needs a new independent verification.
"""
import copy
import time

from .db import add_unit, audit
from .fact_revisions import wire_digest
from .topo_repair import PAINT_RECIPE

SWEEP_SECONDS = 600
_swept = [float('-inf')]


def key(root, number):
    return wire_digest([root, PAINT_RECIPE, number])


def preserved_root(db, version_id, asset_id, lines):
    """Keep shared-photo work shared even when the former proof is rejected."""
    from .topo_cleanup_recovery import root_of
    wanted = {wire_digest(line) for line in lines}
    rows = db.execute('''SELECT u.* FROM units u JOIN climb_media_assets a ON a.asset_id=%s
        WHERE u.version_id=%s AND u.kind='climb_topo_verify' AND u.input->>'assetId'=%s
        AND u.receipt->>'outcome'='ORIGINAL_PRESERVED'
        AND u.input->>'originalSha256'=a.sha256
        ORDER BY u.ordinal DESC LIMIT 128''', (asset_id, version_id, asset_id)).fetchall()
    for row in rows:
        if wanted <= {wire_digest(line) for line in row['input']['lines']}:
            return root_of(row)
    return None


def recover(db, version_id, root):
    from .climb_topo_review import keys
    from .topo_cleanup_recovery import rounds
    row = db.execute('''SELECT * FROM units WHERE version_id=%s AND kind='climb_topo_verify'
        AND input_key=ANY(%s) ORDER BY ordinal DESC LIMIT 1''', (version_id, keys(root))).fetchone()
    if not row or not row['receipt']:
        return None
    data, verdict = row['input'], row['receipt']
    result = data.get('result') or {}
    number = data.get('repairRound', 0)
    if (verdict.get('outcome') != 'ORIGINAL_PRESERVED'
            or verdict.get('linesRegistered') is not True or verdict.get('rockPhotograph') is not True
            or result.get('attempted') is not True or result.get('pixelCleanupRecipe') == PAINT_RECIPE
            or not 0 <= number <= rounds(data)):
        return None
    identifier = key(root, number)
    existing = db.execute('''SELECT id FROM units WHERE version_id=%s
        AND kind='climb_topo_cleanup' AND input_key=%s''', (version_id, identifier)).fetchone()
    if existing:
        return str(existing['id'])
    cleaned = db.execute('''SELECT receipt FROM units WHERE id=%s AND version_id=%s
        AND kind='climb_topo_cleanup' ''', (data['cleanupId'], version_id)).fetchone()
    if not cleaned or cleaned['receipt'] != result:
        raise ValueError('topo_cleanup_receipt_binding')
    next_data = {k: copy.deepcopy(v) for k, v in data.items() if k not in
                 ('result', 'cleanupId', 'images', 'topoVerification', 'sourceLineRegistration', 'reusePreparationId')}
    next_data.update(cleanupRootKey=root, pixelCleanupRecipe=PAINT_RECIPE,
                     repairRound=number, repairReason='overlapping_renderer_changed',
                     previousVerificationId=str(row['id']))
    work = add_unit(db, version_id, 'climb_topo_cleanup', identifier, next_data)
    audit(db, None, 'topo.pixel_cleanup_replanned', row['id'], {
        'workId': str(work), 'recipe': PAINT_RECIPE, 'repairRound': number,
        'retainedReceiptSha256': wire_digest(verdict), 'acceptedCoverage': False})
    from .climb_assembly import request
    request(db, version_id, asset_id=data['assetId'])
    return str(work)


def sweep(db, *, clock=time.monotonic):
    """Completed deliveries also owe recovery; a reviewer need not restart them."""
    if clock() - _swept[0] < SWEEP_SECONDS:
        return 0
    _swept[0] = clock()
    rows = db.execute('''SELECT u.* FROM units u JOIN versions v ON v.id=u.version_id AND v.current
        JOIN sources s ON s.id=v.source_id AND s.retired_at IS NULL
        WHERE u.kind='climb_topo_verify' AND u.receipt->>'outcome'='ORIGINAL_PRESERVED'
        AND u.input#>>'{result,pixelCleanupRecipe}' IS DISTINCT FROM %s
        ORDER BY u.ordinal LIMIT 128''', (PAINT_RECIPE,)).fetchall()
    from .topo_cleanup_recovery import root_of
    return sum(bool(recover(db, row['version_id'], root_of(row))) for row in rows)
