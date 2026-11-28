"""Connection settings and bounded official-client tasks, scheduled by DBOS."""
import hashlib
import json
import os
from pathlib import Path
import pty
import re
import select
import shutil
import signal
import stat
import subprocess
import time
from urllib.parse import urlsplit
from uuid import UUID
from datetime import datetime, timezone

import httpx
from dbos import DBOS
from fastapi import APIRouter, Request
from psycopg.types.json import Jsonb

from .db import APP, connect, uid, stable_id, enqueue, audit, canonical, digest
from .intake import fail
from . import provider
from climbing_ingest_worker.agent_catalog import catalog_entries, openai_agent_catalog, openai_session_identity, openai_subscription_catalog, openai_subscription_rate_limits, public_identity
from climbing_ingest_worker.agent_runtime import load_credential
from climbing_ingest_worker.codex_environment import codex_child_process_config, codex_popen_kwargs, disposable_codex_directory, require_child_uid_reaped, validate_codex_auth_file

router = APIRouter()
ROOT = Path('/etc/topomare/rockingest/secrets/agent-connections')
# Terminal control sequences in a provider client's output: CSI (colours, cursor) and OSC, which Claude Code 2.1.286
# uses to print its sign-in URL as a hyperlink (ESC ]8;;URL BEL URL ESC ]8;; BEL). Left in, the BEL glued two copies
# of the URL into one broken sign-in link (2026-11-12).
ANSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)')
LINK = re.compile(r'https://[^\s<>"\x00-\x1f\x7f]+')
LOGIN_HOSTS = {'openai': {'auth.openai.com'}, 'anthropic': {'claude.com', 'claude.ai', 'console.anthropic.com', 'platform.claude.com'},
               'google': {'accounts.google.com', 'codeassist.google.com'}, 'xai': {'accounts.x.ai'}}


def xai_account(value):
    """The signed-in Grok entry: one user across its issuer/client entries, latest expiry first.

    Entries for different users are not one sign-in and yield nothing.
    """
    entries = [entry for entry in value.values() if isinstance(entry, dict) and entry.get('refresh_token')] \
        if isinstance(value, dict) else []
    if len({entry.get('user_id') for entry in entries}) != 1:
        return {}
    return max(entries, key=lambda entry: str(entry.get('expires_at') or ''))


def xai_login_shape(value):
    """Non-secret shape of a Grok credential file, for a failed sign-in's error code."""
    if not isinstance(value, dict) or not value:
        return 'provider_login_credential_empty'
    entries = [entry for entry in value.values() if isinstance(entry, dict)]
    if not any(entry.get('refresh_token') for entry in entries):
        return 'provider_login_credential_unrefreshable'
    return 'provider_login_credential_ambiguous'



def lookup(configuration, connection_id):
    row = next((item for item in configuration['connections'] if item['id'] == str(connection_id)), None)
    if not row:
        fail('connection_not_found', 404)
    return row


