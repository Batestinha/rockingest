"""Import totals come from the owner's canonical inventory, never fact receipts."""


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
    imported={r['id']:r['complete'] for r in owner['inventory']} if owner else None
    return {'imported':len(imported) if imported is not None else None,
        'complete':sum(imported.values()) if imported is not None else None,
        'incomplete':sum(not value for value in imported.values()) if imported is not None else None,
        'pendingAssembly':states.get('pending',0),'failedAssembly':states.get('failed',0),
        'pendingDelivery':pending['pending'],'failedDelivery':pending['failed'],
        'reconciledAt':owner['checked_at'].isoformat() if owner else None,
        'issues':[{'climbId':r['climb_id'],'name':r['name'],'state':r['state'],'reasons':r['reasons'] or []} for r in issues]}
