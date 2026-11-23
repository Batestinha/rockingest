"""Climb completion must not wait for source-wide catalogue maintenance."""
import logging
import time

from dbos import DBOS
from .db import connect,enqueue,stable_id,audit,live_workflow

QUEUE='climbs'
CONTROL='climb-control'
MEDIA='climb-media'
# A sealed climb's delivery is one short owner request: it must not wait behind
# dozens of completions in the climb queue (Cabo, 2026-11-15: behind 66).
DELIVERY='climb-delivery'
# Approach routing asks the owner's approach-evidence route through RockDB; only
# the resident engine holds that origin and token. It has its own queue so it
# neither runs in the capture worker (KeyError on every launch, 2026-11-18) nor
# waits behind legacy whole-source assembly passes on the shared delivery queue.
ROUTING='climb-routing'
NAME='maintain_climbs'


def start(db):
    # Move only unclaimed deterministic climb workflows. DBOS claims rows under
    # the same row lock; a running invocation stays with its current executor.
    # Preserve its ID, inputs, delay, attempts and all step receipts.
    for queue,names,sources in [(DELIVERY,('deliver_climb',),('delivery',QUEUE)),
                                (QUEUE,('complete_climb','reconcile_climb_inventory'),('delivery',))]:
        moved=db.execute('''UPDATE dbos.workflow_status SET queue_name=%s
            WHERE queue_name=ANY(%s) AND status IN ('ENQUEUED','DELAYED') AND name=ANY(%s)
            RETURNING workflow_uuid''',(queue,list(sources),list(names))).fetchall()
        if moved:audit(db,None,'rocksuite.climb_queue_migrated',None,
            {'queue':queue,'workflowIds':[r['workflow_uuid'] for r in moved],'inputsChanged':False})
    migrate_routing(db)
    if not live_workflow(db,NAME):
        enqueue(db,NAME,NAME+':'+str(time.time_ns()),[],queue=CONTROL)


def migrate_routing(db, cancel=None):
    """Put approach routing that other queues still hold onto the routing queue.

    Unclaimed unit workflows move with their IDs, inputs and delays unchanged. A
    unit workflow a capture worker claimed can only fail there and, while it stays
    PENDING, holds that worker's queue (2026-11-18: `unit:2daf9b40…:5` from 17:57,
    15 captures behind it). It is cancelled; `recover_jobs` turns the cancelled
    workflow into the ordinary retry, which dispatches the unit here."""
    rows=db.execute('''SELECT w.workflow_uuid,w.status,w.queue_name,w.executor_id FROM dbos.workflow_status w
        JOIN units u ON u.workflow_id=w.workflow_uuid
        WHERE u.kind='climb_approach_route' AND u.receipt IS NULL AND w.name='unit'
        AND w.queue_name IN ('capture','delivery') AND w.status IN ('ENQUEUED','DELAYED','PENDING')''').fetchall()
    unclaimed=[r['workflow_uuid'] for r in rows if r['status'] in ('ENQUEUED','DELAYED')]
    if unclaimed:
        db.execute('''UPDATE dbos.workflow_status SET queue_name=%s WHERE workflow_uuid=ANY(%s)
            AND status IN ('ENQUEUED','DELAYED')''',(ROUTING,unclaimed))
    # Only the capture worker cannot route. A routing unit the resident engine
    # already claimed from the shared delivery queue finishes where it is.
    stranded=[r['workflow_uuid'] for r in rows if r['status']=='PENDING' and r['queue_name']=='capture']
    for workflow_id in stranded:(cancel or DBOS.cancel_workflow)(workflow_id)
    if unclaimed or stranded:
        audit(db,None,'rocksuite.climb_routing_migrated',None,
              {'queue':ROUTING,'moved':unclaimed,'cancelled':stranded,'inputsChanged':False})
    return unclaimed,stranded


# One ordinary fallback visit per minute can rotate outside the incumbent
# four. Release-tier selections keep their seats; paid work retains normal
# per-version lanes, source order, and the existing aged-call budget.
PREPARATION_VISIT = 'rocksuite.climb_preparation_visit'
PREPARATION_RESOURCE = stable_id(PREPARATION_VISIT)
PREPARATION_PAGE = 8
PREPARATION_INTERVAL = 60