def store_credentials(connection_id, value):
    directory = ROOT / str(UUID(str(connection_id)))
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.resolve() != directory or directory.stat().st_uid != 0:
        raise RuntimeError('credential_directory_invalid')
    target, scratch = directory / 'credentials.json', directory / (uid() + '.tmp')
    try:
        descriptor = os.open(scratch, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400)
        with os.fdopen(descriptor, 'wb') as output:
            os.fchown(output.fileno(), 0, 0)
            output.write(canonical(value)); output.flush(); os.fsync(output.fileno())
        from climbing_ingest_worker.agent_runtime import credential_lock
        with credential_lock(target,'credential-write'):
            os.replace(scratch, target)
        descriptor = os.open(directory, os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    finally:
        scratch.unlink(missing_ok=True)
    return str(target), hashlib.sha256(canonical(value)).hexdigest()[-8:]


def save(db, row, configuration):
    from .provider_spend import bootstrap, ensure
    for account in configuration.get('connections',[]):
        if account['access_type']=='api':
            # Record new credential/account aliases before any commissioning
            # task can run. Rotation or re-adding a key keeps its allowance.
            bootstrap(db,account)
            ensure(db,account)
    db.execute('UPDATE settings SET revision=revision+1,configuration=%s,updated_at=now() WHERE id=1', (Jsonb(configuration),))
    return row['revision'] + 1


def task(db, connection_id, kind, body, *, identifier=None):
    identifier = identifier or uid()
    inserted = db.execute('''INSERT INTO account_tasks(id,connection_id,kind,input) VALUES(%s,%s,%s,%s)
        ON CONFLICT (id) DO NOTHING RETURNING id''', (identifier, connection_id, kind, Jsonb(body))).fetchone()
    if not inserted:
        return identifier
    # The persistent inference workers own the official-client sandbox. The
    # former extract queue no longer has a consumer in this runtime.
    enqueue(db, 'account', 'account:' + identifier, [identifier], queue='inference')
    return identifier


def route_pending_tasks(db):
    """Recover unstarted account work without replacing its durable input."""
    return db.execute("""UPDATE dbos.workflow_status w SET queue_name='inference'
        FROM account_tasks t WHERE w.workflow_uuid='account:'||t.id::text
        AND w.application_name=%s AND w.name='account' AND w.queue_name='extract'
        AND w.status='ENQUEUED' AND t.state='queued'
        AND EXISTS(SELECT 1 FROM settings WHERE id=1 AND NOT paused)
        RETURNING w.workflow_uuid""", (APP,)).fetchall()


def credential_metadata(account):
    """Validate the commissioned account; retain only a scoped opaque hash."""
    if account['access_type'] != 'subscription' or not account.get('credential_file'):
        return None
    if account['provider'] == 'anthropic':
        # Sign-in records the provider's stable account UUID beside the tokens.
        stable = load_credential(account['credential_file']).get('accountUuid')
        if not isinstance(stable, str) or not stable:
            return None
        return {'credentialFingerprintSuffix': account['capabilities'].get('credentialFingerprintSuffix'),
                'providerAccountKey': digest({'provider': 'anthropic', 'accessType': 'subscription', 'accountId': stable})}
    if account['provider'] == 'xai':
        stable = xai_account(load_credential(account['credential_file'])).get('user_id')
        if not isinstance(stable, str) or not stable:
            return None
        return {'credentialFingerprintSuffix': account['capabilities'].get('credentialFingerprintSuffix'),
                'providerAccountKey': digest({'provider': 'xai', 'accessType': 'subscription', 'accountId': stable})}
    if account['provider'] != 'openai':
        return None
    path = Path(account['credential_file'])
    metadata = path.lstat()
    if metadata.st_gid != 0:
        # Repair only the historical writer's exact root-owned private files.
        # Keep the consumer's strict root:root contract intact.
        if ROOT not in path.parents or metadata.st_gid != 62005:
            raise RuntimeError('credential_owner_repair_rejected')
        validate_codex_auth_file(path, expected_gid=62005)
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            current = os.fstat(descriptor)
            if (current.st_dev, current.st_ino, current.st_uid, current.st_gid,
                    stat.S_IMODE(current.st_mode), current.st_nlink) != (
                    metadata.st_dev, metadata.st_ino, 0, 62005, 0o400, 1):
                raise RuntimeError('credential_changed_during_owner_repair')
            os.fchown(descriptor, 0, 0)
        finally:
            os.close(descriptor)
    validated = validate_codex_auth_file(path)
    return {'credentialFingerprintSuffix': account['capabilities'].get('credentialFingerprintSuffix'),
            'providerAccountKey': digest({'provider': 'openai', 'accessType': 'subscription',
                                          'accountId': validated.account_id})}


def ensure_credential_metadata(account):
    cached = account['capabilities'].get('accountCredentialMetadata')
    if isinstance(cached, dict) and cached.get('credentialFingerprintSuffix') == account['capabilities'].get('credentialFingerprintSuffix'):
        return False
    metadata = credential_metadata(account)
    if metadata is None:
        return False
    account['capabilities']['accountCredentialMetadata'] = metadata
    return True


def remove_duplicate(db, configuration, duplicate, canonical_account):
    """Keep the established connection ID and preserve immutable task history."""
    old, retained = duplicate['id'], canonical_account['id']
    routing = configuration.get('routing', {})
    if routing.get('preferredAccountId') == old:
        routing['preferredAccountId'] = retained
    for policy in routing.get('tasks', {}).values():
        for choice in [policy.get('primary'), *policy.get('fallbacks', [])]:
            if choice and old in choice.get('accountPreferences', []):
                choice['accountPreferences'] = list(dict.fromkeys(retained if value == old else value
                    for value in choice['accountPreferences']))
    configuration['connections'].remove(duplicate)
    db.execute("UPDATE account_tasks SET state='cancelled',public='{}',login_code=NULL WHERE connection_id=%s AND state='queued'", (old,))
    audit(db, None, 'connection.duplicate_merged', old, {
        'duplicateConnectionId': old, 'retainedConnectionId': retained,
        'provider': duplicate['provider'], 'reason': 'same_commissioned_provider_account',
        'historyPreserved': True, 'credentialFilesDeleted': False})


def finish_login(db, configuration, account, credential, patch):
    # Signing in again brings a disconnected account back: routing skips an archived account, so a reconnected one
    # showed Connected and still received no work (2026-11-12).
    account.update(credential_file=credential[0], enabled=True)
    account['capabilities'].pop('archivedAt', None)
    account['capabilities'].update(patch)
    account['capabilities'].pop('accountCredentialMetadata', None)
    ensure_credential_metadata(account)
    identity = (account['capabilities'].get('accountCredentialMetadata') or {}).get('providerAccountKey')
    if not identity:
        return account
    for existing in configuration['connections']:
        if existing['id'] == account['id'] or not existing.get('credential_file'):
            continue
        try:
            ensure_credential_metadata(existing)
        except (RuntimeError, OSError):
            continue
        if (existing['capabilities'].get('accountCredentialMetadata') or {}).get('providerAccountKey') != identity:
            continue
        # Re-authentication refreshes the existing connection through the same
        # private writer. Raw credentials never leave this consumer.
        path, suffix = store_credentials(existing['id'], load_credential(credential[0]))
        existing.update(credential_file=path, enabled=True)
        existing['capabilities'].pop('archivedAt', None)
        existing['capabilities'].update(patch)
        existing['capabilities']['credentialFingerprintSuffix'] = suffix
        existing['capabilities'].pop('accountCredentialMetadata', None)
        ensure_credential_metadata(existing)
        remove_duplicate(db, configuration, account, existing)
        return existing
    return account


def reconcile_connections(db):
    """Repair legacy ownership and remove authenticated duplicates once idle."""
    row = db.execute('SELECT * FROM settings WHERE id=1 FOR UPDATE').fetchone()
    if not row or row['paused']:
        return []
    configuration = row['configuration']; changed = []; known = {}
    for account in list(configuration.get('connections', [])):
        if not account.get('credential_file'):
            continue
        try:
            refreshed = ensure_credential_metadata(account)
        except (RuntimeError, OSError):
            continue
        if refreshed:
            changed.append(account['id'])
        identity = (account['capabilities'].get('accountCredentialMetadata') or {}).get('providerAccountKey')
        if not identity:
            continue
        existing = known.get(identity)
        if existing:
            busy = db.execute("""SELECT 1 FROM agent_attempts WHERE connection_id=%s AND state='running'
                UNION ALL SELECT 1 FROM account_tasks WHERE connection_id=%s AND state IN ('running','awaiting_user') LIMIT 1""",
                (account['id'], account['id'])).fetchone()
            if not busy:
                remove_duplicate(db, configuration, account, existing)
                changed.append(account['id'])
        else:
            known[identity] = account
        if len(changed) >= 20:
            break
    if changed:
        save(db, row, configuration)
    return list(dict.fromkeys(changed))


def maintain_catalogs(db):
    row=db.execute('SELECT configuration,paused FROM settings WHERE id=1').fetchone()
    if not row or row['paused']: return []
    queued=[]
    for account in row['configuration']['connections']:
        if not account.get('enabled') or not account.get('credential_file'): continue
        catalog=(account.get('capabilities') or {}).get('modelCatalog') or {}
        try:
            fetched=datetime.fromisoformat(catalog.get('fetchedAt','').replace('Z','+00:00'))
            if (datetime.now(timezone.utc)-fetched).total_seconds()<86400: continue
        except (ValueError,TypeError): pass
        if db.execute("""SELECT 1 FROM account_tasks WHERE connection_id=%s AND kind='catalog'
            AND (state IN ('queued','running') OR created_at>now()-interval '1 day') LIMIT 1""",(account['id'],)).fetchone(): continue
        queued.append(task(db,account['id'],'catalog',{}))
    return queued


def identity_metadata(account):
    """Read display fields independently of model discovery; never infer identity."""
    if account['provider'] != 'openai' or account['access_type'] != 'subscription' or not account.get('credential_file'):
        return {}
    identity = openai_session_identity(account['credential_file'])
    patch = {'accountIdentityLookup': {
        'credentialFingerprintSuffix': account['capabilities'].get('credentialFingerprintSuffix'),
        'checkedAt': datetime.now(timezone.utc).isoformat()}}
    if identity.get('email'):
        patch['accountIdentity'] = identity
    return patch


def login_capabilities(account):
    patch = identity_metadata(account)
    try:
        discovered = catalog(account)
        identity = discovered.pop('accountIdentity', {})
        patch.update(discovered)
        if identity.get('email'):
            patch['accountIdentity'] = identity
    except Exception:
        # A connected account's display email must survive unavailable catalogs.
        pass
    return patch


def backfill_identities(db):
    """Repair existing metadata once per commissioned credential, without a call."""
    row = db.execute('SELECT * FROM settings WHERE id=1 FOR UPDATE').fetchone()
    if not row or row['paused']:
        return []
    changed = []
    for account in row['configuration'].get('connections', []):
        capabilities = account.get('capabilities', {})
        checked = capabilities.get('accountIdentityLookup')
        if (account['provider'] != 'openai' or account['access_type'] != 'subscription'
                or not account.get('credential_file')
                or (capabilities.get('accountIdentity') or {}).get('email')
                or isinstance(checked, dict) and checked.get('credentialFingerprintSuffix') == capabilities.get('credentialFingerprintSuffix')):
            continue
        capabilities.update(identity_metadata(account))
        account['capabilities'] = capabilities
        changed.append(account['id'])
        if len(changed) == 20:
            break
    if changed:
        save(db, row, row['configuration'])
    return changed


@router.post('/agent-connections')
async def create(request: Request):
    body = await request.json()
    with connect() as db:
        row = db.execute('SELECT * FROM settings WHERE id=1 FOR UPDATE').fetchone()
        configuration = row['configuration']
        # Native retries of the same request reuse the account, including after a lost response.
        identifier = (stable_id('provider-account',request.headers['x-engine-actor'],body['requestId'],
                                digest({k:v for k,v in body.items() if k not in ('requestId','expectedRevision')}))
                      if 'requestId' in body else uid())
        if any(a['id'] == identifier for a in configuration['connections']):
            return {'id': identifier}
        if 'expectedRevision' in body and row['revision'] != body['expectedRevision']:
            fail('settings_revision_changed',409)
        connection = {'id': identifier, 'name': body['name'], 'provider': body['provider'], 'access_type': body['accessType'],
                      'endpoint': body.get('endpoint'), 'credential_file': None, 'enabled': True, 'capabilities': {}}
        if body.get('apiKey'):
            path, suffix = store_credentials(identifier, {'apiKey': body['apiKey']})
            connection.update(credential_file=path)
            connection['capabilities'] = {'credentialFingerprintSuffix': suffix,
                                         'accountIdentity': {'email': body.get('accountEmail'), 'source': 'user'}}
        configuration['connections'].append(connection)
        save(db, row, configuration)
        if connection['credential_file']:
            task(db, identifier, 'catalog', {})
        audit(db, request.headers['x-engine-actor'], 'connection.created', identifier, {'provider': body['provider']})
    return {'id': identifier}


def switch_account(configuration, previous, replacement):
    """Switch preferences after the replacement has proved the configured model access."""
    if previous['id'] == replacement['id'] or not replacement['enabled'] or not replacement.get('credential_file'):
        fail('replacement_account_unavailable')
    if previous['provider'] != replacement['provider'] or previous['access_type'] != replacement['access_type']:
        fail('replacement_account_incompatible')
    def endpoint(account):
        return provider.endpoint(account['provider'], account['access_type'], account.get('endpoint'))
    if endpoint(previous) != endpoint(replacement):
        fail('replacement_account_incompatible')
    verified = [v for v in replacement['capabilities'].get('verifiedConfigurations', [])
                if v.get('vision') and v.get('nativeContract') == '2026-10-06.1']
    routes = configuration['routing']
    choices = [v for policy in routes['tasks'].values() for v in [policy['primary'], *policy['fallbacks']] if v]
    if not verified or any(not any(v['model'] == choice['model'] and v.get('reasoningSettings', {}) == choice.get('reasoningSettings', {})
                                   for v in verified) for choice in choices if previous['id'] in choice.get('accountPreferences', [])):
        fail('replacement_model_check_required')
    for choice in choices:
        ids = choice.get('accountPreferences', [])
        if previous['id'] in ids:
            choice['accountPreferences'] = list(dict.fromkeys(replacement['id'] if i == previous['id'] else i for i in ids))
    if routes.get('preferredAccountId') == previous['id']:
        routes['preferredAccountId'] = replacement['id']
    previous['enabled'] = False


@router.post('/agent-connections/{connection_id}/replace')
async def replace(connection_id: UUID, request: Request):
    body = await request.json()
    with connect() as db:
        row = db.execute('SELECT * FROM settings WHERE id=1 FOR UPDATE').fetchone()
        if row['revision'] != body['expectedRevision']:
            fail('settings_revision_changed')
        config = row['configuration']
        previous, replacement = lookup(config, connection_id), lookup(config, body['replacementId'])
        health = db.execute('SELECT state FROM connection_health WHERE connection_id=%s', (replacement['id'],)).fetchone()
        if health and health['state'] != 'available':
            fail('replacement_account_unavailable')
        switch_account(config, previous, replacement)
        db.execute("UPDATE account_tasks SET state='cancelled',public='{}',login_code=NULL WHERE connection_id=%s AND state='queued' AND kind<>'credential_cleanup'", (connection_id,))
        revision = save(db, row, config)
        audit(db, request.headers['x-engine-actor'], 'connection.replaced', connection_id, {'replacementId':replacement['id']})
    return {'id': str(connection_id), 'revision': revision}


@router.patch('/agent-connections/{connection_id}')
async def update(connection_id: UUID, request: Request):
    body = await request.json()
    if set(body) - {'name', 'enabled', 'accountEmail', 'expectedRevision'} or ('enabled' in body and type(body['enabled']) is not bool):
        fail('invalid_connection_change', 400)
    with connect() as db:
        row = db.execute('SELECT * FROM settings WHERE id=1 FOR UPDATE').fetchone()
        if 'expectedRevision' in body and body['expectedRevision'] != row['revision']:
            fail('settings_revision_changed')
        configuration = row['configuration']; account = lookup(configuration, connection_id)
        if 'name' in body:
            name = str(body['name']).strip()
            if not 1 <= len(name) <= 120:
                fail('invalid_connection_name', 400)
            account['name'] = name
        if 'enabled' in body:
            account['enabled'] = body['enabled']
            if not body['enabled']:
                db.execute("UPDATE account_tasks SET state='cancelled',public='{}',login_code=NULL WHERE connection_id=%s AND state='queued' AND kind<>'credential_cleanup'", (connection_id,))
        if 'accountEmail' in body:
            if account['access_type'] != 'api' or not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', body['accountEmail']):
                fail('invalid_account_identity', 400)
            account['capabilities']['accountIdentity'] = {'email': body['accountEmail'], 'source': 'user'}
        save(db, row, configuration)
        audit(db, request.headers['x-engine-actor'], 'connection.updated', connection_id, {'fields': list(body)})
    return {'id': str(connection_id)}


def remove_connection(db, connection_id, expected_revision, actor):
    row = db.execute('SELECT * FROM settings WHERE id=1 FOR UPDATE').fetchone()
    if expected_revision != row['revision']:
        fail('settings_revision_changed')
    config = row['configuration']; account = lookup(config, connection_id)
    directory = ROOT / str(UUID(str(connection_id)))
    # Only this connection's managed cache is disposable. Other commissioned
    # credential paths may be shared and remain under their owner's control.
    credential = account.get('credential_file')
    if credential and Path(credential) != directory / 'credentials.json':
        fail('connection_credential_not_managed', 409)
    if any(a['id'] != str(connection_id) and a.get('credential_file') and Path(a['credential_file']).is_relative_to(directory)
           for a in config['connections']):
        fail('connection_credential_shared', 409)
    if (directory.exists() or directory.is_symlink()) and (
            directory.resolve() != directory or not directory.is_dir() or directory.stat().st_uid != 0):
        fail('connection_credential_directory_invalid', 409)
    config['connections'].remove(account)
    routing = config.get('routing', {})
    if routing.get('preferredAccountId') == str(connection_id):
        routing['preferredAccountId'] = None
    for policy in routing.get('tasks', {}).values():
        for choice in [policy.get('primary'), *policy.get('fallbacks', [])]:
            if choice:
                choice['accountPreferences'] = [value for value in choice.get('accountPreferences', []) if value != str(connection_id)]
    db.execute("""UPDATE account_tasks SET state=CASE WHEN state IN ('queued','running','awaiting_user')
        THEN 'cancelled' ELSE state END,public='{}',login_code=NULL WHERE connection_id=%s""", (connection_id,))
    cleanup = task(db, connection_id, 'credential_cleanup', {})
    revision = save(db, row, config)
    audit(db, actor, 'connection.removed', connection_id, {'credentialCleanupTask': cleanup,
        'historyPreserved': True, 'routingPreferencesRemoved': True})
    return {'id': str(connection_id), 'state': 'removed', 'revision': revision}


@router.delete('/agent-connections/{connection_id}')
async def remove(connection_id: UUID, request: Request):
    body = await request.json()
    if body.get('confirmConnectionId') != str(connection_id):
        fail('connection_confirmation_required', 400)
    with connect() as db:
        return remove_connection(db, connection_id, body.get('expectedRevision'), request.headers['x-engine-actor'])


def cleanup_credentials(identifier):
    """Drain existing official clients before deleting their exact private cache."""
    with connect() as db:
        settings = db.execute('SELECT * FROM settings WHERE id=1 FOR UPDATE').fetchone()
        row = db.execute('SELECT * FROM account_tasks WHERE id=%s FOR UPDATE', (identifier,)).fetchone()
        if row['state'] == 'succeeded':
            return
        connection_id = row['connection_id']
        if any(a['id'] == str(connection_id) for a in settings['configuration']['connections']):
            raise RuntimeError('credential_cleanup_connection_present')
        busy = db.execute("""SELECT 1 FROM agent_attempts WHERE connection_id=%s AND state='running'
            UNION ALL SELECT 1 FROM account_tasks t JOIN dbos.workflow_status w ON w.workflow_uuid='account:'||t.id::text
            WHERE t.connection_id=%s AND t.id<>%s AND w.status='PENDING' LIMIT 1""", (connection_id, connection_id, identifier)).fetchone()
        if busy:
            return 5
        directory = ROOT / str(connection_id)
        if directory.exists() or directory.is_symlink():
            if directory.resolve() != directory or directory.stat().st_uid != 0:
                raise RuntimeError('credential_cleanup_directory_invalid')
            shutil.rmtree(directory)
        db.execute("UPDATE account_tasks SET state='succeeded',error_code=NULL,public='{}',login_code=NULL WHERE id=%s", (identifier,))
        audit(db, None, 'connection.credentials_removed', connection_id, {'cleanupTask': str(identifier)})


@router.post('/agent-connections/{connection_id}/disconnect')
async def disconnect(connection_id: UUID, request: Request):
    body = await request.json()
    with connect() as db:
        row = db.execute('SELECT * FROM settings WHERE id=1 FOR UPDATE').fetchone()
        if body.get('expectedRevision') != row['revision']:
            fail('settings_revision_changed')
        config = row['configuration']; account = lookup(config, connection_id)
        account['enabled'] = False
        account['credential_file'] = None
        account['capabilities']['archivedAt'] = datetime.now(timezone.utc).isoformat()
        revision = save(db, row, config)
        db.execute("UPDATE account_tasks SET state='cancelled' WHERE connection_id=%s AND state IN ('queued','running','awaiting_user')", (connection_id,))
        audit(db, request.headers['x-engine-actor'], 'connection.disconnected', connection_id, {})
    return {'id': str(connection_id), 'state': 'disconnected', 'revision': revision}


@router.post('/agent-connections/{connection_id}/test')
async def check(connection_id: UUID, request: Request):
    body = await request.json()
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,159}', str(body.get('model', ''))):
        fail('invalid_model', 400)
    with connect() as db:
        account = lookup(db.execute('SELECT configuration FROM settings WHERE id=1').fetchone()['configuration'], connection_id)
        request_id = body.pop('requestId',None)
        identifier = None
        if request_id:
            from .connection_health import generation
            identifier = stable_id('provider-test',request.headers['x-engine-actor'],str(connection_id),request_id,digest(body))
            body['credentialGeneration'] = generation(account)
        identifier = task(db, connection_id, 'test', body, identifier=identifier)
    return {'testId': identifier, 'state': 'queued', 'model': body['model'], 'errorCode': None}


