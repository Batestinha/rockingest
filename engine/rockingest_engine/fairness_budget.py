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


# Readings have their own reserve inside the budget (sidecar-e7, 2026-11-22): on 2026-11-22 seven partly read guides' next
# readings waited 2-8 h with no floor while the aged-unit floor took the budget. The first-read and reading floors may
# take up to READING_PER_HOUR picks an hour even when the shared budget is spent (a pick happens only when one waits, so
# it is min(waiting, READING_PER_HOUR)).
READING_FLOORS = ('first_read_floor', 'reading_floor')
READING_PER_HOUR = 2
_reading_used = {'at': None, 'value': 0}


def reading_used(db, *, clock=time.monotonic):
    """Reading-floor picks in the last hour, from the scheduler's floor-pick audits (resource + action index)."""
    now = clock()
    if _reading_used['at'] is not None and now - _reading_used['at'] < USED_SECONDS:
        return _reading_used['value']
    row = db.execute("""SELECT count(*) AS n FROM audit WHERE resource_id=%s AND action=%s AND created_at>now()-interval '1 hour'
        AND details->>'floor'=ANY(%s)""", (RESOURCE, PICK, list(READING_FLOORS))).fetchone()
    _reading_used.update(at=now, value=int(row['n']) if row else 0)
    return _reading_used['value']


def reading_room(db, *, clock=time.monotonic):
    """Reading picks still reserved this hour, whatever the shared budget says."""
    return max(0, READING_PER_HOUR - reading_used(db, clock=clock))


# Climb-holding work waiting interpretation_schedule.AGED_UNIT_SECONDS has its own reserve too (19e, 2026-11-22: reviews and
# repairs of three smaller guides held climbs 2-14 h behind Cabo's backlog): up to AGED_PER_HOUR aged-unit picks an hour
# even when the shared budget is spent.
AGED_FLOORS = ('aged_unit_floor',)
AGED_PER_HOUR = 2
_aged_used = {'at': None, 'value': 0}


def aged_used(db, *, clock=time.monotonic):
    """Aged-unit floor picks in the last hour, from the scheduler's floor-pick audits (resource + action index)."""
    now = clock()
    if _aged_used['at'] is not None and now - _aged_used['at'] < USED_SECONDS:
        return _aged_used['value']
    row = db.execute("""SELECT count(*) AS n FROM audit WHERE resource_id=%s AND action=%s AND created_at>now()-interval '1 hour'
        AND details->>'floor'=ANY(%s)""", (RESOURCE, PICK, list(AGED_FLOORS))).fetchone()
    _aged_used.update(at=now, value=int(row['n']) if row else 0)
    return _aged_used['value']


def aged_room(db, *, clock=time.monotonic):
    """Aged-unit picks still reserved this hour, whatever the shared budget says."""
    return max(0, AGED_PER_HOUR - aged_used(db, clock=clock))


def record(db, floor, unit):
    """Audit one scheduler floor pick and count it at once."""
    from .db import audit
    audit(db, None, PICK, RESOURCE, {'floor': floor, 'unitId': str(unit['id']), 'kind': unit.get('kind'),
                                      'versionId': str(unit.get('version_id'))})
    _used['value'] += 1
    if floor in READING_FLOORS:
        _reading_used['value'] += 1
    if floor in AGED_FLOORS:
        _aged_used['value'] += 1


def spend_one():
    """Count an aged lift (audited by inference_lanes.lift_aged itself) against the cached use."""
    _used['value'] += 1
