import hashlib
import os
import time
from pathlib import Path

import httpx
from dbos import DBOS
from psycopg.types.json import Jsonb

from . import blobs
from .db import connect, digest, enqueue
from .fact_revisions import wire_digest

COPY_TURN_SECONDS = 60
# The owner re-plans every current fact of every source on each delivery (18-30 s on
# 2026-11-09, growing with the catalogue). Delivery is idempotent, so a long wait is safe;
# at 30 s a committed delivery was recorded as failed and sent again.
DELIVERY_TIMEOUT_SECONDS = 120


MOST_RETRY_SECONDS = 300


# A missing predecessor is usually an earlier batch about to land: retried soon, then less
# often. Waiting behind a stuck predecessor, 89 deliveries were each sent every 2 minutes
# for hours, every one refused (2026-11-08: most of the owner's CPU).
PREDECESSOR_RETRY_MAX_SECONDS = 900
# The owner holds a different revision of these facts: sending the same revision again gets
# the same answer, so it is only checked hourly until the revision is rebased.
CONFLICT_RETRY_SECONDS = 3600


def retry_delay(code, attempt):
    if code == 'fact_predecessor_missing':
        return min(PREDECESSOR_RETRY_MAX_SECONDS, 10 * 2 ** min(attempt, 7))
    if code in ('fact_revision_conflict', 'delivery_conflict'):
        return CONFLICT_RETRY_SECONDS
    # Waiting holds up the source's later facts, so a long failure is still tried often.
    return min(MOST_RETRY_SECONDS, 30 * 2 ** min(attempt, 7))


def token(name):
    return Path(os.environ[name]).read_text().strip()


def checked_json(response):
    if response.status_code==409 and len(response.content)<65536 and response.headers.get('content-type','').startswith('application/json'):
        error=response.json().get('error')
        if error in ('fact_predecessor_missing','fact_revision_conflict'):
            raise RuntimeError(error)
        # The owner refuses what the facts would make of its records (hierarchy, identity): the
        # same facts get the same answer, so this is named and not polled every few minutes.
        if error=='DELIVERY_CONFLICT':
            raise RuntimeError('delivery_conflict')
    if response.status_code == 403:
        if len(response.content) < 65536 and response.headers.get('content-type', '').startswith('application/json') and response.json().get('error') == 'delivery_authorization_revoked':
            raise RuntimeError('delivery_authorization_revoked')
        raise RuntimeError('delivery_authorization_denied')
    if not response.is_success:
        raise RuntimeError('delivery_service_unavailable')
    if len(response.content) > 65536:
        raise RuntimeError('delivery_response_too_large')
    return response.json()


def source_copy(version):
    """Copy for at most one turn of the shared queue, so a very large source still releases the worker."""
    origin = os.environ['ROCKDB_SOURCE_COPY_ORIGIN']
    headers = {'authorization': 'Bearer ' + token('ROCKDB_SOURCE_COPY_TOKEN_FILE')}
    filename = blobs.path(version['original_blob'])
    size = filename.stat().st_size
    endpoint = f"{origin}/v1/source-copies/{version['id']}"
    with httpx.Client(timeout=30, follow_redirects=False) as client:
        progress = checked_json(client.post(endpoint, headers=headers, json={'sourceDocumentId': str(version['id']),
                                                                            'sha256': version['sha256'], 'sizeBytes': size}))
        if type(progress['offset']) is not int or not 0 <= progress['offset'] <= size:
            raise RuntimeError('source_copy_invalid_offset')
        # One turn on the shared queue copies as much as it can. A chunk per turn took
        # the best part of an hour for a large guide while every source's facts waited.
        deadline = time.monotonic() + COPY_TURN_SECONDS
        while not progress['complete'] and progress['offset'] < size:
            with filename.open('rb') as stream:
                stream.seek(progress['offset'])
                data = stream.read(min(1048576, size - progress['offset']))
            next_progress = checked_json(client.put(f"{endpoint}/chunks/{progress['offset']}",
                headers={**headers, 'content-type': 'application/octet-stream', 'x-chunk-sha256': hashlib.sha256(data).hexdigest()}, content=data))
            if next_progress['offset'] != progress['offset'] + len(data):
                raise RuntimeError('source_copy_checkpoint_mismatch')
            progress = next_progress
            if progress['offset'] < size and time.monotonic() > deadline:
                return None
        receipt = progress['receipt'] or checked_json(client.post(endpoint + '/complete', headers=headers, timeout=240))
    unsigned = {key: value for key, value in receipt.items() if key != 'receiptSha256'}
    if receipt['sourceDocumentId'] != str(version['id']) or receipt['sha256'] != version['sha256'] or receipt['sizeBytes'] != size or \
            receipt['objectKey'] != f"source-copies/objects/{version['sha256']}" or digest(unsigned) != receipt['receiptSha256']:
        raise RuntimeError('source_copy_receipt_mismatch')
    return receipt


# An operator hold on deliveries to the owner (settings.configuration.ownerDeliveriesPaused), for an owner release
# whose new record fields the apps must be able to read first (2026-11-10, owner 1.13.43). A held delivery keeps its
# state and attempt and is looked at again later; nothing is sent and nothing is lost.
PAUSE_RECHECK_SECONDS = 300


