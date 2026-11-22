"""Deploy re-judge: a release that changes how climbs are judged asks again, once and paced, the climbs its guards held.

A climb is judged again only when its inputs change or a wake names it. A deploy that changes the assembler or the rules
changes the judgement itself, and re-judged nothing (2026-11-21: pdurso's 63 stale holds after 16h, the 99 woken by
hand, ~929 climbs waiting on book-region map statements that train 18 no longer asks). So, once per change of the
assembly marker (the bundle's sha256, the recipe and RULES_VERSION where the engine has one), every live climb blocked
for an assembler-guard reason and judged before the change is requested again (sidecar-e7's conditions):

- paced: at most PER_MINUTE requests a minute, and none while the host's I/O guard holds (capture.io_pressure);
- once per marker change: an audit opens the wave with the climbs it covers and when they were judged;
- an audit closes it, once every one of them has been judged again: how many it released and how many still wait for
  the same reason, so each deploy shows what its re-judge bought.

A switch (audited, climbs.deploy_rejudge_switch) turns the waves off; they are on unless switched off.
"""
import hashlib
import time
import uuid

from .db import audit

STARTED = 'climbs.deploy_rejudge_started'
FINISHED = 'climbs.deploy_rejudge_finished'
SWITCH = 'climbs.deploy_rejudge_switch'
RESOURCE = str(uuid.uuid5(uuid.NAMESPACE_URL, 'rockingest:climbs.deploy_rejudge'))
PER_MINUTE = 3
MAX_WAVE = 20000
IO_PAUSE_AT = 5.0
# Paused by host I/O, the wave resumes only after RESUME_CLEAR_SECONDS clear; each pause and resume is audited once (the
# host-side guard that did this on 2026-11-22 retires with this).
RESUME_CLEAR_SECONDS = 300
PAUSED = 'climbs.deploy_rejudge_io_paused'
RESUMED = 'climbs.deploy_rejudge_io_resumed'
# Holds an assembler change can lift: identity and parent guards, and statements the assembler decides it owes.
GUARD_REASONS = ('context_parent_changed', 'context_identity_changed', 'context_identity_unresolved',
                 'source_parent_unresolved', 'source_parent_conflict', 'container_map_assessment_pending')
_STATE = {'bundle': None, 'last': None, 'paused': None, 'clear_since': None}


def marker():
    """The assembly marker: what a deploy changes when it changes how climbs are judged."""
    from . import climb_assembly as assembly
    stat = assembly.BUNDLE.stat()
    cached = _STATE['bundle']
    if not cached or cached[0] != (stat.st_mtime_ns, stat.st_size):
        _STATE['bundle'] = ((stat.st_mtime_ns, stat.st_size), hashlib.sha256(assembly.BUNDLE.read_bytes()).hexdigest())
    rules = getattr(assembly, 'RULES_VERSION', None)
    return {'bundleSha256': _STATE['bundle'][1], 'recipe': assembly.RECIPE, 'rulesVersion': rules}


def enabled(db):
    row = db.execute('SELECT details FROM audit WHERE resource_id=%s AND action=%s ORDER BY id DESC LIMIT 1',
                     (RESOURCE, SWITCH)).fetchone()
    return not row or bool(row['details'].get('enabled', True))


def switch(db, on, by, request_id):
    if not by or not request_id:
        raise ValueError('deploy_rejudge_switch_needs_by_and_request')
    audit(db, None, SWITCH, RESOURCE, {'enabled': bool(on), 'by': by, 'requestId': str(request_id)})


GUARDED = """EXISTS(SELECT 1 FROM jsonb_array_elements_text(w.blocker) e WHERE split_part(e,':',1)=ANY(%s))"""
WAVE_SQL = """SELECT w.id::text work, w.climb_id::text climb, w.version_id::text version,
        (SELECT array_agg(DISTINCT split_part(e,':',1)) FROM jsonb_array_elements_text(w.blocker) e
         WHERE split_part(e,':',1)=ANY(%s)) reasons
    FROM climb_work w JOIN versions v ON v.id=w.version_id AND v.current JOIN sources s ON s.id=w.source_id AND s.retired_at IS NULL
    WHERE w.state='blocked' AND w.climb_id IS NOT NULL AND w.completed_generation>=w.generation AND """ + GUARDED + """
    ORDER BY w.id LIMIT %s"""


def current_wave(db, mark):
    """The wave opened for this marker: (started details, finished?) or None."""
    rows = db.execute("""SELECT action,details FROM audit WHERE resource_id=%s AND action=ANY(%s)
        AND details->'marker'=%s::jsonb ORDER BY id""", (RESOURCE, [STARTED, FINISHED], _json(mark))).fetchall()
    started = next((r['details'] for r in rows if r['action'] == STARTED), None)
    return (started, any(r['action'] == FINISHED for r in rows)) if started else None


def _json(value):
    import json
    return json.dumps(value, sort_keys=True)


