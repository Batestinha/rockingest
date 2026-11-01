"""Tell people when a provider account they follow needs signing in again.

Each user chooses, per provider account, whether to be told by email and/or
WhatsApp (connection_notification_preferences). Maintenance queues one notice
per subscriber for each lost sign-in (one per credential generation) and hands
it to the platform, which owns contact details and delivery. Rockingest never
stores an email address or phone number.
"""
import os
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from psycopg.types.json import Jsonb

from .db import audit, connect

router = APIRouter()
CHANNELS = ('email', 'whatsapp')
# Delivery retries back off up to this many minutes; a notice never blocks work.
MAX_BACKOFF_MINUTES = 360
DELIVER_BATCH = 10


def preference(db, connection_id, user_id):
    row = db.execute('''SELECT email,whatsapp FROM connection_notification_preferences
        WHERE connection_id=%s AND user_id=%s''', (connection_id, user_id)).fetchone()
    return {'email': bool(row and row['email']), 'whatsapp': bool(row and row['whatsapp'])}


def known_connection(db, connection_id):
    settings = db.execute('SELECT configuration FROM settings WHERE id=1').fetchone()
    for account in (settings or {}).get('configuration', {}).get('connections', []):
        if account['id'] == str(connection_id):
            return account
    raise HTTPException(404, {'error': 'connection_not_found', 'message': 'This provider account no longer exists.'})


@router.get('/agent-connections/{connection_id}/notifications')
def get_preference(connection_id: UUID, request: Request):
    with connect() as db:
        known_connection(db, connection_id)
        return preference(db, connection_id, request.headers['x-engine-actor'])


@router.put('/agent-connections/{connection_id}/notifications')
async def put_preference(connection_id: UUID, request: Request):
    body = await request.json()
    if not isinstance(body, dict) or set(body) != set(CHANNELS) or not all(isinstance(body[c], bool) for c in CHANNELS):
        raise HTTPException(400, {'error': 'invalid_notification_preference', 'message': 'Choose email and WhatsApp on or off.'})
    actor = request.headers['x-engine-actor']
    with connect() as db:
        known_connection(db, connection_id)
        db.execute('''INSERT INTO connection_notification_preferences(connection_id,user_id,email,whatsapp)
            VALUES(%s,%s,%s,%s) ON CONFLICT(connection_id,user_id) DO UPDATE SET email=excluded.email,
            whatsapp=excluded.whatsapp,updated_at=now()''', (connection_id, actor, body['email'], body['whatsapp']))
        audit(db, actor, 'connection.notifications_updated', connection_id, body)
        return preference(db, connection_id, actor)


def enqueue_due(db):
    """One notice per subscriber per lost sign-in, including sign-ins lost before they subscribed."""
    rows = db.execute("""INSERT INTO connection_notifications(id,connection_id,user_id,channels,reason,credential_generation)
        SELECT gen_random_uuid(),h.connection_id,p.user_id,
            array_remove(ARRAY[CASE WHEN p.email THEN 'email' END,CASE WHEN p.whatsapp THEN 'whatsapp' END],NULL),
            coalesce(h.reason,'reauth_required'),h.credential_generation||':'||h.revision
        FROM connection_health h JOIN connection_notification_preferences p ON p.connection_id=h.connection_id
        WHERE h.state='reauth_required' AND (p.email OR p.whatsapp)
        ON CONFLICT(connection_id,user_id,credential_generation) DO NOTHING RETURNING id""").fetchall()
    return [str(r['id']) for r in rows]


def configured():
    """Delivery needs the platform route and a Rockingest service identity (client credentials).

    ENGINE_NOTIFY_URL: platform-api internal route; ENGINE_NOTIFY_TOKEN_URL: Keycloak token
    endpoint; ENGINE_NOTIFY_CLIENT_ID and ENGINE_NOTIFY_CLIENT_SECRET_FILE: the service client.
    Until all are present, notices queue and nothing is sent.
    """
    names = ('ENGINE_NOTIFY_URL', 'ENGINE_NOTIFY_TOKEN_URL', 'ENGINE_NOTIFY_CLIENT_ID', 'ENGINE_NOTIFY_CLIENT_SECRET_FILE')
    values = [os.environ.get(name) for name in names]
    if not all(values) or not Path(values[3]).is_file():
        return None
    return {'url': values[0], 'tokenUrl': values[1], 'clientId': values[2], 'secret': Path(values[3]).read_text().strip()}


