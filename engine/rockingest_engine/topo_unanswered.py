"""A topo verification that keeps failing settles as unanswered, and reopens once when another provider is there (18).

The same pattern as train 17's coordinate checks (printed_coordinates.failed, bound 3), with the bound e7 ruled for topo
verification (2026-11-21, ruling (b)): after UNANSWERED_AFTER failed provider calls (failed or partial attempts; a wait
for a slot, an account or host capacity is no call) a review-stage or legacy verification settles with the receipt
{'verified': None, 'unanswered': <code>, 'failedCalls': n, 'policy'} and one audit. Its receipt is not display-ready
(climb_topos.display_ready), so its climbs keep waiting on the photograph as before, visibly, with no paid retry.

Ink-region parts are bounded by topo_ink_regions (parked) and their plans read each part's receipt: they are left alone.

Once, ever, per unit (REOPENED audit), an unanswered verification reopens when an enabled account of a provider its
failures did not come from is available (completion_policy.available_providers): a Grok-only streak is not final.
"""
import time

from psycopg.types.json import Jsonb

UNANSWERED_AFTER = 5
UNANSWERED = 'climbs.topo_verification_unanswered'
REOPENED = 'climbs.topo_verification_reopened'
POLICY = 'topo-verification-unanswered-v1'
REOPEN_EVERY_SECONDS = 600
REOPEN_BATCH = 20
_checked = [float('-inf')]


def bounded(unit):
    """Whether this verification is one this bound applies to: review stage, or a legacy request without steps."""
    from .climb_topo_review import KEY
    stage = ((unit.get('input') or {}).get(KEY) or {}).get('stage')
    return unit.get('kind') == 'climb_topo_verify' and stage in (None, 'review')


def failed(db, unit, code):
    """Settle the verification as unanswered once it has UNANSWERED_AFTER failed calls; True when it did."""
    from .recovery import execution_wait
    if not bounded(unit) or execution_wait(code):
        return False
    calls = db.execute("SELECT count(*) n FROM agent_attempts WHERE unit_id=%s AND state IN ('failed','partial')",
                       (unit['id'],)).fetchone()['n']
    if calls < UNANSWERED_AFTER:
        return False
    from .db import audit
    receipt = {'verified': None, 'unanswered': code, 'failedCalls': calls, 'policy': POLICY, 'acceptedCoverage': False}
    db.execute('UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL,retry_at=NULL WHERE id=%s AND receipt IS NULL',
               (Jsonb(receipt), unit['id']))
    audit(db, None, UNANSWERED, unit['version_id'], {'unitId': str(unit['id']), 'assetId': (unit.get('input') or {}).get('assetId'),
          'reason': code, 'failedCalls': calls, 'policy': POLICY})
    return True


def reopen_due(failed_providers, available, reopened_before):
    if reopened_before or not failed_providers:
        return False
    return bool(set(available) - set(failed_providers))


def maintain(db, *, clock=None):
    """Reopen, once each, unanswered verifications whose failures came only from providers that are not the only ones
    available now. Every REOPEN_EVERY_SECONDS, at most REOPEN_BATCH per pass; the reopened unit ids."""
    from .completion_policy import available_providers
    from .db import audit
    now = (clock or time.monotonic)()
    if now - _checked[0] < REOPEN_EVERY_SECONDS:
        return []
    _checked[0] = now
    rows = db.execute("""SELECT u.id,u.version_id FROM units u JOIN versions v ON v.id=u.version_id AND v.current
        JOIN sources s ON s.id=v.source_id AND s.retired_at IS NULL
        WHERE u.kind='climb_topo_verify' AND u.receipt->>'policy'=%s AND u.receipt ? 'unanswered'
        AND NOT EXISTS(SELECT 1 FROM audit a WHERE a.resource_id=u.id AND a.action=%s)
        ORDER BY u.completed_at LIMIT %s""", (POLICY, REOPENED, REOPEN_BATCH)).fetchall()
    if not rows:
        return []
    available = available_providers(db)
    reopened = []
    for row in rows:
        failed_on = [r['provider'] for r in db.execute("""SELECT DISTINCT provider FROM agent_attempts
            WHERE unit_id=%s AND state IN ('failed','partial') AND provider IS NOT NULL""", (row['id'],)).fetchall()]
        if not reopen_due(failed_on, available, False):
            continue
        if db.execute("""UPDATE units SET receipt=NULL,completed_at=NULL,workflow_id=NULL,error_code=NULL,retry_at=NULL
                WHERE id=%s AND receipt->>'policy'=%s RETURNING id""", (row['id'], POLICY)).fetchone():
            audit(db, None, REOPENED, row['id'], {'failedProviders': sorted(failed_on), 'availableProviders': sorted(available),
                                                   'policy': POLICY})
            reopened.append(str(row['id']))
    return reopened
