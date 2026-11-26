"""Omission recoveries that stopped without a word end visibly (19g2; the user, 2026-11-09: never let something fail
repeatedly or idle while failing; sidecar-e7, 2026-11-22).

A climb whose source does state a missing element (its omission question answered PRESENT or UNRESOLVED) waits on
pending_work:<element> while the source reading that holds the element is recovered (climb_assessment.recover_missing).
On 2026-11-22 about 85 climbs waited so with nothing live behind them: the review-loop bound had refused the recovery
(Cabo 0c4bbaf1, 'bounded'), the recovery had run and the element was still missing ('ran_not_reassessed'), the recovery
review was queued but never admitted ('undispatched', Dinossauros 4da582c3 / be4de6a4 since 11-21 22:46), the yields
to a busy root had used every retry ('yield_exhausted'), or no recovery was ever planned ('unplanned').

Every PASS_SECONDS, a requirement that blocks a judged climb, is 'pending', has seen no change for STALL_MINUTES and has
no live recovery (no open unit, no operator hold, no yield still being retried) is marked stalled with its cause: its
reason becomes recovery_stalled:<cause>, its state stays 'pending' (it IS owed work; climb_requirements' state CHECK and
every reader of state stay as they are: 19g's first version wrote state 'stalled', which the CHECK refuses, and the step
failed every pass, sidecar-e7 / ingestion speed 2026-11-22). Its climbs then say recovery_stalled:<element> and one audit
(STALLED) names the cause. Nothing is decided for the climb: the mark is cleared the moment a recovery is live again, and
a 'bounded' one is planned again once its root's bound no longer refuses it (interpretation_budget.review_loop).
"""
import datetime
import time

from .db import stable_id

# Off in 19k (sidecar-e7, 2026-11-22): each judged requirement read its version's recovery rounds with their whole input
# (_recoveries; ~12,974 Cabo rows, ~25 MB detoasted per requirement), ~4-9 GB of units TOAST per pass, the first pass at
# process start: 19j's restart minute read units TOAST at 5.95 GB/min (quality). On again in 19l: rounds are read through
# the incremental per-version cycle map (_cycle_map; only new rounds are detoasted, at most FULL_READS_PER_PASS versions
# read in full per pass), recovery rows by key without input. Disabled, a pass touches no database.
ENABLED = True
PASS_SECONDS = 900
STALL_MINUTES = 60
UNDISPATCHED_MINUTES = 120
# Candidates judged per pass. The scan walks every candidate through a keyset cursor (_cursor) and wraps, so live
# requirements at the front never starve the rest (19l: 19j's first passes re-read the 200 oldest of 8,123 candidates
# and never reached Meca's location requirements, ingestion speed / sidecar-e7, 2026-11-22).
BATCH = 600
MARK = 'recovery_stalled:'
STALLED_AUDIT = 'rocksuite.recovery_stalled'
UNSTALLED_AUDIT = 'rocksuite.recovery_unstalled'
CAUSES = ('bounded', 'ran_not_reassessed', 'undispatched', 'yield_exhausted', 'unplanned')
REFUSED = ('reviewLoop', 'budgetSettled')
REPLAN = 'recovery-replan-v1'
_checked = [float('-inf')]
# (updated_at, id) of the last candidate judged; None starts a new sweep. Per process: a restart starts a fresh sweep.
_cursor = [None]
# {version id: {'ordinal': newest unit ordinal read, 'by_cycle': {cycle: [unit ids]}}}: which review / repair / diagnose
# rounds belong to which assessment's cycle. Read once per version, then only units newer than the last read: 19g2
# read units.input->>'cycle' over every round of the version for EACH requirement judged, ~25 MB of TOAST per Cabo
# requirement and ~4-9 GB per pass (19l; ingestion quality, 2026-11-22).
_cycles = {}
RECHECK_AUDIT = 'interpretation.claim_recheck_requested'
# Versions whose cycle map is read in full per pass. The first passes after a restart load a few versions each instead
# of all at once (sidecar-e7, 2026-11-22: the watchdog's first pass ran at process start and was the restart burst).
FULL_READS_PER_PASS = 2


class NotLoaded(Exception):
    """A version's cycle map is not read yet and this pass's full reads are spent: judge its requirements later."""


