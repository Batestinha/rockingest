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


TRACE_RECIPE = 'rocksuite-guide-trace-v1'


def pin_physical_revisions(candidate, owner):
    """Replayed source sections keep their immutable Trails revision. Only changed guide evidence advances it."""
    prior = {s['record']['id']: s for s in owner.get('records', [])}
    changes = []
    for record in candidate['records']:
        fields = record['fields']
        state = prior.get(record['id'])
        if fields['kind'] != 'PATH_SEGMENT' or not state:
            continue
        def free(sections):
            return [c for s in sections for c in ([s] if s['mode']=='FREE' else s['connectors']) if c.get('path')]
        old = {s['path']['segmentId']: s for s in free(state['record'].get('pathSections') or [])}
        for section in free(fields.get('pathSections') or []):
            path = section['path']
            saved = old.get(path['segmentId'])
            if not saved or section.get('traversal') or not any(s['kind']=='GUIDEBOOK' for s in path['sources']):
                continue
            former = saved['path']
            if state.get('corrections', {}).get('pathSections'):
                # The canonical owner overlays the surveyed correction when resolving the source contribution.
                continue
            same = (path['evidence']==former['evidence'] and section['coordinates']==saved['coordinates']
                    and path['classification']==former['classification'])
            path['revision'] = former['revision'] + int(not same)
            if same:
                section['path'] = copy.deepcopy(former)
            else:
                keys = {(s['sourceId'],s['edition']) for s in path['sources']}
                path['sources'] += [s for s in former['sources'] if (s['sourceId'],s['edition']) not in keys]
                path['derivedFrom'] = former['derivedFrom']
            changes.append([record['id'], path['segmentId'], path['revision']])
    if changes:
        candidate['dependencySha256'] = wire_digest([candidate['dependencySha256'], sorted(changes)])


def prepare_traces(db, version, candidate):
    from .climb_requirements import unit as requirement
    completed = []
    records = {r['id']: r for r in candidate['records']}
    for record in list(records.values()):
        fields = record['fields']
        if fields['kind']=='PARKING' and fields.get('sources') and not fields['spatial']['point']:
            sector = next((records.get(id) for id in fields['sectorIds'] if records.get(id)), None)
            anchor = sector and sector['fields']['spatial'].get('point')
            if anchor:
                data = {'operation':'parking','sourceId':str(version['source_id']),'point':anchor['coordinates'],
                        'parkingId':record['id'],'evidenceIds':record['evidenceIds'], 'outline':sector['fields']['spatial'].get('footprint')}
                key = wire_digest([TRACE_RECIPE, data])
                unit_id = add_unit(db,version['id'],'climb_approach_route',key,data)
                row = db.execute('SELECT receipt FROM units WHERE id=%s',(unit_id,)).fetchone()
                receipt = row['receipt'] if row else None
                requirement(db,version['id'],candidate,'parking:'+record['id'],'approach-routing',data,[unit_id],receipt)
                if not receipt:
                    candidate['errors'].append('approach_routing_pending:'+record['id'])
                elif receipt['dependencySha256']!=key or receipt['resultSha256']!=wire_digest(receipt['result']):
                    raise ValueError('parking_evidence_mismatch')
                else:
                    result = receipt['result']
                    if result['point']:
                        fields['spatial'].update(point={'type':'Point','coordinates':result['point']},precision='APPROXIMATE',
                            evidenceIds=record['evidenceIds'],horizontalUncertaintyMetres=320)
                        fields['parkingEstimate']={'basis':'NEARBY_ROAD','evidenceIds':record['evidenceIds']}
                    completed.append({'assessmentId':str(unit_id),'dependencySha256':key,'resultSha256':receipt['resultSha256']})
        fields = record['fields']
        sections = fields.get('pathSections') or []
        if fields['kind'] != 'PATH_SEGMENT' or len(sections) != 1:
            continue
        section = sections[0]
        meta = section.get('path') or {}
        if (meta.get('classification') != 'UNVERIFIED' or
                not any(s['kind']=='GUIDEBOOK' for s in meta.get('sources', []))):
            continue
        line = section['coordinates']
        resolved, comparisons = [], []
        for first in range(0, len(line)-1, 511):
            chunk = line[first:first+512]
            chunk_id = meta['segmentId'] if len(line)<=512 else stable_id(meta['segmentId'], 'chunk', str(first))
            data = {'operation':'trace','sourceId':str(version['source_id']), 'chunkId':chunk_id,
                    'section':{**section, 'coordinates':chunk, 'path':{**meta,'segmentId':chunk_id}}}
            key = wire_digest([TRACE_RECIPE, data])
            unit_id = add_unit(db, version['id'], 'climb_approach_route', key, data)
            row = db.execute('SELECT receipt FROM units WHERE id=%s',(unit_id,)).fetchone()
            receipt = row['receipt'] if row else None
            requirement(db,version['id'],candidate,'trace:'+chunk_id,'approach-routing',data,[unit_id],receipt)
            if not receipt:
                candidate['errors'].append('approach_routing_pending:'+chunk_id)
                continue
            if receipt['dependencySha256']!=key or receipt['resultSha256']!=wire_digest(receipt['result']):
                raise ValueError('guide_trace_receipt_mismatch')
            result = receipt['result']
            resolved.extend(result['sections'])
            comparisons.append({k:result[k] for k in ('proofSha256','graphSha256','outcome')} |
                               {'first':first,'last':first+len(chunk)-1})
            completed.append({'assessmentId':str(unit_id),'dependencySha256':key,'resultSha256':receipt['resultSha256']})
        if comparisons and len(comparisons)==(len(line)-2)//511+1:
            fields['pathSections'] = resolved
            fields['line']['coordinates'] = [p for i,s in enumerate(resolved) for p in s['coordinates'][int(i>0):]]
            fields['traceComparisons'] = comparisons
    if completed:
        candidate['traceReceipts'] = completed
        candidate['dependencySha256'] = wire_digest([candidate['dependencySha256'], TRACE_RECIPE, completed])


