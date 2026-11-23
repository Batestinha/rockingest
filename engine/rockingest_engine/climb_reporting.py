"""Import totals come from the owner's canonical inventory, never fact receipts."""
from psycopg.types.json import Jsonb

from .climb_requirements import current_generation_sql


def sync_rock_label_findings(db, work_id, version_id, climb_id, findings):
    """Replace only changed current findings; clearing a resolved finding is durable."""
    wanted=sorted((str(version_id),str(climb_id),item['recordId'],item['code'],item['name'],item['labels'])
                  for item in findings)
    rows=db.execute('''SELECT version_id,climb_id,record_id,code,name,labels
        FROM climb_work_findings WHERE work_id=%s ORDER BY record_id''',(work_id,)).fetchall()
    held=sorted((str(row['version_id']),row['climb_id'],row['record_id'],row['code'],row['name'],row['labels'])
                for row in rows)
    if held==wanted:return False
    if rows:db.execute('DELETE FROM climb_work_findings WHERE work_id=%s',(work_id,))
    for version,climb,record,code,name,labels in wanted:
        db.execute('''INSERT INTO climb_work_findings(work_id,version_id,climb_id,record_id,code,name,labels)
            VALUES(%s,%s,%s,%s,%s,%s,%s)''',(work_id,version,climb,record,code,name,Jsonb(labels)))
    return True


def rock_label_findings(db, version_id):
    """Nonblocking assembler diagnostics for the source's operator climb view.

    One row per rock, even when several climbs share the same disputed label.
    Only the small current-findings table is read, through its version index.
    """
    rows=db.execute('''SELECT DISTINCT ON (record_id) climb_id,record_id,code,labels,name
        FROM climb_work_findings WHERE version_id=%s
        ORDER BY record_id,climb_id LIMIT 25''',(version_id,)).fetchall()
    findings=[];seen=set()
    for row in rows:
        if row['record_id'] in seen:continue
        seen.add(row['record_id'])
        findings.append({'climbId':row['climb_id'],'recordId':row['record_id'],'name':row['name'],
                         'code':row['code'],'labels':row['labels']})
    return findings


def summary(db, source_id, version_id):
    owner=db.execute('SELECT inventory,checked_at FROM climb_reconciliation WHERE source_id=%s',(source_id,)).fetchone()
    assemblies=db.execute('''SELECT state,count(*) n FROM (SELECT DISTINCT ON(climb_id) climb_id,state
        FROM climb_assemblies WHERE version_id=%s ORDER BY climb_id,created_at DESC,id DESC) latest GROUP BY state''',
        (version_id,)).fetchall()
    issues=db.execute('''SELECT climb_id,coalesce(nullif(candidate#>>'{records,0,fields,name}',''),
        CASE WHEN candidate#>'{records,0}' IS NULL THEN 'Climb awaiting assembly' ELSE
        'Unnamed climb'||coalesce(' · '||(candidate#>>'{records,0,fields,printedLabel}'),'') END) name,state,candidate->'errors' reasons
        FROM (SELECT DISTINCT ON(climb_id) * FROM climb_assemblies WHERE version_id=%s ORDER BY climb_id,created_at DESC,id DESC) latest
        WHERE state<>'ready' ORDER BY name,climb_id LIMIT 25''',(version_id,)).fetchall()
    pending=db.execute('''SELECT count(DISTINCT climb_id) pending,
        count(DISTINCT climb_id) FILTER(WHERE error_code IS NOT NULL) failed FROM climb_outbox
        WHERE version_id=%s AND state IN('pending','waiting')''',(version_id,)).fetchone()
    states={r['state']:r['n'] for r in assemblies}
    from .climb_work import enabled
    if enabled(db,version_id):
        work_states={r['state']:r['n'] for r in db.execute('''SELECT state,count(*) n FROM climb_work
            WHERE version_id=%s GROUP BY state''',(version_id,))}
        states={'pending':sum(work_states.get(s,0) for s in ('pending','running','waiting','blocked')),
                'failed':work_states.get('failed',0)}
        issues=db.execute(f'''SELECT coalesce(w.climb_id,w.id::text) climb_id,
            coalesce(nullif(a.candidate#>>'{{records,0,fields,name}}',''),
                CASE WHEN a.candidate#>'{{records,0}}' IS NOT NULL THEN
                    'Unnamed climb'||coalesce(' · '||nullif(a.candidate#>>'{{records,0,fields,printedLabel}}',''),'')
                WHEN entry.name IS NULL THEN 'Source climb awaiting evidence'
                ELSE coalesce(nullif(entry.name,''),'Unnamed climb'||coalesce(' · '||nullif(entry.source_label,''),'')) END,
                'Source climb awaiting evidence') name,
            CASE WHEN w.state='failed' THEN 'failed' ELSE 'pending' END state,
            w.blocker||jsonb_build_array('workflow_stage:'||w.state)||coalesce((
                SELECT jsonb_agg(kind||':'||n) FROM (SELECT r.kind,count(*) n
                FROM climb_dependencies d JOIN climb_requirements r ON r.id=d.requirement_id
                WHERE d.work_id=w.id AND d.generation={current_generation_sql()}
                AND r.state NOT IN ('verified','absent') GROUP BY r.kind ORDER BY r.kind) needs),'[]'::jsonb) reasons
            FROM climb_work w JOIN sources s ON s.id=w.source_id
            LEFT JOIN climb_assemblies a ON a.id=w.assembly_id
            LEFT JOIN LATERAL (SELECT e.name,e.source_label FROM source_entity_bindings b
                JOIN entities e ON e.key=b.entity_key WHERE b.source_subject_id=w.subject_id
                AND e.version_id=w.version_id ORDER BY e.key LIMIT 1) entry ON true
            WHERE w.version_id=%s AND w.state IN ('pending','running','waiting','blocked','failed')
            ORDER BY CASE WHEN s.climb_rollout_subjects IS NULL OR w.subject_id=ANY(s.climb_rollout_subjects) THEN 0 ELSE 1 END,
                w.last_progress_at DESC,w.id LIMIT 25''',(version_id,)).fetchall()
    imported={r['id']:r['complete'] for r in owner['inventory']} if owner else None
    entries=db.execute('''SELECT coalesce(sum(jsonb_array_length(inventory->'climbs')),0) n
        FROM climb_inventories WHERE version_id=%s''',(version_id,)).fetchone()['n']
    return {'inventoryEntries':int(entries),'imported':len(imported) if imported is not None else None,
        'complete':sum(imported.values()) if imported is not None else None,
        'incomplete':sum(not value for value in imported.values()) if imported is not None else None,
        'pendingAssembly':states.get('pending',0),'failedAssembly':states.get('failed',0),
        'pendingDelivery':pending['pending'],'failedDelivery':pending['failed'],
        'reconciledAt':owner['checked_at'].isoformat() if owner else None,
        'awaitingReview':db.execute('''SELECT count(*) n FROM climb_proposals WHERE version_id=%s
            AND state='awaiting_review' ''',(version_id,)).fetchone()['n'],
        'issues':[{'climbId':r['climb_id'],'name':r['name'],'state':r['state'],'reasons':r['reasons'] or []} for r in issues],
        'findings':rock_label_findings(db,version_id)}


