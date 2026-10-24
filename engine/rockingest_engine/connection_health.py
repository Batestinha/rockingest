"""Durable authentication quarantine, fenced by credentials and failure revision."""
from .db import audit, uid

AUTH_ERRORS = ('agent_auth_revoked', 'agent_auth_refresh_reused', 'agent_auth_expired',
               'agent_auth_invalid', 'agent_auth_unavailable', 'agent_auth_required',
               'provider_authentication_required')


def generation(account):
    capabilities = account.get('capabilities') or {}
    return capabilities.get('credentialGeneration') or 'legacy:' + (
        capabilities.get('credentialFingerprintSuffix') or account.get('credential_file') or 'uncommissioned')


def states(db):
    return [{'key': 'provider:' + str(row['connection_id']), 'seconds': 60,
             'reason': 'provider_authentication_required', 'authBlocked': True}
            for row in db.execute("SELECT connection_id FROM connection_health WHERE state<>'available'").fetchall()]


def snapshot(db, account):
    row = db.execute('SELECT * FROM connection_health WHERE connection_id=%s', (account['id'],)).fetchone()
    return {'connectionId': account['id'], 'generation': generation(account),
            'revision': row['revision'] if row else None}


def admits(db, account, probe=None):
    row = db.execute('SELECT * FROM connection_health WHERE connection_id=%s', (account['id'],)).fetchone()
    # Admission and account removal share this lock: a deleted or disabled
    # account cannot start a request from a previously captured configuration.
    settings = db.execute('SELECT configuration FROM settings WHERE id=1 FOR SHARE').fetchone()
    current = next((a for a in (settings or {}).get('configuration', {}).get('connections', []) if a['id'] == account['id']), None)
    if not current or not current['enabled'] or generation(current) != generation(account):
        return False
    if not row and not probe:
        return True
    if probe:
        return probe == snapshot(db, current) and (not row or row['credential_generation'] == generation(current))
    return not row or row['state'] == 'available' and row['credential_generation'] == generation(current)


def failed(db, account, code):
    if code not in AUTH_ERRORS:
        return False
    settings = db.execute('SELECT configuration FROM settings WHERE id=1 FOR SHARE').fetchone()
    current = next((a for a in (settings or {}).get('configuration', {}).get('connections', []) if a['id'] == account['id']), None)
    if not current or generation(current) != generation(account):
        return False
    db.execute('''INSERT INTO connection_health(connection_id,credential_generation,state,revision,reason)
        VALUES(%s,%s,'reauth_required',1,%s) ON CONFLICT(connection_id) DO UPDATE
        SET credential_generation=excluded.credential_generation,state=excluded.state,
            revision=connection_health.revision+1,reason=excluded.reason,checked_at=NULL,updated_at=now()''',
        (account['id'], generation(account), code))
    audit(db, None, 'connection.authentication_blocked', account['id'], {'reason': code})
    return True


def credentials_changed(db, account, configuration):
    """Called under the settings lock after the private credential writer succeeds."""
    account['capabilities']['credentialGeneration'] = uid()
    db.execute('''INSERT INTO connection_health(connection_id,credential_generation,state,revision)
        VALUES(%s,%s,'verifying',1) ON CONFLICT(connection_id) DO UPDATE
        SET credential_generation=excluded.credential_generation,state='verifying',
            revision=connection_health.revision+1,reason=NULL,checked_at=NULL,updated_at=now()''',
        (account['id'], generation(account)))
    # A refreshed account uses an already configured assignment, never an invented model.
    from .provider import configured_accounts
    from .accounts import task
    routes = configuration.get('routing', {}).get('tasks', {})
    for name in ['topo_verification', *[name for name in routes if name != 'topo_verification']]:
        route = routes.get(name, {})
        for choice in [route.get('primary'), *route.get('fallbacks', [])]:
            if choice and any(a['id'] == account['id'] for a in configured_accounts(configuration, choice)):
                task(db, account['id'], 'test', {'model': choice['model'],
                     'reasoningSettings': choice.get('reasoningSettings', {}), 'needsVision': True,
                     'credentialGeneration': generation(account)})
                return


def verified(db, account, probe):
    """Only a fresh successful vision/JSON canary clears the exact observed block."""
    if not probe or not admits(db, account, probe):
        return False
    if probe['revision'] is None:
        return True
    cleared = db.execute('''UPDATE connection_health SET state='available',reason=NULL,
        checked_at=now(),updated_at=now() WHERE connection_id=%s AND credential_generation=%s
        AND revision=%s RETURNING connection_id''',
        (account['id'], probe['generation'], probe['revision'])).fetchone()
    if not cleared:
        return False
    db.execute('DELETE FROM cooldowns WHERE key=%s AND reason=ANY(%s)',
               ('provider:' + account['id'], list(AUTH_ERRORS)))
    from .account_health import release_quota_waits
    release_quota_waits(db, account)
    audit(db, None, 'connection.authentication_verified', account['id'], {})
    return True
