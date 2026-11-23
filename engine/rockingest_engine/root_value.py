"""One scale for interpretation work: the held climbs a root releases per call it still needs (sidecar-31, 2026-11-21).

interpretation_schedule.choose ran a cascade of preferences: the oldest source's work only (first_in_queue), then one
awaited linked-document reading, then a finishing review, then hinted climb repairs, then lane cost. Each preference
was right on its own, and together they starved everything outside them. On 2026-11-21 659 eligible recovery units
(review 436, repair 223) had waited since as early as 11-03, while Cabo da Roca's attachment roots took 25 of 25 Cabo
calls in 3 h. A Penoita review whose root holds 153 climbs (agent_incomplete_output on 11-19) was never dispatched again.

With the switch on, every candidate is ranked by one number (Smith's rule, count every hold):

    value = (subject credit + awaited-reading credit) / calls it still needs + AGE_CREDIT_PER_DAY x days waited

- subject credit: each climb held on unfinished_subject / required_processing_pending counts 1/n for each of the n
  open roots that hold it (publication_readiness.held_subjects_cte: a root's active published facts, reconciliations
  and open identity findings hold that subject and its descendants). A climb only that root holds counts 1; a Cabo
  climb waiting on 7 roots counts 1/7 for each, so bulk sources rank by what each root actually contributes.
- awaited credit: an unread linked-document root (climb_work.awaited_readings) counts the climbs it helps wake per root
  of its document still unread (1/reading_rank), the same unit.
- calls: a review finishes in one call, a repair needs its review after it, a diagnosis both.
- age: a root rises by AGE_CREDIT_PER_DAY for every day since it last ran or became eligible, so no eligible unit
  waits for weeks again, whatever it holds.

Seat seconds (16i, 2026-11-21): the one Grok subscription runs one call at a time (provider_admission.exclusive_key),
so a choice spends time on that seat, not a number of calls. With durations, calls become the expected seconds of the
remaining call chain (each call's 7-day median, the version's own once it has DURATION_SAMPLES), and value is credit per
seat-minute (age SEAT_AGE_CREDIT_PER_DAY): a 12-minute understand costs about twenty 37-second reviews. A long call (over LONG_CALL_SECONDS) also waits
while climb-lane AI has been queued SHORT_WAIT_SECONDS and long calls already took LONG_SHARE of the last hour.

A retained paid result still replays first, and a starved lane still gets its floor turn (interpretation_schedule).
Off until switched on: python -m rockingest_engine.root_value --switch on --by NAME --request ID. A failure computing
credits costs this ranking for that pass and never the pass."""
import argparse
import json
import logging
import time
import uuid

from .climb_requirements import current_generation_sql

ROOT_VALUE_SECONDS = 600
AGE_CREDIT_PER_DAY = 0.5
# Per seat-minute values run ~1.6x the per-call ones (a review is ~37 s), so age weighs 0.8 a day there: the 27-day Cabo
# reviews keep the place 16h gave them (~#10), the break-even against a fresh review staying at ~15 climbs (sidecar-e7).
SEAT_AGE_CREDIT_PER_DAY = 0.8
EXPECTED_CALLS = {'review_interpretation': 1, 'repair_interpretation': 2, 'diagnose_interpretation': 3, 'understand': 2}
CREDIT_TIMEOUT = '30s'
SWITCH = 'interpretation.root_value_switch'
RESOURCE = str(uuid.uuid5(uuid.NAMESPACE_URL, 'rockingest:' + SWITCH))
SWITCH_SECONDS = 30
# A unit that just waited for a provider account (every slot busy: a 5-s retry that returns it to the pool) ranks after
# the rest for this long. The top value would otherwise take each freed slot, wait again and hold the slot meanwhile.
# Short (16i): at 120 s the next pick was a different unit with a fresh admission row, which lost its seat place to
# older climb-lane waiters every time (2026-11-21: 40 units dispatched in 30 min, 2 ran). Now interpretation_slots no
# longer dispatches into a seat an exclusive call holds, the same top unit retries and keeps its row's requested_at.
ACCOUNT_WAIT_BACKOFF_SECONDS = 15