@router.get('/agent-connections/{connection_id}/tests/{test_id}')
def check_status(connection_id: UUID, test_id: UUID):
    with connect() as db:
        row = db.execute('SELECT * FROM account_tasks WHERE id=%s AND connection_id=%s', (test_id, connection_id)).fetchone()
        if not row:
            fail('test_not_found', 404)
    return {'testId': str(row['id']), 'model': row['input']['model'], 'reasoningSettings': row['input'].get('reasoningSettings', {}),
            'state': row['state'], 'errorCode': row['error_code'], 'createdAt': row['created_at'].isoformat()}


@router.post('/agent-connections/{connection_id}/model-catalog/refresh')
def refresh(connection_id: UUID):
    with connect() as db:
        lookup(db.execute('SELECT configuration FROM settings WHERE id=1').fetchone()['configuration'], connection_id)
        task(db, connection_id, 'catalog', {})
    return {'state': 'refreshing', 'modelCount': 0, 'errorCode': None}


@router.post('/agent-connections/{connection_id}/login')
def login(connection_id: UUID):
    with connect() as db:
        row = db.execute('SELECT * FROM settings WHERE id=1 FOR UPDATE').fetchone()
        account = lookup(row['configuration'], connection_id)
        if account['access_type'] != 'subscription':
            fail('subscription_login_required', 400)
        prior = db.execute("SELECT id FROM account_tasks WHERE connection_id=%s AND kind='login' AND state IN ('queued','running','awaiting_user') ORDER BY created_at DESC LIMIT 1", (connection_id,)).fetchone()
        identifier = str(prior['id']) if prior else task(db, connection_id, 'login', {})
    return {'state': 'queued', 'sessionId': identifier}