def service_token(client, target):
    response = client.post(target['tokenUrl'], data={'grant_type': 'client_credentials', 'client_id': target['clientId'],
                                                     'client_secret': target['secret']})
    if response.status_code >= 400:
        raise RuntimeError('notify_token_%d' % response.status_code)
    return response.json()['access_token']


def send(target, notice, account):
    import httpx
    payload = {'schemaVersion': 1, 'purpose': 'provider_sign_in_required', 'app': 'rockingest',
               'userId': str(notice['user_id']), 'channels': sorted(notice['channels']),
               'providerName': PROVIDER_NAMES.get(account['provider'], account['provider']),
               'accountName': str(account.get('name') or '')[:60]}
    # The public token endpoint sits behind Cloudflare, which refuses default
    # library user agents (2026-11-01: python-urllib got 403).
    with httpx.Client(timeout=20, follow_redirects=False, headers={'User-Agent': 'rockingest-engine/1'}) as client:
        token = service_token(client, target)
        response = client.post(target['url'], json=payload, headers={'Authorization': 'Bearer ' + token,
                                                                     'Idempotency-Key': str(notice['id'])})
    if response.status_code >= 400:
        raise RuntimeError('notify_http_%d' % response.status_code)
    result = response.json()
    return {channel: str(result.get(channel, 'unknown'))[:40] for channel in notice['channels']}


PROVIDER_NAMES = {'anthropic': 'Claude', 'openai': 'OpenAI', 'xai': 'Grok', 'google': 'Gemini'}


def deliver(db, transport=send):
    """Hand due notices to the platform; failures retry with backoff and never block work."""
    target = configured() if transport is send else {'test': True}
    if not target:
        return []
    settings = db.execute('SELECT configuration FROM settings WHERE id=1').fetchone()
    accounts = {a['id']: a for a in (settings or {}).get('configuration', {}).get('connections', [])}
    notices = db.execute('''SELECT * FROM connection_notifications WHERE sent_at IS NULL AND cancelled_at IS NULL
        AND next_attempt_at<=now() ORDER BY created_at LIMIT %s FOR UPDATE SKIP LOCKED''', (DELIVER_BATCH,)).fetchall()
    delivered = []
    for notice in notices:
        account = accounts.get(str(notice['connection_id']))
        health = db.execute('SELECT state FROM connection_health WHERE connection_id=%s', (notice['connection_id'],)).fetchone()
        if not account or not health or health['state'] != 'reauth_required':
            # Signed in again (or removed) before delivery: nothing to tell.
            db.execute('UPDATE connection_notifications SET cancelled_at=now() WHERE id=%s', (notice['id'],))
            continue
        try:
            outcome = transport(target, notice, account)
        except Exception as error:
            code = str(error)[:60] if str(error).startswith('notify_') else type(error).__name__
            db.execute('''UPDATE connection_notifications SET attempts=attempts+1,last_error=%s,
                next_attempt_at=now()+make_interval(mins=>least(%s,power(2,attempts)::int)) WHERE id=%s''',
                       (code, MAX_BACKOFF_MINUTES, notice['id']))
            continue
        db.execute('UPDATE connection_notifications SET sent_at=now(),outcome=%s,attempts=attempts+1 WHERE id=%s',
                   (Jsonb(outcome), notice['id']))
        audit(db, None, 'connection.sign_in_notice_sent', str(notice['connection_id']),
              {'userId': str(notice['user_id']), 'channels': list(notice['channels']), 'outcome': outcome})
        delivered.append(str(notice['id']))
    return delivered


def maintain(db):
    # Notices are best effort: a delivery defect must never stop maintenance.
    try:
        with db.transaction():
            enqueue_due(db)
            deliver(db)
    except Exception as error:
        import logging
        logging.getLogger(__name__).warning('sign-in notices unavailable: %s', type(error).__name__)
