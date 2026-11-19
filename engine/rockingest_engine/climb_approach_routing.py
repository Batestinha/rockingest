"""Producer-owned Valhalla checks of approach geometry, before access classification (delivery rules 5).

Every delivered PATH_SEGMENT carries the comparisons the owner reproduces from its own ledger of issued
evidence (user decision 2026-11-18): a guide stretch is compared in chunks of at most 512 points (TRACE),
and every gap the guide does not draw (parking to its line, between two of its stretches, its end to the
sector border, parking to the sector for written directions) is routed between its two known ends
(ROUTE). One fresh owner proof per unit, shared by neighbouring climbs; Rockingest verifies it and retains
the receipt before any delivery can be sealed. Outside the pinned graph's coverage an approach keeps only
its written directions. Nothing here walks the network itself: the former FOLLOW terminal extension could
never be reproduced by the owner and is retired.
"""
import copy
import os

import httpx
from psycopg.types.json import Jsonb

from . import blobs
from .db import add_unit, enqueue, stable_id
from .delivery import token
from .fact_revisions import wire_digest

MAX_PROOF_BYTES = 48 * 1024 * 1024
# Parking estimates are unchanged by rules 5, so their retained receipts stay valid.
PARKING_RECIPE = 'rocksuite-guide-trace-v1'
# v4 (rockexplorer 2.4.1, user 2026-11-19: "entirely replaced by valhala's path"): a guide stretch is Valhalla's
# path unless the discrepancy is massive. v3 (2.3.0) followed only the vertices Valhalla matched within 25 m.
TRACE_RECIPE = 'rocksuite-guide-trace-v4'
# A chunk compared under an earlier recipe keeps the owner proof it retained: the new recipe re-reads that same
# evidence, which the owner still holds in its ledger, instead of asking Valhalla again (no owner call, no wait).
EARLIER_TRACE_RECIPES = ('rocksuite-guide-trace-v3', 'rocksuite-guide-trace-v2')
ROUTE_RECIPE = 'rocksuite-gap-route-v1'
RECIPES = {'parking': PARKING_RECIPE, 'trace': TRACE_RECIPE, 'route': ROUTE_RECIPE}
MAX_SECTIONS = 512  # The record model's bound on one segment's sections.
CHUNK = 512
# No approach geometry without a Valhalla comparison: these answers leave written directions only.
WITHHELD = ('OUTSIDE_COVERAGE', 'UNREPRESENTABLE')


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


def _proof_unit(db, version, candidate, resource, operation, data):
    """The shared unit for one owner proof, its requirement, and its verified receipt once retained."""
    from .climb_requirements import unit as requirement
    key = wire_digest([RECIPES[operation], data])
    stored = data
    if operation == 'trace' and not db.execute('SELECT 1 FROM units WHERE id=%s',
                                                (stable_id(version['id'], 'climb_approach_route', key),)).fetchone():
        for recipe in EARLIER_TRACE_RECIPES:
            earlier = db.execute('''SELECT id,receipt->>'proofBlob' blob,input->'retainedProof' retained FROM units
                WHERE id=%s AND receipt ? 'proofBlob' ''',
                (stable_id(version['id'], 'climb_approach_route', wire_digest([recipe, data])),)).fetchone()
            if earlier:
                # A proof is bound to the request it was issued for. An earlier unit that itself re-read a retained
                # proof names that original request; keep naming it, or the proof can never verify again.
                kept = earlier['retained'] if earlier['retained'] and earlier['retained'].get('proofBlob') == earlier['blob'] else None
                stored = {**data, 'retainedProof': kept or {'unitId': str(earlier['id']), 'proofBlob': earlier['blob']}}
                break
    unit_id = add_unit(db, version['id'], 'climb_approach_route', key, stored)
    row = db.execute('SELECT receipt FROM units WHERE id=%s', (unit_id,)).fetchone()
    receipt = row['receipt'] if row else None
    requirement(db, version['id'], candidate, resource, 'approach-routing', data, [unit_id], receipt)
    if receipt is not None and (receipt.get('recipe') != RECIPES[operation] or receipt['dependencySha256'] != key
                                or receipt['resultSha256'] != wire_digest(receipt['result'])):
        raise ValueError('approach_routing_receipt_mismatch')
    return {'assessmentId': str(unit_id), 'dependencySha256': key,
            'resultSha256': receipt['resultSha256']} if receipt else None, receipt


