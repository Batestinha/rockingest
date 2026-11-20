"""Durable page transitions and measured inference activity; no synthetic rates."""
import os
from psycopg.types.json import Jsonb
from . import inference_admission

def record_pages(db,version_id,page_ids=None):
    from .interpretation_views import page_status
    rows=page_status(db,version_id,page_ids) or []
    if not rows:return
    previous={str(row['page_id']):row for row in db.execute('''SELECT * FROM review_page_progress
        WHERE page_id=ANY(%s::uuid[]) ORDER BY page_id FOR UPDATE''',([str(row['id']) for row in rows],)).fetchall()}
    changes=[];events=[]
    for row in rows:
        old=previous.get(str(row['id']))
        current={'extracted':bool(row['extracted']),'verified':bool(row['checked'])}
        if old is not None and all(bool(old[key])==value for key,value in current.items()):continue
        changes.append({'page_id':str(row['id']),'version_id':str(version_id),**current})
        for stage,key in (('extraction','extracted'),('verification','verified')):
            if old is None or bool(old[key])!=current[key]:
                events.append({'page_id':str(row['id']),'version_id':str(version_id),'stage':stage,
                               'complete':current[key],'baseline':old is None})
    if not changes:return
    db.execute('''INSERT INTO review_page_progress(page_id,version_id,extracted,verified)
        SELECT page_id,version_id,extracted,verified FROM jsonb_to_recordset(%s)
        AS change(page_id uuid,version_id uuid,extracted boolean,verified boolean)
        ON CONFLICT(page_id) DO UPDATE SET extracted=excluded.extracted,
        verified=excluded.verified,updated_at=clock_timestamp()''',(Jsonb(changes),))
    db.execute('''INSERT INTO review_page_events(page_id,version_id,stage,complete,baseline)
        SELECT page_id,version_id,stage,complete,baseline FROM jsonb_to_recordset(%s)
        AS event(page_id uuid,version_id uuid,stage text,complete boolean,baseline boolean)''',(Jsonb(events),))

def metrics(db,version_id):
    events=db.execute('''SELECT stage,
        count(*) FILTER(WHERE complete AND recorded_at>now()-interval '15 minutes') AS done15,
        count(*) FILTER(WHERE NOT complete AND recorded_at>now()-interval '15 minutes') AS reopened15,
        count(*) FILTER(WHERE complete) AS done60,count(*) FILTER(WHERE NOT complete) AS reopened60
        FROM review_page_events WHERE version_id=%s AND NOT baseline AND recorded_at>now()-interval '60 minutes'
        GROUP BY stage''',(version_id,)).fetchall()
    counts={row['stage']:row for row in events};windows=[]
    for minutes in (15,60):
        stages={}
        for stage in ('extraction','verification'):
            row=counts.get(stage,{});done=int(row.get('done'+str(minutes),0));reopened=int(row.get('reopened'+str(minutes),0))
            stages[stage]={'completed':done,'reopened':reopened,'net':done-reopened,'pagesPerHour':round((done-reopened)*60/minutes,2)}
        windows.append({'minutes':minutes,**stages})
    active=db.execute('''SELECT s.stage,coalesce(sum(greatest(0,extract(epoch FROM
        (coalesce(s.finished_at,least(now(),s.heartbeat_at+interval '15 seconds'))-greatest(s.started_at,now()-interval '60 minutes'))))),0) AS seconds
        FROM execution_spans s WHERE s.version_id=%s AND (s.finished_at>now()-interval '60 minutes' OR s.finished_at IS NULL)
        GROUP BY s.stage''',(version_id,)).fetchall()
    pending=db.execute('''SELECT count(*) n,min(u.eligible_at) AS oldest,
        coalesce(max(extract(epoch FROM(now()-u.eligible_at))),0) AS oldest_seconds
        FROM units u WHERE u.version_id=%s AND u.kind IN ('understand','review_interpretation','repair_interpretation','diagnose_interpretation','format_interpretation')
        AND u.receipt IS NULL AND (u.retry_at IS NULL OR u.retry_at<=now())
        AND NOT EXISTS(SELECT 1 FROM execution_spans s WHERE s.unit_id=u.id AND s.finished_at IS NULL AND s.heartbeat_at>now()-interval '15 seconds')''',(version_id,)).fetchone()
    workers=db.execute("SELECT count(*) n FROM inference_workers WHERE heartbeat_at>now()-interval '15 seconds'").fetchone()['n']
    waiting=current_wait(db)
    queue_times=db.execute('''SELECT coalesce(avg(greatest(0,extract(epoch FROM(s.started_at-u.eligible_at)))),0) AS mean,
        coalesce(max(greatest(0,extract(epoch FROM(s.started_at-u.eligible_at)))),0) AS maximum
        FROM execution_spans s JOIN units u ON u.id=s.unit_id WHERE s.version_id=%s
        AND s.started_at>now()-interval '60 minutes'
        AND u.kind IN ('understand','review_interpretation','repair_interpretation','diagnose_interpretation','format_interpretation')''',(version_id,)).fetchone()
    return {'windows':windows,'activeSeconds60':{row['stage']:max(0,int(row['seconds'])) for row in active},
        'queuedUnits':pending['n'],'oldestQueuedSeconds':max(0,int(pending['oldest_seconds'])),
        'waitReason':waiting if pending['n'] else None,'workersAvailable':workers,
        'meanQueueSeconds60':max(0,round(float(queue_times['mean']),2)),
        'maximumQueueSeconds60':max(0,round(float(queue_times['maximum']),2))}

def current_wait(db):
    """Why queued work is not running at this moment, for every source alike."""
    workers=db.execute("SELECT count(*) n FROM inference_workers WHERE heartbeat_at>now()-interval '15 seconds'").fetchone()['n']
    paused=(db.execute('SELECT paused FROM settings WHERE id=1').fetchone() or {}).get('paused',False)
    return 'administrative_pause' if paused else inference_admission.reason() or ('inference_workers_unavailable' if not workers else 'inference_capacity')


def heartbeat(stop):
    from .db import connect
    name=os.environ.get('ENGINE_EXECUTOR_ID','inference-worker');revision=os.environ.get('ROCKINGEST_ENGINE_REVISION','development')
    while not stop.is_set():
        try:
            with connect() as db:
                db.execute('''INSERT INTO inference_workers(executor_id,revision) VALUES(%s,%s)
                    ON CONFLICT(executor_id) DO UPDATE SET revision=excluded.revision,heartbeat_at=clock_timestamp()''',(name,revision))
        except Exception:
            import logging
            logging.getLogger(__name__).warning('Inference worker heartbeat unavailable')
        stop.wait(5)
