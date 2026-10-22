"""Fresh-run completion policy; retained runs keep their historical semantics."""
POLICY = 'verified-completion-v1'


def enabled(db, version_id):
    row = db.execute('SELECT behavior_revision FROM interpretation_runs WHERE version_id=%s', (version_id,)).fetchone()
    return bool(row and row['behavior_revision'] == POLICY)


def block(db, row, unit, reason, details=None):
    from psycopg.types.json import Jsonb
    from .db import audit
    db.execute("""UPDATE interpretation_units SET state='blocked',technical_blocker=%s,
        blocked_at=coalesce(blocked_at,now()),completed_at=NULL WHERE id=%s""", (reason,row['id']))
    db.execute("UPDATE interpretation_runs SET state='active',completed_at=NULL WHERE version_id=%s", (row['version_id'],))
    db.execute('UPDATE versions SET complete_at=NULL WHERE id=%s', (row['version_id'],))
    # Close this bounded execution, retaining the root's unfinished obligation.
    db.execute("""UPDATE units SET receipt=%s,completed_at=now(),retry_at=NULL,error_code=NULL
        WHERE id=%s AND receipt IS NULL""", (Jsonb({'technicalBlocker':reason,'acceptedCoverage':False}),unit['id']))
    audit(db,None,'interpretation.technically_blocked',row['id'],
          {'workId':str(unit['id']),'reason':reason,'acceptedCoverage':False,**(details or {})})


def admit_recovery(db,row,unit,packet,plan):
    """Word changes and new work IDs cannot renew an unsuccessful strategy."""
    from .db import digest,canonical
    from .interpretation import check_status, graph_for
    graph=graph_for(db,row)
    deps,checks=check_status(db,row,graph,packet)
    dependencies=digest({'dependencies':deps,'accepted':sorted(t for t,v in checks.items() if v=='accepted')})
    strategy=digest(sorted([{key:sorted(set(step.get(key) or [])) for key in ('targets','evidence')}
                            for step in plan],key=canonical))
    admitted=db.execute('''INSERT INTO interpretation_recovery_plans(interpretation_id,dependency_sha256,
        strategy_sha256,work_id) VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING work_id''',
        (row['id'],dependencies,strategy,unit['id'])).fetchone()
    if not admitted:
        block(db,row,unit,'repeated_recovery_plan')
    return bool(admitted)
