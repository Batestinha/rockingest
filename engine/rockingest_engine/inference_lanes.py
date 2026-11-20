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
DIRECT_PRIORITY = 10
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
    that releases held climbs (a waking tier, below DIRECT_PRIORITY) counts."""
    from .interpretation import KINDS
    tier = (' AND coalesce(w.priority,0)<%d' % DIRECT_PRIORITY) if holding else ''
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
