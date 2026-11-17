"""Reconsider a rejected native union after a bounded renderer change.

The retained verdict and every localized polygon remain immutable. This may
schedule the next already-budgeted cleanup, never a photo acceptance.
"""
import time

from . import topo_cleanup_recovery as recovery
from .db import audit
from .fact_revisions import wire_digest

ACTION = 'topo.rejected_mask_rechecked'
LOCK_RETRY_SECONDS = 30
_swept = [float('-inf')]


def reconsider(db, unit):
    from . import climb_topo_review as steps, topo_ink_regions as regions
    data, receipt = unit['input'], unit['receipt'] or {}
    if (not regions.active(data) or data[steps.KEY]['stage'] != 'ink_join'
            or receipt.get('repairStatus') != 'mask_rejected'
            or receipt.get('outcome') != 'UNRESOLVED'
            or not receipt.get('linesRegistered') or not receipt.get('rockPhotograph')
            or data.get('repairRound', 0) >= recovery.rounds(data)):
        return False
    if not db.execute('SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE SKIP LOCKED',
                      (unit['version_id'],)).fetchone():
        return None
    if db.execute('''SELECT 1 FROM audit WHERE action=%s AND resource_id=%s
        AND details->>'maskRecipe'=%s LIMIT 1''', (ACTION, unit['id'], recovery.MASK_RECIPE)).fetchone():
        return False
    root = recovery.root_of(unit)
    latest = db.execute('''SELECT id FROM units WHERE version_id=%s AND kind='climb_topo_verify'
        AND input_key=ANY(%s) ORDER BY ordinal DESC LIMIT 1''', (unit['version_id'], steps.keys(root))).fetchone()
    status = 'newer_work'
    if latest and latest['id'] == unit['id']:
        cleaned = db.execute('''SELECT receipt FROM units WHERE id=%s AND version_id=%s
            AND kind='climb_topo_cleanup' ''', (data['cleanupId'], unit['version_id'])).fetchone()
        if not cleaned or cleaned['receipt'] != data['result']:
            raise ValueError('topo_cleanup_receipt_binding')
        # Rebuild only the deterministic union of real native part receipts.
        # Bind it to the original independent verdict before using its masks.
        bound = regions.resolve(db, unit, regions.combine(db, unit))
        if any(receipt.get(key) != value for key, value in bound.items()):
            raise ValueError('topo_ink_union_binding')
        status = recovery.queue(db, unit, bound)
    audit(db, None, ACTION, unit['id'], {'maskRecipe': recovery.MASK_RECIPE,
        'status': status, 'retainedReceiptSha256': wire_digest(receipt),
        'repairRound': data.get('repairRound', 0), 'acceptedCoverage': False, 'budgetReset': False})
    return status == 'queued'


def plan(db, version_id, root):
    from .climb_topo_review import keys
    unit = db.execute('''SELECT * FROM units WHERE version_id=%s AND kind='climb_topo_verify'
        AND input_key=ANY(%s) ORDER BY ordinal DESC LIMIT 1''', (version_id, keys(root))).fetchone()
    return bool(unit and reconsider(db, unit))


def sweep(db, *, clock=time.monotonic):
    """Retained failures recover without another source or reviewer action."""
    if clock() - _swept[0] < recovery.SWEEP_SECONDS:
        return 0
    _swept[0] = clock()
    from .topo_ink_regions import POLICY
    rows = db.execute('''SELECT u.* FROM units u JOIN versions v ON v.id=u.version_id AND v.current
        JOIN sources s ON s.id=v.source_id AND s.retired_at IS NULL
        WHERE u.kind='climb_topo_verify' AND u.input#>>'{topoVerification,stage}'='ink_join'
        AND u.input#>>'{topoVerification,localizationPolicy}'=%s
        AND u.receipt->>'repairStatus'='mask_rejected'
        AND u.receipt->>'outcome'='UNRESOLVED' AND u.receipt->>'linesRegistered'='true'
        AND u.receipt->>'rockPhotograph'='true'
        AND coalesce((u.input->>'repairRound')::int,0)<%s+
            CASE WHEN u.input#>>'{escalation,policy}'=%s THEN %s ELSE 0 END
        AND NOT EXISTS(SELECT 1 FROM audit a WHERE a.action=%s AND a.resource_id=u.id
            AND a.details->>'maskRecipe'=%s)
        ORDER BY u.ordinal LIMIT 8''', (POLICY, recovery.MAX_ROUNDS, recovery.ESCALATION_POLICY,
            recovery.ESCALATION_ROUNDS, ACTION, recovery.MASK_RECIPE)).fetchall()
    results = [reconsider(db, row) for row in rows]
    if any(result is None for result in results):
        # A busy source has not had its retained masks checked. Retry the
        # skipped work soon, without waiting out the ten-minute interval for
        # completed sweeps. Checked rows already have their once-only audit.
        _swept[0] -= recovery.SWEEP_SECONDS - LOCK_RETRY_SECONDS
    return sum(bool(result) for result in results)
