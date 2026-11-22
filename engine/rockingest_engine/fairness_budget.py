"""One budget for every fairness floor: aged lifts, the source floor, the first-read floor and the aged-unit floor (18).

Each floor was bounded on its own (one pick per pass, ~30 aged lifts an hour assumed against ~125 starts an hour), but the
real rate was ~30 AI calls an hour on 2026-11-21: floors together could take most of the seats, and the work the ranking
puts first waited (sidecar-e7, 21:00). Together they take at most SHARE of the last hour's provider calls, never fewer
than MIN_PER_HOUR (one per 30 minutes), so a starved source or unit still moves when calls are few. Every floor pick is
audited (PICK); the count is read through the audit index and reused for USED_SECONDS.

The quarter is a quarter of the last hour's call SECONDS (19k, 2026-11-22): counted in picks, aged-lifted map calibrations
(~196 s on Grok) against ~50-s reviews took about half the capacity, and from 14:50 Grok's whole slot, so climb questions
and photo checks had no start for over 30 min (sidecar-e7). Each pick is charged its kind's median call length
(call_seconds); room() still answers in picks of the hour's typical length, so every caller reads it as before. With no
seconds known, every call counts DEFAULT_CALL_SECONDS and the budget is the old pick count exactly.
"""
import time
import uuid

SHARE = 0.25
MIN_PER_HOUR = 2
USED_SECONDS = 30
PICK = 'rocksuite.fairness_floor_pick'
AGED_LIFT = 'rocksuite.inference_aged_lift'
RESOURCE = str(uuid.uuid5(uuid.NAMESPACE_URL, 'rockingest:' + PICK))
_used = {'at': None, 'value': 0, 'kinds': {}}


def _default_seconds():
    from .root_value import DEFAULT_CALL_SECONDS
    return DEFAULT_CALL_SECONDS


def call_seconds(known, kind):
    """A pick's charge: its kind's median call length on the provider serving it most now, else over all, else the default."""
    known = known or {}
    primary = (known.get('primary') or {}).get(kind) or known.get('primary_any')
    seconds = (known.get('provider') or {}).get((kind, primary)) or (known.get('kind') or {}).get(kind)
    return float(seconds) if seconds else _default_seconds()


def recent_seconds(known):
    """The last hour's call seconds (root_value.durations), or its calls at the default length when not known."""
    seconds = float((known or {}).get('recent_seconds') or 0)
    return seconds if seconds > 0 else recent_calls(known) * _default_seconds()


def typical_seconds(known):
    """The hour's mean call length: the unit room() answers in."""
    calls = recent_calls(known)
    return recent_seconds(known) / calls if calls > 0 and recent_seconds(known) > 0 else _default_seconds()


def budget_seconds(known):
    """Floor seconds allowed in an hour: SHARE of the last hour's call seconds, at least MIN_PER_HOUR typical calls."""
    return max(MIN_PER_HOUR * typical_seconds(known), SHARE * recent_seconds(known))


def budget(recent_calls):
    """Floor picks allowed in an hour: SHARE of the last hour's provider calls, at least MIN_PER_HOUR."""
    return max(MIN_PER_HOUR, int(SHARE * max(0, int(recent_calls or 0))))


def recent_calls(known):
    """The last hour's successful provider calls, from root_value.durations (no extra read)."""
    return int((known or {}).get('recent_calls') or 0)


USED_SQL = """SELECT details->>'kind' AS kind, count(*) AS n FROM audit WHERE resource_id IS NULL AND action=%s
        AND created_at>now()-interval '1 hour' GROUP BY 1
    UNION ALL SELECT details->>'kind', count(*) FROM audit WHERE resource_id=%s AND action=%s
        AND created_at>now()-interval '1 hour' GROUP BY 1"""


def used_kinds(db, *, clock=time.monotonic):
    """Floor picks in the last hour by kind: aged lifts (resource NULL) and the scheduler's floor picks (RESOURCE)."""
    now = clock()
    if _used['at'] is not None and now - _used['at'] < USED_SECONDS:
        return _used['kinds']
    kinds = {}
    for row in db.execute(USED_SQL, (AGED_LIFT, RESOURCE, PICK)).fetchall():
        kinds[row['kind']] = kinds.get(row['kind'], 0) + int(row['n'])
    _used.update(at=now, value=sum(kinds.values()), kinds=kinds)
    return kinds


def used(db, *, clock=time.monotonic):
    """Floor picks in the last hour, of any kind."""
    return sum(used_kinds(db, clock=clock).values())


def used_seconds(db, known, *, clock=time.monotonic):
    """Seconds the last hour's floor picks are charged (call_seconds of each pick's kind)."""
    return sum(n * call_seconds(known, kind) for kind, n in used_kinds(db, clock=clock).items())


def room(db, known, *, clock=time.monotonic):
    """Floor picks still allowed this hour, in calls of the hour's typical length (0 when the budget is spent)."""
    left = budget_seconds(known) - used_seconds(db, known, clock=clock)
    return max(0, int(left // typical_seconds(known)))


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


# The climb-lane floor has its own reserve too (19k, 2026-11-22: with the shared budget spent by aged lifts, climb questions
# and photo checks waited behind them): up to CLIMB_PER_HOUR picks an hour even when the shared budget is spent. Its picks
# still count in the shared budget, so they come out of the aged lifts' room first.
CLIMB_FLOORS = ('climb_lane_floor',)
CLIMB_PER_HOUR = 12  # one per CLIMB_FLOOR_SECONDS (300 s) at most (19l)
_climb_used = {'at': None, 'value': 0}


def climb_used(db, *, clock=time.monotonic):
    """Climb-lane floor picks in the last hour, from the scheduler's floor-pick audits (resource + action index)."""
    now = clock()
    if _climb_used['at'] is not None and now - _climb_used['at'] < USED_SECONDS:
        return _climb_used['value']
    row = db.execute("""SELECT count(*) AS n FROM audit WHERE resource_id=%s AND action=%s AND created_at>now()-interval '1 hour'
        AND details->>'floor'=ANY(%s)""", (RESOURCE, PICK, list(CLIMB_FLOORS))).fetchone()
    _climb_used.update(at=now, value=int(row['n']) if row else 0)
    return _climb_used['value']


def climb_room(db, *, clock=time.monotonic):
    """Climb-lane floor picks still reserved this hour, whatever the shared budget says."""
    return max(0, CLIMB_PER_HOUR - climb_used(db, clock=clock))


def record(db, floor, unit, extra=None):
    """Audit one scheduler floor pick and count it at once."""
    from .db import audit
    audit(db, None, PICK, RESOURCE, {'floor': floor, 'unitId': str(unit['id']), 'kind': unit.get('kind'),
                                      'versionId': str(unit.get('version_id')), **(extra or {})})
    _count(unit.get('kind'))
    if floor in CLIMB_FLOORS:
        _climb_used['value'] += 1
    if floor in READING_FLOORS:
        _reading_used['value'] += 1
    if floor in AGED_FLOORS:
        _aged_used['value'] += 1


def _count(kind):
    _used['value'] += 1
    _used['kinds'][kind] = _used['kinds'].get(kind, 0) + 1


def spend_one(kind=None):
    """Count an aged lift (audited by inference_lanes.lift_aged itself) against the cached use."""
    _count(kind)