def _single_free(record):
    """The one FREE section of a not yet compared, delivered PATH_SEGMENT, or None."""
    fields = record['fields']
    if fields['kind'] != 'PATH_SEGMENT' or 'referenceRevision' in record or fields.get('traceComparisons'):
        return None
    sections = fields.get('pathSections') or []
    if len(sections) != 1 or sections[0].get('mode') != 'FREE' or not sections[0].get('path') or not fields.get('line'):
        return None
    return sections[0]


def _retain(candidate, completed):
    if completed:
        candidate['traceReceipts'] = [*candidate.get('traceReceipts', []), *completed]
        candidate['dependencySha256'] = wire_digest([candidate['dependencySha256'], 'approach-comparisons-v1', completed])


def placed_parking_sectors(candidate):
    """Sectors that already have a parking with a position."""
    return {sector for r in candidate['records'] if r['fields']['kind'] == 'PARKING' and r['fields']['spatial'].get('point')
            for sector in r['fields'].get('sectorIds') or []}


def suppress_unplaced_parkings(candidate):
    """A sector with a placed parking does not also deliver parkings that have no position.

    Praia da Ursa (Cabo da Roca, 2026-11-19): two text parkings with no point ("Parking", "parque de
    estacionamento") sat beside the guide map's "Parking Farol Cabo Roca". A parking without a position
    tells a climber nothing on the map; its source text stays a fact. References to it are cleared.
    Returns the parking ids left out."""
    placed = placed_parking_sectors(candidate)
    drop = {r['id'] for r in candidate['records'] if r['fields']['kind'] == 'PARKING' and 'referenceRevision' not in r
            and not r['fields']['spatial'].get('point') and set(r['fields'].get('sectorIds') or []) & placed}
    if not drop:
        return set()
    candidate['records'] = [r for r in candidate['records'] if r['id'] not in drop]
    for record in candidate['records']:
        if record['fields'].get('parkingId') in drop:
            record['fields']['parkingId'] = None
    candidate['unplacedParkingsLeftOut'] = sorted(drop)
    return drop


def estimate_parkings(db, version, candidate):
    """A sector's unplaced source parking, estimated on the nearest accessible road. Returns pending.

    A sector that already has a placed parking needs no estimate: the unplaced one is left out instead."""
    pending, completed = False, []
    records = {r['id']: r for r in candidate['records']}
    placed = placed_parking_sectors(candidate)
    for record in candidate['records']:
        fields = record['fields']
        if not (fields['kind'] == 'PARKING' and fields.get('sources') and not fields['spatial']['point']):
            continue
        if set(fields.get('sectorIds') or []) & placed:
            continue
        sector = next((records.get(id) for id in fields['sectorIds'] if records.get(id)), None)
        anchor = sector and sector['fields']['spatial'].get('point')
        if not anchor:
            continue
        data = {'operation': 'parking', 'sourceId': str(version['source_id']), 'point': anchor['coordinates'],
                'parkingId': record['id'], 'evidenceIds': record['evidenceIds'], 'outline': sector['fields']['spatial'].get('footprint')}
        done, receipt = _proof_unit(db, version, candidate, 'parking:'+record['id'], 'parking', data)
        if not receipt:
            candidate['errors'].append('approach_routing_pending:'+record['id'])
            pending = True
            continue
        result = receipt['result']
        if result['point']:
            fields['spatial'].update(point={'type': 'Point', 'coordinates': result['point']}, precision='APPROXIMATE',
                                     evidenceIds=record['evidenceIds'], horizontalUncertaintyMetres=320)
            fields['parkingEstimate'] = {'basis': 'NEARBY_ROAD', 'evidenceIds': record['evidenceIds']}
        completed.append(done)
    _retain(candidate, completed)
    return pending