def _held(unit):
    return str(unit.get('error_code') or '').startswith('operator_held:')


def _undispatched(unit, now):
    eligible = unit.get('eligible_at')
    return (unit.get('workflow_id') is None and not unit.get('attempt') and eligible is not None
            and eligible < now - datetime.timedelta(minutes=UNDISPATCHED_MINUTES))


def recovering(assessment):
    """The answered assessments that owe a recovery: any element the source states (not ABSENT)."""
    return [u for u in assessment if u['kind'] == 'climb_assess' and u.get('receipt')
            and any(a.get('status') != 'ABSENT' for a in u['receipt'].get('assessments') or [])]


def cause(units, recoveries, yields, retries, now, most_retries=3):
    """Why a pending omission requirement has nothing live behind it, or None while something is.

    ``units`` are its own work units, ``recoveries`` the review / repair rounds whose cycle is one of its assessments
    (newest last), ``yields`` maps an assessment id to the (root, key) it yielded under, ``retries`` maps (root, key)
    to how many idle states retried it."""
    for unit in [*units, *recoveries]:
        if unit.get('receipt') is None:
            if _held(unit):
                return None
            return 'undispatched' if _undispatched(unit, now) else None
    answered = recovering(units)
    if not answered:
        return None
    if recoveries:
        return 'bounded' if any(key in (recoveries[-1].get('receipt') or {}) for key in REFUSED) else 'ran_not_reassessed'
    tried = [yields[str(a['id'])] for a in answered if str(a['id']) in yields]
    if tried:
        return 'yield_exhausted' if all(retries.get(t, 0) >= most_retries for t in tried) else None
    return 'unplanned'


def stalled(requirement):
    """Whether a requirement is marked stalled (its reason), and so its climbs say recovery_stalled:<element>."""
    return requirement['state'] == 'pending' and str(requirement.get('reason') or '').startswith(MARK)


def _set(db, requirement_id, reason):
    """Mark (reason MARK + cause) or clear (None) a pending requirement's stall, and judge its current climbs again.
    Only a requirement without a reason, or with a stall mark, is ever touched: a reason some other step gave a pending
    requirement is never overwritten nor cleared by the watchdog (sidecar-e7, 2026-11-22)."""
    from .climb_requirements import current_generation_sql
    changed = db.execute('''UPDATE climb_requirements SET reason=%s,updated_at=now()
        WHERE id=%s AND receipt IS NULL AND state='pending' AND reason IS DISTINCT FROM %s
        AND (reason IS NULL OR reason LIKE 'recovery_stalled:%%')
        AND (%s::text IS NOT NULL OR reason LIKE 'recovery_stalled:%%') RETURNING id''',
        (reason, requirement_id, reason, reason)).fetchone()
    if changed:
        db.execute(f'''UPDATE climb_work w SET generation=generation+1,updated_at=now()
            WHERE w.state NOT IN ('superseded','withdrawn') AND EXISTS(SELECT 1 FROM climb_dependencies d WHERE d.work_id=w.id
                AND d.generation={current_generation_sql()} AND d.requirement_id=%s)''', (requirement_id,))
    return bool(changed)


def _yields(db):
    """(assessment id -> (root, key)) of recent yields and ((root, key) -> idle states retried), from a pkey range."""
    from .yielded_recovery import YIELDED, BUSY, RETRIED
    # Preserve old diagnostics only while their durable interests are being restored.
    if not db.execute("SELECT 1 FROM climb_reading_backfill WHERE kind='page' LIMIT 1").fetchone():
        return {}, {}
    rows = db.execute("""WITH recent AS MATERIALIZED (SELECT id, action FROM audit WHERE id > (SELECT coalesce(max(id), 0) FROM audit) - %s)
        SELECT a.action, a.resource_id::text root, a.details FROM recent r JOIN audit a ON a.id=r.id
        WHERE r.action=ANY(%s)""", (60000, [YIELDED, RETRIED])).fetchall()
    yields, retried = {}, {}
    for row in rows:
        details = row['details'] or {}
        key = details.get('key') or details.get('requestId')
        if row['action'] == YIELDED and details.get('code') == BUSY and details.get('requestId'):
            yields[str(details['requestId'])] = (row['root'], key)
        elif row['action'] == RETRIED:
            retried.setdefault((row['root'], key), set()).add(details.get('after'))
    return yields, {k: len(v) for k, v in retried.items()}