def preparation_visit(db, incumbents):
    from .climb_aged import AGED_SECONDS, KINDS
    from .climb_requirements import current_generation_sql
    from .inference_admission import dispatch_paused

    if dispatch_paused():
        return None
    # Keep the cursor across engine restarts and share the one turn across
    # concurrent maintenance invocations. The existing audit index is keyed.
    if not db.execute("SELECT pg_try_advisory_xact_lock(hashtext(%s)) locked", (PREPARATION_VISIT,)).fetchone()['locked']:
        return None
    last = db.execute("""SELECT details,created_at>now()-make_interval(secs=>%s) recent FROM audit
        WHERE resource_id=%s AND action=%s ORDER BY created_at DESC LIMIT 1""",
        (PREPARATION_INTERVAL,PREPARATION_RESOURCE,PREPARATION_VISIT)).fetchone()
    previous = last['details'] if last else {}
    cursor = previous.get('cursor') or {}
    if previous.get('selected'):
        # Even if a slow pass took longer than the cooldown, the displaced
        # ordinary incumbent gets the next fallback visit before rotation.
        audit(db,None,PREPARATION_VISIT,PREPARATION_RESOURCE,{
            'cursor': cursor,'selected': None,'boundedVersions':0,'incumbentTurn':True})
        return None
    if last and last['recent']:
        return None
    rows = db.execute(f"""WITH page AS MATERIALIZED (
        SELECT v.id,s.created_at FROM versions v JOIN sources s ON s.id=v.source_id
        WHERE v.current AND s.retired_at IS NULL AND s.climb_workflow='requirements-v1'
        AND s.reading_policy IS NULL AND s.scope<>'attachment' AND NOT(v.id=ANY(%s::uuid[]))
        AND (%s::timestamptz IS NULL OR (s.created_at,v.id)>(%s::timestamptz,%s::uuid))
        AND NOT EXISTS(SELECT 1 FROM climb_source_rebuilds h WHERE h.source_id=s.id AND h.released_at IS NULL)
        ORDER BY s.created_at,v.id LIMIT %s
    )
    SELECT p.id,p.created_at,EXISTS(SELECT 1 FROM units u
        WHERE u.version_id=p.id AND u.kind=ANY(%s) AND u.receipt IS NULL AND u.workflow_id IS NULL
        AND (u.retry_at IS NULL OR u.retry_at<=now()) AND u.eligible_at<now()-make_interval(secs=>%s)
        AND coalesce(u.error_code,'') NOT LIKE 'operator_held%%'
        AND NOT EXISTS(SELECT 1 FROM provider_admissions pa WHERE pa.work_id=u.id AND
            (pa.state='running' OR (pa.state='waiting' AND pa.unit_attempt_at_request IS NOT DISTINCT FROM u.attempt)))
        AND NOT EXISTS(SELECT 1 FROM agent_attempts aa WHERE aa.unit_id=u.id AND aa.state='running')
        AND EXISTS(SELECT 1 FROM climb_requirements r JOIN climb_dependencies d ON d.requirement_id=r.id AND d.blocking
            JOIN climb_work cw ON cw.id=d.work_id AND cw.version_id=p.id AND d.generation={current_generation_sql('cw')}
            JOIN sources cs ON cs.id=cw.source_id
            WHERE r.work_ids @> ARRAY[u.id] AND cw.state NOT IN ('imported','withdrawn','superseded')
            AND (cs.climb_rollout_subjects IS NULL OR cw.subject_id=ANY(cs.climb_rollout_subjects))
            AND NOT (r.state IN ('verified','absent') AND r.receipt IS NOT NULL))) due
    FROM page p ORDER BY p.created_at,p.id""",
    (incumbents,cursor.get('created'),cursor.get('created'),cursor.get('id'),PREPARATION_PAGE,
     list(KINDS),AGED_SECONDS)).fetchall()
    selected = next((r for r in rows if r['due']), None)
    checkpoint = selected or (rows[-1] if len(rows)==PREPARATION_PAGE else None)
    audit(db,None,PREPARATION_VISIT,PREPARATION_RESOURCE,{
        'cursor': {'created':checkpoint['created_at'].isoformat(),'id':str(checkpoint['id'])} if checkpoint else None,
        'selected': str(selected['id']) if selected else None,'boundedVersions':len(rows)})
    return selected['id'] if selected else None