def prepare_traces(db, version, candidate):
    """Every guide stretch compared, chunk by chunk, with the pinned pedestrian graph.

    Returns (pending, withheld segment ids, any aligned geometry applied)."""
    pending, withheld, aligned, completed = False, set(), False, []
    for record in candidate['records']:
        section = _single_free(record)
        meta = section['path'] if section else {}
        if (not section or meta.get('classification') != 'UNVERIFIED'
                or not any(s['kind'] == 'GUIDEBOOK' for s in meta.get('sources', []))):
            continue
        line = section['coordinates']
        firsts = range(0, len(line)-1, CHUNK-1)
        resolved, comparisons, outside = [], [], False
        for first in firsts:
            chunk = line[first:first+CHUNK]
            chunk_id = meta['segmentId'] if len(line) <= CHUNK else stable_id(meta['segmentId'], 'chunk', str(first))
            data = {'operation': 'trace', 'sourceId': str(version['source_id']), 'chunkId': chunk_id,
                    'first': first, 'last': first+len(chunk)-1,
                    'section': {**section, 'coordinates': chunk, 'path': {**meta, 'segmentId': chunk_id}}}
            done, receipt = _proof_unit(db, version, candidate, 'trace:'+chunk_id, 'trace', data)
            if not receipt:
                candidate['errors'].append('approach_routing_pending:'+chunk_id)
                pending = True
                continue
            completed.append(done)
            result = receipt['result']
            if result['outcome'] in WITHHELD:
                outside = True
                candidate['accessOutsideCoverage'] = candidate.get('accessOutsideCoverage') or result['outcome'] == 'OUTSIDE_COVERAGE'
                continue
            resolved.extend(result['sections'])
            comparisons.append(result['comparison'])
        if outside or len(resolved) > MAX_SECTIONS:
            withheld.add(record['id'])
        elif len(comparisons) == len(firsts):
            fields = record['fields']
            fields['pathSections'] = resolved
            # Exactly the owner's join of the compared sections.
            fields['line'] = {**fields['line'], 'coordinates': [p for i, s in enumerate(resolved) for p in s['coordinates'][int(i > 0):]]}
            fields['traceComparisons'] = comparisons
            aligned = aligned or any(c['outcome'] == 'ALIGNED' for c in comparisons)
    _retain(candidate, completed)
    return pending, withheld, aligned


def route_connectors(db, version, candidate, skip=frozenset()):
    """Every gap connector routed between its two ends. Returns (pending, withheld segment ids, any routed)."""
    pending, withheld, routed, completed = False, set(), False, []
    for record in candidate['records']:
        section = _single_free(record)
        if (not section or record['id'] in skip or section['path'].get('classification') != 'ESTIMATED_CONNECTOR'
                or len(section['coordinates']) != 2):
            continue
        data = {'operation': 'route', 'sourceId': str(version['source_id']), 'chunkId': section['path']['segmentId'], 'section': section}
        done, receipt = _proof_unit(db, version, candidate, 'route:'+section['path']['segmentId'], 'route', data)
        if not receipt:
            candidate['errors'].append('approach_routing_pending:'+section['path']['segmentId'])
            pending = True
            continue
        completed.append(done)
        result = receipt['result']
        if result['outcome'] in WITHHELD:
            withheld.add(record['id'])
            candidate['accessOutsideCoverage'] = candidate.get('accessOutsideCoverage') or result['outcome'] == 'OUTSIDE_COVERAGE'
            continue
        fields = record['fields']
        fields['pathSections'] = result['sections']
        fields['line'] = {**fields['line'], 'coordinates': result['sections'][0]['coordinates']}
        fields['traceComparisons'] = [result['comparison']]
        routed = routed or result['outcome'] == 'ROUTED'
    _retain(candidate, completed)
    return pending, withheld, routed


def withhold(candidate, withheld):
    """An approach that uses a withheld segment keeps only its written directions. The withheld segments,
    and those only such an approach used, leave the candidate. Returns the approach ids changed."""
    approaches = [r for r in candidate['records'] if r['fields']['kind'] == 'APPROACH']
    changed, released = [], set(withheld)
    for approach in approaches:
        if set(approach['fields']['segmentIds']) & withheld:
            released |= set(approach['fields']['segmentIds'])
            approach['fields']['segmentIds'] = []
            changed.append(approach['id'])
    drop = released - {id for a in approaches for id in a['fields']['segmentIds']}
    candidate['records'] = [r for r in candidate['records'] if r['fields']['kind'] != 'PATH_SEGMENT' or r['id'] not in drop]
    return changed


