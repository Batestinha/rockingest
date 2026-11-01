"""Stage results and a completion receipt shared by the UI and qualification."""
from datetime import datetime, timezone

from .db import digest


def iso(value):
    return value.isoformat() if value is not None else None


def snapshot(db,version_id):
    run=db.execute('''SELECT r.*,v.capture_closed,v.complete_at FROM interpretation_runs r
        JOIN versions v ON v.id=r.version_id WHERE r.version_id=%s''',(version_id,)).fetchone()
    if not run:return None
    stages={name:{'required':0,'verified':0,'settled':0,'outstanding':0,'blocked':0,'sourceConflicts':0,
                  'superseded':0,'startedAt':None,'lastProgressAt':None}
            for name in ('interpretation','reconciliation')}
    rows=db.execute('''SELECT CASE WHEN r.interpretation_id IS NULL THEN 'interpretation' ELSE 'reconciliation' END stage,
        count(*) FILTER(WHERE i.state<>'excluded') required,
        count(*) FILTER(WHERE i.state='complete' AND NOT coalesce(i.settled_revision_id=i.revision_id,false)
            AND i.settled_reason IS NULL AND i.technical_blocker IS NULL) verified,
        count(*) FILTER(WHERE i.state='complete' AND (i.settled_revision_id=i.revision_id OR i.settled_reason IS NOT NULL)) settled,
        count(*) FILTER(WHERE i.technical_blocker IS NOT NULL) blocked,
        count(*) FILTER(WHERE r.status='resolved' AND r.outcome='conflict') conflicts,
        count(*) FILTER(WHERE r.status='superseded') superseded,min(i.created_at) started,
        max(i.completed_at) FILTER(WHERE i.state='complete') finished
        FROM interpretation_units i LEFT JOIN interpretation_reconciliations r ON r.interpretation_id=i.id
        WHERE i.version_id=%s GROUP BY 1''',(version_id,)).fetchall()
    for row in rows:
        # Settled work finished automatically without every check accepted;
        # its facts carry the open findings. It is not outstanding work.
        stages[row['stage']].update(required=row['required'],verified=row['verified'],settled=row['settled'],
            outstanding=row['required']-row['verified']-row['settled'],blocked=row['blocked'],sourceConflicts=row['conflicts'],
            superseded=row['superseded'],startedAt=iso(row['started']),lastProgressAt=iso(row['finished']))
    semantic=db.execute('''SELECT CASE WHEN r.interpretation_id IS NULL THEN 'interpretation' ELSE 'reconciliation' END stage,
        max(a.created_at) FILTER(WHERE a.details->'progress'->>'advanced'='true' OR a.details->>'complete'='true') advanced,
        coalesce(sum((a.details->'progress'->>'newlyVerified')::int) FILTER(WHERE a.created_at>now()-interval '60 minutes'),0) newly,
        coalesce(sum((a.details->'progress'->>'regressions')::int) FILTER(WHERE a.created_at>now()-interval '60 minutes'),0) regressed,
        coalesce(sum((a.details->'progress'->>'resolved')::int) FILTER(WHERE a.created_at>now()-interval '60 minutes'),0) resolved
        FROM interpretation_units i JOIN audit a ON a.resource_id=i.id AND a.action='interpretation.review'
        LEFT JOIN interpretation_reconciliations r ON r.interpretation_id=i.id WHERE i.version_id=%s GROUP BY 1''',
        (version_id,)).fetchall()
    for row in semantic:
        stage=stages[row['stage']]
        if row['advanced']:stage['lastProgressAt']=max(filter(None,[stage['lastProgressAt'],iso(row['advanced'])]))
    provider=db.execute('''SELECT max(a.finished_at) FILTER(WHERE a.state='succeeded') success,
        max(a.finished_at) FILTER(WHERE a.state='failed') failure,count(*) FILTER(WHERE a.state='running') running,
        count(*) FILTER(WHERE a.state='succeeded' AND a.finished_at>now()-interval '60 minutes') succeeded,
        count(*) FILTER(WHERE a.state='failed' AND a.finished_at>now()-interval '60 minutes') failed
        FROM agent_attempts a JOIN units u ON u.id=a.unit_id WHERE u.version_id=%s
        AND a.error_code IS DISTINCT FROM 'agent_credential_busy' ''',(version_id,)).fetchone()
    errors=db.execute('''SELECT a.error_code,count(*) n FROM agent_attempts a JOIN units u ON u.id=a.unit_id
        WHERE u.version_id=%s AND a.error_code IS NOT NULL AND a.error_code<>'agent_credential_busy'
        AND a.finished_at>now()-interval '60 minutes'
        GROUP BY a.error_code ORDER BY a.error_code''',(version_id,)).fetchall()
    pending=db.execute('SELECT count(*) n FROM units WHERE version_id=%s AND receipt IS NULL',(version_id,)).fetchone()['n']
    feedback=db.execute("SELECT 1 FROM feedback WHERE version_id=%s AND state='processing' LIMIT 1",(version_id,)).fetchone()
    complete=bool(run['capture_closed'] and run['state']=='complete' and run['completed_at'] and run['complete_at']
                  and not pending and not feedback and not any(s['outstanding'] or s['blocked'] for s in stages.values()))
    if complete:
        from .interpretation_publish import pending as publication_pending
        from .source_links import pending as links_pending
        from .observation_scope import pending as scope_pending
        from .interpretation_views import page_status
        pages=page_status(db,version_id)
        complete=bool(pages and all(p['checked'] for p in pages) and not publication_pending(db,version_id)
                      and not links_pending(db,version_id) and not scope_pending(db,version_id))
    comparisons=db.execute('''SELECT input_sha256,output_sha256,status FROM interpretation_reconciliations
        WHERE version_id=%s ORDER BY input_sha256''',(version_id,)).fetchall()
    receipt=digest({'version':str(version_id),'inventory':run['inventory_sha256'],
                    'completedAt':iso(run['completed_at']),'reconciliations':comparisons}) if complete else None
    progress_times=[s['lastProgressAt'] for s in stages.values() if s['lastProgressAt']]
    from .connection_health import AUTH_ERRORS
    waits=db.execute('SELECT error_code FROM units WHERE version_id=%s AND receipt IS NULL',(version_id,)).fetchall()
    waiting_codes={w['error_code'] for w in waits}
    external=set(AUTH_ERRORS)|{'provider_rate_limited','subscription_rate_limited','agent_credential_busy','inference_account_wait'}
    wait_reason=None
    if waits and not provider['running'] and waiting_codes<=external:
        wait_reason=('provider_authentication_required' if waiting_codes&set(AUTH_ERRORS) else
                     'provider_rate_limited' if waiting_codes&{'provider_rate_limited','subscription_rate_limited'} else 'provider_account_busy')
    from .parser_progress import snapshot as parser_progress
    return {'parserImprovement':parser_progress(db,version_id), 'stages':stages,'completion':{'complete':complete,'discoveryClosed':run['capture_closed'],
            'outstandingWork':pending,'receipt':receipt,'completedAt':iso(run['completed_at']) if complete else None},
        'semanticProgress':{'lastAdvancedAt':max(progress_times,default=None),
            'newlyVerified60':sum(r['newly'] for r in semantic),'regressions60':sum(r['regressed'] for r in semantic),
            'resolvedFindings60':sum(r['resolved'] for r in semantic)},
        'providerProgress':{'lastSuccessAt':iso(provider['success']),'lastFailureAt':iso(provider['failure']),
            'running':provider['running'],'succeeded60':provider['succeeded'],'failed60':provider['failed'],
            'errors60':{r['error_code']:r['n'] for r in errors}},
        'waitReason':wait_reason,
        'wallSeconds':max(0,int(((run['completed_at'] if complete else datetime.now(timezone.utc))-run['created_at']).total_seconds()))}