# The calls each kind still needs, in order: a repair is followed by its review, a diagnosis by a repair and a review.
CHAIN = {'review_interpretation': ('review_interpretation',),
         'repair_interpretation': ('repair_interpretation', 'review_interpretation'),
         'diagnose_interpretation': ('diagnose_interpretation', 'repair_interpretation', 'review_interpretation'),
         'understand': ('understand', 'review_interpretation')}
DEFAULT_CALL_SECONDS = 120.0
DURATION_SAMPLES = 5
# The duty-cycle guard: a call expected longer than LONG_CALL_SECONDS is held while any work has waited on the inference
# queue SHORT_WAIT_SECONDS and long interpretation calls used LONG_SHARE of the seat in the last hour. Never a ban: below
# the share, or with nothing waiting, long reads run, so linked documents keep moving.
LONG_CALL_SECONDS = 300
SHORT_WAIT_SECONDS = 600
LONG_SHARE = 1 / 3
GUARD_SECONDS = 60

_credits = {'at': None, 'value': None}
_durations = {'at': None, 'value': None}
_guard = {'at': None, 'value': False}
_switch = {'at': None, 'value': False}

# 7-day median seconds of a successful call, per kind, per (version, kind) and per (kind, provider); 8,000-odd calls, read
# with the credits. `recent` counts the last hour's calls per (kind, provider): the provider serving a kind now.
DURATIONS_SQL = '''SELECT u.kind,u.version_id::text AS version_id,a.provider,count(*) n,
        count(*) FILTER (WHERE a.finished_at>now()-interval '1 hour') recent,
        GROUPING(u.version_id) AS by_kind_only,GROUPING(a.provider) AS no_provider,
        percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM a.finished_at-a.created_at))::float8 p50
    FROM agent_attempts a JOIN units u ON u.id=a.unit_id
    WHERE a.state='succeeded' AND a.reused_from_id IS NULL AND a.finished_at IS NOT NULL
    AND a.created_at>now()-interval '7 days' GROUP BY GROUPING SETS ((u.kind,u.version_id),(u.kind),(u.kind,a.provider))'''

# Whether work has waited on the inference queue SHORT_WAIT_SECONDS, and the seat seconds long kinds used in the last hour.
GUARD_SQL = '''SELECT EXISTS(SELECT 1 FROM dbos.workflow_status q WHERE q.queue_name='inference' AND q.status='ENQUEUED'
        AND q.created_at<(extract(epoch FROM now())*1000)::bigint-%(wait)s::bigint*1000) AS waiting,
    coalesce((SELECT sum(extract(epoch FROM coalesce(a.finished_at,now())-greatest(a.created_at,now()-interval '1 hour')))
        FROM agent_attempts a JOIN units u ON u.id=a.unit_id
        WHERE a.created_at>now()-interval '3 hours' AND (a.finished_at IS NULL OR a.finished_at>now()-interval '1 hour')
        AND a.reused_from_id IS NULL AND u.kind=ANY(%(long)s)),0)::float8 AS long_seconds'''