def prepare(db, version, candidate):
    """Parking estimates, compared guide stretches, routed gaps, then the access they measure."""
    pending = estimate_parkings(db, version, candidate)
    left_out = suppress_unplaced_parkings(candidate)
    traced, withheld, aligned = prepare_traces(db, version, candidate)
    if pending or traced:
        # Every connector starts from a compared line's own ends and a placed parking.
        return
    from .climb_assembly import compiler
    access = candidate.get('access')
    if access and left_out:
        candidate['access'] = access = compiler('recomputeAccess', {'records': candidate['records'], 'sectorId': access['sectorId']})
    finished = False
    if access and any(r['fields'].get('sourceAccess', {}).get('guideEvidence') for r in candidate['records']):
        final = compiler('finishGuideAccess', {'records': candidate['records'], 'sectorId': access['sectorId']})
        candidate['records'].extend(final['added'])
        changed = {r['id']: r['segmentIds'] for r in final['updated']}
        for r in candidate['records']:
            if r['id'] in changed:
                r['fields']['segmentIds'] = changed[r['id']]
        access = candidate['access'] = final['access']
        finished = True
    # An approach already losing its geometry keeps written directions only: its connectors are not routed.
    doomed = {id for r in candidate['records'] if r['fields']['kind'] == 'APPROACH' and set(r['fields']['segmentIds']) & withheld
              for id in r['fields']['segmentIds']}
    routing, gaps, routed = route_connectors(db, version, candidate, doomed)
    if routing:
        return
    withheld |= gaps
    # A segment neither compared nor routed is never delivered as geometry.
    withheld |= {r['id'] for r in candidate['records'] if r['fields']['kind'] == 'PATH_SEGMENT'
                 and 'referenceRevision' not in r and not r['fields'].get('traceComparisons')}
    if withheld:
        withhold(candidate, withheld)
    if access and (withheld or routed or aligned and not finished):
        candidate['access'] = compiler('recomputeAccess', {'records': candidate['records'], 'sectorId': access['sectorId']})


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
    from .climb_assembly import compiler, CompilerFailure
    from .memory_trim import trim
    data = unit['input']
    operation = data.get('operation')
    if operation not in RECIPES or operation == 'trace' and 'first' not in data:
        # Work from a retired recipe (the former FOLLOW terminal extension, v1 trace evidence) is no longer
        # requested by any assembly; it fails plainly instead of calling the owner.
        raise ValueError('approach_routing_recipe_retired')
    source = data['sourceId']
    try:
        if operation == 'parking':
            request = {'requestId': str(unit['id']), 'point': data['point']}
            value = {'sourceId': source, 'request': request, 'outline': data.get('outline')}
            name = 'estimateParking'
        elif operation == 'trace':
            trace = data['section']['coordinates']
            request = {'requestId': str(unit['id']), 'point': trace[-1], 'trace': trace}
            value = {k: data[k] for k in ('sourceId', 'chunkId', 'section', 'first', 'last')} | {'request': request}
            name = 'alignGuideSection'
        else:
            start, end = data['section']['coordinates']
            request = {'requestId': str(unit['id']), 'point': start, 'route': {'from': start, 'to': end}}
            value = {k: data[k] for k in ('sourceId', 'chunkId', 'section')} | {'request': request}
            name = 'routeConnector'
        result, kept = None, None
        retained = data.get('retainedProof') if operation == 'trace' else None
        if retained:
            # The same owner proof, verified as of its issue time under its original request. Any failure falls
            # back to a fresh proof below, so a re-check can never strand a chunk.
            try:
                body = blobs.read(retained['proofBlob'])
                result = compiler(name, value | {'retained': True, 'request': {**request, 'requestId': retained['unitId']}},
                                  raw={'proof': body})
                kept = retained['proofBlob']
            except (CompilerFailure, ValueError, RuntimeError, OSError):
                result = None
        if result is None:
            body = fetch_proof(source, request)
            # The proof goes to the assembler as the bytes the owner sent; the engine never parses it.
            result = compiler(name, value, raw={'proof': body})
        # Proof expiry is checked now, before immutable retention. Replays reuse the committed calculation.
        return {'recipe': RECIPES[operation], 'dependencySha256': unit['input_key'], 'proofBlob': kept or blobs.put(body),
                'resultSha256': wire_digest(result), 'result': result}
    finally:
        body = None
        trim()


def commit(db, unit, result):
    from .climb_assembly import request
    if (result['recipe'] != RECIPES.get(unit['input'].get('operation')) or result['dependencySha256'] != unit['input_key']
            or result['resultSha256'] != wire_digest(result['result'])):
        raise ValueError('approach_routing_receipt_mismatch')
    db.execute('UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL,retry_at=NULL WHERE id=%s',
               (Jsonb(result), unit['id']))
    request(db, unit['version_id'], unit_id=unit['id'])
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
