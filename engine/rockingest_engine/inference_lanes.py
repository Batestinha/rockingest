"""Share the two native inference slots between source and parser work.

Parser repair and component observation each run one unit at a time, but they
enqueue directly. Two learning lanes could hold both slots, and a third unit
already ENQUEUED took every freed slot before source interpretation was
arbitrated. While both kinds wait, each keeps one slot; an idle kind lends its
slot to the other. Nothing here spends, refunds or reorders semantic work.
"""
import logging

from .inference_capacity import SLOTS as CAPACITY
PARSER_KINDS = ('parser_repair', 'parser_observe', 'parser_verify_observation')
# Climb preparation and map work enqueue themselves on the inference queue, each
# guide's as soon as it is admissible. At DBOS's default priority, the 13+ queued
# ones held both slots on paper: interpretation, which is only enqueued into a
# free slot, had none from 21:44 to past midnight (2026-11-19, ingestion quality).
# At this lower priority, a queued one waits behind interpretation and parser work
# instead, and holds no slot until DBOS starts it; while it holds none, the others
# leave it one (interpretation_slots).
# Direct work that releases no held climb. 11, not 10: aged such work (AGED_FLOOR, 10) then sorts between it and the last
# waking tier (9), so waiting longer moves it ahead of newer idle work, never ahead of work that releases climbs.
DIRECT_PRIORITY = 11
# Direct work that wakes held climbs goes before other direct work, still behind interpretation and
# parser work: a sector-access reading whose sector holds climbs (sector_access.due ranks them by that
# count) waited ~2 h behind other guides' outline rounds that hold nothing (2026-11-20, ingestion quality).
WAKING_PRIORITY = 5
# Queued at or above this, a unit waits behind interpretation and parser work and holds no slot.
DIRECT_FLOOR = WAKING_PRIORITY
_HELD = "(w.status='PENDING' OR coalesce(w.priority,0)<%s)" % DIRECT_FLOOR


# Direct work that releases more held climbs goes first, by tier (largest first), all still at or above DIRECT_FLOOR so a
# queued unit holds no slot. 2026-11-20: 16 outline rounds, dispatched at the flat DIRECT_PRIORITY and then demoted as
# holding nothing, sat behind map work that woke no one while 2,328 climbs waited on them (guide_outline_pending); the
# one-off repair tiered them 5–8 by held climbs (ingestion speed), and this keeps doing so.
WAKING_TIERS = ((500, WAKING_PRIORITY), (150, WAKING_PRIORITY + 1), (100, WAKING_PRIORITY + 2), (10, WAKING_PRIORITY + 3),
                (1, WAKING_PRIORITY + 4))
OUTLINE_KINDS = ('climb_outline_read', 'climb_outline_verify')


def waking_priority(held):
    """DBOS priority of direct work that releases ``held`` climbs: the first tier it reaches, else DIRECT_PRIORITY."""
    return next((priority for least, priority in WAKING_TIERS if int(held or 0) >= least), DIRECT_PRIORITY)


def held_climbs_sql():
    """Each climb once: a climb waiting on its guide's outline is usually also listed by a requirement of the round."""
    from .climb_requirements import current_generation_sql
    return f'''SELECT count(*) AS held FROM (
        SELECT cw.id FROM climb_requirements r JOIN climb_dependencies d ON d.requirement_id=r.id
            JOIN climb_work cw ON cw.id=d.work_id WHERE r.work_ids @> ARRAY[%s::uuid]
            AND cw.state NOT IN ('imported','withdrawn','superseded') AND d.generation={current_generation_sql('cw')}
        UNION
        SELECT w.id FROM versions v JOIN climb_work w ON w.source_id=v.source_id AND w.version_id=v.id
            WHERE %s AND v.id=%s AND w.state='waiting' AND w.blocker @> '["guide_outline_pending"]'::jsonb) released'''


def held_climbs(db, row):
    """Live climbs this unit's completion can release: those whose current requirements list it (indexed on work_ids) and,
    for an outline round, every climb waiting on its guide's outline (climb_work's source index)."""
    return int(db.execute(held_climbs_sql(), (str(row['id']), row['kind'] in OUTLINE_KINDS, str(row['version_id']))).fetchone()['held'])


