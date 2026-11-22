"""A version's climb lane: more than one climb unit in flight when its climb backlog is large (19b, 2026-11-22).

db._dispatch_units admits one extract-lane unit in flight per version. With priority-9 climb units waiting ~40-45 min
in the shared inference queue, Cabo da Roca's 3,595 open climb_assess units got ~1-2 calls an hour (none started after
02:33:46 on 2026-11-22): a stall by the user's rule, though nothing was broken (sidecar-e7 approved SEATS = 3 over
BACKLOG = 200). While a version's lane holds only climb units, it may hold up to SEATS of them when more than BACKLOG of
its climb units are open, undispatched and due. Each keeps its own tier priority in the shared queue, so interpretation
(p0) and other sources keep their turns; work that is not climb work still has the version's lane to itself.

The backlog is a bounded count (at most BACKLOG + 1 rows) cached per version for CACHE_SECONDS. Every dispatch on an
extra seat is audited (SEAT, resource = the version): climb units started per version per hour are read through the
audit's (resource_id, action, created_at) index.
"""
import time

SEATS = 3
BACKLOG = 200
CACHE_SECONDS = 120
SEAT = 'rocksuite.climb_lane_seat'
_backlog = {}


def seats(open_units):
    """Climb units a version may have in flight at once."""
    return SEATS if open_units > BACKLOG else 1


def backlog(db, version_id, *, clock=time.monotonic):
    """Open, undispatched, due climb units of the version (photo checks and topo verifications have their own lane),
    counted up to BACKLOG + 1."""
    from .inference_lanes import MEDIA_KINDS
    now, key = clock(), str(version_id)
    hit = _backlog.get(key)
    if hit and now - hit[0] < CACHE_SECONDS:
        return hit[1]
    n = db.execute("""SELECT count(*) AS n FROM (SELECT 1 FROM units WHERE version_id=%s AND left(kind,6)='climb_'
        AND kind<>ALL(%s) AND receipt IS NULL AND workflow_id IS NULL AND (retry_at IS NULL OR retry_at<=now())
        LIMIT %s) open_units""", (version_id, list(MEDIA_KINDS), BACKLOG + 1)).fetchone()['n']
    _backlog[key] = (now, n)
    return n


def room(db, version_id, in_flight, *, clock=time.monotonic):
    """Whether one more climb unit of the version may be dispatched while in_flight are already queued or running."""
    if in_flight < 1:
        return True
    return in_flight < seats(backlog(db, version_id, clock=clock))


def record(db, unit, seat):
    """Audit a dispatch on an extra seat (seat 2..SEATS)."""
    from .db import audit
    audit(db, None, SEAT, str(unit['version_id']), {'unitId': str(unit['id']), 'kind': unit['kind'], 'seat': seat,
                                                   'seats': SEATS, 'backlogOver': BACKLOG})