# Per open root of every current version: the held climbs it holds, each counted 1/n over its n holders. The walk goes
# up from the held climbs (a climb is held by a root holding its subject or any ancestor of it), so it reads only the
# held climbs' chains, not every root's descendants: 3.6 s for all sources on live (2026-11-21 13:45).
CREDITS_SQL = r'''WITH RECURSIVE vs AS MATERIALIZED (SELECT DISTINCT i.version_id id FROM interpretation_units i
        JOIN versions v ON v.id=i.version_id AND v.current JOIN sources s ON s.id=v.source_id AND s.retired_at IS NULL
        WHERE i.state NOT IN ('complete','excluded')),
    open_roots AS MATERIALIZED (SELECT i.id,i.version_id FROM interpretation_units i
        WHERE i.version_id IN (SELECT id FROM vs) AND i.state NOT IN ('complete','excluded')),
    relevant_work AS MATERIALIZED (
        SELECT w.id,w.version_id,w.source_id,w.subject_id,w.completed_generation,w.queued_generation,
            w.blocker='["recovery_stalled:location"]'::jsonb location_recovery,
            (w.state='waiting' AND w.climb_id IS NULL AND w.assembly_id IS NULL
                AND w.blocker='["source_definition_pending"]'::jsonb) first_definition
        FROM climb_work w WHERE w.version_id IN (SELECT id FROM vs)
        AND w.state NOT IN ('imported','withdrawn','superseded')
        AND jsonb_typeof(w.blocker)='array' AND (
            (w.state='blocked' AND w.blocker='["recovery_stalled:location"]'::jsonb) OR
            (w.state='waiting' AND w.climb_id IS NULL AND w.assembly_id IS NULL
                AND w.blocker='["source_definition_pending"]'::jsonb) OR
            EXISTS(SELECT 1 FROM jsonb_array_elements_text(w.blocker) c
                WHERE c LIKE 'unfinished\_subject:%%' OR c='required_processing_pending'))),
    held AS MATERIALIZED (SELECT DISTINCT w.id climb,w.version_id,b.entity_key AS key FROM relevant_work w
        JOIN source_entity_bindings b ON b.source_subject_id=w.subject_id WHERE NOT w.location_recovery AND NOT w.first_definition),
    up(climb,version_id,key,depth) AS (SELECT climb,version_id,key,0 FROM held
        UNION SELECT u.climb,u.version_id,e.parent_key,u.depth+1 FROM up u
            JOIN entities e ON e.version_id=u.version_id AND e.key=u.key WHERE e.parent_key IS NOT NULL AND u.depth<12),
    keys AS MATERIALIZED (SELECT DISTINCT version_id,key FROM up),
    root_keys AS MATERIALIZED (
        SELECT DISTINCT p.interpretation_id root,f.version_id,f.subject_key AS key FROM keys k
            JOIN facts f ON f.version_id=k.version_id AND f.subject_key=k.key AND NOT f.superseded AND NOT f.removed
            JOIN interpretation_publications p ON p.fact_id=f.id JOIN open_roots r ON r.id=p.interpretation_id
            WHERE NOT EXISTS(SELECT 1 FROM interpretation_projection_heads ch
                WHERE ch.interpretation_id=p.interpretation_id AND NOT ch.active_fact_ids ? f.id::text)
        UNION SELECT c.interpretation_id,c.version_id,c.subject_key FROM interpretation_reconciliations c
            JOIN keys k ON k.version_id=c.version_id AND k.key=c.subject_key JOIN open_roots r ON r.id=c.interpretation_id
        UNION SELECT x.root,x.version_id,x.key FROM (SELECT f.interpretation_id root,r.version_id,
                (regexp_matches(f.details::text,'([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})','g'))[1] AS key
                FROM interpretation_findings f JOIN open_roots r ON r.id=f.interpretation_id
                WHERE f.code='identity' AND f.state='open') x
            JOIN keys k ON k.version_id=x.version_id AND k.key=x.key),
    pairs AS (SELECT u.climb,rk.root,rk.version_id FROM up u
        JOIN root_keys rk ON rk.version_id=u.version_id AND rk.key=u.key
        -- Direct current omission dependencies do not necessarily publish a
        -- fact on the held subject or its ancestors. Credit only still-owed
        -- native reviews, sharing one climb's credit across all holding roots.
        UNION SELECT w.id,i.id,w.version_id FROM relevant_work w
        JOIN sources s ON s.id=w.source_id AND s.climb_workflow='requirements-v1'
        JOIN climb_dependencies d ON d.work_id=w.id AND d.generation=__CURRENT_EDGE_GENERATION__ AND d.blocking
        JOIN climb_requirements r ON r.id=d.requirement_id AND r.version_id=w.version_id
        JOIN LATERAL unnest(r.work_ids) native(id) ON true
        JOIN LATERAL (SELECT u.input FROM units u WHERE u.id=native.id
            AND u.version_id=w.version_id AND u.kind='review_interpretation'
            AND u.receipt IS NULL AND u.completed_at IS NULL AND u.workflow_id IS NULL AND u.error_code IS NULL
            AND u.eligible_at<=now() AND (u.retry_at IS NULL OR u.retry_at<=now()) OFFSET 0) u ON true
        JOIN open_roots o ON o.id::text=u.input->>'rootId' AND o.version_id=w.version_id
        JOIN interpretation_units i ON i.id=o.id AND i.state='verifying'
        WHERE w.location_recovery AND r.kind='omission:location' AND r.state='pending' AND r.receipt IS NULL
        AND r.reason='recovery_stalled:undispatched'
        AND i.revision_id::text=u.input->>'revisionId'
        AND (s.climb_rollout_subjects IS NULL OR w.subject_id=ANY(s.climb_rollout_subjects))
        AND NOT EXISTS(SELECT 1 FROM climb_source_rebuilds h WHERE h.source_id=w.source_id AND h.released_at IS NULL)
        -- Discovery can predict the subject before any approved fact exists. Value only its own due
        -- first review of a current blocking native target, never old owner work or a generic root waiter.
        UNION SELECT w.id,i.id,w.version_id FROM relevant_work w
        JOIN sources s ON s.id=w.source_id AND s.climb_workflow='requirements-v1'
        JOIN climb_work_origins origin ON origin.work_id=w.id
        JOIN interpretation_units i ON i.id=origin.root_id AND i.version_id=w.version_id AND i.state='verifying'
        JOIN climb_dependencies d ON d.work_id=w.id AND d.generation=__CURRENT_EDGE_GENERATION__ AND d.blocking
        JOIN climb_requirements r ON r.id=d.requirement_id AND r.version_id=w.version_id AND r.kind='native'
            AND r.state='pending' AND r.receipt IS NULL AND r.input->>'rootId'=i.id::text
        WHERE w.first_definition
        AND (s.climb_rollout_subjects IS NULL OR w.subject_id=ANY(s.climb_rollout_subjects))
        AND NOT EXISTS(SELECT 1 FROM climb_source_rebuilds h WHERE h.source_id=w.source_id AND h.released_at IS NULL)
        AND NOT EXISTS(SELECT 1 FROM interpretation_reconciliations reconciled
            WHERE reconciled.interpretation_id=i.id AND reconciled.protocol='native-field-reconciliation-v1')
        AND EXISTS(SELECT 1 FROM units u WHERE u.input->>'interpretationId'=i.id::text
            AND u.version_id=w.version_id AND u.kind='review_interpretation'
            AND u.input->>'rootId'=i.id::text AND u.input->>'revisionId'=i.revision_id::text
            AND (u.input->'targets') ? (r.input->>'target')
            AND u.receipt IS NULL AND u.completed_at IS NULL AND u.workflow_id IS NULL AND u.error_code IS NULL
            AND u.eligible_at<=now() AND (u.retry_at IS NULL OR u.retry_at<=now()))),
    counted AS (SELECT climb,root,version_id,count(*) OVER (PARTITION BY climb) n FROM pairs)
    SELECT version_id,root,sum(1.0/n)::float8 credit,count(*) held_any,count(*) FILTER (WHERE n=1) held_only
    FROM counted GROUP BY 1,2'''.replace('__CURRENT_EDGE_GENERATION__', current_generation_sql())


