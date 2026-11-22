"""One budget for every fairness floor: aged lifts, the source floor, the first-read floor and the aged-unit floor (18).

Each floor was bounded on its own (one pick per pass, ~30 aged lifts an hour assumed against ~125 starts an hour), but the
real rate was ~30 AI calls an hour on 2026-11-21: floors together could take most of the seats, and the work the ranking
puts first waited (sidecar-e7, 21:00). Together they take at most SHARE of the last hour's provider calls, never fewer
than MIN_PER_HOUR (one per 30 minutes), so a starved source or unit still moves when calls are few. Every floor pick is
audited (PICK); the count is read through the audit index and reused for USED_SECONDS.
"""
import time
import uuid

SHARE = 0.25
MIN_PER_HOUR = 2
USED_SECONDS = 30
PICK = 'rocksuite.fairness_floor_pick'
AGED_LIFT = 'rocksuite.inference_aged_lift'
RESOURCE = str(uuid.uuid5(uuid.NAMESPACE_URL, 'rockingest:' + PICK))
_used = {'at': None, 'value': 0}


def budget(recent_calls):
    """Floor picks allowed in an hour: SHARE of the last hour's provider calls, at least MIN_PER_HOUR."""
    return max(MIN_PER_HOUR, int(SHARE * max(0, int(recent_calls or 0))))


def recent_calls(known):
    """The last hour's successful provider calls, from root_value.durations (no extra read)."""
    return int((known or {}).get('recent_calls') or 0)


def used(db, *, clock=time.monotonic):
    """Floor picks in the last hour: aged lifts (resource NULL) and the scheduler's floor picks (RESOURCE)."""
    now = clock()
    if _used['at'] is not None and now - _used['at'] < USED_SECONDS:
        return _used['value']
    row = db.execute("""SELECT (SELECT count(*) FROM audit WHERE resource_id IS NULL AND action=%s
            AND created_at>now()-interval '1 hour')+(SELECT count(*) FROM audit WHERE resource_id=%s AND action=%s
            AND created_at>now()-interval '1 hour') AS n""", (AGED_LIFT, RESOURCE, PICK)).fetchone()
    _used.update(at=now, value=int(row['n']) if row else 0)
    return _used['value']


def room(db, known, *, clock=time.monotonic):
    """Floor picks still allowed this hour (0 when the budget is spent)."""
    return max(0, budget(recent_calls(known)) - used(db, clock=clock))


def record(db, floor, unit):
    """Audit one scheduler floor pick and count it at once."""
    from .db import audit
    audit(db, None, PICK, RESOURCE, {'floor': floor, 'unitId': str(unit['id']), 'kind': unit.get('kind'),
                                      'versionId': str(unit.get('version_id'))})
    _used['value'] += 1


def spend_one():
    """Count an aged lift (audited by inference_lanes.lift_aged itself) against the cached use."""
    _used['value'] += 1