UNIT_COLUMNS = 'id,kind,receipt,error_code,workflow_id,attempt,eligible_at,completed_at,ordinal'


def _units(db, ids):
    """Units by primary key, without their input (read by key only where a step needs it)."""
    return db.execute(f'''SELECT {UNIT_COLUMNS} FROM units WHERE id=ANY(%s::uuid[]) ORDER BY ordinal''',
                      ([str(i) for i in ids],)).fetchall() if ids else []


def _cycle_map(db, version_id, budget=None):
    """cycle -> round ids for one version, read incrementally: the filter on ordinal runs before the projection, so
    only rounds newer than the last read are detoasted. A version not read yet spends one of the pass's full reads
    (``budget``: a one-item list), or raises NotLoaded when none is left."""
    from .interpretation_budget import LOOP_KINDS
    if str(version_id) not in _cycles and budget is not None:
        if budget[0] <= 0:
            raise NotLoaded(str(version_id))
        budget[0] -= 1
    entry = _cycles.setdefault(str(version_id), {'ordinal': 0, 'by_cycle': {}})
    for row in db.execute('''SELECT id, ordinal, input->>'cycle' AS cycle FROM units
            WHERE version_id=%s AND kind=ANY(%s) AND ordinal>%s ORDER BY ordinal''',
            (version_id, list(LOOP_KINDS), entry['ordinal'])).fetchall():
        entry['ordinal'] = max(entry['ordinal'], row['ordinal'])
        if row['cycle']:
            entry['by_cycle'].setdefault(row['cycle'], []).append(str(row['id']))
    return entry['by_cycle']


def _roots(db, version_id, subjects, pages):
    """Roots publishing these subjects' live facts on these pages: the readings recover_missing asks."""
    from .current_publications import active_sql
    return [r['interpretation_id'] for r in db.execute('''SELECT DISTINCT p.interpretation_id
        FROM interpretation_publications p JOIN facts f ON f.id=p.fact_id
        JOIN source_entity_bindings b ON b.entity_key=f.subject_key
        WHERE f.version_id=%s AND b.source_subject_id=ANY(%s::uuid[]) AND NOT f.superseded AND NOT f.removed
        AND '''+active_sql()+''' AND (f.page_id=ANY(%s::uuid[]) OR EXISTS(SELECT 1 FROM fact_evidence e
            WHERE e.fact_id=f.id AND e.page_id=ANY(%s::uuid[])))''',
        (version_id, subjects, pages, pages)).fetchall()] if subjects and pages else []


def _answer_rechecks(db, version_id, answer_ids, memo):
    """Work ids of the claim rechecks an answer itself requested (audit requestId = the answer, at or after its
    completion, which is the same transaction), on the roots its recovery targets (19l): recover_missing asks them,
    and they were never a cycle of it (Meca, 2026-11-22: 06fc6077's recheck 3b563d0e ran and completed, and its 27
    requirements read 'unplanned'). The audit is read by resource and action only (its index); details only for those
    rows."""
    found = []
    for answer_id in answer_ids:
        key = str(answer_id)
        if key not in memo:
            answer = db.execute('SELECT input, receipt, completed_at FROM units WHERE id=%s', (key,)).fetchone()
            pages = sorted({p for a in ((answer or {}).get('receipt') or {}).get('assessments', []) for p in a.get('pageIds', [])})
            roots = _roots(db, version_id, ((answer or {}).get('input') or {}).get('subjectIds') or [], pages) if answer else []
            memo[key] = [r['details']['workId'] for r in db.execute('''SELECT details FROM audit
                WHERE resource_id=ANY(%s::uuid[]) AND action=%s AND created_at>=%s ORDER BY id''',
                ([str(r) for r in roots], RECHECK_AUDIT, answer['completed_at'])).fetchall()
                if (r['details'] or {}).get('requestId') == key and (r['details'] or {}).get('workId')] if roots else []
        found.extend(memo[key])
    return found