def enabled(db, *, clock=time.monotonic):
    """The latest switch audit says on; reread at most every SWITCH_SECONDS (the pass runs every dispatch tick)."""
    now = clock()
    if _switch['at'] is not None and now - _switch['at'] < SWITCH_SECONDS:
        return _switch['value']
    row = db.execute('SELECT details FROM audit WHERE resource_id=%s AND action=%s ORDER BY created_at DESC LIMIT 1',
                     (RESOURCE, SWITCH)).fetchone()
    _switch.update(at=now, value=bool(row and (row['details'] or {}).get('enabled') is True))
    return _switch['value']


def switch(db, on, by, request_id):
    from .db import audit
    if not by or not request_id:
        raise ValueError('root_value_switch_incomplete')
    audit(db, None, SWITCH, RESOURCE, {'enabled': bool(on), 'by': by, 'requestId': request_id})
    _switch.update(at=None)


def credits(db, *, clock=time.monotonic):
    """{(version, root): {'credit', 'held_any', 'held_only'}}, reused for ROOT_VALUE_SECONDS. Inside a savepoint with its
    own statement timeout: on any failure the last value stands (or None), so a slow read never stops scheduling."""
    now = clock()
    if _credits['at'] is not None and now - _credits['at'] < ROOT_VALUE_SECONDS:
        return _credits['value']
    try:
        with db.transaction():
            previous = db.execute("SELECT current_setting('statement_timeout') AS t").fetchone()['t']
            db.execute("SELECT set_config('statement_timeout',%s,true)", (CREDIT_TIMEOUT,))
            rows = db.execute(CREDITS_SQL).fetchall()
            db.execute("SELECT set_config('statement_timeout',%s,true)", (previous,))
        value = {(str(r['version_id']), str(r['root'])): {'credit': float(r['credit']), 'held_any': int(r['held_any']),
                 'held_only': int(r['held_only'])} for r in rows}
    except Exception:
        logging.getLogger(__name__).exception('root credits failed; ranking keeps the last value')
        _credits['at'] = now
        return _credits['value']
    _credits.update(at=now, value=value)
    return value


