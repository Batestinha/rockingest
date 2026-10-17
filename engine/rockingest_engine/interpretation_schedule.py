"""Arbitrate DBOS admission by measured active work, with durable ownership."""
from .db import enqueue
from .interpretation import KINDS
from .inference_admission import reason as admission_reason,AI_KINDS

QUEUE='inference'
CAPACITY=2


def served_turns(db,candidates):
    """Queue order outlives the rolling window used to balance resource cost.

    Once a backlog takes more than fifteen minutes to rotate, forgetting a
    completed turn makes an old root jump ahead again at its activation time.
    Read retained execution history only for currently eligible roots. Input
    replacement and worker restarts cannot reset their actual queue position.
    """
    if not candidates:return {}
    versions=sorted({str(c['version_id']) for c in candidates})
    roots=sorted({c['input']['rootId'] for c in candidates})
    rows=db.execute('''SELECT s.version_id,u.input->>'rootId' AS root,
        max(extract(epoch FROM s.started_at)) AS last_started_seconds
        FROM execution_spans s JOIN units u ON u.id=s.unit_id
        WHERE u.kind=ANY(%s) AND s.version_id=ANY(%s::uuid[])
        AND u.input->>'rootId'=ANY(%s) GROUP BY s.version_id,u.input->>'rootId' ''',
        (list(KINDS),versions,roots)).fetchall()
    return {(str(r['version_id']),r['root']):float(r['last_started_seconds']) for r in rows}


def choose(candidates, costs, last_served=None):
    if not candidates: return None
    last_served=last_served or {}
    # Equal entitlement for new coverage and recovery; an empty lane lends its
    # allocation. Charge actual active seconds, not queue entries or descendants.
    lanes={c['input'].get('lane','recovery') for c in candidates}
    lane=min(lanes,key=lambda lane:(sum(v for (source,root,l),v in costs.items() if l==lane),lane!='advance'))
    eligible=[c for c in candidates if c['input'].get('lane','recovery')==lane]
    def score(candidate):
        source=str(candidate['version_id']);root=candidate['input']['rootId']
        # Charge a source inside the selected lane. Otherwise a source with
        # fresh work can permanently lose recovery priority to a source that
        # only has repairs, even while their total shares remain equal.
        source_time=sum(v for (s,r,l),v in costs.items() if s==source and l==lane)
        # Lifetime root cost is not queue priority: a stream of cheaper new
        # repairs would indefinitely postpone an older, expensive review.
        # Rotate roots by their last actual execution, retaining that position
        # when a queued input is replaced with fresher identity context.
        turn=last_served.get((source,root),float(candidate.get('root_activated_seconds') or 0))
        # Finish the independent first review before more first-pass drafts.
        return source_time,candidate['kind']=='understand',turn,candidate['ordinal']
    return min(eligible,key=score)


def schedule(db):
    if not db.execute("SELECT pg_try_advisory_xact_lock(hashtext('rockingest-understanding-admission')) AS acquired").fetchone()['acquired']: return
    if db.execute('SELECT paused FROM settings WHERE id=1').fetchone()['paused']: return
    if admission_reason():return
    # Let an existing queued/running inference finish before selecting its
    # successor. DBOS owns execution and its global concurrency limit.
    running=db.execute('''SELECT u.input->>'rootId' AS root FROM units u
        JOIN dbos.workflow_status w ON w.workflow_uuid=u.workflow_id
        JOIN versions v ON v.id=u.version_id WHERE u.receipt IS NULL
        AND (v.current OR w.status='PENDING')
        AND w.queue_name IN ('inference','extract') AND w.status IN ('ENQUEUED','PENDING')
        AND u.kind=ANY(%s)''',(list(AI_KINDS),)).fetchall()
    occupied={row['root'] for row in running}
    if len(running)>=CAPACITY:return
    candidates=db.execute('''SELECT u.*,extract(epoch FROM i.activated_at) AS root_activated_seconds
        FROM units u JOIN interpretation_units i ON i.id::text=u.input->>'rootId'
        JOIN versions v ON v.id=u.version_id
        JOIN sources s ON s.id=v.source_id WHERE v.current AND s.retired_at IS NULL
        AND u.kind=ANY(%s) AND u.receipt IS NULL AND u.workflow_id IS NULL
        AND (u.retry_at IS NULL OR u.retry_at<=now()) ORDER BY u.ordinal
        FOR UPDATE OF u SKIP LOCKED''',(list(KINDS),)).fetchall()
    costs={};last_served=served_turns(db,candidates)
    for row in db.execute('''SELECT s.version_id,u.input->>'rootId' AS root,u.input->>'lane' AS lane,
        sum(greatest(0,extract(epoch FROM (coalesce(s.finished_at,
            CASE WHEN s.heartbeat_at>now()-interval '15 seconds' THEN now() ELSE s.heartbeat_at END)
            -greatest(s.started_at,now()-interval '15 minutes'))))) AS seconds
        FROM execution_spans s JOIN units u ON u.id=s.unit_id WHERE u.kind=ANY(%s)
        AND (s.finished_at>now()-interval '15 minutes' OR s.finished_at IS NULL)
        GROUP BY s.version_id,u.input->>'rootId',u.input->>'lane' ''',(list(KINDS),)).fetchall():
        costs[(str(row['version_id']),row['root'],row['lane'] or 'recovery')]=float(row['seconds'])
    deferred_versions=set();reserved=0
    while reserved<CAPACITY-len(running):
        eligible=[c for c in candidates if c['input']['rootId'] not in occupied
                  and str(c['version_id']) not in deferred_versions]
        selected=choose(eligible,costs,last_served)
        if not selected:break
        # Preparation and human review lock the source before its records.
        # Stand aside while another transaction owns it; never wait here with
        # the selected queue rows locked, and never dispatch stale context.
        if not db.execute('SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE SKIP LOCKED',
                          (selected['version_id'],)).fetchone():
            deferred_versions.add(str(selected['version_id']));continue
        # Pin fresh identity/source context at the actual handoff. Refreshing
        # every waiting root on every maintenance pass holds the source lock
        # and churns immutable inputs that cannot use an inference slot yet.
        from .interpretation import refresh_pending_handoffs
        replacements=refresh_pending_handoffs(db,selected['version_id'],selected['id'])
        replacement=replacements.get(str(selected['id']))
        if replacement:
            selected=db.execute('SELECT * FROM units WHERE id=%s',(replacement,)).fetchone()
        key=f"unit:{selected['id']}:{selected['attempt']}"
        db.execute('UPDATE units SET workflow_id=%s WHERE id=%s',(key,selected['id']))
        enqueue(db,'unit',key,[str(selected['id']),selected['attempt']],queue=QUEUE)
        occupied.add(selected['input']['rootId'])
        reserved+=1
        # A just-reserved slot counts toward fairness before it starts a span.
        source=str(selected['version_id']);root=selected['input']['rootId'];lane=selected['input'].get('lane','recovery')
        costs[source,root,lane]=costs.get((source,root,lane),0)+1