def _recoveries(db, version_id, assessment_ids, memo=None, budget=None):
    """The recovery rounds of these assessments: their cycles' rounds and the rechecks they requested, by key."""
    if not assessment_ids:
        return []
    by_cycle = _cycle_map(db, version_id, budget)
    ids = {i for a in assessment_ids for i in by_cycle.get(str(a), [])}
    ids.update(_answer_rechecks(db, version_id, assessment_ids, {} if memo is None else memo))
    return _units(db, sorted(ids))


def judge(db, requirement, yields, retries, now, memo=None, budget=None):
    """(cause or None, its units, its recoveries) for one requirement."""
    units = _units(db, requirement['work_ids'] or [])
    recoveries = _recoveries(db, requirement['version_id'], [u['id'] for u in recovering(units)], memo, budget)
    newest = max([u['completed_at'] for u in [*units, *recoveries] if u.get('completed_at')], default=None)
    if newest and newest > now - datetime.timedelta(minutes=STALL_MINUTES):
        return None, units, recoveries
    return cause(units, recoveries, yields, retries, now), units, recoveries


STALE_SQL = """WITH judged AS MATERIALIZED (SELECT w.id, w.climb_id, w.completed_generation FROM climb_work w
        JOIN versions v ON v.id=w.version_id AND v.current
        WHERE w.state IN ('blocked','waiting') AND w.blocker::text LIKE '%%pending_work:%%')
    SELECT r.id, r.version_id, r.kind, r.resource_key, r.input, r.work_ids, r.updated_at, array_agg(DISTINCT j.climb_id) climbs
    FROM judged j JOIN climb_dependencies d ON d.work_id=j.id AND d.generation=j.completed_generation AND d.blocking
    JOIN climb_requirements r ON r.id=d.requirement_id
    WHERE starts_with(r.kind,'omission:') AND r.state='pending' AND r.receipt IS NULL AND r.updated_at < now()-make_interval(mins=>%s)
        AND r.reason IS NULL AND (%s::timestamptz IS NULL OR (r.updated_at, r.id) > (%s::timestamptz, %s::uuid))
    GROUP BY r.id ORDER BY r.updated_at, r.id LIMIT %s"""

STALLED_SQL = """WITH judged AS MATERIALIZED (SELECT w.id, w.completed_generation FROM climb_work w
        JOIN versions v ON v.id=w.version_id AND v.current
        WHERE w.state IN ('blocked','waiting') AND w.blocker::text LIKE '%%recovery_stalled:%%')
    SELECT DISTINCT r.id, r.version_id, r.kind, r.resource_key, r.input, r.work_ids, r.reason, r.updated_at
    FROM judged j JOIN climb_dependencies d ON d.work_id=j.id AND d.generation=j.completed_generation AND d.blocking
    JOIN climb_requirements r ON r.id=d.requirement_id
    WHERE r.state='pending' AND r.reason LIKE 'recovery_stalled:%%' AND r.receipt IS NULL ORDER BY r.updated_at LIMIT %s"""


def replan(db, requirement, recoveries):
    """Plan a bounded recovery again once its root no longer refuses it, once per assessment.

    The root the bound held (held:interpretation_review_loop) is reopened through the explicit reopening the routing fix
    uses (completion_policy.reopen_settled: a fresh allowance from its current revision), then the recovery is asked
    under a new request id, because request_claim_recheck returns the refused round for the old one. Returns the work ids
    it joined to the requirement; [] while the bound still refuses."""
    from .climb_assessment import recover_missing
    from .climb_requirements import require
    from .completion_policy import reopen_settled
    from .interpretation import held_marker
    from .interpretation_budget import LOOP_REASON, review_loop
    refused = recoveries[-1] if recoveries else None
    data = refused and (db.execute('SELECT input FROM units WHERE id=%s', (str(refused['id']),)).fetchone() or {}).get('input') or {}
    root_id = refused and (data.get('interpretationId') or data.get('rootId'))
    root = root_id and db.execute('SELECT * FROM interpretation_units WHERE id=%s', (root_id,)).fetchone()
    if not root or review_loop(db, root):
        return []
    if held_marker(db, root['id']):
        reopen_settled(db, root['version_id'], [LOOP_REASON], only=[str(root['id'])])
        if held_marker(db, root['id']):
            return []
    joined = []
    for answer in recovering(_units(db, requirement['work_ids'] or [])):
        unit = db.execute('SELECT * FROM units WHERE id=%s', (answer['id'],)).fetchone()
        joined += recover_missing(db, unit, unit['receipt'], request_id=stable_id(REPLAN, str(unit['id'])))
    if joined:
        require(db, requirement['version_id'], requirement['resource_key'], requirement['kind'], requirement['input'],
                work_ids=joined)
    return joined


