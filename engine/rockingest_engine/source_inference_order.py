"""Keep auxiliary source calls behind earlier eligible source work.

Interpretation already arbitrates oldest source families. Maps, photo checks
and climb preparation can also reach the inference queue through per-source
maintenance. Check them before admission and before any new paid call, including
work queued by an older release. Running calls and retained results are never
interrupted or discarded; ordinary durable retries return to arbitration.
"""
import time

from .inference_admission import AI_KINDS
from .inference_lanes import PARSER_KINDS


# Source order: migrated guides first, in the order they were migrated (Cabo da
# Roca 11-15, then each guide as it moves, smallest first per the user's 11-18
# decision), then legacy guides by age. A linked source takes its family's place.
RANK = """(coalesce({family}.climb_workflow,{source}.climb_workflow)='legacy',
    coalesce((SELECT min(a.created_at) FROM audit a WHERE a.resource_id=coalesce({family}.id,{source}.id)
        AND a.action='rocksuite.climb_workflow_changed'),coalesce({family}.created_at,{source}.created_at)),
    {source}.created_at,{version}.id)"""
# Auxiliary kinds whose results are live without a climb delivery. A gym source's facility reading and its
# check feed venue contributions directly (agreed with ingestion speed, 2026-11-19).
SHARED_KINDS = ('map_calibration', 'categorize_source', 'facility_read', 'facility_verify')


# A guide's outline reading opens the whole guide: until it is verified, none of the guide's climbs can
# even be planned. There is one per guide, so it is never held behind earlier guides' work (12 guides
# and 663 climbs waited behind Cabo's queue for hours, 2026-11-19).
OPENING_KINDS = ('climb_outline_read', 'climb_outline_verify')
# A sector's access readings wake the climbs held on sector_access_incomplete (sector_access.due reads only sectors
# whose climbs wait, a few per pass): never held behind earlier guides. Through the fair turn alone, each guide got
# one reading per FAIR_TURN_CALLS calls elsewhere, so 23 of 25 readings for ~180 held climbs were refused at
# execution (inference_source_order, 2026-11-20 06:58). They queue at or below the direct priorities, so they
# hold no slot from interpretation while they wait.
WAKING_STAGES = ('sector_access', 'sector_access_verify')


# A guide held behind earlier guides still gets a turn once this many AI calls have started anywhere
# since its own last call: every migrated guide with admissible work moves at least every
# FAIR_TURN_CALLS calls, instead of waiting hours to days behind Cabo (sidecar-e7, 2026-11-19).
# Total spend is unchanged; only the order is.
FAIR_TURN_CALLS = 10
# The earlier-guide count is several seconds. Share it across admission passes, not only
# inside one scheduling_scope. fair_turn is not cached, so a guide's turn still moves.
ORDER_BUSY_SECONDS = 5
_order_busy = {}


def earlier_busy(version_id, compute):
    """The earlier-guide count, reused for ORDER_BUSY_SECONDS, then computed again."""
    now = time.monotonic()
    cached = _order_busy.get(version_id)
    if cached is not None and now - cached[0] < ORDER_BUSY_SECONDS:
        return cached[1]
    value = compute()
    _order_busy[version_id] = (now, value)
    if len(_order_busy) > 128:
        oldest = min(_order_busy, key=lambda key: _order_busy[key][0])
        if oldest != version_id:
            _order_busy.pop(oldest, None)
    return value


def fair_turn(db, version_id):
    """Whether FAIR_TURN_CALLS AI calls have started since this version's own last call (or in a day)."""
    return db.execute('''WITH own AS (SELECT max(a.created_at) last FROM agent_attempts a
            WHERE a.created_at>now()-interval '1 day' AND a.reused_from_id IS NULL
            AND a.unit_id IN (SELECT id FROM units WHERE version_id=%s))
        SELECT count(*)>=%s turn FROM agent_attempts a, own WHERE a.reused_from_id IS NULL
            AND a.created_at>coalesce(own.last, now()-interval '1 day')''',
        (version_id, FAIR_TURN_CALLS)).fetchone()['turn']


