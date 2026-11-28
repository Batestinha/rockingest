"""Account-wide transport backoff with one leased half-open request."""
TRANSPORT = frozenset(('agent_subscription_unavailable','agent_provider_unavailable',
    'agent_provider_error','provider_execution_failed'))


def failed(db, account, code):
    if code not in TRANSPORT:
        return False
    db.execute('''INSERT INTO provider_circuits(connection_id,failures,next_probe_at,reason)
        VALUES(%s,1,now()+interval '60 seconds',%s) ON CONFLICT(connection_id) DO UPDATE
        SET failures=provider_circuits.failures+1,reason=excluded.reason,probe_work_id=NULL,
            next_probe_at=now()+make_interval(secs=>least(1800,60*power(2,least(provider_circuits.failures,5)))::int),
            updated_at=now()''',(account['id'],code))
    return True


def succeeded(db, connection_id):
    db.execute('DELETE FROM provider_circuits WHERE connection_id=%s',(connection_id,))


def states(db):
    return [{'key':'provider:'+str(row['connection_id']), 'reason':'provider_transport_cooldown',
             'seconds':row['seconds']} for row in db.execute('''SELECT connection_id,
        greatest(1,ceil(extract(epoch FROM next_probe_at-now())))::int AS seconds
        FROM provider_circuits c WHERE next_probe_at>now() OR (probe_work_id IS NOT NULL AND EXISTS(
            SELECT 1 FROM provider_admissions a WHERE a.work_id=c.probe_work_id AND a.state='running'))''').fetchall()]


def claim(db, account, work_id):
    row=db.execute('SELECT * FROM provider_circuits WHERE connection_id=%s FOR UPDATE',(account['id'],)).fetchone()
    if not row:
        return True
    return db.execute('''UPDATE provider_circuits SET probe_work_id=%s WHERE connection_id=%s
        AND next_probe_at<=now() AND (probe_work_id IS NULL OR probe_work_id=%s OR NOT EXISTS(
            SELECT 1 FROM provider_admissions WHERE work_id=provider_circuits.probe_work_id AND state='running'))
        RETURNING connection_id''',(work_id,account['id'],work_id)).fetchone() is not None
