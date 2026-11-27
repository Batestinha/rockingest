"""A source's photo lane: more than one photo check or topo verification in flight when many of its photos hold climbs (19g,
2026-11-22).

db._dispatch_media admitted ONE media unit of a source in flight at a time. Topo verifications are per drawn line, ~8-12 per
photo, ~47 s each; on 2026-11-22 3,444 waited undispatched (oldest 11-14, ~7 days deep at ~20 done an hour), ~2,330 of them
on ~300 photos whose preparation requirements held ~1,470 live climbs (Cabo 557, Mexilhoeiro 114, FHM 99, ...). MEDIA_TIER_FREE
was not the limit: it caps only units that release no climb (sidecar-e7 approved SEATS = 3 over BACKLOG = 50, 2026-11-22).

While more than BACKLOG of a source's open, undispatched, due media units belong to photos holding a live climb, the source may
have up to SEATS media units queued at once. An extra seat takes only climb-holding work: tier-free units keep their one seat
and MEDIA_TIER_FREE. Each keeps its own tier priority in the shared queue, so interpretation and other sources keep their turns.
Within a source, the photo whose preparation holds the most climbs goes first (prefer), so the extra share becomes deliveries
soonest. Counts are one bounded read per source, cached CACHE_SECONDS, joining a photo's requirements through their indexed
resource_key ('photo:' || asset, the same as input.assetId for every photo-preparation requirement on 2026-11-22) rather than
reading each requirement's input; every extra-seat dispatch is audited (SEAT).
"""
import time

SEATS = 3
BACKLOG = 50
# Tunable without a rebuild (sidecar-e7, 19j): settings.configuration.mediaSeats {seats, backlog}, read at most every
# SETTINGS_SECONDS; a missing or unreadable key keeps SEATS / BACKLOG. Seats are clamped to 1..SEATS and the backlog to at
# least BACKLOG (a lower backlog would give more sources the width): the setting can only narrow the approved width (19g's first hour: media's extra seats took every start from the p9 climb questions).
SETTINGS_SECONDS = 60
SETTINGS_SQL = "SELECT configuration->'mediaSeats' AS m FROM settings WHERE id=1"
_limits = {'at': None, 'value': (SEATS, BACKLOG)}
# One read per source per process every CACHE_SECONDS (3 processes call _dispatch_media: the engine and both inference workers).
# On live, Cabo's read is ~19k buffers, 98 % shared hits, 45 ms warm (sidecar-31's EXPLAIN, 2026-11-22 13:5x): every 10 min it
# costs ~100 buffer touches a second in all, and the seat count and the photo order need no fresher view.
CACHE_SECONDS = 600
SEAT = 'rocksuite.media_lane_seat'
_held = {}
_check_consumers = {}


def limits(db, *, clock=time.monotonic):
    """(seats, backlog) from the runtime settings, else the defaults."""
    now = clock()
    if _limits['at'] is not None and now - _limits['at'] < SETTINGS_SECONDS:
        return _limits['value']
    seats, backlog = SEATS, BACKLOG
    try:
        # Its own savepoint: a failed read (a lock or statement timeout) rolls back only itself, so the dispatch's transaction
        # goes on with the defaults instead of failing its next statement as "current transaction is aborted" (sidecar-e7).
        with db.transaction():
            row = db.execute(SETTINGS_SQL).fetchone()
        chosen = row['m'] if row else None
    except Exception:
        chosen = None
    if isinstance(chosen, dict):
        try:
            seats = max(1, min(SEATS, int(chosen.get('seats', SEATS))))
        except (TypeError, ValueError):
            seats = SEATS
        try:
            backlog = max(BACKLOG, int(chosen.get('backlog', BACKLOG)))
        except (TypeError, ValueError):
            backlog = BACKLOG
    _limits.update(at=now, value=(seats, backlog))
    return _limits['value']


def seats(holding_units, limit=None):
    """Media units a source may have queued at once, under `limit` = (seats, backlog) (limits(); the defaults if omitted)."""
    width, backlog = limit or (SEATS, BACKLOG)
    return width if holding_units > backlog else 1


