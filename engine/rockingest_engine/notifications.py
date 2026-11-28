"""Tell people when a provider account needs signing in again, or no AI route is left.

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


def notice_update(body):
    if not isinstance(body, dict):
        raise HTTPException(400, {'error':'invalid_notification_preference'})
    value = {k:v for k,v in body.items() if k != 'expected'}
    expected = body.get('expected')
    for choices in [value, *([expected] if 'expected' in body else [])]:
        if not isinstance(choices, dict) or set(choices) != set(CHANNELS) or any(type(v) is not bool for v in choices.values()):
            raise HTTPException(400, {'error':'invalid_notification_preference','message':'Choose email and WhatsApp on or off.'})
    return value, expected


def notice_changed(current, requested, expected):
    if requested == current:
        return False
    if expected is not None and expected != current:
        raise HTTPException(409, {'error':'notification_preference_changed'})
    return True


@router.get('/agent-connections/{connection_id}/notifications')
def get_preference(connection_id: UUID, request: Request):
    with connect() as db:
        known_connection(db, connection_id)
        return preference(db, connection_id, request.headers['x-engine-actor'])


@router.put('/agent-connections/{connection_id}/notifications')
async def put_preference(connection_id: UUID, request: Request):
    body, expected = notice_update(await request.json())
    actor = request.headers['x-engine-actor']
    with connect() as db:
        known_connection(db, connection_id)
        db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('notice:'+str(connection_id)+':'+actor,))
        current = preference(db,connection_id,actor)
        if not notice_changed(current,body,expected):
            return current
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
    """Delivery needs the platform route and the machine token shared with platform-api.

    ENGINE_NOTIFY_URL: platform-api internal route. ENGINE_NOTIFY_TOKEN_FILE: a
    root-only 32-byte base64url token, the same bytes platform-api checks.
    Until both are present, notices queue and nothing is sent.
    """
    url, token = os.environ.get('ENGINE_NOTIFY_URL'), os.environ.get('ENGINE_NOTIFY_TOKEN_FILE')
    if not url or not token or not Path(token).is_file():
        return None
    return {'url': url, 'token': Path(token).read_text().strip()}


def send(target, notice, account):
    import httpx
    payload = {'schemaVersion': 1, 'purpose': 'provider_sign_in_required', 'app': 'rockingest',
               'userId': str(notice['user_id']), 'channels': sorted(notice['channels']),
               'providerName': PROVIDER_NAMES.get(account['provider'], account['provider']),
               'accountName': str(account.get('name') or '')[:60]}
    with httpx.Client(timeout=20, follow_redirects=False, headers={'User-Agent': 'rockingest-engine/1'}) as client:
        response = client.post(target['url'], json=payload, headers={'Authorization': 'Bearer ' + target['token'],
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


# ---- No suitable AI agent -------------------------------------------------

TOPIC = 'ai_agent_unavailable'
TASKS = ('topo_extraction', 'topo_verification', 'runtime_review', 'candidate_review',
         'fact_correction', 'parser_repair', 'targeted_repair')


def current_digest(db):
    from .completion_policy import routing_digest
    settings = db.execute('SELECT configuration FROM settings WHERE id=1').fetchone()
    return routing_digest(db, settings['configuration']) if settings else None


def record_route_gap(db, task):
    """Real work found no usable AI route for this task under the current routing."""
    if task not in TASKS:
        return False
    digest = current_digest(db)
    if not digest:
        return False
    return bool(db.execute('''INSERT INTO route_gaps(task,routing_digest) VALUES(%s,%s)
        ON CONFLICT DO NOTHING RETURNING task''', (task, digest)).fetchone())


def workspace_preference(db, user_id):
    row = db.execute('''SELECT email,whatsapp FROM workspace_notification_preferences
        WHERE user_id=%s AND topic=%s''', (user_id, TOPIC)).fetchone()
    return {'email': bool(row and row['email']), 'whatsapp': bool(row and row['whatsapp'])}


@router.get('/notification-preferences/ai-agent-unavailable')
def get_workspace_preference(request: Request):
    with connect() as db:
        return workspace_preference(db, request.headers['x-engine-actor'])


@router.put('/notification-preferences/ai-agent-unavailable')
async def put_workspace_preference(request: Request):
    body, expected = notice_update(await request.json())
    actor = request.headers['x-engine-actor']
    with connect() as db:
        db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('notice:'+TOPIC+':'+actor,))
        current = workspace_preference(db,actor)
        if not notice_changed(current,body,expected):
            return current
        db.execute('''INSERT INTO workspace_notification_preferences(user_id,topic,email,whatsapp) VALUES(%s,%s,%s,%s)
            ON CONFLICT(user_id,topic) DO UPDATE SET email=excluded.email,whatsapp=excluded.whatsapp,updated_at=now()''',
                   (actor, TOPIC, body['email'], body['whatsapp']))
        audit(db, actor, 'workspace.notifications_updated', None, {'topic': TOPIC, **body})
        return workspace_preference(db, actor)


def enqueue_gaps(db, digest):
    """One notice per subscriber per task gap under the current routing."""
    rows = db.execute("""INSERT INTO agent_unavailable_notices(id,user_id,task,routing_digest,channels)
        SELECT gen_random_uuid(),p.user_id,g.task,g.routing_digest,
            array_remove(ARRAY[CASE WHEN p.email THEN 'email' END,CASE WHEN p.whatsapp THEN 'whatsapp' END],NULL)
        FROM route_gaps g JOIN workspace_notification_preferences p ON p.topic=%s AND (p.email OR p.whatsapp)
        WHERE g.routing_digest=%s
        ON CONFLICT(user_id,task,routing_digest) DO NOTHING RETURNING id""", (TOPIC, digest)).fetchall()
    return [str(r['id']) for r in rows]


def send_gap(target, notice):
    import httpx
    payload = {'schemaVersion': 1, 'purpose': TOPIC, 'app': 'rockingest', 'userId': str(notice['user_id']),
               'channels': sorted(notice['channels']), 'task': notice['task']}
    with httpx.Client(timeout=20, follow_redirects=False, headers={'User-Agent': 'rockingest-engine/1'}) as client:
        response = client.post(target['url'], json=payload, headers={'Authorization': 'Bearer ' + target['token'],
                                                                     'Idempotency-Key': str(notice['id'])})
    if response.status_code >= 400:
        raise RuntimeError('notify_http_%d' % response.status_code)
    result = response.json()
    return {channel: str(result.get(channel, 'unknown'))[:40] for channel in notice['channels']}


def deliver_gaps(db, digest, transport=send_gap):
    """Hand due gap notices to the platform; cancel those whose routing has since changed."""
    target = configured() if transport is send_gap else {'test': True}
    if not target:
        return []
    notices = db.execute('''SELECT * FROM agent_unavailable_notices WHERE sent_at IS NULL AND cancelled_at IS NULL
        AND next_attempt_at<=now() ORDER BY created_at LIMIT %s FOR UPDATE SKIP LOCKED''', (DELIVER_BATCH,)).fetchall()
    delivered = []
    for notice in notices:
        if notice['routing_digest'] != digest:
            # A sign-in, a passed check or a routing edit happened before delivery.
            db.execute('UPDATE agent_unavailable_notices SET cancelled_at=now() WHERE id=%s', (notice['id'],))
            continue
        try:
            outcome = transport(target, notice)
        except Exception as error:
            code = str(error)[:60] if str(error).startswith('notify_') else type(error).__name__
            db.execute('''UPDATE agent_unavailable_notices SET attempts=attempts+1,last_error=%s,
                next_attempt_at=now()+make_interval(mins=>least(%s,power(2,attempts)::int)) WHERE id=%s''',
                       (code, MAX_BACKOFF_MINUTES, notice['id']))
            continue
        db.execute('UPDATE agent_unavailable_notices SET sent_at=now(),outcome=%s,attempts=attempts+1 WHERE id=%s',
                   (Jsonb(outcome), notice['id']))
        audit(db, None, 'workspace.agent_unavailable_notice_sent', None,
              {'userId': str(notice['user_id']), 'task': notice['task'], 'channels': list(notice['channels']),
               'outcome': outcome})
        delivered.append(str(notice['id']))
    return delivered


def maintain(db):
    # Notices are best effort: a delivery defect must never stop maintenance.
    try:
        with db.transaction():
            enqueue_due(db)
            deliver(db)
            digest = current_digest(db)
            if digest:
                enqueue_gaps(db, digest)
                deliver_gaps(db, digest)
    except Exception as error:
        import logging
        logging.getLogger(__name__).warning('notices unavailable: %s', type(error).__name__)