def lane_serves_climbs(db, row):
    """Whether the unit's source has live unfinished climbs behind its extract lane.

    The extract dispatcher sends one unit per source at a time, so that unit gates the whole lane. At the flat
    DIRECT_PRIORITY a unit releasing no climb itself (a follow-up outline round) held Cabo's 5,076 required climb
    questions, 776 topo checks and 65 absence questions behind every tiered unit of other guides (2026-11-20 10:20,
    ingestion quality). It now takes at least the last waking tier: still behind rounds that release more climbs."""
    return bool(db.execute('''SELECT 1 FROM versions v JOIN climb_work w ON w.source_id=v.source_id AND w.version_id=v.id
        WHERE v.id=%s AND w.state NOT IN ('imported','withdrawn','superseded') LIMIT 1''', (str(row['version_id']),)).fetchone())


def extract_priority(db, row):
    """DBOS priority of a unit the extract dispatcher sends to the inference queue, by the climbs it releases; a unit
    whose source has live climbs behind its lane takes at least the last waking tier (lane_serves_climbs).

    A gym's facility reading or check releases no climb, but its result is published as it stands and only ONE facility
    unit may be queued or running at a time (facility_reading.another_in_flight): at the idle tier that one unit never
    started while climb work refilled the tiers above, and every other gym waited behind it (2026-11-21: 1 reading done
    since 11-19 17:28, 57 waiting across ~30 gyms, the one in flight queued at p10 from 10:26). It takes the last waking
    tier; being one at a time, it cannot crowd climb work."""
    from .facility_reading import KINDS as FACILITY_KINDS
    if row.get('kind') in FACILITY_KINDS:
        return LAST_WAKING_TIER
    # A unit whose answer releases climbs goes above the waking tiers by the answers they still need (climb_release).
    from .climb_release import release_priority
    released = release_priority(db, row['id']) if row.get('id') is not None else None
    if released is not None:
        return released
    held = held_climbs(db, row)
    return waking_priority(held if held else (1 if lane_serves_climbs(db, row) else 0))


def direct_priority(unit):
    """DBOS priority of direct map work by the held climbs it wakes (its input's blockedClimbs), tiered like extract work."""
    return waking_priority((unit.get('input') or {}).get('blockedClimbs'))


# A queued direct or extract unit keeps the DBOS priority it was given at dispatch. Cabo's outline read, holding 1,730
# climbs, was dispatched at the flat DIRECT_PRIORITY at 10:30, minutes before computed tiers, and waited behind every
# tiered unit until 15:57 (2026-11-20). Maintenance lifts a queued unit to its live tier, and ages a queued unit that
# releases nothing to AGED_FLOOR after AGING_SECONDS: ahead of newer idle work, never ahead of any work that releases a
# held climb (aged into the waking tiers, 101 idle readings would have jumped every unit releasing 1-149 climbs, or with
# them FIFO at tier 9, 17 such units would have waited ~14 h: previews, 2026-11-20 16:05), and never below DIRECT_FLOOR.
AGING_SECONDS = 1800
AGED_FLOOR = DIRECT_PRIORITY - 1
RETIER_BATCH = 200
RETIER_EVERY_SECONDS = 120
_retiered_at = [0.0]


SECTOR_READING_STAGES = ('sector_access', 'sector_access_verify')


def map_priority(db, unit):
    """DBOS priority of direct map work: a sector's access reading by the held climbs its settlement wakes
    (sector_access.reading_holds); map work on a page also by the held climbs whose sector reading its open page keeps
    back (sector_access.page_holds); other map work by its input's blockedClimbs."""
    stage = (unit.get('input') or {}).get('stage')
    blocked = int((unit.get('input') or {}).get('blockedClimbs') or 0)
    if stage in SECTOR_READING_STAGES:
        from .sector_access import reading_holds
        return waking_priority(max(blocked, reading_holds(db, unit)))
    if (unit.get('input') or {}).get('pageId'):
        from .sector_access import page_holds
        return waking_priority(max(blocked, page_holds(db, unit)))
    return direct_priority(unit)


# A source's photo checks and topo verifications take their own slot beside its extract lane (db._dispatch_media).
# In that lane they never ran: every source's one extract slot was held by a QUEUED inventory read in the saturated
# inference lane, so 1,302 verifications (0.8 min each) and 58 photo checks waited from 11-19 22:20 and 11-16 22:28
# (2026-11-20, sidecar-e7). Each is tiered by the climbs its photo holds; one that holds none is tier-free, and at
# most MEDIA_TIER_FREE of those wait in the queue at once.
MEDIA_KINDS = ('climb_topo_verify', 'climb_photo_check')
MEDIA_TIER_FREE = 2
LAST_WAKING_TIER = WAKING_TIERS[-1][1]