@router.get('/agent-connections/{connection_id}/login')
def login_status(connection_id: UUID):
    with connect() as db:
        row = db.execute("SELECT * FROM account_tasks WHERE connection_id=%s AND kind='login' ORDER BY created_at DESC LIMIT 1", (connection_id,)).fetchone()
    return {'state': row['state'] if row else 'idle', 'sessionId': str(row['id']) if row else None,
            'verificationUri': row['public'].get('verificationUri') if row else None, 'userCode': row['public'].get('userCode') if row else None,
            'needsCode': row['public'].get('needsCode', False) if row else False, 'errorCode': row['error_code'] if row else None}


@router.post('/agent-connections/{connection_id}/login/code')
async def login_code(connection_id: UUID, request: Request):
    body = await request.json(); code = body.get('code', '')
    if not isinstance(code, str) or not 1 <= len(code) <= 4096 or '\n' in code or '\r' in code:
        fail('invalid_login_code', 400)
    with connect() as db:
        if not db.execute("UPDATE account_tasks SET login_code=%s WHERE connection_id=%s AND kind='login' AND state='awaiting_user' RETURNING id", (code, connection_id)).fetchone():
            fail('login_not_waiting')
    return {'state': 'awaiting_user'}


@router.post('/agent-connections/{connection_id}/login/{session_id}/cancel')
def cancel_login(connection_id: UUID, session_id: UUID):
    with connect() as db:
        db.execute("UPDATE account_tasks SET state='cancelled',public='{}',login_code=NULL WHERE id=%s AND connection_id=%s AND kind='login'", (session_id, connection_id))
    return {'state': 'cancelled'}


