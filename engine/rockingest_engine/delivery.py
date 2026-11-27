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
    if code in ('fact_revision_conflict', 'delivery_conflict', 'unverified_readings_disabled'):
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


# Deliveries in bursts, then a rest (settings.configuration.ownerDeliveryPacing; ownerDeliveryBurst, ownerDeliveryRestSeconds).
# The owner's native parse memory is released only after ~5 idle minutes: a steady stream (14 POSTs in 6 min, 2026-11-21)
# kept it climbing toward its restart line. A run is the deliveries since the last gap of at least REST seconds; once a run
# reaches BURST, the next waits until REST seconds after the last, so every full run is followed by an idle owner. Counting
# a REST-long window instead let a steady trickle (one every 35 s: 8.6 per 300 s) run forever with no gap (sidecar-e7).
# climb-delivery runs one delivery at a time (main.py: global_concurrency=1), each checking at its start, so the deliveries
# released after a rest go one by one and the run closes again at BURST. Off unless switched on; read like the pause, so
# settings.revision is never bumped.
PACING_BURST = 10
PACING_REST_SECONDS = 300


def owner_pacing_wait(db):
    """Seconds this delivery waits under the pacer, 0 when it may go now (or pacing is off or unreadable)."""
    row = db.execute("""SELECT coalesce((configuration->>'ownerDeliveryPacing')::boolean,false) AS pacing,
        configuration->>'ownerDeliveryBurst' AS burst,configuration->>'ownerDeliveryRestSeconds' AS rest FROM settings WHERE id=1""").fetchone()
    if not row or not row['pacing']:
        return 0
    try:
        burst = max(1, int(row['burst'] or PACING_BURST))
        rest = max(1, int(row['rest'] or PACING_REST_SECONDS))
    except (TypeError, ValueError):
        burst, rest = PACING_BURST, PACING_REST_SECONDS
    ages = [float(r['age']) for r in db.execute("""SELECT extract(epoch FROM now()-delivered_at) AS age FROM climb_outbox
        WHERE delivered_at IS NOT NULL ORDER BY delivered_at DESC LIMIT %s""", (burst,)).fetchall()]
    return run_wait(ages, burst, rest)


def run_wait(ages, burst, rest):
    """The wait for the newest `burst` delivery ages (seconds ago, newest first): 0 unless they form one run (no gap of
    `rest` between them, the newest under `rest` ago), else until `rest` after the newest."""
    if len(ages) < burst or ages[0] >= rest:
        return 0
    if any(older - newer >= rest for newer, older in zip(ages, ages[1:])):
        return 0
    return max(1, int(rest - ages[0]))


@DBOS.step()
def deliver_once(delivery_id, attempt):
    """Retained DBOS work can only request reassembly; Raw Facts never leave."""
    with connect() as db:
        row = db.execute('SELECT * FROM deliveries WHERE id=%s', (delivery_id,)).fetchone()
        if not row or row['state'] in ('delivered', 'revoked', 'reviewed'):
            return
        db.execute("UPDATE deliveries SET state='reviewed',error_code='raw_fact_delivery_retired' WHERE id=%s", (delivery_id,))
        from .climb_assembly import request
        request(db, row['version_id'])


@DBOS.workflow(name='deliver', max_recovery_attempts=None)
def deliver_workflow(delivery_id: str, attempt: int):
    deliver_once(delivery_id, attempt)