def row_summary(db, source_id, version_id):
    """The Sources row's climbs, as counts only (user, 2026-11-21: Sources is organised around climbs, facts are evidence):
    what the source lists, what RockSuite holds from it, what is still on its way, and why, by the reason's code (the
    first blocker before its first ':'; the web words it). Grouped counts over one version's work and outbox (27 ms over
    every live version at once, 2026-11-21), cheap enough for every row build."""
    owner = db.execute('SELECT inventory FROM climb_reconciliation WHERE source_id=%s', (source_id,)).fetchone()
    imported = [bool(item.get('complete')) for item in owner['inventory']] if owner else None
    listed = db.execute("""SELECT coalesce(sum(jsonb_array_length(inventory->'climbs')),0) n FROM climb_inventories
        WHERE version_id=%s""", (version_id,)).fetchone()['n']
    work = db.execute("""SELECT count(*) FILTER(WHERE state IN ('pending','running','waiting','blocked')) open,
        count(*) FILTER(WHERE state='failed') failed FROM climb_work WHERE version_id=%s""", (version_id,)).fetchone()
    delivery = db.execute("""SELECT count(DISTINCT climb_id) n,count(DISTINCT climb_id) FILTER(WHERE error_code IS NOT NULL) failed
        FROM climb_outbox WHERE version_id=%s AND state IN ('pending','waiting')""", (version_id,)).fetchone()
    reasons = db.execute("""SELECT CASE WHEN state IN ('pending','running') THEN state
            ELSE split_part(coalesce(blocker->>0,'unfinished_requirements'),':',1) END code,count(*) n
        FROM climb_work WHERE version_id=%s AND state IN ('pending','running','waiting','blocked')
        GROUP BY 1 ORDER BY 2 DESC,1 LIMIT 24""", (version_id,)).fetchall()
    return {'listed': int(listed), 'imported': len(imported) if imported is not None else None,
            'complete': sum(imported) if imported is not None else None,
            'open': int(work['open']), 'delivering': int(delivery['n']), 'failed': int(work['failed']) + int(delivery['failed']),
            'awaitingReview': db.execute("""SELECT count(*) n FROM climb_proposals WHERE version_id=%s
                AND state='awaiting_review'""", (version_id,)).fetchone()['n'],
            'reasons': [{'code': row['code'][:80], 'count': int(row['n'])} for row in reasons]}