def waiting_requirements(db, rows):
    return {r['id'] for r in db.execute("""SELECT r.id FROM climb_requirements r
        WHERE r.id=ANY(%s::uuid[]) AND EXISTS (SELECT 1 FROM unnest(r.work_ids) u(id)
            JOIN climb_recovery_waits t ON t.assessment_id=u.id AND t.kind=r.kind
            WHERE (t.member='' OR t.member=r.input->>'climbId') AND (t.climb_id='' OR t.climb_id=r.resource_key))""",
        ([r['id'] for r in rows],)).fetchall()} if rows else set()


def maintain(db, *, clock=None, now=None):
    """Mark stalled requirements, release the ones live again; {'stalled': [...], 'released': [...]}."""
    if not ENABLED:
        return {'stalled': [], 'released': []}
    from .db import audit
    tick = (clock or time.monotonic)()
    if tick - _checked[0] < PASS_SECONDS:
        return {'stalled': [], 'released': []}
    _checked[0] = tick
    now = now or db.execute('SELECT now() AS t').fetchone()['t']
    yields, retries = _yields(db)
    stalled, released, memo, budget = [], [], {}, [FULL_READS_PER_PASS]
    after = _cursor[0] or (None, None)
    candidates = db.execute(STALE_SQL, (STALL_MINUTES, after[0], after[0], after[1], BATCH)).fetchall()
    # The next pass continues after the last candidate judged; a short page ends the sweep and the next one restarts.
    _cursor[0] = (candidates[-1]['updated_at'], str(candidates[-1]['id'])) if len(candidates) == BATCH else None
    last = after if after[0] is not None else None
    marked = db.execute(STALLED_SQL, (BATCH,)).fetchall()
    waiting = waiting_requirements(db, candidates + marked)
    for requirement in candidates:
        if requirement['id'] in waiting:
            last = (requirement['updated_at'], str(requirement['id']))
            continue
        try:
            found, units, recoveries = judge(db, requirement, yields, retries, now, memo, budget)
        except NotLoaded:
            # Its version's rounds are read on a later pass: the next pass resumes right before this requirement.
            _cursor[0] = last
            break
        last = (requirement['updated_at'], str(requirement['id']))
        if found and _set(db, requirement['id'], MARK + found):
            audit(db, None, STALLED_AUDIT, str(requirement['id']), {
                'cause': found, 'kind': requirement['kind'], 'versionId': str(requirement['version_id']),
                'climbs': sorted(str(c) for c in requirement['climbs']),
                'assessments': [str(u['id']) for u in recovering(units)],
                'recoveries': [str(u['id']) for u in recoveries][-5:]})
            stalled.append(str(requirement['id']))
    for requirement in marked:
        if requirement['id'] in waiting:
            if _set(db, requirement['id'], None):
                audit(db, None, UNSTALLED_AUDIT, str(requirement['id']), {'was': requirement['reason'], 'waitingForPage': True})
                released.append(str(requirement['id']))
            continue
        units = _units(db, requirement['work_ids'] or [])
        try:
            recoveries = _recoveries(db, requirement['version_id'], [u['id'] for u in recovering(units)], memo, budget)
        except NotLoaded:
            continue  # released on a later pass, once its version's rounds are read
        joined = replan(db, requirement, recoveries) if requirement['reason'] == MARK + 'bounded' else []
        if joined:
            units = _units(db, list(requirement['work_ids'] or []) + joined)
        if joined or cause(units, recoveries, yields, retries, now) is None:
            if _set(db, requirement['id'], None):
                audit(db, None, UNSTALLED_AUDIT, str(requirement['id']), {
                    'was': requirement['reason'], 'replanned': [str(j) for j in joined]})
                released.append(str(requirement['id']))
    return {'stalled': stalled, 'released': released}
