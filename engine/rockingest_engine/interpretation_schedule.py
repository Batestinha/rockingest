"""Arbitrate DBOS admission by measured active work, with durable ownership."""
from .db import enqueue
from .interpretation import KINDS


def choose(candidates, costs):
    if not candidates: return None
    # Equal entitlement for new coverage and recovery; an empty lane lends its
    # allocation. Charge actual active seconds, not queue entries or descendants.
    lanes={c['input'].get('lane','recovery') for c in candidates}
    lane=min(lanes,key=lambda lane:(sum(v for (source,root,l),v in costs.items() if l==lane),lane!='advance'))
    eligible=[c for c in candidates if c['input'].get('lane','recovery')==lane]
    def score(candidate):
        source=str(candidate['version_id']);root=candidate['input']['rootId']
        source_time=sum(v for (s,r,l),v in costs.items() if s==source)
        root_time=sum(v for (s,r,l),v in costs.items() if s==source and r==root)
        # Finish the independent first review before more first-pass drafts.
        return source_time,root_time,candidate['kind']=='understand',candidate['ordinal']
    return min(eligible,key=score)


def schedule(db):
    if not db.execute("SELECT pg_try_advisory_xact_lock(hashtext('rockingest-understanding-admission')) AS acquired").fetchone()['acquired']: return
    if db.execute('SELECT paused FROM settings WHERE id=1').fetchone()['paused']: return
    # Let an existing queued/running inference finish before selecting its
    # successor. DBOS owns execution and its global concurrency limit.
    if db.execute('''SELECT 1 FROM units u JOIN dbos.workflow_status w ON w.workflow_uuid=u.workflow_id
        WHERE u.receipt IS NULL AND w.queue_name='extract' AND w.status IN ('ENQUEUED','PENDING') LIMIT 1''').fetchone(): return
    candidates=db.execute('''SELECT u.* FROM units u JOIN versions v ON v.id=u.version_id
        JOIN sources s ON s.id=v.source_id WHERE v.current AND s.retired_at IS NULL
        AND u.kind=ANY(%s) AND u.receipt IS NULL AND u.workflow_id IS NULL ORDER BY u.ordinal
        FOR UPDATE OF u SKIP LOCKED''',(list(KINDS),)).fetchall()
    costs={}
    for row in db.execute('''SELECT s.version_id,u.input->>'rootId' AS root,u.input->>'lane' AS lane,
        sum(greatest(0,extract(epoch FROM (coalesce(s.finished_at,
            CASE WHEN s.heartbeat_at>now()-interval '15 seconds' THEN now() ELSE s.heartbeat_at END)-s.started_at)))) AS seconds
        FROM execution_spans s JOIN units u ON u.id=s.unit_id WHERE u.kind=ANY(%s)
        GROUP BY s.version_id,u.input->>'rootId',u.input->>'lane' ''',(list(KINDS),)).fetchall():
        costs[(str(row['version_id']),row['root'],row['lane'] or 'recovery')]=float(row['seconds'])
    selected=choose(candidates,costs)
    if selected:
        key=f"unit:{selected['id']}:{selected['attempt']}"
        db.execute('UPDATE units SET workflow_id=%s WHERE id=%s',(key,selected['id']))
        enqueue(db,'unit',key,[str(selected['id']),selected['attempt']],queue='extract')
