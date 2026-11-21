"""Climb units whose answer releases a climb: ranked by the answers their climbs still need (train 18).

On 2026-11-21 no climb was delivered for over an hour while 3,111 were blocked. About 98 of them had a single
AI-answerable blocker, yet the ~360 units behind them were not even queued: climb admission took the oldest sources
first and any unit of a source by ordinal, and the waking tiers counted every climb a unit holds, released or not, so a
unit behind 500 climbs that each wait on more work outranked one whose answer delivers a climb (operator lift 1784746).

The first set (a requirement of a one-blocker climb lists the unit) released nothing: a container-map requirement lists
hundreds of units, so 21 of 27 units fronted that night were answered and no climb moved (sidecar-e7, 2026-11-21 21:00).
A climb's answers still needed are the open units across its current, blocking, unsatisfied requirements. A unit is
ONE_ANSWER when some one-blocker climb needs only it, FEW_ANSWERS when some one-blocker climb needs 2..FEW of them
(the operator selector that ran hourly that night: p3 = 1, p4 = 2..5). Both rank first within their source
(db._dispatch_units / _dispatch_media), their sources before plain age (climb_execution.preparation), and they
dispatch at ONE_ANSWER_PRIORITY / FEW_ANSWERS_PRIORITY, above the waking tiers and aged lifts (inference_lanes).
The set is read once per RELEASE_SECONDS (~40 ms on live data, 2026-11-22).
"""
import time

from .climb_requirements import current_generation_sql

RELEASE_SECONDS = 120
FEW = 5
ONE_ANSWER_PRIORITY = 3
FEW_ANSWERS_PRIORITY = 4
_cache = {'at': None, 'tiers': {}}

NEEDED_SQL = f'''SELECT cw.id AS climb, array_agg(DISTINCT u.id::text) FILTER (WHERE u.receipt IS NULL) AS open_units
    FROM climb_work cw
    JOIN climb_dependencies d ON d.work_id=cw.id AND d.blocking AND d.generation={current_generation_sql('cw')}
    JOIN climb_requirements r ON r.id=d.requirement_id AND NOT (r.state IN ('verified','absent') AND r.receipt IS NOT NULL)
    JOIN units u ON u.id=ANY(r.work_ids)
    WHERE cw.state='blocked' AND jsonb_typeof(cw.blocker)='array' AND jsonb_array_length(cw.blocker)=1
    GROUP BY cw.id'''


def tiers_from(rows):
    """{unit id: priority} from (climb, open_units) rows: the best tier any of its climbs gives it."""
    tiers = {}
    for row in rows:
        units = row['open_units'] or []
        if len(units) == 1:
            priority = ONE_ANSWER_PRIORITY
        elif 2 <= len(units) <= FEW:
            priority = FEW_ANSWERS_PRIORITY
        else:
            continue
        for unit in units:
            tiers[str(unit)] = min(priority, tiers.get(str(unit), priority))
    return tiers


def tiers(db, *, clock=time.monotonic):
    """{open unit id (text): priority} for the units whose answers release climbs, cached for RELEASE_SECONDS."""
    now = clock()
    if _cache['at'] is None or now - _cache['at'] >= RELEASE_SECONDS:
        _cache['tiers'] = tiers_from(db.execute(NEEDED_SQL).fetchall())
        _cache['at'] = now
    return _cache['tiers']


def units(db, *, clock=time.monotonic):
    """The open unit ids (text) whose answer releases at least one climb within FEW answers."""
    return frozenset(tiers(db, clock=clock))


def releases(db, unit_id):
    return str(unit_id) in units(db)


def release_priority(db, unit_id):
    """ONE_ANSWER_PRIORITY / FEW_ANSWERS_PRIORITY for a releasing unit, else None."""
    return tiers(db).get(str(unit_id))