def media_climbs(db, row):
    """Live climbs a photo check or topo verification can release: those whose current requirements list the unit, or
    whose photo-preparation requirement names its photo (those list no unit; preparation_sql admits them the same way)."""
    from .climb_requirements import current_generation_sql
    unit = db.execute("SELECT version_id,kind,input_key,input->>'assetId' AS asset FROM units WHERE id=%s",
                      (str(row['id']),)).fetchone()
    if not unit:
        return 0
    asset = unit['asset'] or (unit['input_key'] if unit['kind'] == 'climb_photo_check' else None)
    consumers = ()
    if unit['kind'] == 'climb_photo_check':
        from .media_seats import photo_check_consumers
        consumers = photo_check_consumers(db, unit['version_id']).get(str(row['id']), ())
    live = f"""JOIN climb_dependencies d ON d.requirement_id=r.id JOIN climb_work cw ON cw.id=d.work_id
        WHERE d.blocking AND d.generation={current_generation_sql('cw')}
        AND cw.state NOT IN ('imported','withdrawn','superseded')
        AND NOT (r.state IN ('verified','absent') AND r.receipt IS NOT NULL)"""
    return int(db.execute(f"""SELECT count(*) AS held FROM (
        SELECT cw.id FROM climb_requirements r {live} AND r.work_ids @> ARRAY[%s::uuid]
        UNION
        SELECT cw.id FROM climb_requirements r {live} AND r.version_id=%s AND r.kind='photo-preparation'
            AND r.input->>'assetId'=%s
        UNION SELECT unnest(%s::uuid[])) released""",
        (str(row['id']), str(unit['version_id']), asset, list(consumers))).fetchone()['held'])


def media_priority(db, row):
    """DBOS priority of a photo check or topo verification.

    Topo verification is the idle tier. Climbs go out on the original photograph first; cleaning replaces that
    image once climb-releasing work is not waiting (user, 2026-11-23). A photo check stays ranked by the climbs
    it releases: it is the short decision that tells a drawing from a photograph.
    """
    if row.get('kind') == 'climb_topo_verify':
        return DIRECT_PRIORITY
    from .climb_release import release_priority
    released = release_priority(db, row['id']) if row.get('id') is not None else None
    if released is not None:
        return released
    return waking_priority(media_climbs(db, row))


def tier_free(priority):
    return priority is None or priority > LAST_WAKING_TIER


def live_priority(db, row):
    """The priority a queued unit would be dispatched at now: extract work, media and sector readings by the climbs they
    release."""
    if row['kind'] == 'map_calibration':
        return map_priority(db, row)
    return media_priority(db, row) if row['kind'] in MEDIA_KINDS else extract_priority(db, row)