def admitted_at_dispatch(db, unit):
    """Whether a queued unit already passed this gate at dispatch, so execution need not ask again.

    The dispatch paths that apply the gate (db._dispatch_units for extract work, place_positions.dispatch_calibration
    for map work) enqueue at a direct priority, at or above inference_lanes.DIRECT_FLOOR; work queued without the gate
    (an older release, a recovery) keeps DBOS's default 0 and is still checked. Asked again at the front of the queue,
    hours after its admission, a unit was refused because earlier guides' state had moved meanwhile, and went to the back
    again: an Altos Picos access reading at attempt 1,472 after 18 h (2026-11-20)."""
    from .inference_lanes import DIRECT_FLOOR
    row = db.execute('SELECT priority FROM dbos.workflow_status WHERE workflow_uuid=%s', (unit.get('workflow_id'),)).fetchone()
    priority = (row['priority'] or 0) if row else 0
    if priority >= DIRECT_FLOOR:
        return True
    if unit.get('kind') == 'climb_topo_verify':
        from .climb_release import ONE_ANSWER_PRIORITY, photo_admitted
        if priority == ONE_ANSWER_PRIORITY:
            return photo_admitted(db, unit)
    return False


def blocked(db, unit):
    from .facility_reading import KINDS as FACILITY_KINDS, another_in_flight
    if unit['kind'] in FACILITY_KINDS and another_in_flight(db, unit):
        return True  # One facility unit in flight at a time, globally (facility_reading.another_in_flight).
    if unit['kind'] in OPENING_KINDS:
        return False
    # A unit whose answer releases a climb on its own is never held behind earlier guides (sidecar-e7, 2026-11-21): the
    # one-guide-at-a-time order came from the finished migration, and behind Cabo's endless admissible work it kept every
    # other guide's deliverable climbs waiting (0 of 383 lifted units ran, 18:52-19:36). Like an opening read.
    from .climb_release import releases
    if unit.get('id') is not None and releases(db, unit['id']):
        return False
    if unit['kind'] == 'map_calibration' and (unit.get('input') or {}).get('stage') in WAKING_STAGES:
        return False
    from .interpretation import KINDS, enabled
    if unit['kind'] not in AI_KINDS or unit['kind'] in (*KINDS,*PARSER_KINDS) or not enabled(db):
        return False
    if db.execute("""SELECT 1 FROM agent_attempts WHERE unit_id=%s
        AND (state='running' OR state='succeeded' AND output_blob IS NOT NULL) LIMIT 1""",(unit['id'],)).fetchone():
        return False
    # An already running unit, a future retry or an obsolete source cannot hold
    # an idle slot. No row locks are acquired across sources, and no
    # interpretation inputs are rewritten. Three regimes (2026-11-19):
    # - A migrated guide's climb work runs while fewer than CAPACITY guides
    #   ranked before it have work the scheduler would admit or a call in
    #   flight: Cabo first, then one guide at a time, smallest first, instead
    #   of every guide sharing and none finishing. Only admissible work counts:
    #   Cabo da Roca always holds thousands of never-admissible units, and
    #   counting them froze every other guide from 11-17 to 11-19.
    # - Map placement and categorisation feed live pages: an earlier source
    #   that already has a call in flight lets them take the other slot.
    # - A legacy guide's climb work cannot deliver until the guide is migrated,
    #   so it keeps strict order behind every earlier source.
    from .climb_work import preparation_sql
    from .provider_admission import CAPACITY
    kinds=[k for k in AI_KINDS if k not in PARSER_KINDS]
    # A linked source (a topo PDF a guide's own site attaches) is in its family's scope and workflow.
    migrated=bool(db.execute("""SELECT 1 FROM versions v JOIN sources s ON s.id=v.source_id
        LEFT JOIN sources family ON family.id=s.parent_id
        WHERE v.id=%s AND coalesce(family.climb_workflow,s.climb_workflow)<>'legacy'""",(unit['version_id'],)).fetchone())
    earlier="""FROM versions v JOIN sources s ON s.id=v.source_id LEFT JOIN sources parent ON parent.id=s.parent_id
        JOIN versions own_version ON own_version.id=%s JOIN sources own ON own.id=own_version.source_id
        LEFT JOIN sources family ON family.id=own.parent_id
        WHERE v.current AND s.retired_at IS NULL AND v.id<>own_version.id
        AND """+RANK.format(source='s',family='parent',version='v')+"""
          < """+RANK.format(source='own',family='family',version='own_version')
    waiting="""SELECT 1 FROM units u LEFT JOIN dbos.workflow_status w ON w.workflow_uuid=u.workflow_id
        WHERE u.version_id=v.id AND u.receipt IS NULL
        AND u.kind=ANY(%s) AND (u.retry_at IS NULL OR u.retry_at<=now())
        AND (u.workflow_id IS NULL OR w.status='ENQUEUED')
        AND NOT EXISTS(SELECT 1 FROM agent_attempts a WHERE a.unit_id=u.id AND a.state='running')
        AND NOT EXISTS(SELECT 1 FROM units r JOIN dbos.workflow_status rw ON rw.workflow_uuid=r.workflow_id
            WHERE r.id<>u.id AND r.receipt IS NULL AND rw.status IN ('ENQUEUED','PENDING')
            AND r.input->>'rootId'=u.input->>'rootId')"""
    flight="""SELECT 1 FROM units f JOIN dbos.workflow_status fw ON fw.workflow_uuid=f.workflow_id
        WHERE f.version_id=v.id AND f.receipt IS NULL AND f.kind=ANY(%s) AND fw.status IN ('ENQUEUED','PENDING')"""
    if migrated and unit['kind'] not in SHARED_KINDS:
        # The answer depends on the version alone (earlier guides' admissible work and this guide's fair turn), and a
        # dispatch pass enqueues only this version's work. The extract lane and the media slot both ask it in one pass:
        # ~2-3 s each on the requirement boundary (2026-11-20), so a pass asks it once (climb_work.scheduling_scope).
        from .climb_work import _SCHEDULING_SCOPE
        memo=_SCHEDULING_SCOPE.get();key=('source-order-busy',str(unit['version_id']))
        if memo is not None and key in memo:
            busy=memo[key]
        else:
            # Only the capacity threshold is used. Stop after that many guides
            # instead of reevaluating every earlier guide's hot requirement graph.
            def compute():
                return db.execute("SELECT count(*) n FROM (SELECT 1 "+earlier+" AND (EXISTS("+waiting+" AND (u.kind NOT LIKE 'climb\\_%%' OR "
                    +preparation_sql('u')+")) OR EXISTS("+flight+")) LIMIT %s) earlier_ready",
                    (unit['version_id'],kinds,kinds,CAPACITY)).fetchone()['n']
            busy=earlier_busy(str(unit['version_id']), compute)
            if memo is not None:
                memo[key]=busy
        return busy>=CAPACITY and not fair_turn(db, unit['version_id'])
    held = db.execute("SELECT EXISTS(SELECT 1 "+earlier+" AND EXISTS("+waiting+")"
        +(" AND NOT EXISTS("+flight+")" if unit['kind'] in SHARED_KINDS else "")+") AS blocked",
        (unit['version_id'],kinds,*([kinds] if unit['kind'] in SHARED_KINDS else []))).fetchone()['blocked']
    # Map work of a migrated guide gets the same fair turn as its climb work: its sector-access readings never
    # ran while any earlier guide had waiting work and no call in flight, so ~180 climbs of six guides waited
    # on them with 0 read (2026-11-20). A legacy guide keeps strict order.
    return held and not (migrated and unit['kind'] in SHARED_KINDS and fair_turn(db, unit['version_id']))
