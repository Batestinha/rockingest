"""Learn from a Rockdev review receipt.

One receipt is one accepted record revision. For each source-owned field it
names the delivered value, the accepted value and whether a person changed it.
An unchanged field is ``passed=true``; a changed field is ``passed=false``,
``kind='human_review'``. ``model_learning.human_decision`` still credits only
the single ``understand`` attempt that authored the fact, and an inherited fact
earns nothing.

A changed field is also the rejection ``auto_publish.sent_back`` already
honours, so automatic mode does not approve that statement again. The receipt
carries no source text, prompt or model output, and neither does the decision.
Pending records never arrive here: the owner writes a receipt only on submit.
"""
import logging
import os
import re
import time

import httpx

from .db import connect, digest, stable_id
from .pending_delivery import fact_passed

log = logging.getLogger(__name__)
_UUID = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
_NOTE = 'Rockdev review did not accept this reading'
# In-process. A restart reads the latest page again; apply is idempotent.
_cursor = None
_pulled = 0.0
PULL_SECONDS = 120


def _facts(db, receipt):
    row = db.execute('''SELECT payload->>'sourceId' source_id, payload FROM climb_outbox
        WHERE assembly_id=%s AND state='delivered' AND payload->>'operation'='UPSERT'
        ORDER BY revision DESC LIMIT 1''', (receipt['requestId'],)).fetchone()
    if not row:
        return None, []
    record = next((item for item in (row['payload'].get('records') or []) if item.get('id') == receipt['recordId']), None)
    evidence = [str(item) for item in (record or {}).get('evidenceIds') or [] if _UUID.match(str(item))]
    if not evidence:
        return row['source_id'], []
    facts = db.execute('''SELECT f.id,f.version_id,f.field,f.value,f.fact_sha256,f.evidence_sha256,f.inherited_decision_id
        FROM source_fact_revisions r JOIN facts f ON f.id=r.fact_id
        WHERE r.id=ANY(%s::uuid[])''', (evidence,)).fetchall()
    return row['source_id'], facts


def apply_receipt(db, receipt):
    """Credit the authoring attempt, and reject a statement the person changed. Returns rows learned."""
    from .model_learning import human_decision
    fields = receipt.get('fields') or []
    source_id, facts = _facts(db, receipt)
    if not source_id or not _UUID.match(str(receipt.get('requestId', ''))):
        return 0
    learned = 0
    rejected = []
    for fact in facts:
        passed = fact_passed(fact['field'], fields)
        if passed is None:
            continue
        evidence = stable_id(receipt['requestId'], str(fact['id']), str(receipt.get('revision')))
        learned += human_decision(db, fact, 'approved' if passed else 'rejected', evidence, source_id)
        if not passed:
            rejected.append(fact)
    actor = str(receipt.get('actorId') or '')
    if rejected and _UUID.match(actor):
        request_id = stable_id(receipt['requestId'], receipt['recordId'], str(receipt.get('revision')), 'rockdev-review')
        body = {'kind': 'rockdev_review', 'recordId': receipt['recordId'], 'revision': receipt.get('revision')}
        from psycopg.types.json import Jsonb
        db.execute('''INSERT INTO decision_requests(id,source_id,actor_id,input_sha256,input,state)
            VALUES(%s,%s,%s,%s,%s,'committed') ON CONFLICT DO NOTHING''',
                   (request_id, source_id, actor, digest(body), Jsonb(body)))
        for fact in rejected:
            decision_id = stable_id(request_id, str(fact['id']))
            db.execute('''INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value,note)
                VALUES(%s,%s,%s,%s,'rejected',%s,%s,%s,%s) ON CONFLICT DO NOTHING''',
                       (decision_id, request_id, fact['id'], actor, fact['fact_sha256'], fact['evidence_sha256'],
                        Jsonb(fact['value']), _NOTE))
    return learned


def _fetch(cursor):
    origin = os.environ.get('ROCKDB_APPROVED_DELIVERY_ORIGIN', '').rstrip('/')
    if not origin:
        return [], cursor
    from .delivery import token
    headers = {'authorization': 'Bearer ' + token('ROCKDB_APPROVED_DELIVERY_TOKEN_FILE')}
    collected = []
    page_cursor = cursor
    with httpx.Client(timeout=10, follow_redirects=False) as client:
        while len(collected) < 200:
            params = {'limit': 50}
            if page_cursor:
                params['after'] = page_cursor['createdAt']
                params['afterRecord'] = page_cursor['recordId']
                params['afterRevision'] = page_cursor['revision']
            response = client.get(origin + '/v1/climbing/review-receipts', headers=headers, params=params)
            response.raise_for_status()
            page = (response.json() or {}).get('receipts') or []
            collected.extend(page)
            if len(page) < 50:
                break
            last = page[-1]
            page_cursor = {'createdAt': last['createdAt'], 'recordId': last['recordId'], 'revision': last['revision']}
    if not collected:
        return [], cursor
    last = collected[-1]
    return collected, {'createdAt': last['createdAt'], 'recordId': last['recordId'], 'revision': last['revision']}


def maybe_pull():
    """Pull new receipts. No-op unless automatic mode is the delivery mode, and at most once per two minutes."""
    global _cursor, _pulled
    now = time.monotonic()
    if now - _pulled < PULL_SECONDS:
        return 0
    from .operation_modes import approves_doubts
    try:
        with connect() as db:
            if not approves_doubts(db):
                _pulled = now
                return 0
        receipts, cursor = _fetch(_cursor)
    except Exception:
        log.info('review receipt pull failed')
        _pulled = now
        return 0
    _pulled = now
    if not receipts:
        return 0
    learned = 0
    with connect() as db:
        for receipt in receipts:
            try:
                learned += apply_receipt(db, receipt)
            except Exception:
                log.info('review receipt apply failed')
                return learned
    _cursor = cursor
    return learned