def calls(kind):
    return EXPECTED_CALLS.get(kind, 2)


def durations(db, *, clock=time.monotonic):
    """{'kind': {kind: p50}, 'version': {(version, kind): p50}} (versions with DURATION_SAMPLES calls), reused for
    ROOT_VALUE_SECONDS. A failed read keeps the last value, or {} (every call then counts DEFAULT_CALL_SECONDS)."""
    now = clock()
    if _durations['at'] is not None and now - _durations['at'] < ROOT_VALUE_SECONDS:
        return _durations['value']
    try:
        with db.transaction():
            rows = db.execute(DURATIONS_SQL).fetchall()
        value = durations_from(rows)
    except Exception:
        logging.getLogger(__name__).exception('call durations failed; ranking keeps the last value')
        _durations['at'] = now
        return _durations['value'] if _durations['value'] is not None else {}
    _durations.update(at=now, value=value)
    return value


def durations_from(rows):
    """The durations map from DURATIONS_SQL rows. A kind's `primary` is the provider that served most of its calls in the
    last hour (else the provider serving most calls of any kind): the median of a 7-day mix of providers made an OpenAI
    understand (p50 112 s) look like Grok's (778 s), so the long-call guard held first reads one at a time (2026-11-21)."""
    value = {'kind': {}, 'version': {}, 'provider': {}, 'primary': {}, 'primary_any': None, 'recent_calls': 0}
    recent, overall, recent_p50 = {}, {}, {}
    for r in rows:
        if r.get('no_provider', 1) == 0:
            if r['provider'] is None:
                continue
            if int(r['n']) >= DURATION_SAMPLES:
                value['provider'][(r['kind'], r['provider'])] = float(r['p50'])
            if int(r.get('recent') or 0) > 0:
                recent.setdefault(r['kind'], {})[r['provider']] = int(r['recent'])
                recent_p50[(r['kind'], r['provider'])] = float(r['p50'])
                overall[r['provider']] = overall.get(r['provider'], 0) + int(r['recent'])
        elif r.get('by_kind_only', 1 if r['version_id'] is None else 0) == 1 or r['version_id'] is None:
            value['kind'][r['kind']] = float(r['p50'])
        elif int(r['n']) >= DURATION_SAMPLES:
            value['version'][(r['version_id'], r['kind'])] = float(r['p50'])
    for kind, counts in recent.items():
        value['primary'][kind] = max(sorted(counts), key=lambda p: counts[p])
    if overall:
        value['primary_any'] = max(sorted(overall), key=lambda p: overall[p])
    value['recent_calls'] = sum(overall.values())  # the fairness budget's base (fairness_budget)
    # And its seconds (19k): each kind and provider's last-hour calls at that pair's median length, so a 200-s map
    # calibration weighs four 50-s reviews (fairness_budget charges picks by duration).
    value['recent_seconds'] = sum(count * float(recent_p50.get((kind, provider)) or value['kind'].get(kind)
                                                or DEFAULT_CALL_SECONDS)
                                  for kind, counts in recent.items() for provider, count in counts.items())
    return value


def call_seconds(kind, version, known):
    """One call's expected seat seconds: the kind's median on the provider serving it now (with DURATION_SAMPLES calls),
    else the version's own median, else the kind's, else DEFAULT_CALL_SECONDS."""
    known = known or {}
    primary = (known.get('primary') or {}).get(kind) or known.get('primary_any')
    current = (known.get('provider') or {}).get((kind, primary)) if primary else None
    if current is not None:
        return current
    own = (known.get('version') or {}).get((str(version), kind))
    if own is not None:
        return own
    return (known.get('kind') or {}).get(kind, DEFAULT_CALL_SECONDS)