def aged_priority(priority, waited_seconds):
    """One tier per AGING_SECONDS queued, never past AGED_FLOOR (and never raising a unit already above it)."""
    return priority if priority <= AGED_FLOOR else max(AGED_FLOOR, priority - int(max(0, waited_seconds) // AGING_SECONDS))


def retier_queued(db, now=None):
    """Lift queued direct and extract units to their live tier, aged. Promotion only; bounded; audited per pass.
    A unit queued at FEW_ANSWERS_PRIORITY is looked at too, so one whose climb is now a single answer away rises to
    ONE_ANSWER_PRIORITY (climb_release)."""
    import time
    from .climb_release import FEW_ANSWERS_PRIORITY
    from .db import audit
    clock = time.monotonic()
    if clock - _retiered_at[0] < RETIER_EVERY_SECONDS:
        return []
    _retiered_at[0] = clock
    rows = db.execute('''SELECT u.id,u.kind,u.version_id,u.input,w.workflow_uuid,w.priority,
            extract(epoch FROM coalesce(%s,clock_timestamp()))-w.created_at/1000.0 AS waited
        FROM dbos.workflow_status w JOIN units u ON u.workflow_id=w.workflow_uuid
        WHERE w.queue_name='inference' AND w.status='ENQUEUED' AND w.priority>=%s AND u.receipt IS NULL
        ORDER BY w.created_at LIMIT %s FOR UPDATE OF w SKIP LOCKED''', (now, min(DIRECT_FLOOR, FEW_ANSWERS_PRIORITY), RETIER_BATCH)).fetchall()
    changed = []
    for row in rows:
        # Aged from its live tier, not from a priority an earlier pass already aged: one tier per AGING_SECONDS in all.
        target = min(row['priority'], aged_priority(live_priority(db, row), float(row['waited'])))
        if target < row['priority']:
            db.execute("UPDATE dbos.workflow_status SET priority=%s WHERE workflow_uuid=%s AND status='ENQUEUED'",
                       (target, row['workflow_uuid']))
            changed.append({'workflowId': row['workflow_uuid'], 'kind': row['kind'], 'from': row['priority'], 'to': target,
                            'waitedSeconds': int(row['waited'])})
    if changed:
        audit(db, None, 'rocksuite.inference_priority_retiered', None, {'units': changed, 'acceptedCoverage': False})
    # The climb-lane floor first: when both are due it takes the budget before an aged lift (sidecar-e7, 19k). In its own
    # savepoint: a fault in it never aborts the re-tier above or the aged lift (_climb_floor_guarded).
    floor = _climb_floor_guarded(db, now)
    lifted = lift_aged(db, now)
    return changed + ([floor] if floor else []) + ([lifted] if lifted else [])


# A waiting unit keeps the code of its last attempt: a settings pause of 11-14 16:52-18:02 still showed as
# administrative_pause on 537 units a week later, host_capacity_paused and inference_account_wait likewise, though nothing
# was paused or busy any more (2026-11-21). Once that state has passed, the code is cleared so it says what is true now;
# nothing else about the unit changes. Every STALE_EVERY_SECONDS, bounded, one audit per pass.
STALE_WAIT_CODES = ('administrative_pause', 'host_capacity_paused', 'host_io_pressure', 'inference_account_wait')
STALE_EVERY_SECONDS = 600
STALE_BATCH = 500
_stale_at = [float('-inf')]


def clear_stale_wait_codes(db, *, clock=None):
    """Clear wait codes whose pause or busy account has passed from units waiting idle 15+ minutes; the count cleared."""
    import time
    from .db import audit
    from .inference_admission import dispatch_paused
    now = (clock or time.monotonic)()
    if now - _stale_at[0] < STALE_EVERY_SECONDS:
        return 0
    _stale_at[0] = now
    codes = ['inference_account_wait']
    if not db.execute('SELECT paused FROM settings WHERE id=1').fetchone()['paused']:
        codes.append('administrative_pause')
    if not dispatch_paused():
        codes += ['host_capacity_paused', 'host_io_pressure']
    # A unit queued again keeps the code too (train 18: 66 units still read host_capacity_paused at 19:00, queued since a
    # 10:2x pause, though the gate had long been open): one whose workflow only waits in the queue is cleared as well.
    rows = db.execute('''UPDATE units SET error_code=NULL WHERE id IN (SELECT u.id FROM units u WHERE u.receipt IS NULL
        AND u.error_code=ANY(%s) AND u.eligible_at<now()-interval '15 minutes'
        AND (u.workflow_id IS NULL OR EXISTS(SELECT 1 FROM dbos.workflow_status w WHERE w.workflow_uuid=u.workflow_id
            AND w.status='ENQUEUED'))
        LIMIT %s FOR UPDATE OF u SKIP LOCKED) RETURNING id''', (codes, STALE_BATCH)).fetchall()
    if rows:
        audit(db, None, 'rocksuite.stale_wait_codes_cleared', None, {'units': len(rows), 'codes': codes,
              'sample': [str(r['id']) for r in rows[:20]]})
    return len(rows)


# Idle-tier work never starts while the tiers above refill: on 2026-11-21 p10 started nothing in 6 h and 189 map
# calibrations had waited there since 11-20 19:40 (1,190 topo verifications never even queued behind them). Each retier
# pass lifts ONE workflow that has waited AGED_LIFT_SECONDS in an idle tier to WAKING_PRIORITY, taking sources in turn
# (least recently lifted first, its oldest unit): ~30 an hour in all, about a quarter of the lane's starts, so current
# work keeps the rest (sidecar-e7: a global cap, never one per source, or 15 starved sources would lift ~450 an hour).
AGED_LIFT_SECONDS = 6 * 3600
_aged_lifts = {}


def lift_aged(db, now=None):
    """Lift the next aged idle-tier workflow (see AGED_LIFT_SECONDS), audited; the lift's record, or None. Within the one
    fairness budget the scheduler's floors share (fairness_budget): at most a quarter of the last hour's provider calls."""
    from .db import audit
    import time
    from . import fairness_budget, root_value
    if fairness_budget.room(db, root_value.durations(db)) <= 0:
        return None
    rows = db.execute('''SELECT w.workflow_uuid,w.priority,u.kind,v.source_id::text source,
            extract(epoch FROM coalesce(%s,clock_timestamp()))-w.created_at/1000.0 AS waited
        FROM dbos.workflow_status w JOIN units u ON u.workflow_id=w.workflow_uuid JOIN versions v ON v.id=u.version_id
        WHERE w.queue_name='inference' AND w.status='ENQUEUED' AND w.priority>%s AND u.receipt IS NULL
        AND w.created_at<(extract(epoch FROM coalesce(%s,clock_timestamp()))*1000)::bigint-%s::bigint*1000
        ORDER BY w.created_at LIMIT 500''', (now, LAST_WAKING_TIER, now, AGED_LIFT_SECONDS)).fetchall()
    if not rows:
        return None
    oldest = {}
    for row in rows:
        oldest.setdefault(row['source'], row)  # ordered by age: the first is the source's oldest
    pick = min(oldest.values(), key=lambda r: (_aged_lifts.get(r['source'], float('-inf')), -float(r['waited'])))
    db.execute("UPDATE dbos.workflow_status SET priority=%s WHERE workflow_uuid=%s AND status='ENQUEUED'",
               (WAKING_PRIORITY, pick['workflow_uuid']))
    _aged_lifts[pick['source']] = time.monotonic()
    if len(_aged_lifts) > 1000:
        _aged_lifts.clear()
    lifted = {'workflowId': pick['workflow_uuid'], 'kind': pick['kind'], 'from': pick['priority'], 'to': WAKING_PRIORITY,
              'waitedSeconds': int(pick['waited']), 'aged': True}
    audit(db, None, 'rocksuite.inference_aged_lift', None, {**lifted, 'sourceId': pick['source'], 'waitingAged': len(rows),
          'sourcesWaiting': len(oldest), 'acceptedCoverage': False})
    fairness_budget.spend_one(pick['kind'])
    return lifted


# The climb lanes' floor (19k, 2026-11-22): interpretation holds one slot by design and leaves the other to direct work,
# where strict priority gave it to aged-lifted map calibrations (WAKING_PRIORITY, ~196 s each on Grok): from 14:54 climb
# questions (p9) and photo checks (p6/p8) had no start for over 30 min while 64 and 15 waited and climb completions fell
# by a third (sidecar-e7). When a climb tier has had no start AT that tier for CLIMB_FLOOR_SECONDS (each tier on its own),
# the oldest queued workflow among the starved tiers is lifted to CLIMB_FLOOR_PRIORITY: below DIRECT_FLOOR, so occupancy() and queued_ahead() count it as holding the next
# freed slot and interpretation leaves that slot to it; ahead of the aged lifts (WAKING_PRIORITY); behind anything
# already queued at DBOS's default priority (parser and interpretation work queued for a slot). One at a time, at most
# one per CLIMB_FLOOR_SECONDS, inside the fairness budget (its picks are charged there) or its own CLIMB_PER_HOUR reserve.
# 300, not 900 (sidecar-e7, 2026-11-22 16:5x): once the re-deliveries and 19j's Peninha burst were sent, every completion
# ended blocked on climb questions queued at p8 / p9 (pending_work:line / location / photograph), and one lift per 15 min
# left new deliveries at a trickle. At most 12 climb-tier lifts an hour, ~720 of the hour's 7,200 slot-seconds.
CLIMB_FLOOR_SECONDS = 300
CLIMB_FLOOR_TIERS = (WAKING_PRIORITY + 1, LAST_WAKING_TIER)
CLIMB_FLOOR_PRIORITY = DIRECT_FLOOR - 1
CLIMB_FLOOR = 'climb_lane_floor'


def _climb_floor_queued(db):
    """Whether a floor-lifted workflow still waits (the floor lifts one at a time)."""
    return bool(db.execute("""SELECT 1 FROM dbos.workflow_status WHERE queue_name='inference' AND status='ENQUEUED'
        AND priority=%s LIMIT 1""", (CLIMB_FLOOR_PRIORITY,)).fetchone())


def _climb_floor_lifted(db, now):
    """Whether the floor lifted one within CLIMB_FLOOR_SECONDS (the floor-pick audit's resource + action + created_at)."""
    from . import fairness_budget
    # now(), a stable bound: a volatile clock keeps created_at out of the index condition (EXPLAIN on live, 16:2x).
    return bool(db.execute("""SELECT 1 FROM audit WHERE resource_id=%s AND action=%s
        AND created_at > coalesce(%s,now())-make_interval(secs=>%s) AND details->>'floor'=%s LIMIT 1""",
        (fairness_budget.RESOURCE, fairness_budget.PICK, now, CLIMB_FLOOR_SECONDS, CLIMB_FLOOR)).fetchone())


def _climb_tiers_starved(db, now):
    """The climb tiers that are starved, each on its own: open work queued AT the tier and no start AT the tier within
    CLIMB_FLOOR_SECONDS (sidecar-e7's review: p6 starting every few minutes left p8 148 min and p9 60 min without a start,
    2026-11-22 15:44, so another tier's starts never reset a tier's clock). Queued through the in-flight index, starts
    through started_at_epoch_ms. Both read workflow_status alone (EXPLAIN on live, 2026-11-22 16:2x: with a volatile clock
    the starts were a sequential scan of 920 k rows, and the units join cost ~0.8 s a pass). A tier whose only queued tickets
    hold finished units may look starved; _climb_tiers_oldest still takes only an open unit, or none."""
    rows = db.execute("""WITH queued AS (SELECT DISTINCT priority FROM dbos.workflow_status
            WHERE queue_name='inference' AND status='ENQUEUED' AND priority BETWEEN %s AND %s),
        started AS (SELECT DISTINCT priority FROM dbos.workflow_status WHERE queue_name='inference'
            AND started_at_epoch_ms > (extract(epoch FROM coalesce(%s,now()))*1000)::bigint-%s::bigint*1000
            AND priority BETWEEN %s AND %s)
        SELECT q.priority FROM queued q WHERE q.priority NOT IN (SELECT priority FROM started) ORDER BY 1""",
        (*CLIMB_FLOOR_TIERS, now, CLIMB_FLOOR_SECONDS, *CLIMB_FLOOR_TIERS)).fetchall()
    return [int(r['priority']) for r in rows]


def _climb_tiers_oldest(db, tiers):
    """The oldest queued open workflow among the starved ``tiers``, locked for the lift."""
    return db.execute("""SELECT w.workflow_uuid,w.priority,w.created_at,u.id,u.kind,u.version_id
        FROM dbos.workflow_status w JOIN units u ON u.workflow_id=w.workflow_uuid
        WHERE w.queue_name='inference' AND w.status='ENQUEUED' AND w.priority=ANY(%s) AND u.receipt IS NULL
        ORDER BY w.created_at LIMIT 1 FOR UPDATE OF w SKIP LOCKED""", (list(tiers),)).fetchone()


CLIMB_FLOOR_FAILED = 'rocksuite.climb_floor_failed'
CLIMB_FLOOR_FAILED_AUDIT_SECONDS = 3600
_climb_floor_failed_at = [float('-inf')]


def _climb_floor_guarded(db, now):
    """lift_climb_floor in its own savepoint. A failure rolls back only the floor's own writes, is logged
    (climb_floor_failed) and audited at most once per CLIMB_FLOOR_FAILED_AUDIT_SECONDS; the retier pass goes on."""
    import logging
    import time
    try:
        with db.transaction():
            return lift_climb_floor(db, now)
    except Exception as error:
        logging.getLogger(__name__).exception('climb_floor_failed')
        clock = time.monotonic()
        if clock - _climb_floor_failed_at[0] >= CLIMB_FLOOR_FAILED_AUDIT_SECONDS:
            _climb_floor_failed_at[0] = clock
            try:
                from .db import audit
                with db.transaction():
                    audit(db, None, CLIMB_FLOOR_FAILED, None, {'error': str(error)[:500], 'type': type(error).__name__,
                                                               'policy': 'climb-lane-floor-v2'})
            except Exception:
                logging.getLogger(__name__).exception('climb_floor_failed audit')
        return None


def lift_climb_floor(db, now=None):
    """Lift the oldest queued workflow of the starved climb tiers to CLIMB_FLOOR_PRIORITY; the lift's record, or None."""
    from . import fairness_budget, root_value
    if _climb_floor_queued(db) or _climb_floor_lifted(db, now):
        return None
    starved = _climb_tiers_starved(db, now)
    if not starved:
        return None
    if fairness_budget.room(db, root_value.durations(db)) <= 0 and fairness_budget.climb_room(db) <= 0:
        return None
    pick = _climb_tiers_oldest(db, starved)
    if not pick:
        return None
    db.execute("UPDATE dbos.workflow_status SET priority=%s WHERE workflow_uuid=%s AND status='ENQUEUED'",
               (CLIMB_FLOOR_PRIORITY, pick['workflow_uuid']))
    lifted = {'workflowId': pick['workflow_uuid'], 'kind': pick['kind'], 'from': pick['priority'], 'to': CLIMB_FLOOR_PRIORITY,
              'floor': CLIMB_FLOOR, 'starvedTiers': starved}
    fairness_budget.record(db, CLIMB_FLOOR, pick, {'workflowId': pick['workflow_uuid'], 'from': pick['priority'],
                                                   'to': CLIMB_FLOOR_PRIORITY, 'starvedTiers': starved,
                                                   'policy': 'climb-lane-floor-v2'})
    return lifted


def occupancy(db):
    """Parser and other units holding an inference slot: running, or queued ahead of direct work."""
    rows = db.execute('''SELECT u.kind FROM units u
        JOIN dbos.workflow_status w ON w.workflow_uuid=u.workflow_id
        WHERE u.receipt IS NULL AND w.queue_name='inference'
        AND w.status IN ('ENQUEUED','PENDING') AND ''' + _HELD).fetchall()
    parser = sum(r['kind'] in PARSER_KINDS for r in rows)
    return parser, len(rows) - parser


def queued_ahead(db):
    """Whether any unit waits on the inference queue below the direct priorities (it takes the next freed slot)."""
    return bool(db.execute("""SELECT 1 FROM units u JOIN dbos.workflow_status w ON w.workflow_uuid=u.workflow_id
        WHERE u.receipt IS NULL AND w.queue_name='inference' AND w.status='ENQUEUED'
        AND coalesce(w.priority,0)<%s LIMIT 1""", (DIRECT_FLOOR,)).fetchone())


def direct_waiting(db, holding=False):
    """Whether direct work waits on the inference queue while none of it holds a slot. With ``holding``, only direct work
    that releases held climbs (a waking tier; aged idle work at AGED_FLOOR is not one) counts."""
    from .interpretation import KINDS
    tier = (' AND coalesce(w.priority,0)<=%d' % WAKING_TIERS[-1][1]) if holding else ''
    return db.execute('''SELECT count(*) FILTER (WHERE NOT ''' + _HELD + tier + ''')>0
            AND count(*) FILTER (WHERE ''' + _HELD + ''')=0 AS waiting
        FROM units u JOIN dbos.workflow_status w ON w.workflow_uuid=u.workflow_id
        WHERE u.receipt IS NULL AND w.queue_name='inference' AND w.status IN ('ENQUEUED','PENDING')
        AND NOT (u.kind=ANY(%s))''', (list(KINDS) + list(PARSER_KINDS),)).fetchone()['waiting']


def interpretation_waiting(db):
    # Mirrors the scheduler's candidate filter closely enough to know whether
    # a free slot would be used. A root with a unit in flight cannot start.
    from .interpretation import KINDS
    return db.execute('''SELECT EXISTS(SELECT 1 FROM units u JOIN versions v ON v.id=u.version_id
        JOIN sources s ON s.id=v.source_id WHERE v.current AND s.retired_at IS NULL
        AND u.kind=ANY(%s) AND u.receipt IS NULL AND u.workflow_id IS NULL
        AND (u.retry_at IS NULL OR u.retry_at<=now())
        AND NOT EXISTS(SELECT 1 FROM units r JOIN dbos.workflow_status w ON w.workflow_uuid=r.workflow_id
            WHERE r.receipt IS NULL AND w.status IN ('ENQUEUED','PENDING')
            AND r.input->>'rootId'=u.input->>'rootId')) AS waiting''', (list(KINDS),)).fetchone()['waiting']


def parser_due(db):
    """Whether either learning lane would enqueue now (see their maintain())."""
    from .parser_repair import MAX_ATTEMPTS
    return db.execute('''SELECT NOT s.paused AND s.parser_improvement_enabled AND (
        EXISTS(SELECT 1 FROM parser_improvement_jobs j JOIN units u ON u.id=j.work_id
            WHERE j.state='repairing' AND u.receipt IS NULL AND u.workflow_id IS NULL AND u.retry_at IS NULL)
        OR (NOT EXISTS(SELECT 1 FROM parser_improvement_jobs WHERE state='repairing')
            AND EXISTS(SELECT 1 FROM parser_improvement_jobs WHERE state='ready_for_repair'
                AND (retry_at IS NULL OR retry_at<=now()) AND attempts<%s))
        OR (s.parser_visual_enabled AND (
            EXISTS(SELECT 1 FROM parser_component_observations o JOIN units u ON u.id=o.work_id
                WHERE o.state IN ('observing','reviewing') AND u.receipt IS NULL
                AND u.workflow_id IS NULL AND u.retry_at IS NULL)
            OR (NOT EXISTS(SELECT 1 FROM parser_component_observations WHERE state IN ('observing','reviewing'))
                AND EXISTS(SELECT 1 FROM parser_component_observations WHERE state='pending'
                    AND attempts < CASE WHEN observation_contract_recovered THEN 6 ELSE 3 END))))) AS due
        FROM settings s WHERE s.id=1''', (MAX_ATTEMPTS,)).fetchone()['due']


def parser_may_start(db):
    """A learning lane may take a free slot, but only its second one when idle."""
    parser, other = occupancy(db)
    if parser + other >= CAPACITY:
        return False
    return parser == 0 or not interpretation_waiting(db)


# A Grok sign-in serializes near its renewal (agent_runtime.parallel_subscription: within XAI_RENEWAL_MARGIN of expiry its
# running admission carries an exclusive_key). Interpretation counted every slot regardless and dispatched into the held
# seat: each unit waited 5 s, went back, and the next was dispatched (2026-11-21 14:33-15:18: 85 waits, 2 calls in 30 min).
SEAT_SQL = """SELECT count(*) FILTER (WHERE r.exclusive_key IS NOT NULL) AS exclusive,
    (SELECT count(DISTINCT a.connection_id) FROM agent_attempts a WHERE a.created_at>now()-interval '30 minutes'
        AND a.connection_id IS NOT NULL AND a.connection_id NOT IN (SELECT h.connection_id FROM provider_admissions h
            WHERE h.state='running' AND h.exclusive_key IS NOT NULL AND h.connection_id IS NOT NULL)) AS other_accounts
    FROM provider_admissions r WHERE r.state='running'"""


def seat_capacity(db, capacity=CAPACITY):
    """(slots, held): one slot per sign-in an exclusive call holds plus one per other account that ran a call in the last
    30 minutes, at most `capacity`; `held` when that is fewer than `capacity`. Every slot when nothing is exclusive, or
    when the read fails (the provider still refuses what it cannot take)."""
    try:
        with db.transaction():
            row = db.execute(SEAT_SQL).fetchone()
    except Exception:
        logging.getLogger(__name__).exception('seat capacity unavailable; counting every slot')
        return capacity, False
    if not row or not row['exclusive']:
        return capacity, False
    seats = min(capacity, int(row['exclusive']) + int(row['other_accounts'] or 0))
    return seats, seats < capacity


def interpretation_slots(db, running, capacity=CAPACITY, handover=False, held=False):
    """Free slots for source interpretation, keeping one for waiting parser work.

    ``handover``: asked by an interpretation unit as it finishes, about the slot it is about to free. That slot goes to
    waiting direct work only when that work releases held climbs; direct work that holds none waits for the next one
    (2026-11-20: 128 of 150 queued direct units held no climb, while every handover gave them interpretation's slot
    and the next reading waited a median 148 s, with 165 Cabo climbs on its linked documents)."""
    parser, other = occupancy(db)
    # Map and climb-preparation work has no interpretation root, but still
    # occupies the same queue. Include it without double-counting native roots.
    free = capacity - max(running,parser+other)
    if free <= 0:
        # Interpretation holds nothing, running or queued, while running work fills every slot: queue one of its units
        # now. At DBOS's default priority it takes the next freed slot. Enqueued only into a free slot, it lost each one
        # to direct work already queued below it, in the same instant (2026-11-20 08:30: 2 interpretation starts in
        # 40 min, both slots on tiered outline rounds). Not while anything is already queued ahead of direct work, and
        # not into a seat an exclusive call holds (`held`): the idle worker takes the unit at once and only waits.
        if held:
            return 0
        return 1 if running == 0 and not queued_ahead(db) else 0
    if parser == 0 and parser_due(db):
        free -= 1
    # Direct work waits behind interpretation; while it holds no slot, it gets the next one.
    return free - 1 if free > 0 and direct_waiting(db, holding=handover) else free