def owner_deliveries_paused(db):
    row = db.execute("SELECT coalesce((configuration->>'ownerDeliveriesPaused')::boolean,false) AS paused FROM settings WHERE id=1").fetchone()
    return bool(row and row['paused'])


@DBOS.step()
def deliver_once(delivery_id, attempt):
    with connect() as db:
        row = db.execute('SELECT * FROM deliveries WHERE id=%s', (delivery_id,)).fetchone()
        if not row or row['state'] in ('delivered', 'revoked'):
            return
        if owner_deliveries_paused(db):
            enqueue(db, 'deliver', f'deliver:{delivery_id}:{attempt}:held:{int(time.time()) // PAUSE_RECHECK_SECONDS}', [delivery_id, attempt],
                    queue='delivery', delay=PAUSE_RECHECK_SECONDS)
            return
        if row['error_code'] == 'fact_predecessor_missing':
            from .system_delivery_recovery import recover
            if recover(db, delivery_id):
                return
        version = db.execute('SELECT * FROM versions WHERE id=%s', (row['version_id'],)).fetchone()
        ids = {str(row['version_id']), *[fact['citation']['sourceDocumentId'] for fact in row['payload']['facts']]}
        if row['payload'].get('schemaVersion')==2:
            ids.update(fact['sourceVersionId'] for fact in row['payload']['facts'])
            ids.update(fact['approval']['documentId'] for fact in row['payload']['facts'])
        missing = db.execute('''SELECT v.* FROM versions v WHERE id=ANY(%s::uuid[]) AND NOT EXISTS
            (SELECT 1 FROM source_copy_receipts r WHERE r.version_id=v.id) ORDER BY id LIMIT 1''', (list(ids),)).fetchone()
    delay, code = 0, None
    try:
        v2=row['payload'].get('schemaVersion')==2
        if (wire_digest(row['payload']) if v2 else digest(row['payload'])) != row['payload_sha256']:
            raise RuntimeError('delivery_seal_invalid')
        if missing:
            receipt = source_copy(missing)
            if receipt:
                with connect() as db:
                    db.execute('INSERT INTO source_copy_receipts(version_id,receipt) VALUES(%s,%s) ON CONFLICT DO NOTHING',
                               (missing['id'], Jsonb(receipt)))
        else:
            with httpx.Client(timeout=DELIVERY_TIMEOUT_SECONDS, follow_redirects=False) as client:
                automatic = v2 and all(fact['approval']['kind'] == 'system_derivation' for fact in row['payload']['facts'])
                receipt = checked_json(client.post(os.environ['ROCKDB_APPROVED_DELIVERY_ORIGIN'] + ('/v2/catalog/system-deliveries' if automatic else '/v2/catalog/approved-deliveries' if v2 else '/v1/catalog/approved-deliveries'),
                    headers={'authorization': 'Bearer ' + token('ROCKDB_APPROVED_DELIVERY_TOKEN_FILE')},
                    json={'schemaVersion': 2 if v2 else 1, 'contract': 'catalog.approved-delivery.v2' if v2 else 'catalog.approved-delivery.v1',
                          'authorizationId': str(row['authorization_id']), 'payload': row['payload']}))
            if receipt['payloadSha256'] != row['payload_sha256'] or receipt['idempotencyKey'] != delivery_id:
                raise RuntimeError('delivery_receipt_mismatch')
            if v2:
                from .reviewed_contract import validate_schema
                validate_schema('catalog.approved-delivery.receipt.v2',receipt)
                if set(receipt['revisionIds'])!={fact['revisionId'] for fact in row['payload']['facts']}:
                    raise RuntimeError('delivery_receipt_mismatch')
            with connect() as db:
                db.execute("UPDATE deliveries SET state='delivered',receipt=%s,error_code=NULL,delivered_at=now() WHERE id=%s",
                           (Jsonb(receipt), delivery_id))
            return
    except Exception as error:
        if str(error) in ('delivery_authorization_revoked', 'delivery_seal_invalid'):
            with connect() as db:
                db.execute("UPDATE deliveries SET state='revoked',error_code=%s WHERE id=%s AND state<>'delivered'", (str(error), delivery_id))
            return
        code = str(error) if str(error) in ('delivery_authorization_denied', 'delivery_seal_invalid', 'delivery_receipt_mismatch',
                                           'source_copy_receipt_mismatch','fact_predecessor_missing','fact_revision_conflict','delivery_conflict') else 'delivery_service_unavailable'
        delay = retry_delay(code, attempt)
    with connect() as db:
        db.execute("UPDATE deliveries SET state='waiting',error_code=%s,workflow_id=%s,attempt=%s WHERE id=%s AND state NOT IN ('delivered','revoked')",
                   (code, f'deliver:{delivery_id}:{attempt + 1}', attempt + 1, delivery_id))
        enqueue(db, 'deliver', f'deliver:{delivery_id}:{attempt + 1}', [delivery_id, attempt + 1], queue='delivery', delay=delay)


@DBOS.workflow(name='deliver', max_recovery_attempts=None)
def deliver_workflow(delivery_id: str, attempt: int):
    deliver_once(delivery_id, attempt)