def catalog(account):
    registry = json.loads(Path('/app/providerRegistry.json').read_text())
    identity = {}
    if account['access_type'] == 'subscription':
        if account['provider'] == 'openai':
            entries = openai_subscription_catalog(account['credential_file'], identity); source = 'subscription_client'
        else:
            entries = [{'model': model, 'displayName': model, 'suggested': True} for model in registry['suggestedModels'].get(account['provider'], [])]
            source = 'provider_documentation'
    else:
        key = load_credential(account['credential_file']).get('apiKey', '') if account.get('credential_file') else ''
        endpoint = account.get('endpoint') or registry['providers'][account['provider']]['endpoint']
        headers = {'Authorization': 'Bearer ' + key} if key else {}
        if account['provider'] == 'anthropic': headers = {'x-api-key': key, 'anthropic-version': '2023-06-01'}
        if account['provider'] == 'google': headers = {'x-goog-api-key': key}
        with httpx.Client(timeout=20, follow_redirects=False) as client:
            with client.stream('GET', endpoint.rstrip('/') + ('/v1/models' if account['provider'] == 'cohere' else '/models'), headers=headers) as response:
                response.raise_for_status(); chunks = bytearray()
                for chunk in response.iter_bytes():
                    chunks.extend(chunk)
                    if len(chunks) > 1024 * 1024: raise RuntimeError('catalog_too_large')
                value = json.loads(chunks)
        items = value.get('data') or value.get('models') or []
        if account['provider'] == 'openai':
            items = openai_agent_catalog(items)
        entries = catalog_entries(items, google=account['provider'] == 'google')
        source = 'compatible_api' if account['provider'] == 'compatible' else 'provider_api'
    if not entries:
        raise RuntimeError('catalog_unavailable')
    result = {'models': [item['model'] for item in entries], 'modelCatalog': {'models': [item['model'] for item in entries],
        'entries': entries, 'fetchedAt': datetime.now(timezone.utc).isoformat(), 'stale': False, 'errorCode': None, 'source': source}}
    from .model_roster import enrich_catalog
    enrich_catalog(account['provider'],result['modelCatalog'],(account.get('capabilities') or {}).get('modelCatalog'))
    if identity: result['accountIdentity'] = identity
    return result


