"""Replace an undeliverable automatic chain, retaining its exact failed history."""
from . import fact_revisions, place_positions, review
from .db import audit


def recover(db, delivery_id):
    row = db.execute('SELECT * FROM deliveries WHERE id=%s', (delivery_id,)).fetchone()
    if not row or row['state'] != 'waiting' or row['error_code'] != 'fact_predecessor_missing':
        return None
    payload = row['payload']
    if payload.get('schemaVersion') != 2 or not payload.get('facts') or any(
            item['approval']['kind'] != 'system_derivation' for item in payload['facts']):
        return None
    version = db.execute('SELECT * FROM versions WHERE id=%s FOR UPDATE', (row['version_id'],)).fetchone()
    row = db.execute('SELECT * FROM deliveries WHERE id=%s FOR UPDATE', (delivery_id,)).fetchone()
    if row['state'] != 'waiting' or row['error_code'] != 'fact_predecessor_missing':
        return None
    observations = sorted({item['observationId'] for item in payload['facts']})
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended('source-observation:'||o,0)) FROM unnest(%s::text[]) o", (observations,))
    # A valid earlier delivery merely awaiting acknowledgement must retain its normal retry.
    missing = db.execute('''SELECT 1 FROM source_fact_revisions r WHERE r.id=ANY(%s::uuid[])
        AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=r.fact_id AND d.fact_sha256=r.sha256
            AND d.decision='approved') LIMIT 1''',
        ([item['previousRevisionId'] for item in payload['facts'] if item['previousRevisionId']],)).fetchone()
    if not missing:
        return None
    # This repair has no authority over a later delivery or any human-approved hash.
    depended_on = db.execute('''SELECT 1 FROM deliveries d JOIN versions v ON v.id=d.version_id
        CROSS JOIN LATERAL jsonb_array_elements(d.payload->'facts') f
        WHERE v.source_id=%s AND d.id<>%s AND d.state<>'revoked'
          AND f->>'previousRevisionId'=ANY(%s::text[]) LIMIT 1''',
        (version['source_id'], delivery_id, [item['revisionId'] for item in payload['facts']])).fetchone()
    if depended_on:
        return None
    facts = []
    for item in payload['facts']:
        fact = db.execute('''SELECT f.* FROM facts f JOIN source_fact_revisions r ON r.fact_id=f.id
            WHERE r.id=%s AND r.sha256=%s AND f.delivery_revision_id=r.id AND f.fact_sha256=r.sha256
              AND f.version_id=%s FOR UPDATE OF f''',
            (item['revisionId'], item['factSha256'], version['id'])).fetchone()
        if not fact:
            return None
        another_decision = db.execute('''SELECT 1 FROM decisions WHERE fact_id=%s AND fact_sha256=%s
            AND request_id<>%s LIMIT 1''', (fact['id'], fact['fact_sha256'], delivery_id)).fetchone()
        if another_decision:
            return None
        facts.append(fact)
    # Validate the native derivation seal before revoking it. No payload or decision is rewritten.
    review.proof(db, {'schemaVersion': 2, 'contract': 'rockingest.approval-seal.request.v2',
                     'idempotencyKey': str(row['id']), 'payloadSha256': row['payload_sha256'],
                     'authorizationId': str(row['authorization_id'])})
    db.execute("UPDATE deliveries SET state='revoked',error_code=%s WHERE id=%s",
               (fact_revisions.REPLACED_SYSTEM_CHAIN, delivery_id))
    replacement = place_positions.deliver(db, version, facts, 'repair automatic revision chain ' + str(delivery_id))
    if replacement is None:
        raise ValueError('system_delivery_replacement_missing')
    audit(db, None, 'delivery.system_chain_replaced', version['source_id'],
          {'previousDeliveryId': str(delivery_id), 'replacementDeliveryId': str(replacement),
           'count': len(facts), 'humanApprovalCreated': False, 'originalPayloadPreserved': True})
    return replacement