def preparation(db):
    """Admit prepared requirements without reinterpreting a whole source.

    Reuse the ordinary dispatcher, its source ordering and paid-call fences.
    Native interpretation admission has its own global slot arbitration.
    """
    from .db import dispatch_units
    # A source holding a unit whose answer releases a climb on its own comes before plain age (climb_release, train 18):
    # oldest-first alone kept Cabo (10-13, 4,062 climb units) ahead of every younger source's deliverable climbs.
    from .climb_release import units as releasing
    rows=db.execute('''SELECT v.id,EXISTS(SELECT 1 FROM units u WHERE u.version_id=v.id AND u.id=ANY(%s::uuid[])
        AND u.receipt IS NULL AND u.workflow_id IS NULL) AS release
        FROM versions v JOIN sources s ON s.id=v.source_id
        WHERE v.current AND s.retired_at IS NULL AND s.climb_workflow='requirements-v1'
        AND EXISTS(SELECT 1 FROM units u WHERE u.version_id=v.id AND u.receipt IS NULL
            AND u.workflow_id IS NULL AND u.kind LIKE 'climb_%%')
        ORDER BY release DESC,s.created_at,v.id LIMIT 4''',(list(releasing(db)),)).fetchall()
    versions=[row['id'] for row in rows]
    alternate=None
    if len(rows)==4 and not rows[-1]['release']:
        alternate=preparation_visit(db, versions)
        if alternate:
            versions[-1]=alternate
    for version_id in versions:
        if db.execute('SELECT id FROM versions WHERE id=%s AND current FOR NO KEY UPDATE SKIP LOCKED',(version_id,)).fetchone():
            if version_id!=alternate or db.execute('''SELECT 1 FROM versions v JOIN sources s ON s.id=v.source_id
                WHERE v.id=%s AND s.retired_at IS NULL AND s.climb_workflow='requirements-v1'
                AND NOT EXISTS(SELECT 1 FROM climb_source_rebuilds h WHERE h.source_id=s.id AND h.released_at IS NULL)''',
                (version_id,)).fetchone():
                dispatch_units(db,version_id,v2=True,ordering=False,climbs_only=True)
        db.commit()


def hand_off(version_id):
    """Start a source's next prepared climb call as soon as one has committed.

    A source's climb calls run one at a time, and the next one was admitted only
    by the next maintenance pass or source advance (Cabo da Roca, 2026-11-15:
    15-60 s between calls of 10-30 s, so the slot stood idle about half of the
    time). The ordinary dispatcher keeps its order and fences; a source locked
    elsewhere waits for the next pass as before."""
    from .db import dispatch_units
    try:
        with connect() as db:
            if db.execute('''SELECT v.id FROM versions v JOIN sources s ON s.id=v.source_id
                WHERE v.id=%s AND v.current AND s.retired_at IS NULL AND s.climb_workflow='requirements-v1'
                FOR NO KEY UPDATE OF v SKIP LOCKED''', (version_id,)).fetchone():
                dispatch_units(db, version_id, v2=True, ordering=False, climbs_only=True)
    except Exception as error:
        logging.getLogger(__name__).warning('climb hand-off for %s deferred: %s', version_id, type(error).__name__)


def stages():
    from .climb_assembly import maintain, resume_deliveries
    from .climb_release import dispatch_final_question
    from .interpretation_schedule import schedule
    from .topo_cleanup_recovery import sweep
    from .topo_pixel_cleanup import sweep as recover_pixels
    from .topo_mask_recovery import sweep as recover_masks
    from .topo_clean_reuse import sweep as reuse_clean_pixels
    from .climb_inventory_coverage import maintain as inventory_coverage
    from .inventory_recovery import maintain as recover_entries
    return [('completion',maintain),('inventory_coverage',inventory_coverage),('inventory_entries',recover_entries),
            ('final_question',dispatch_final_question),('preparation',preparation),('native_admission',schedule),('deliveries',resume_deliveries),
            ('topo_escalations',sweep),('topo_pixels',recover_pixels),('topo_masks',recover_masks),('topo_clean_reuse',reuse_clean_pixels)]


@DBOS.step(name='maintain_climbs_once',retries_allowed=True,interval_seconds=10,max_attempts=100000,backoff_rate=1)
def tick():
    # Both queues run in the engine process, including while work is paused.
    from .climb_assembly import expire_snapshot_cache
    expire_snapshot_cache()
    with connect() as db:
        paused=db.execute('SELECT paused FROM settings WHERE id=1').fetchone()['paused']
    if not paused:
        for name,stage in stages():
            try:
                with connect() as db:stage(db)
            except Exception as error:
                logging.getLogger(__name__).warning('climb %s deferred: %s',name,type(error).__name__)
        with connect() as db:
            if (db.execute("SELECT 1 FROM climb_media_assets WHERE receipt IS NULL AND (retry_at IS NULL OR retry_at<=now()) LIMIT 1").fetchone()
                and not live_workflow(db,'stage_climb_assets')):
                enqueue(db,'stage_climb_assets','stage-climb-assets:'+stable_id(DBOS.workflow_id),[],queue=MEDIA)
    with connect() as db:
        enqueue(db,NAME,NAME+':'+stable_id(DBOS.workflow_id),[],queue=CONTROL,delay=60 if paused else 15)


@DBOS.workflow(name=NAME,max_recovery_attempts=None)
def maintain_workflow():
    tick()


@DBOS.workflow(name='stage_climb_assets',max_recovery_attempts=None)
def stage_workflow():
    from .workflows import deliver_source_topos
    deliver_source_topos()