def expected_seconds(candidate, known):
    """The remaining call chain's seat seconds (CHAIN)."""
    kind = candidate.get('kind')
    return sum(call_seconds(step, candidate['version_id'], known) for step in CHAIN.get(kind, (kind,)))


def long_call(candidate, known):
    """This candidate's own next call is long (the guard looks at the call about to hold the seat, not its chain)."""
    return call_seconds(candidate.get('kind'), candidate['version_id'], known) > LONG_CALL_SECONDS


def hold_long(db, known, *, clock=time.monotonic):
    """True while work has waited SHORT_WAIT_SECONDS on the inference queue and long interpretation calls already used
    LONG_SHARE of the last hour. Reread at most every GUARD_SECONDS; a failed read holds nothing."""
    now = clock()
    if _guard['at'] is not None and now - _guard['at'] < GUARD_SECONDS:
        return _guard['value']
    long_kinds = sorted(kind for kind in ((known or {}).get('kind') or {})
                        if kind in CHAIN and call_seconds(kind, None, known) > LONG_CALL_SECONDS)
    value = False
    if long_kinds:
        try:
            with db.transaction():
                row = db.execute(GUARD_SQL, {'wait': SHORT_WAIT_SECONDS, 'long': long_kinds}).fetchone()
            value = bool(row['waiting']) and float(row['long_seconds']) >= LONG_SHARE * 3600
        except Exception:
            logging.getLogger(__name__).exception('long-call guard failed; nothing held this pass')
    _guard.update(at=now, value=value)
    return value


def awaited_credit(rank):
    """Climbs woken per still-unread root of the closest document (climb_work.reading_rank: (unscored, roots/climb, ord))."""
    if not rank or rank[0] or not rank[1]:
        return 0.0
    return 1.0 / float(rank[1])


def waited_days(candidate, last_started, now):
    """Days since this root last ran (served_history) or, never run, since the unit became eligible."""
    since = last_started
    if since is None:
        eligible = candidate.get('eligible_at')
        since = eligible.timestamp() if hasattr(eligible, 'timestamp') else candidate.get('root_activated_seconds')
    if since is None:
        return 0.0
    return max(0.0, (now - float(since)) / 86400.0)


def value(candidate, held, last_started, now, known=None):
    """The one number choose() ranks by (module docstring): credit per seat-minute with durations (16i), else per call."""
    key = (str(candidate['version_id']), candidate['input'].get('rootId'))
    credit = (held.get(key) or {}).get('credit', 0.0) + awaited_credit(candidate.get('awaited_rank'))
    if known is not None:
        return (credit / (expected_seconds(candidate, known) / 60.0)
                + SEAT_AGE_CREDIT_PER_DAY * waited_days(candidate, last_started, now))
    return credit / calls(candidate.get('kind')) + AGE_CREDIT_PER_DAY * waited_days(candidate, last_started, now)


def backing_off(candidate, now):
    eligible = candidate.get('eligible_at')
    return (candidate.get('error_code') == 'inference_account_wait' and hasattr(eligible, 'timestamp')
            and now - eligible.timestamp() < ACCOUNT_WAIT_BACKOFF_SECONDS)


def best(candidates, held, last_served, now, known=None):
    """The highest value; a unit just back from an account wait after the rest; equal values in source order (ordinal)."""
    last_served = last_served or {}
    return max(candidates, key=lambda c: (not backing_off(c, now),
                                          value(c, held, last_served.get((str(c['version_id']), c['input'].get('rootId'))), now, known),
                                          -int(c.get('ordinal') or 0), str(c['id'])))


