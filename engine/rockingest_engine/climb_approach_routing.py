"""Durable producer-owned terminal routing, before access classification.

One bounded proof per approach/geometry/border, shared by neighbouring climbs.
The owner's endpoint returns geographic evidence only; Rockingest verifies it,
calculates the walk and retains its receipt before any delivery can be sealed.
"""
import copy
import json
import os

import httpx
from psycopg.types.json import Jsonb

from . import blobs
from .db import add_unit, enqueue, stable_id
from .delivery import token
from .fact_revisions import wire_digest

RECIPE = 'rockingest-approach-terminal-v1'
MAX_PROOF_BYTES = 48 * 1024 * 1024


def prepare(db, version, candidate):
    access = candidate.get('access')
    if not access or not access.get('routing'):
        return
    records = {r['id']: r for r in candidate['records']}
    completed = []
    for approach_id, point in sorted(access['routing'].items()):
        approach = records[approach_id]
        fields = approach['fields']
        selected = [approach, records[fields['sectorId']], records[fields['parkingId']],
                    *(records[id] for id in fields['segmentIds'])]
        data = {'sourceId': str(version['source_id']), 'point': point,
                'approach': {k: approach[k] for k in ('id', 'fields')},
                'sector': {k: selected[1][k] for k in ('id', 'fields')},
                'parking': {k: selected[2][k] for k in ('id', 'fields')},
                'segments': [{k: r[k] for k in ('id', 'fields')} for r in selected[3:]],
                'evidenceIds': sorted({id for r in selected for id in r['evidenceIds']})}
        key = wire_digest([RECIPE, data])
        id = add_unit(db, version['id'], 'climb_approach_route', key, data)
        row = db.execute('SELECT receipt FROM units WHERE id=%s', (id,)).fetchone()
        receipt = row['receipt'] if row else None
        from .climb_requirements import unit as requirement
        requirement(db,version['id'],candidate,'approach:'+approach_id,'approach-routing',data,[id],receipt)
        if not receipt:
            candidate['errors'].append('approach_routing_pending:'+approach_id)
            continue
        if receipt['dependencySha256'] != key or receipt['resultSha256'] != wire_digest(receipt['result']):
            raise ValueError('approach_routing_receipt_mismatch')
        result = receipt['result']
        if result['approach']['id'] != approach_id:
            raise ValueError('approach_routing_binding')
        approach['fields'] = copy.deepcopy(result['approach']['fields'])
        extension = result['extension']
        if extension:
            candidate['records'].append({**copy.deepcopy(extension), 'aliases': [],
                'evidenceIds': data['evidenceIds'], 'replaces': []})
        access['distances'][approach_id] = result['distance']
        if result['reaches']:
            access['missing'] = [m for m in access['missing'] if m != 'sector_border']
            access['complete'] = not access['missing']
        completed.append({'approachId': approach_id, 'assessmentId': str(id),
            'dependencySha256': key, 'resultSha256': receipt['resultSha256'],
            'proofSha256': result['proofSha256'], 'unassessedContinuation': result['unassessedContinuation']})
    candidate['approachRouting'] = completed
    if completed:
        candidate['dependencySha256'] = wire_digest([candidate['dependencySha256'], RECIPE, completed])


def fetch_proof(source_id, request):
    url = os.environ['ROCKDB_APPROVED_DELIVERY_ORIGIN']+'/v1/climbing/sources/'+source_id+'/approach-evidence'
    with httpx.Client(timeout=45, follow_redirects=False) as client:
        with client.stream('POST', url, json=request,
                headers={'authorization': 'Bearer '+token('ROCKDB_APPROVED_DELIVERY_TOKEN_FILE')}) as response:
            if not response.is_success:
                raise RuntimeError('approach_evidence_unavailable')
            body = bytearray()
            for chunk in response.iter_bytes():
                if len(body)+len(chunk) > MAX_PROOF_BYTES:
                    raise ValueError('approach_evidence_byte_bound')
                body.extend(chunk)
    return bytes(body)


def perform(unit):
    from .climb_assembly import compiler
    data = unit['input']
    request = {'requestId': str(unit['id']), 'point': data['point']}
    body = fetch_proof(data['sourceId'], request)
    # Proof expiry is checked now, before immutable retention. Replays reuse the
    # committed calculation, not an expired proof as if it were newly fetched.
    result = compiler('routeApproach', {k: data[k] for k in ('sourceId', 'approach', 'sector', 'parking', 'segments')} | {
        'request': request, 'proof': json.loads(body),
        'extensionId': stable_id(data['sourceId'], data['approach']['id'], RECIPE)})
    return {'recipe': RECIPE, 'dependencySha256': unit['input_key'],
            'proofBlob': blobs.put(body), 'resultSha256': wire_digest(result), 'result': result}


def commit(db, unit, result):
    from .climb_assembly import request
    if result['recipe'] != RECIPE or result['dependencySha256'] != unit['input_key'] or result['resultSha256'] != wire_digest(result['result']):
        raise ValueError('approach_routing_receipt_mismatch')
    db.execute('UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL,retry_at=NULL WHERE id=%s',
               (Jsonb(result), unit['id']))
    request(db, unit['version_id'],unit_id=unit['id'])
    enqueue(db, 'advance_source', 'approach-routing:'+str(unit['id']), [str(unit['version_id']), str(unit['id'])])


def verify_receipts(db, version_id, candidate):
    for expected in candidate.get('approachRouting', []):
        row = db.execute("SELECT receipt,input_key FROM units WHERE id=%s AND version_id=%s AND kind='climb_approach_route'",
                         (expected['assessmentId'], version_id)).fetchone()
        receipt = row['receipt'] if row else None
        if (not receipt or row['input_key'] != expected['dependencySha256']
                or receipt['resultSha256'] != expected['resultSha256']
                or wire_digest(receipt['result']) != expected['resultSha256']):
            raise ValueError('climb_approach_calculation_changed')