class AccountTaskError(RuntimeError):
    def __init__(self, code):
        super().__init__(code)
        self.error_code = code


def anthropic_account(home, deadline):
    """The official client records its signed-in account beside its config."""
    config = home / '.claude.json'
    while time.monotonic() < deadline:
        try:
            account = json.loads(config.read_text()).get('oauthAccount') or {}
        except (OSError, ValueError):
            account = {}
        if isinstance(account.get('accountUuid'), str) and account['accountUuid']:
            return account
        time.sleep(0.5)
    raise AccountTaskError('provider_identity_unavailable')


def official_login(identifier, account):
    child = codex_child_process_config(); process = None; master = None
    with disposable_codex_directory(prefix='engine-login-') as workspace:
        workspace.chmod(0o711); home = workspace / 'home'; home.mkdir(mode=0o700); os.chown(home, child.uid, child.gid)
        environment = {**child.environment, 'HOME': str(home), 'NO_BROWSER': 'true', 'TERM': 'xterm',
                       'GROK_HOME': str(home / '.grok'), 'GROK_DISABLE_AUTOUPDATER': '1'}
        provider_name = account['provider']
        args, cache = {'openai': (['codex', 'login', '--device-auth'], home / '.codex/auth.json'),
                       'anthropic': (['claude', 'auth', 'login'], home / '.claude/.credentials.json'),
                       'google': (['gemini'], home / '.gemini/oauth_creds.json'),
                       'xai': (['grok', 'login', '--device-auth', '--leader-socket', str(home / '.grok/leader.sock')],
                               home / '.grok/auth.json')}[provider_name]
        try:
            master, slave = pty.openpty()
            try:
                process = subprocess.Popen(args, stdin=slave, stdout=slave, stderr=slave, cwd=home, start_new_session=True,
                                           **{**codex_popen_kwargs(child), 'env': environment})
            except FileNotFoundError:
                os.close(slave)
                raise AccountTaskError('provider_client_unavailable') from None
            os.close(slave); deadline = time.monotonic() + 480; output = ''; selected = False
            while time.monotonic() < deadline:
                with connect() as db:
                    current = db.execute('SELECT * FROM account_tasks WHERE id=%s FOR UPDATE', (identifier,)).fetchone()
                    if current['state'] == 'cancelled': return None
                    if current['login_code']:
                        os.write(master, (current['login_code'] + '\n').encode())
                        db.execute('UPDATE account_tasks SET login_code=NULL WHERE id=%s', (identifier,))
                if select.select([master], [], [], 1)[0]:
                    try: chunk = os.read(master, 8192)
                    except OSError: chunk = b''
                    output = ANSI.sub('', output + chunk.decode(errors='replace'))[-32768:]
                    public = {}
                    for uri in LINK.findall(output):
                        uri = uri.rstrip(').,'); parsed = urlsplit(uri)
                        if parsed.hostname in LOGIN_HOSTS[provider_name] and 'access_token' not in parsed.query:
                            public = {'verificationUri': uri, 'needsCode': provider_name != 'openai'}
                    if provider_name == 'openai':
                        code = re.search(r'\b[A-Z0-9]{4}-[A-Z0-9]{5}\b', output)
                        if code: public.update(userCode=code.group(), needsCode=False)
                    if provider_name == 'xai' and public:
                        # The device URL already carries the code; the user only confirms it.
                        code = re.search(r'\b[A-Z0-9]{4}-[A-Z0-9]{4}\b', output)
                        public.update(needsCode=False, **({'userCode': code.group()} if code else {}))
                    if public:
                        with connect() as db:
                            db.execute("UPDATE account_tasks SET state='awaiting_user',public=%s WHERE id=%s AND state<>'cancelled'", (Jsonb(public), identifier))
                    if provider_name == 'google' and not selected and 'Login with Google' in output:
                        os.write(master, b'\r'); selected = True
                if cache.exists() and cache.stat().st_size:
                    try: value = json.loads(cache.read_text())
                    except ValueError: continue  # the client is still writing it
                    valid = (provider_name == 'openai' and value.get('auth_mode') == 'chatgpt' and value.get('tokens', {}).get('refresh_token') or
                             provider_name == 'anthropic' and value.get('claudeAiOauth', {}).get('refreshToken') or
                             provider_name == 'google' and value.get('refresh_token') or
                             provider_name == 'xai' and xai_account(value).get('refresh_token'))
                    if valid and provider_name == 'xai':
                        signed_in = xai_account(value)
                        if not signed_in.get('user_id'):
                            raise AccountTaskError('provider_identity_unavailable')
                        return (*store_credentials(account['id'], value), public_identity({'email': signed_in.get('email')}))
                    if valid and provider_name == 'anthropic':
                        # Its tokens are opaque and rotate on refresh; keep the
                        # stable account UUID so refreshes stay bound to it.
                        signed_in = anthropic_account(home, min(deadline, time.monotonic() + 15))
                        value['accountUuid'] = signed_in['accountUuid']
                        identity = public_identity({'email': signed_in.get('emailAddress'),
                                                    'planType': value['claudeAiOauth'].get('subscriptionType')})
                        return (*store_credentials(account['id'], value), identity)
                    if valid: return (*store_credentials(account['id'], value), None)
                if process.poll() is not None: raise AccountTaskError('provider_login_failed')
            if provider_name == 'xai' and cache.exists() and cache.stat().st_size:
                try: raise AccountTaskError(xai_login_shape(json.loads(cache.read_text())))
                except ValueError: raise AccountTaskError('provider_login_credential_unreadable') from None
            raise AccountTaskError('provider_login_expired')
        finally:
            if process and process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL); process.wait(timeout=10)
            if master is not None: os.close(master)
            require_child_uid_reaped(child)