def photos(db, version_id, *, clock=time.monotonic):
    """{asset id: (live climbs its photo-preparation requirements hold, open undispatched due media units on it)} for the
    source's photos that hold a climb; read at most every CACHE_SECONDS."""
    from .inference_lanes import MEDIA_KINDS
    from .climb_requirements import current_generation_sql
    now, key = clock(), str(version_id)
    hit = _held.get(key)
    if hit and now - hit[0] < CACHE_SECONDS:
        return hit[1]
    rows = db.execute(f'''WITH open AS MATERIALIZED (
            SELECT u.input->>'assetId' asset, count(*) n FROM units u
            WHERE u.version_id=%s AND u.kind=ANY(%s) AND u.receipt IS NULL AND u.workflow_id IS NULL
              AND (u.retry_at IS NULL OR u.retry_at<=now()) AND u.input ? 'assetId'
            GROUP BY 1)
        SELECT o.asset, o.n units, count(DISTINCT cw.id) climbs FROM open o
        JOIN climb_requirements r ON r.version_id=%s AND r.resource_key='photo:'||o.asset AND r.kind='photo-preparation'
          AND NOT (r.state IN ('verified','absent') AND r.receipt IS NOT NULL)
        JOIN climb_dependencies d ON d.requirement_id=r.id AND d.blocking
        JOIN climb_work cw ON cw.id=d.work_id AND d.generation={current_generation_sql('cw')}
          AND cw.state NOT IN ('imported','withdrawn','superseded')
        GROUP BY o.asset, o.n''', (version_id, list(MEDIA_KINDS), version_id)).fetchall()
    value = {r['asset']: (int(r['climbs']), int(r['units'])) for r in rows}
    _held[key] = (now, value)
    return value


def holding_units(held):
    """Open media units on photos that hold a climb."""
    return sum(units for _, units in held.values())


def photo_check_consumers(db, version_id, *, clock=time.monotonic):
    """Climbs whose last assembly used this unchecked original and flagged its source subject."""
    from .climb_requirements import current_generation_sql
    now, key = clock(), str(version_id)
    hit = _check_consumers.get(key)
    if hit and now - hit[0] < CACHE_SECONDS:
        return hit[1]
    # Cleaning an original is optional. Identifying the photograph used by a
    # held record can still be required, including on generations predating this lookup.
    rows = db.execute(f"""WITH checks AS MATERIALIZED (
            SELECT id, version_id, input_key AS asset FROM units
            WHERE version_id=%s AND kind='climb_photo_check' AND receipt IS NULL
              AND input->>'assetId'=input_key AND NOT starts_with(coalesce(error_code,''),'operator_held'))
        SELECT c.id, array_agg(DISTINCT w.id) AS climbs FROM checks c
        JOIN climb_requirements r ON r.version_id=c.version_id AND r.resource_key='photo:'||c.asset
            AND r.kind='photo-preparation'
        JOIN climb_dependencies d ON d.requirement_id=r.id
        JOIN climb_work w ON w.id=d.work_id AND w.version_id=c.version_id AND d.generation={current_generation_sql('w')}
        JOIN versions v ON v.id=w.version_id AND v.current
        JOIN sources s ON s.id=v.source_id AND s.id=w.source_id
        JOIN climb_assemblies a ON a.id=w.assembly_id AND a.version_id=w.version_id AND a.climb_id=w.climb_id
        WHERE s.climb_workflow='requirements-v1' AND s.retired_at IS NULL
          AND (s.climb_rollout_subjects IS NULL OR w.subject_id=ANY(s.climb_rollout_subjects))
          AND w.state NOT IN ('imported','withdrawn','superseded')
          AND NOT EXISTS (SELECT 1 FROM climb_source_rebuilds h WHERE h.source_id=s.id AND h.released_at IS NULL)
          AND EXISTS (SELECT 1 FROM jsonb_array_elements(a.candidate->'records') rec
              WHERE rec#>'{{fields,media}}' @> jsonb_build_array(jsonb_build_object(
                  'assetId',c.asset,'kind','TOPO','imageView',jsonb_build_object('role','ORIGINAL','processing','PENDING')))
              AND EXISTS (SELECT 1 FROM jsonb_array_elements(rec#>'{{fields,sources}}') src
                  WHERE src->>'sourceId'=s.id::text AND w.blocker ? ('unfinished_media:'||(src->>'subjectId'))))
        GROUP BY c.id""", (version_id,)).fetchall()
    demand = {str(row['id']): row['climbs'] for row in rows}
    if len(_check_consumers) >= 256:
        _check_consumers.clear()
    _check_consumers[key] = (now, demand)
    return demand


def prefer(rows, held, check_consumers=None):
    """The candidates on the photo holding the most climbs (all of them when none holds one): within a source, the photo
    whose verification releases the most climbs is worked first."""
    def climbs(row):
        asset = ((row.get('input') or {}).get('assetId'))
        held_climbs = held.get(str(asset), (0, 0))[0] if asset else 0
        return max(held_climbs, len((check_consumers or {}).get(str(row['id']), ())))
    top = max((climbs(r) for r in rows), default=0)
    return [r for r in rows if climbs(r) == top] if top > 0 else rows
