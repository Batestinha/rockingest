"""Climb units whose answer releases a climb on its own: "one answer away" (train 18).

On 2026-11-21 no climb was delivered for over an hour while 3,111 were blocked. About 98 of them had a single
AI-answerable blocker, yet the ~360 units behind them were not even queued: climb admission took the oldest sources
first and any unit of a source by ordinal, and the waking tiers counted every climb a unit holds, released or not, so a
unit behind 500 climbs that each wait on more work outranked one whose answer delivers a climb (operator lift 1784746).

A unit releases a climb when a current, blocking, unsatisfied requirement of a blocked climb with exactly one blocker
lists it. The set is read once per RELEASE_SECONDS (~0.3 s on live data) and ranks those units first within their
source (db._dispatch_units), their sources before plain age (climb_execution.preparation) and at the first waking tier
(inference_lanes).
"""
import time

from .climb_requirements import current_generation_sql

RELEASE_SECONDS = 120
_cache = {'at': None, 'units': frozenset()}

RELEASED_SQL = f'''SELECT DISTINCT released.unit_id::text AS unit_id FROM (
        SELECT unnest(r.work_ids) AS unit_id FROM climb_work cw
        JOIN climb_dependencies d ON d.work_id=cw.id AND d.blocking AND d.generation={current_generation_sql('cw')}
        JOIN climb_requirements r ON r.id=d.requirement_id AND NOT (r.state IN ('verified','absent') AND r.receipt IS NOT NULL)
        WHERE cw.state='blocked' AND jsonb_typeof(cw.blocker)='array' AND jsonb_array_length(cw.blocker)=1) released
    JOIN units u ON u.id=released.unit_id AND u.receipt IS NULL'''


def units(db, *, clock=time.monotonic):
    """The open unit ids (text) whose answer releases at least one climb, cached for RELEASE_SECONDS."""
    now = clock()
    if _cache['at'] is None or now - _cache['at'] >= RELEASE_SECONDS:
        _cache['units'] = frozenset(row['unit_id'] for row in db.execute(RELEASED_SQL).fetchall())
        _cache['at'] = now
    return _cache['units']


def releases(db, unit_id):
    return str(unit_id) in units(db)
