"""Read-only projection of native calls that still hold their execution lease."""


def snapshot(db, source_id=None):
    observed=db.execute('SELECT clock_timestamp() observed').fetchone()['observed']
    paused=db.execute('SELECT paused FROM settings WHERE id=1').fetchone()
    rows=db.execute("""SELECT a.id,a.provider,a.model,a.task,a.created_at,u.kind,
        s.id source_id,s.display_name
        FROM agent_attempts a JOIN provider_admissions r ON r.work_id=a.unit_id
            AND r.connection_id=a.connection_id AND r.state='running'
        LEFT JOIN units u ON u.id=a.unit_id
        LEFT JOIN versions v ON v.id=u.version_id LEFT JOIN sources s ON s.id=v.source_id
        WHERE a.state='running' AND a.reused_from_id IS NULL
        AND (%s::uuid IS NULL OR s.id=%s::uuid)
        AND EXISTS(SELECT 1 FROM pg_locks l WHERE l.locktype='advisory'
            AND l.mode='ExclusiveLock' AND l.granted AND l.objsubid=1
            AND l.database=(SELECT oid FROM pg_database WHERE datname=current_database())
            AND l.classid=((hashtextextended('rockingest-provider-admission:'||r.work_id::text,0)>>32)&4294967295)::oid
            AND l.objid=(hashtextextended('rockingest-provider-admission:'||r.work_id::text,0)&4294967295)::oid)
        ORDER BY a.created_at,a.id""",(source_id,source_id)).fetchall()
    return {'schemaVersion':1,'observedAt':observed.isoformat(),'paused':bool(paused and paused['paused']),
            'calls':[{'id':str(r['id']),'provider':r['provider'],'model':r['model'],
                'task':r['task'],'workKind':r['kind'],
                'sourceId':str(r['source_id']) if r['source_id'] else None,'sourceName':r['display_name'],
                'startedAt':r['created_at'].isoformat(),
                'elapsedSeconds':max(0,int((observed-r['created_at']).total_seconds()))} for r in rows]}
