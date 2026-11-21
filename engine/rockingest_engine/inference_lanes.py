"""Share the two native inference slots between source and parser work.

Parser repair and component observation each run one unit at a time, but they
enqueue directly. Two learning lanes could hold both slots, and a third unit
already ENQUEUED took every freed slot before source interpretation was
arbitrated. While both kinds wait, each keeps one slot; an idle kind lends its
slot to the other. Nothing here spends, refunds or reorders semantic work.
"""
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
    whose source has live climbs behind its lane takes at least the last waking tier (lane_serves_climbs)."""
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
    (sector_access.reading_holds), other map work by its input's blockedClimbs."""
    if ((unit.get('input') or {}).get('stage')) in SECTOR_READING_STAGES:
        from .sector_access import reading_holds
        return waking_priority(max(int((unit.get('input') or {}).get('blockedClimbs') or 0), reading_holds(db, unit)))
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
    live = f"""JOIN climb_dependencies d ON d.requirement_id=r.id JOIN climb_work cw ON cw.id=d.work_id
        WHERE d.blocking AND d.generation={current_generation_sql('cw')}
        AND cw.state NOT IN ('imported','withdrawn','superseded')
        AND NOT (r.state IN ('verified','absent') AND r.receipt IS NOT NULL)"""
    return int(db.execute(f"""SELECT count(*) AS held FROM (
        SELECT cw.id FROM climb_requirements r {live} AND r.work_ids @> ARRAY[%s::uuid]
        UNION
        SELECT cw.id FROM climb_requirements r {live} AND r.version_id=%s AND r.kind='photo-preparation'
            AND r.input->>'assetId'=%s) released""",
        (str(row['id']), str(unit['version_id']), asset)).fetchone()['held'])


def media_priority(db, row):
    """DBOS priority of a photo check or topo verification: the tier of the climbs it releases, else tier-free."""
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
    """Lift queued direct and extract units to their live tier, aged. Promotion only; bounded; audited per pass."""
    import time
    from .db import audit
    clock = time.monotonic()
    if clock - _retiered_at[0] < RETIER_EVERY_SECONDS:
        return []
    _retiered_at[0] = clock
    rows = db.execute('''SELECT u.id,u.kind,u.version_id,u.input,w.workflow_uuid,w.priority,
            extract(epoch FROM coalesce(%s,clock_timestamp()))-w.created_at/1000.0 AS waited
        FROM dbos.workflow_status w JOIN units u ON u.workflow_id=w.workflow_uuid
        WHERE w.queue_name='inference' AND w.status='ENQUEUED' AND w.priority>=%s AND u.receipt IS NULL
        ORDER BY w.created_at LIMIT %s FOR UPDATE OF w SKIP LOCKED''', (now, DIRECT_FLOOR, RETIER_BATCH)).fetchall()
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
    return changed


# A climb's subject questions (climb_assess, climb_verify_absence: what the source says, or that it is silent, about each
# element) clear unfinished_subject, the commonest hold. They queue among the direct tiers and, behind interpretation and
# every tier ahead of them, got 2 of the last ~70 inference calls while 182 waited outside held sources (2026-11-21 02:30).
# One turn in SUBJECT_TURN_EVERY goes to the oldest queued one: when none of the last SUBJECT_TURN_EVERY-1 calls was one,
# or it has waited SUBJECT_AGED_SECONDS, it is lifted to SUBJECT_PRIORITY, ahead of every direct tier, behind interpretation
# and parser work (0), and below DIRECT_FLOOR, so it holds the turn (interpretation_slots leaves it one). One at a time.
SUBJECT_KINDS = ('climb_assess', 'climb_verify_absence')
SUBJECT_TURN_EVERY = 4
SUBJECT_PRIORITY = DIRECT_FLOOR - 1
SUBJECT_AGED_SECONDS = 1800
SUBJECT_EVERY_SECONDS = 60
_subject_at = [0.0]


def subject_in_flight(db):
    """A subject question running, or already lifted to its turn."""
    return bool(db.execute('''SELECT 1 FROM units u JOIN dbos.workflow_status w ON w.workflow_uuid=u.workflow_id
        WHERE u.kind=ANY(%s) AND u.receipt IS NULL AND w.queue_name='inference'
        AND (w.status='PENDING' OR (w.status='ENQUEUED' AND w.priority<=%s)) LIMIT 1''',
        (list(SUBJECT_KINDS), SUBJECT_PRIORITY)).fetchone())


def recent_call_kinds(db, n):
    """The unit kinds of the last n inference calls started."""
    return [r['kind'] for r in db.execute('''SELECT u.kind FROM agent_attempts a JOIN units u ON u.id=a.unit_id
        ORDER BY a.created_at DESC LIMIT %s''', (n,)).fetchall()]


def oldest_subject(db):
    """The longest-waiting queued subject question at a direct tier, locked."""
    return db.execute('''SELECT w.workflow_uuid,w.priority,u.kind,
            extract(epoch FROM clock_timestamp())-w.created_at/1000.0 AS waited
        FROM units u JOIN dbos.workflow_status w ON w.workflow_uuid=u.workflow_id
        WHERE u.kind=ANY(%s) AND u.receipt IS NULL AND w.queue_name='inference' AND w.status='ENQUEUED' AND w.priority>=%s
        ORDER BY w.created_at LIMIT 1 FOR UPDATE OF w SKIP LOCKED''', (list(SUBJECT_KINDS), DIRECT_FLOOR)).fetchone()


def share_subject_turn(db, now=None):
    """From climb_work.maintain: give a queued subject question its turn (see SUBJECT_TURN_EVERY). Paced; audited; returns
    the lifted workflow id, or None."""
    import time
    from .db import audit
    clock = time.monotonic() if now is None else now
    if clock - _subject_at[0] < SUBJECT_EVERY_SECONDS:
        return None
    _subject_at[0] = clock
    if subject_in_flight(db):
        return None
    row = oldest_subject(db)
    if not row:
        return None
    starved = not any(kind in SUBJECT_KINDS for kind in recent_call_kinds(db, SUBJECT_TURN_EVERY - 1))
    if not starved and float(row['waited']) < SUBJECT_AGED_SECONDS:
        return None
    db.execute("UPDATE dbos.workflow_status SET priority=%s WHERE workflow_uuid=%s AND status='ENQUEUED'",
               (SUBJECT_PRIORITY, row['workflow_uuid']))
    audit(db, None, 'rocksuite.inference_subject_turn', None, {'workflowId': row['workflow_uuid'], 'kind': row['kind'],
          'from': row['priority'], 'to': SUBJECT_PRIORITY, 'waitedSeconds': int(float(row['waited'])),
          'reason': 'starved' if starved else 'aged', 'acceptedCoverage': False})
    return row['workflow_uuid']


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


def interpretation_slots(db, running, capacity=CAPACITY, handover=False):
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
        # 40 min, both slots on tiered outline rounds). Not while anything is already queued ahead of direct work.
        return 1 if running == 0 and not queued_ahead(db) else 0
    if parser == 0 and parser_due(db):
        free -= 1
    # Direct work waits behind interpretation; while it holds no slot, it gets the next one.
    return free - 1 if free > 0 and direct_waiting(db, holding=handover) else free