CHECK_WAIT_SECONDS = 1800


@DBOS.step()
def run_account(identifier):
    from . import connection_health
    with connect() as db:
        row = db.execute('SELECT * FROM account_tasks WHERE id=%s', (identifier,)).fetchone()
        if row['state'] in ('connected', 'succeeded', 'cancelled'): return
        cleanup = row['kind'] == 'credential_cleanup'
    if cleanup:
        try:
            return cleanup_credentials(identifier)
        except OSError:
            with connect() as db:
                db.execute("UPDATE account_tasks SET error_code='credential_cleanup_unavailable' WHERE id=%s", (identifier,))
            return 30
    with connect() as db:
        settings = db.execute('SELECT * FROM settings WHERE id=1').fetchone()
        # Removal can commit between dispatch and this step's first read.
        if not any(a['id'] == str(row['connection_id']) for a in settings['configuration']['connections']):
            return
        account = lookup(settings['configuration'], row['connection_id'])
        probe = connection_health.snapshot(db,account) if row['kind']=='test' else None
        if not db.execute("UPDATE account_tasks SET state='running',error_code=NULL,public='{}' WHERE id=%s AND state<>'cancelled' RETURNING id", (identifier,)).fetchone():
            return
    try:
        patch = {}; credential = None; quota = None
        if row['kind'] == 'login':
            credential = official_login(identifier, account)
            if credential is None: return
            account['credential_file'] = credential[0]
            account['capabilities']['credentialFingerprintSuffix'] = credential[1]
            patch = {**login_capabilities(account), 'credentialFingerprintSuffix': credential[1]}
            if credential[2] and credential[2].get('email'):
                patch['accountIdentity'] = credential[2]
        elif row['kind'] == 'catalog':
            patch = catalog(account)
        elif row['kind'] == 'quota':
            quota = openai_subscription_rate_limits(account['credential_file'])
            # A reset earned, or an exhaustion missed, while this account was cooling down.
            from .account_health import redeem_usage_reset
            try:
                if redeem_usage_reset(account, quota):
                    quota = openai_subscription_rate_limits(account['credential_file'])
            except Exception:
                pass  # Keep the read: the account simply waits for its normal reset.
        else:
            config = settings['configuration']; body = row['input']
            if body.get('credentialGeneration',connection_health.generation(account)) != connection_health.generation(account):
                raise RuntimeError('credential_generation_changed')
            config['routing']['tasks']['topo_verification'] = {'primary': {'provider': account['provider'], 'accessType': account['access_type'],
                'model': body['model'], 'endpoint': account.get('endpoint'), 'reasoningSettings': body.get('reasoningSettings', {}), 'accountPreferences': [account['id']]}, 'fallbacks': []}
            # A check answers for this account even while it is switched off for ordinary work.
            config['connections'] = [{**account, 'enabled': True}]
            image = None
            expected={'ok':True}
            prompt='Return {"ok":true}.'
            schema={'type':'object','additionalProperties':False,'required':['ok'],'properties':{'ok':{'type':'boolean'}}}
            if body.get('needsVision'):
                import io
                from PIL import Image, ImageDraw
                from . import blobs
                # Stable across replay of this random task UUID; the expected
                # answer is present only in the image, never in the prompt.
                code=str(100000+int(hashlib.sha256(str(identifier).encode()).hexdigest(),16)%900000)
                expected={'code':code};prompt='Read the six-digit code in the attached image and return it as code.'
                schema={'type':'object','additionalProperties':False,'required':['code'],'properties':{'code':{'type':'string'}}}
                canvas = Image.new('RGB', (320, 160), 'white'); ImageDraw.Draw(canvas).text((48,58),code,fill='black',font_size=42)
                output = io.BytesIO(); canvas.save(output, format='PNG'); image = blobs.put(output.getvalue())
            result = provider.invoke('topo_verification',prompt,schema,identifier,0,settings,image,
                health_probe=probe if image else None)
            if result['output'] != expected: raise RuntimeError('model_access_check_failed')
            # Repeated checks refresh one entry rather than growing the list.
            others = [item for item in account['capabilities'].get('verifiedConfigurations', []) if (item.get('model'), item.get('reasoningSettings'), bool(item.get('vision')))
                      != (body['model'], body.get('reasoningSettings', {}), bool(body.get('needsVision')))]
            patch = {'testedModels': list(set(account['capabilities'].get('testedModels', []) + [body['model']])),
                'verifiedConfigurations': others + [{'model': body['model'],
                'reasoningSettings': body.get('reasoningSettings', {}), 'vision': bool(body.get('needsVision')),
                'nativeContract':'2026-10-06.1','verifiedAt': datetime.now(timezone.utc).isoformat()}]}
        with connect() as db:
            current = db.execute('SELECT * FROM settings WHERE id=1 FOR UPDATE').fetchone(); config = current['configuration']
            if db.execute('SELECT state FROM account_tasks WHERE id=%s FOR UPDATE', (identifier,)).fetchone()['state'] == 'cancelled':
                return
            target = lookup(config, row['connection_id'])
            if credential:
                target = finish_login(db, config, target, credential, patch)
                connection_health.credentials_changed(db,target,config)
            else:
                if connection_health.generation(target) != connection_health.generation(account):
                    raise RuntimeError('credential_generation_changed')
                target['capabilities'].update(patch)
                if row['kind']=='test' and row['input'].get('needsVision'):
                    if not connection_health.verified(db,target,probe):raise RuntimeError('credential_verification_superseded')
            if quota is not None:
                from .account_health import apply_quota_snapshot
                apply_quota_snapshot(db, target, row['input'], quota)
            save(db, current, config)
            db.execute("UPDATE account_tasks SET state=%s,public='{}',login_code=NULL WHERE id=%s AND state<>'cancelled'", ('connected' if credential else 'succeeded', identifier))
    except Exception as error:
        # A fixed code naming the failure class; never the message, which may quote provider output.
        code = getattr(error, 'error_code', None) or 'provider_account_' + re.sub(r'[^a-z0-9]+', '_', type(error).__name__.lower())
        from .provider_admission import WAIT
        if code == WAIT and row['kind'] == 'test':
            # The account is busy with other work: keep this check's place in the
            # admission queue and answer on its turn (2026-11-16: two checks failed
            # outright the moment ordinary work resumed on the same subscription).
            with connect() as db:
                waiting = db.execute('''UPDATE account_tasks SET state='queued',error_code=%s WHERE id=%s AND state='running'
                    AND created_at>now()-%s::int*interval '1 second' RETURNING id''', (code, identifier, CHECK_WAIT_SECONDS)).fetchone()
            if waiting:
                return max(1, int(getattr(error, 'retry_after', 5)))
        with connect() as db:
            db.execute("UPDATE account_tasks SET state='failed',error_code=%s,public='{}',login_code=NULL WHERE id=%s AND state<>'cancelled'", (code, identifier))


@DBOS.workflow(name='account', max_recovery_attempts=None)
def account_workflow(identifier: str):
    while delay := run_account(identifier):
        DBOS.sleep(delay)
