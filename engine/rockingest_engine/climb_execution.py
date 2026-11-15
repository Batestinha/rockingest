"""Climb completion must not wait for source-wide catalogue maintenance."""
import logging
import time

from dbos import DBOS
from .db import connect,enqueue,stable_id,audit

QUEUE='climbs'
CONTROL='climb-control'
MEDIA='climb-media'
NAME='maintain_climbs'


def start(db):
    # Move only unclaimed deterministic climb workflows. DBOS claims rows under
    # the same row lock; a running invocation stays with its current executor.
    # Preserve its ID, inputs, delay, attempts and all step receipts.
    moved=db.execute('''UPDATE dbos.workflow_status SET queue_name=%s
        WHERE queue_name='delivery' AND status IN ('ENQUEUED','DELAYED')
        AND name IN ('complete_climb','deliver_climb','reconcile_climb_inventory')
        RETURNING workflow_uuid''',(QUEUE,)).fetchall()
    if moved:audit(db,None,'rocksuite.climb_queue_migrated',None,
        {'queue':QUEUE,'workflowIds':[r['workflow_uuid'] for r in moved],'inputsChanged':False})
    if not db.execute('''SELECT 1 FROM dbos.workflow_status WHERE name=%s
        AND status IN ('ENQUEUED','PENDING','DELAYED') LIMIT 1''',(NAME,)).fetchone():
        enqueue(db,NAME,NAME+':'+str(time.time_ns()),[],queue=CONTROL)


def preparation(db):
    """Admit prepared requirements without reinterpreting a whole source.

    Reuse the ordinary dispatcher, its source ordering and paid-call fences.
    Native interpretation admission has its own global slot arbitration.
    """
    from .db import dispatch_units
    rows=db.execute('''SELECT v.id FROM versions v JOIN sources s ON s.id=v.source_id
        WHERE v.current AND s.retired_at IS NULL AND s.climb_workflow='requirements-v1'
        AND EXISTS(SELECT 1 FROM units u WHERE u.version_id=v.id AND u.receipt IS NULL
            AND u.workflow_id IS NULL AND u.kind LIKE 'climb_%%')
        ORDER BY s.created_at,v.id LIMIT 4''').fetchall()
    for row in rows:
        if db.execute('SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE SKIP LOCKED',(row['id'],)).fetchone():
            dispatch_units(db,row['id'],v2=True,ordering=False,climbs_only=True)
        db.commit()


def stages():
    from .climb_assembly import maintain
    from .interpretation_schedule import schedule
    return [('completion',maintain),('preparation',preparation),('native_admission',schedule)]


@DBOS.step(name='maintain_climbs_once',retries_allowed=True,interval_seconds=10,max_attempts=100000,backoff_rate=1)
def tick():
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
                and not db.execute("SELECT 1 FROM dbos.workflow_status WHERE name='stage_climb_assets' AND status IN ('ENQUEUED','PENDING','DELAYED') LIMIT 1").fetchone()):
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