def prepare(db, version, candidate):
    prepare_traces(db, version, candidate)
    access = candidate.get('access')
    if not access:
        return
    if any(r['fields'].get('sourceAccess',{}).get('guideEvidence') for r in candidate['records']):
        from .climb_assembly import compiler
        final = compiler('finishGuideAccess', {'records':candidate['records'],'sectorId':access['sectorId']})
        candidate['records'].extend(final['added'])
        changed = {r['id']:r['segmentIds'] for r in final['updated']}
        for r in candidate['records']:
            if r['id'] in changed: r['fields']['segmentIds'] = changed[r['id']]
        access = candidate['access'] = final['access']
    if not access.get('routing'):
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
    if data.get('operation') == 'parking':
        request = {'requestId':str(unit['id']),'point':data['point']}
        body = fetch_proof(data['sourceId'],request)
        result = compiler('estimateParking',{'sourceId':data['sourceId'],'request':request,'proof':json.loads(body),'outline':data.get('outline')})
        return {'recipe':TRACE_RECIPE,'dependencySha256':unit['input_key'],'proofBlob':blobs.put(body),
                'resultSha256':wire_digest(result),'result':result}
    if data.get('operation') == 'trace':
        trace = data['section']['coordinates']
        request = {'requestId':str(unit['id']),'point':trace[-1],'trace':trace}
        body = fetch_proof(data['sourceId'],request)
        result = compiler('alignGuideSection',{k:data[k] for k in ('sourceId','chunkId','section')} |
                          {'request':request,'proof':json.loads(body)})
        return {'recipe':TRACE_RECIPE,'dependencySha256':unit['input_key'],'proofBlob':blobs.put(body),
                'resultSha256':wire_digest(result),'result':result}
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
    if result['recipe'] != (TRACE_RECIPE if unit['input'].get('operation') in ('trace','parking') else RECIPE) or result['dependencySha256'] != unit['input_key'] or result['resultSha256'] != wire_digest(result['result']):
        raise ValueError('approach_routing_receipt_mismatch')
    db.execute('UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL,retry_at=NULL WHERE id=%s',
               (Jsonb(result), unit['id']))
    request(db, unit['version_id'],unit_id=unit['id'])
    enqueue(db, 'advance_source', 'approach-routing:'+str(unit['id']), [str(unit['version_id']), str(unit['id'])])


def verify_receipts(db, version_id, candidate):
    for expected in [*candidate.get('approachRouting', []), *candidate.get('traceReceipts', [])]:
        row = db.execute("SELECT receipt,input_key FROM units WHERE id=%s AND version_id=%s AND kind='climb_approach_route'",
                         (expected['assessmentId'], version_id)).fetchone()
        receipt = row['receipt'] if row else None
        if (not receipt or row['input_key'] != expected['dependencySha256']
                or receipt['resultSha256'] != expected['resultSha256']
                or wire_digest(receipt['result']) != expected['resultSha256']):
            raise ValueError('climb_approach_calculation_changed')
