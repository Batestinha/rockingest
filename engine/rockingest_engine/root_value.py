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

A retained paid result still replays first, and a starved lane still gets its floor turn (interpretation_schedule).
Off until switched on: python -m rockingest_engine.root_value --switch on --by NAME --request ID. A failure computing
credits costs this ranking for that pass and never the pass."""
import argparse
import json
import logging
import time
import uuid

ROOT_VALUE_SECONDS = 600
AGE_CREDIT_PER_DAY = 0.5
EXPECTED_CALLS = {'review_interpretation': 1, 'repair_interpretation': 2, 'diagnose_interpretation': 3, 'understand': 2}
CREDIT_TIMEOUT = '30s'
SWITCH = 'interpretation.root_value_switch'
RESOURCE = str(uuid.uuid5(uuid.NAMESPACE_URL, 'rockingest:' + SWITCH))
SWITCH_SECONDS = 30
# A unit that just waited for a provider account (every slot busy: a 5-s retry that returns it to the pool) ranks after
# the rest for this long. The top value would otherwise take each freed slot, wait again and hold the slot meanwhile.
ACCOUNT_WAIT_BACKOFF_SECONDS = 120

_credits = {'at': None, 'value': None}
_switch = {'at': None, 'value': False}

# Per open root of every current version: the held climbs it holds, each counted 1/n over its n holders. The walk goes
# up from the held climbs (a climb is held by a root holding its subject or any ancestor of it), so it reads only the
# held climbs' chains, not every root's descendants: 3.6 s for all sources on live (2026-11-21 13:45).
CREDITS_SQL = r'''WITH RECURSIVE vs AS MATERIALIZED (SELECT DISTINCT i.version_id id FROM interpretation_units i
        JOIN versions v ON v.id=i.version_id AND v.current JOIN sources s ON s.id=v.source_id AND s.retired_at IS NULL
        WHERE i.state NOT IN ('complete','excluded')),
    open_roots AS MATERIALIZED (SELECT i.id,i.version_id FROM interpretation_units i
        WHERE i.version_id IN (SELECT id FROM vs) AND i.state NOT IN ('complete','excluded')),
    held AS MATERIALIZED (SELECT DISTINCT w.id climb,w.version_id,b.entity_key AS key FROM climb_work w
        JOIN source_entity_bindings b ON b.source_subject_id=w.subject_id
        WHERE w.version_id IN (SELECT id FROM vs) AND w.state NOT IN ('imported','withdrawn','superseded')
        AND jsonb_typeof(w.blocker)='array' AND EXISTS(SELECT 1 FROM jsonb_array_elements_text(w.blocker) c
            WHERE c LIKE 'unfinished\_subject:%%' OR c='required_processing_pending')),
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
    pairs AS (SELECT DISTINCT u.climb,rk.root,rk.version_id FROM up u
        JOIN root_keys rk ON rk.version_id=u.version_id AND rk.key=u.key),
    counted AS (SELECT climb,root,version_id,count(*) OVER (PARTITION BY climb) n FROM pairs)
    SELECT version_id,root,sum(1.0/n)::float8 credit,count(*) held_any,count(*) FILTER (WHERE n=1) held_only
    FROM counted GROUP BY 1,2'''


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


def value(candidate, held, last_started, now):
    """The one number choose() ranks by (module docstring)."""
    key = (str(candidate['version_id']), candidate['input'].get('rootId'))
    credit = (held.get(key) or {}).get('credit', 0.0) + awaited_credit(candidate.get('awaited_rank'))
    return credit / calls(candidate.get('kind')) + AGE_CREDIT_PER_DAY * waited_days(candidate, last_started, now)


def backing_off(candidate, now):
    eligible = candidate.get('eligible_at')
    return (candidate.get('error_code') == 'inference_account_wait' and hasattr(eligible, 'timestamp')
            and now - eligible.timestamp() < ACCOUNT_WAIT_BACKOFF_SECONDS)


def best(candidates, held, last_served, now):
    """The highest value; a unit just back from an account wait after the rest; equal values in source order (ordinal)."""
    last_served = last_served or {}
    return max(candidates, key=lambda c: (not backing_off(c, now),
                                          value(c, held, last_served.get((str(c['version_id']), c['input'].get('rootId'))), now),
                                          -int(c.get('ordinal') or 0), str(c['id'])))


def preview(db, top=30):
    """Read-only: the next `top` admissions by the current cascade and by value, from the same eligible candidates (no
    locks, no writes). Each pick takes its root out, as one scheduling pass does."""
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
    now = time.time()

    def describe(c, n):
        key = (str(c['version_id']), c['input'].get('rootId'))
        h = held.get(key) or {}
        return {'n': n, 'source': c['source_name'], 'root': str(key[1])[:8], 'kind': c['kind'], 'lane': c['input'].get('lane', 'recovery'),
                'value': round(value(c, held, last_served.get(key), now), 2), 'credit': round(h.get('credit', 0.0), 2),
                'heldAny': h.get('held_any', 0), 'heldOnly': h.get('held_only', 0),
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

    before = order(lambda left: schedule.choose(left, {}, last_served, finish_reviews=True, history=history,
                                                read_awaited=True, awaited_first=bool(readings)))
    after = order(lambda left: best(left, held, last_served, now))
    return {'candidates': len(candidates), 'rootsWithCredit': len(held), 'before': before, 'after': after}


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