def preview(db, top=30):
    """Read-only: the next `top` admissions by value per call (16h, 'before') and by value per seat-minute with the
    long-call guard (16i, 'after'), from the same eligible candidates (no locks, no writes). Each pick takes its root out,
    as one scheduling pass does; the cascade's order (switch off) is 'cascade'."""
    from .interpretation import KINDS
    from .climb_work import eligible_units
    from . import interpretation_schedule as schedule
    rows = db.execute('''SELECT u.*,extract(epoch FROM i.activated_at) AS root_activated_seconds,i.source_key AS root_source_key,
        extract(epoch FROM coalesce(parent.created_at,s.created_at)) AS family_added_seconds,
        extract(epoch FROM s.created_at) AS source_added_seconds,false AS retained_result_retry,left(s.display_name,24) source_name
        FROM units u JOIN interpretation_units i ON i.id::text=u.input->>'rootId' JOIN versions v ON v.id=u.version_id
        JOIN sources s ON s.id=v.source_id LEFT JOIN sources parent ON parent.id=s.parent_id
        WHERE v.current AND s.retired_at IS NULL AND u.kind=ANY(%s) AND u.receipt IS NULL AND u.workflow_id IS NULL
        AND (u.retry_at IS NULL OR u.retry_at<=now()) ORDER BY u.ordinal''', (list(KINDS),)).fetchall()
    readings = schedule.awaited_ranks(db, sorted({str(c['version_id']) for c in rows}))
    candidates = eligible_units(db, rows, readings=readings)
    for c in candidates:
        key = (str(c['version_id']), c['input'].get('rootId'))
        c['awaited_reading'] = key in readings
        c['awaited_rank'] = readings.get(key) if isinstance(readings, dict) else None
        c['queue_position'] = (float(c['family_added_seconds']), float(c['source_added_seconds']), str(c['version_id']))
    from .climb_work_order import annotate
    from .review_batches import preferred_review
    annotate(db, schedule.first_in_queue(candidates))  # the climb hints the cascade reads (reads only)
    history = schedule.served_history(db, candidates)
    last_served = {key: h['started'] for key, h in history.items()}
    for c in candidates:
        previous = history.get((str(c['version_id']), c['input'].get('rootId')), {})
        c['review_after_correction'] = schedule.correction_review(c['kind'], previous)
        c['review_after_partial'] = c['kind'] == 'review_interpretation' and preferred_review(c['input'], previous)
    held = credits(db) or {}
    known = durations(db)
    guard = hold_long(db, known)
    now = time.time()

    def describe(c, n):
        key = (str(c['version_id']), c['input'].get('rootId'))
        h = held.get(key) or {}
        return {'n': n, 'source': c['source_name'], 'root': str(key[1])[:8], 'kind': c['kind'], 'lane': c['input'].get('lane', 'recovery'),
                'value': round(value(c, held, last_served.get(key), now), 2),
                'valuePerMinute': round(value(c, held, last_served.get(key), now, known), 2),
                'expectedSeconds': round(expected_seconds(c, known)), 'long': long_call(c, known),
                'credit': round(h.get('credit', 0.0), 2), 'heldAny': h.get('held_any', 0), 'heldOnly': h.get('held_only', 0),
                'awaited': round(awaited_credit(c.get('awaited_rank')), 2), 'waitedDays': round(waited_days(c, last_served.get(key), now), 1)}

    def order(pick):
        left, out = list(candidates), []
        while left and len(out) < top:
            chosen = pick(left)
            if not chosen:
                break
            out.append(describe(chosen, len(out) + 1))
            root = chosen['input'].get('rootId')
            left = [c for c in left if c['input'].get('rootId') != root]
        return out

    cascade = order(lambda left: schedule.choose(left, {}, last_served, finish_reviews=True, history=history,
                                                 read_awaited=True, awaited_first=bool(readings)))
    before = order(lambda left: best(left, held, last_served, now))

    def seat(left):
        allowed = [c for c in left if not (guard and long_call(c, known))]
        return best(allowed, held, last_served, now, known) if allowed else None
    after = order(seat)
    return {'candidates': len(candidates), 'rootsWithCredit': len(held), 'holdLong': guard,
            'callSeconds': {k: round(v) for k, v in sorted((known.get('kind') or {}).items()) if k in CHAIN},
            'cascade': cascade[:10], 'before': before, 'after': after}


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--switch', choices=('on', 'off'))
    parser.add_argument('--by')
    parser.add_argument('--request')
    parser.add_argument('--preview', action='store_true')
    parser.add_argument('--top', type=int, default=30)
    args = parser.parse_args()
    from .db import connect
    with connect() as db:
        if args.switch:
            switch(db, args.switch == 'on', args.by, args.request)
            print(json.dumps({'rootValue': args.switch == 'on'}))
        elif args.preview:
            db.execute('SET TRANSACTION READ ONLY')
            print(json.dumps(preview(db, args.top), default=str, ensure_ascii=False, indent=1))
            db.rollback()
        else:
            parser.error('--switch or --preview')


if __name__ == '__main__':
    main()