def open_wave(db, mark):
    """Open this marker's wave: the guard-held climbs as they stand now, judged before it."""
    judged_before = db.execute('SELECT now() t').fetchone()['t']
    rows = db.execute(WAVE_SQL, (list(GUARD_REASONS), list(GUARD_REASONS), MAX_WAVE)).fetchall()
    details = {'marker': mark, 'judgedBefore': judged_before.isoformat(), 'perMinute': PER_MINUTE,
               'climbs': {r['work']: sorted(r['reasons'] or []) for r in rows}}
    previous = db.execute('SELECT details FROM audit WHERE resource_id=%s AND action=%s ORDER BY id DESC LIMIT 1',
                          (RESOURCE, STARTED)).fetchone()
    if previous:
        details['previousMarker'] = previous['details'].get('marker')
    audit(db, None, STARTED, RESOURCE, details)
    return details


def due(db, started, limit):
    """Climbs of the wave not judged again since it opened, still held for a guard reason."""
    if limit <= 0:
        return []
    return db.execute("""SELECT w.id::text work, w.climb_id::text climb, w.version_id::text version FROM climb_work w
        JOIN versions v ON v.id=w.version_id AND v.current JOIN sources s ON s.id=w.source_id AND s.retired_at IS NULL
        WHERE w.id=ANY(%s::uuid[]) AND w.state='blocked' AND w.completed_generation>=w.generation
          AND w.updated_at<%s::timestamptz AND """ + GUARDED + """ ORDER BY w.id LIMIT %s""",
        (list(started['climbs']), started['judgedBefore'], list(GUARD_REASONS), limit)).fetchall()


def finish_if_done(db, started):
    """Close the wave once each of its climbs was judged again: what it released, what still waits for the same reason."""
    rows = db.execute("""SELECT w.id::text work, w.state, w.generation, w.completed_generation, w.updated_at>=%s::timestamptz judged,
            (SELECT array_agg(DISTINCT split_part(e,':',1)) FROM jsonb_array_elements_text(w.blocker) e) reasons
        FROM climb_work w WHERE w.id=ANY(%s::uuid[])""", (started['judgedBefore'], list(started['climbs']))).fetchall()
    if any(r['state'] == 'blocked' and (r['completed_generation'] < r['generation'] or not r['judged']) and
           set(r['reasons'] or ()) & set(GUARD_REASONS) for r in rows):
        return None
    if any(r['completed_generation'] < r['generation'] for r in rows):
        return None  # asked again and not yet judged
    still, released, moved = 0, 0, 0
    for r in rows:
        before = set(started['climbs'].get(r['work']) or ())
        now = set(r['reasons'] or ())
        if r['state'] in ('withdrawn', 'superseded'):
            continue
        if before & now:
            still += 1
        elif r['state'] == 'blocked':
            moved += 1
        else:
            released += 1
    result = {'marker': started['marker'], 'climbs': len(rows), 'released': released, 'nextBlocker': moved,
              'stillSameReason': still}
    audit(db, None, FINISHED, RESOURCE, result)
    return result


def io_allows(db, level, streak, now):
    """Whether host I/O lets the wave go on now: paused at IO_PAUSE_AT or any streak, resumed after RESUME_CLEAR_SECONDS
    clear; each transition audited once."""
    if level >= IO_PAUSE_AT or streak:
        if _STATE['paused'] is None:
            _STATE['paused'] = now
            audit(db, None, PAUSED, RESOURCE, {'level': level, 'streak': streak, 'pauseAt': IO_PAUSE_AT})
        _STATE['clear_since'] = None
        return False
    if _STATE['paused'] is None:
        return True
    if _STATE['clear_since'] is None:
        _STATE['clear_since'] = now
    if now - _STATE['clear_since'] < RESUME_CLEAR_SECONDS:
        return False
    audit(db, None, RESUMED, RESOURCE, {'level': level, 'pausedSeconds': round(now - _STATE['paused']),
                                        'clearSeconds': RESUME_CLEAR_SECONDS})
    _STATE['paused'] = _STATE['clear_since'] = None
    return True


def maintain(db, *, clock=time.monotonic, pressure=None):
    """From climb_work.maintain: open the wave for a new marker, ask the next few of it again, close it when done."""
    if not enabled(db):
        return None
    mark = marker()
    wave = current_wave(db, mark)
    if wave is None:
        started = open_wave(db, mark)
        _STATE['last'] = None
    else:
        started, finished = wave
        if finished:
            return None
    if not started['climbs']:
        return finish_if_done(db, started)
    if pressure is None:
        from .capture import io_pressure as pressure
    level, streak = pressure()
    now = clock()
    if not io_allows(db, level, streak, now):
        return None
    last = _STATE['last']
    allowed = PER_MINUTE if last is None else int((now - last) / 60 * PER_MINUTE)
    if allowed <= 0:
        return None  # not this pass: the pace allows none yet
    rows = due(db, started, min(allowed, PER_MINUTE * 5))
    if not rows:
        return finish_if_done(db, started)
    from .climb_assembly import request
    for row in rows:
        request(db, row['version'], climb_id=row['climb'])
    _STATE['last'] = now
    return len(rows)
