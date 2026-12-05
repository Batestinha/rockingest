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
from .db import add_unit, enqueue, foreground_unit, stable_id
from .delivery import token
from .fact_revisions import wire_digest

MAX_PROOF_BYTES = 48 * 1024 * 1024
# Parking estimates are unchanged by rules 5, so their retained receipts stay valid.
PARKING_RECIPE = 'rocksuite-guide-trace-v1'
# v4 (rockexplorer 2.4.1, user 2026-11-19: "entirely replaced by valhala's path"): a guide stretch is Valhalla's
# path unless the discrepancy is massive. v3 (2.3.0) followed only the vertices Valhalla matched within 25 m.
LEGACY_TRACE_RECIPE = 'rocksuite-guide-trace-v4'
# v5 reproduces the current owner Rules >= 7 (network bridges and explicit gaps).
TRACE_RECIPE = 'rocksuite-guide-trace-v5'
# A chunk compared under an earlier recipe keeps the owner proof it retained: the new recipe re-reads that same
# evidence, which the owner still holds in its ledger, instead of asking Valhalla again (no owner call, no wait).
EARLIER_TRACE_RECIPES = (LEGACY_TRACE_RECIPE, 'rocksuite-guide-trace-v3', 'rocksuite-guide-trace-v2')
ROUTE_RECIPE = 'rocksuite-gap-route-v1'
ROUTE_STUB_RECIPE = 'rocksuite-gap-route-v2'


# A parking must be on or beside a mapped road or path (user 2026-11-19, Monte Rodel "Place P2", 50 m into the forest:
# "the closest path is 50 meters away. so you're expect to drive thru 50 meters of forest to park. this is obviously non
# sensical and can be detected"; "path or road of course"). One farther than PARKING_WAY_METRES from every mapped way is
# revised: moved onto the nearest car-accessible way within PARKING_REVISE_METRES when that way is unambiguous, otherwise
# left unplaced, so its sector's other placed parking or the sector's road estimate applies instead.
PARKING_CHECK_RECIPE = 'rocksuite-parking-road-check-v1'
PARKING_WAY_METRES = 25
PARKING_REVISE_METRES = 100
RECIPES = {'parking': PARKING_RECIPE, 'parking_check': PARKING_CHECK_RECIPE, 'trace': TRACE_RECIPE, 'route': ROUTE_RECIPE}
MAX_SECTIONS = 512  # The record model's bound on one segment's sections.
CHUNK = 512
# No approach geometry without a Valhalla comparison: these answers leave written directions only.
WITHHELD = ('OUTSIDE_COVERAGE', 'UNREPRESENTABLE')


def evidence_recipe(operation, data):
    # The opt-in travels with the immutable work item. Retried v1 units still
    # ask the owner the v1 question even after the producer enables stubs.
    if operation == 'trace':
        return TRACE_RECIPE if data.get('comparisonRecipe') == TRACE_RECIPE else LEGACY_TRACE_RECIPE
    return ROUTE_STUB_RECIPE if operation == 'route' and data.get('stubs') is True else RECIPES[operation]


def trace_input(data):
    return {k: v for k, v in data.items() if k not in ('retainedProof', 'comparisonRecipe')}


def active_gap_context(candidate, owner, source_id):
    """Choose the current comparison recipe without copying owner geometry.

    An already accepted shared path of this source can contain current
    gap-aware TRACE proof. A later ordinary sibling must not silently
    regress that proof to the legacy comparison just because it has no
    pending/marked writer capability. Actual source trace receipts are still
    recomputed and verified through the existing owner ledger.
    """
    states={s['record']['id']:s for s in owner.get('records',())}
    for record in candidate.get('records',()):
        if 'referenceRevision' in record or record.get('fields',{}).get('kind')!='PATH_SEGMENT':
            continue
        state=states.get(record['id'])
        if not state or state['record'].get('stage')=='ARCHIVED':
            continue
        key='rocksuite:'+str(source_id)+':'+record['id']
        claims=[c for c in state.get('contributions',()) if c.get('key')==key and c.get('withdrawn') is False]
        if len(claims)!=1 or claims[0]['fields'].get('kind')!='PATH_SEGMENT':
            continue
        if any(c.get('mode')=='TRACE' and isinstance(c.get('gaps'),list) for c in claims[0]['fields'].get('traceComparisons',())):
            return True
    return False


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
        old = {}
        for saved in free(state['record'].get('pathSections') or []):
            old.setdefault(saved['path']['segmentId'], []).append(saved)
        sections = fields.get('pathSections') or []
        split_route = len(sections) > 1 and any(c.get('mode') == 'ROUTE' and c.get('outcome') == 'ROUTED'
                                                for c in fields.get('traceComparisons') or [])
        for section in free(sections):
            path = section['path']
            predecessors = old.get(path['segmentId'])
            if not predecessors or section.get('traversal') or not any(s['kind']=='GUIDEBOOK' for s in path['sources']):
                continue
            if state.get('corrections', {}).get('pathSections'):
                # The canonical owner overlays the surveyed correction when resolving the source contribution.
                continue
            # A routed centre and its stubs share an ID. Replay each unchanged
            # section against its own geometry before considering a revision.
            saved = next((old for old in predecessors if old['coordinates']==section['coordinates']
                          and old['path']['evidence']==path['evidence']
                          and old['path']['classification']==path['classification']), None)
            same = saved is not None
            former = (saved or max(predecessors, key=lambda old: old['path']['revision']))['path']
            path['revision'] = former['revision'] + int(not same)
            if same:
                section['path'] = copy.deepcopy(former)
            else:
                # The old mapped section does not provide network evidence for a new stub.
                if not (split_route and path['classification'] == 'ESTIMATED_CONNECTOR'):
                    keys = {(s['sourceId'],s['edition']) for s in path['sources']}
                    path['sources'] += [s for s in former['sources'] if (s['sourceId'],s['edition']) not in keys]
                path['derivedFrom'] = former['derivedFrom']
            changes.append([record['id'], path['segmentId'], path['revision']])
    if changes:
        candidate['dependencySha256'] = wire_digest([candidate['dependencySha256'], sorted(changes)])


def _proof_unit(db, version, candidate, resource, operation, data):
    """The shared unit for one owner proof, its requirement, and its verified receipt once retained."""
    from .climb_requirements import unit as requirement
    if operation == 'trace' and candidate.get('_approachCurrent'):
        stored = {**data, 'comparisonRecipe': TRACE_RECIPE}
    else:
        stored = data
    recipe = evidence_recipe(operation, stored)
    key = wire_digest([recipe, data])
    if operation == 'trace' and not db.execute('SELECT 1 FROM units WHERE id=%s',
                                                (stable_id(version['id'], 'climb_approach_route', key),)).fetchone():
        previous = EARLIER_TRACE_RECIPES if recipe == TRACE_RECIPE else EARLIER_TRACE_RECIPES[1:]
        for earlier_recipe in previous:
            earlier = db.execute('''SELECT id,receipt->>'proofBlob' blob,input->'retainedProof' retained FROM units
                WHERE id=%s AND receipt ? 'proofBlob' ''',
                (stable_id(version['id'], 'climb_approach_route', wire_digest([earlier_recipe, data])),)).fetchone()
            if earlier and earlier['blob']:
                # A proof is bound to the request it was issued for. Keep the original request ID over upgrades.
                kept = earlier['retained'] if earlier['retained'] and earlier['retained'].get('proofBlob') == earlier['blob'] else None
                stored = {**stored, 'retainedProof': kept or {'unitId': str(earlier['id']), 'proofBlob': earlier['blob']}}
                break
    create = foreground_unit if candidate.get('_foreground') else add_unit
    unit_id = create(db,version['id'],'climb_approach_route',key,stored)
    row = db.execute('SELECT receipt FROM units WHERE id=%s', (unit_id,)).fetchone()
    receipt = row['receipt'] if row else None
    # A new recipe is a new immutable requirement; do not append its work to the old verified requirement.
    requirement_input = {**data, 'comparisonRecipe': recipe} if operation == 'trace' and recipe == TRACE_RECIPE else data
    requirement(db, version['id'], candidate, resource, 'approach-routing', requirement_input, [unit_id], receipt)
    if receipt is not None and (receipt.get('recipe') != recipe or receipt['dependencySha256'] != key
                                or receipt['resultSha256'] != wire_digest(receipt['result'])):
        raise ValueError('approach_routing_receipt_mismatch')
    if operation == 'trace' and receipt is not None:
        candidate['_usedCurrentTrace' if recipe == TRACE_RECIPE else '_usedLegacyTrace'] = True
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


def check_parkings(db, version, candidate):
    """Every placed source parking checked against the pinned network, one shared owner proof per parking.

    Returns (pending, revised parking ids). A parking a person placed on the owner keeps its correction there; a
    reference, an estimate (already on a road) or a parking outside the network is left as it is."""
    pending, revised, completed, checks = False, [], [], []
    for record in candidate['records']:
        fields = record['fields']
        point = fields['kind'] == 'PARKING' and fields['spatial'].get('point')
        if not point or 'referenceRevision' in record or fields.get('parkingEstimate') or not fields.get('sources'):
            continue
        data = {'operation': 'parking_check', 'sourceId': str(version['source_id']), 'parkingId': record['id'],
                'point': point['coordinates'], 'reviseMetres': PARKING_REVISE_METRES}
        done, receipt = _proof_unit(db, version, candidate, 'parking-check:'+record['id'], 'parking_check', data)
        if not receipt:
            candidate['errors'].append('approach_routing_pending:'+record['id'])
            pending = True
            continue
        result = receipt['result']
        way, road = result.get('way'), result.get('road')
        if not result.get('covered'):
            outcome = 'UNMEASURED' if result.get('unmeasured') else 'OUTSIDE_NETWORK'
        elif way and way['metres'] <= PARKING_WAY_METRES:
            outcome = 'ON_WAY'
        elif road:
            outcome = 'MOVED_TO_ROAD'
            spatial = fields['spatial']
            spatial.update(point={'type': 'Point', 'coordinates': road['point']}, precision='APPROXIMATE',
                           horizontalUncertaintyMetres=max(spatial.get('horizontalUncertaintyMetres') or 0, round(road['metres'])))
            fields['parkingEstimate'] = {'basis': 'NEARBY_ROAD', 'evidenceIds': record['evidenceIds']}
        else:
            outcome = 'UNPLACED'
            fields['spatial'].update(point=None, footprint=None, precision='UNKNOWN', horizontalUncertaintyMetres=None)
        if outcome in ('MOVED_TO_ROAD', 'UNPLACED'):
            # Only a revision binds the climb to its proof: a parking left as it is changes nothing the climb holds,
            # so the check alone never re-delivers a climb.
            revised.append(record['id'])
            completed.append(done)
        checks.append({'parkingId': record['id'], 'outcome': outcome, 'point': point['coordinates'],
                       'wayMetres': way and way['metres'], 'roadMetres': road and road['metres']})
    if checks:
        candidate['parkingChecks'] = checks
    _retain(candidate, completed)
    return pending, revised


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
        if os.environ.get('ENGINE_APPROACH_ROUTE_STUBS') == 'on':
            data['stubs'] = True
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
        fields['line'] = {**fields['line'], 'coordinates': [p for i, section in enumerate(result['sections'])
                                                          for p in section['coordinates'][int(i > 0):]]}
        fields['traceComparisons'] = [result['comparison']]
        routed = routed or result['outcome'] == 'ROUTED'
    _retain(candidate, completed)
    return pending, withheld, routed


# A walk the router could not route is never delivered as a straight line (19h; user 2026-11-21: "make the approach stack
# not work where there is no routing … keeping just the parking and original guidebook maps. this is better than
# inventing"; sidecar-e7 2026-11-22, after Mito's 620 m straight connector from its parking). The approach keeps the guide's
# words and its parking, the sector its original maps. Only a short gap between routed or traced stretches stays an
# unverified connector.
GAP_CONNECTOR_METRES = 50


def _no_route(segment):
    comparisons = segment['fields'].get('traceComparisons') or []
    return len(comparisons) == 1 and comparisons[0].get('mode') == 'ROUTE' and comparisons[0].get('outcome') == 'NO_ROUTE'


def unrouted_walks(candidate):
    """The segments of every approach the router left straight: all its segments NO_ROUTE connectors (the whole walk a
    line from the parking to the sector, at any length), or one NO_ROUTE connector longer than GAP_CONNECTOR_METRES
    between its compared stretches."""
    records = {r['id']: r for r in candidate['records']}
    found = set()
    for approach in candidate['records']:
        ids = approach['fields'].get('segmentIds') or [] if approach['fields']['kind'] == 'APPROACH' else []
        segments = [records[i] for i in ids if i in records]
        if not ids or len(segments) != len(ids):
            continue
        straight = [s for s in segments if _no_route(s)]
        if straight and (len(straight) == len(segments) or any(
                _length((s['fields'].get('line') or {}).get('coordinates') or []) > GAP_CONNECTOR_METRES for s in straight)):
            found |= set(ids)
    return found


# A walk routed for written directions to a sector with no border must agree with what the guide says of it (contract
# session, 2026-11-20): a stated distance D within [0.5 D, 2 D] (guides round, and often understate), a stated time of M
# minutes within [25 M, 100 M] metres (1.5 to 6 km/h, a steep path to a brisk flat walk).
DISTANCE_BAND = (0.5, 2.0)
METRES_PER_MINUTE = (25, 100)


def _length(coordinates):
    import math
    return sum(math.hypot((b[0] - a[0]) * 111320 * math.cos(math.radians((a[1] + b[1]) / 2)), (b[1] - a[1]) * 110540)
               for a, b in zip(coordinates, coordinates[1:]))


def disagreeing_walks(candidate):
    """(approach id, its segment ids, what was measured) for each routed written-directions walk to a sector with no
    border whose length contradicts the distance or time its words state. A walk the guide draws, or one ending at a
    border, is measured by the owner's own comparisons instead."""
    access = candidate.get('access') or {}
    records = {r['id']: r for r in candidate.get('records', [])}
    sector = records.get(access.get('sectorId'))
    if not sector or ((sector['fields'].get('spatial') or {}).get('footprint')):
        return []
    found = []
    for approach in records.values():
        fields = approach['fields']
        if fields['kind'] != 'APPROACH' or fields.get('sectorId') != sector['id']:
            continue
        stated = fields.get('sourceAccess') or {}
        segments = [records[s] for s in fields.get('segmentIds') or () if s in records]
        if stated.get('originalLine') or not segments or not all(
                s['fields'].get('generated') and s['fields'].get('traceComparisons') for s in segments):
            continue
        length = sum(_length((s['fields'].get('line') or {}).get('coordinates') or []) for s in segments)
        metres, minutes = stated.get('metres'), stated.get('minutes')
        wrong = (metres and not DISTANCE_BAND[0] * metres <= length <= DISTANCE_BAND[1] * metres) or \
                (minutes and not METRES_PER_MINUTE[0] * minutes <= length <= METRES_PER_MINUTE[1] * minutes)
        if wrong:
            found.append((approach['id'], [s['id'] for s in segments],
                          {'routedMetres': round(length), 'statedMetres': metres, 'statedMinutes': minutes}))
    return found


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
    """Parking checks and estimates, compared guide stretches, routed gaps, then the access they measure."""
    checking, revised = check_parkings(db, version, candidate)
    # A parking the check left unplaced is estimated on its sector's nearest road, or left out beside a placed one.
    pending = estimate_parkings(db, version, candidate) or checking
    left_out = suppress_unplaced_parkings(candidate)
    traced, withheld, aligned = prepare_traces(db, version, candidate)
    if pending or traced:
        # Every connector starts from a compared line's own ends and a placed parking.
        return
    from .climb_assembly import compiler
    access = candidate.get('access')
    if access and (left_out or revised):
        candidate['access'] = access = compiler('recomputeAccess', {'records': candidate['records'], 'sectorId': access['sectorId']})
    finished = False
    if access and any(r['fields'].get('sourceAccess', {}).get('guideEvidence') for r in candidate['records']):
        # Without a border: the sector's real rock positions, as the assembler had them (sector_rocks, train 20 E′).
        from .climb_work import outline_structure
        from .sector_rocks import MOST, for_subjects as sector_rock_targets
        sector = next((r for r in candidate['records'] if r['id'] == access['sectorId']), None)
        own = [s['subjectId'] for s in ((sector or {}).get('fields') or {}).get('sources') or []
               if s.get('sourceId') == str(version['source_id'])]
        rocks = sorted({tuple(p) for points in sector_rock_targets(db, version['id'], outline_structure(db, version), own).values()
                        for p in points})[:MOST]
        final = compiler('finishGuideAccess', {'records': candidate['records'], 'sectorId': access['sectorId'],
                                               **({'sectorRocks': [list(p) for p in rocks]} if rocks else {})})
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
    unrouted = unrouted_walks(candidate)
    if unrouted:
        # Written directions and the parking only; a straight line is never measured against the guide's words either.
        withhold(candidate, unrouted)
        withheld |= unrouted
        candidate['accessRoutingYieldedNothing'] = True
    for approach, segments, measured in disagreeing_walks(candidate):
        # The routed walk contradicts the guide's own distance or time: a visible finding, never delivered geometry.
        withheld |= set(segments)
        candidate['errors'] = sorted({*candidate['errors'], 'approach_route_disagrees:' + approach})
        candidate.setdefault('approachDisagreements', []).append({'approachId': approach, **measured})
    # A segment neither compared nor routed is never delivered as geometry.
    withheld |= {r['id'] for r in candidate['records'] if r['fields']['kind'] == 'PATH_SEGMENT'
                 and 'referenceRevision' not in r and not r['fields'].get('traceComparisons')}
    if withheld:
        withhold(candidate, withheld)
    if access and (withheld or routed or aligned and not finished):
        candidate['access'] = compiler('recomputeAccess', {'records': candidate['records'], 'sectorId': access['sectorId']})


class EvidenceTooLarge(RuntimeError):
    """The owner refused the request's network selection as over its byte bound (HTTP 413)."""


def fetch_proof(source_id, request):
    url = os.environ['ROCKDB_APPROVED_DELIVERY_ORIGIN']+'/v1/climbing/sources/'+source_id+'/approach-evidence'
    with httpx.Client(timeout=45, follow_redirects=False) as client:
        with client.stream('POST', url, json=request,
                headers={'authorization': 'Bearer '+token('ROCKDB_APPROVED_DELIVERY_TOKEN_FILE')}) as response:
            if response.status_code == 413:
                # The owner's bounded shard selection around this request is too large: permanent for this release.
                raise EvidenceTooLarge('approach_evidence_selection_too_large')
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
    if operation == 'trace' and unit['input_key'] != wire_digest([evidence_recipe(operation, data), trace_input(data)]):
        raise ValueError('approach_routing_recipe_retired')
    source = data['sourceId']
    try:
        if operation == 'parking':
            request = {'requestId': str(unit['id']), 'point': data['point']}
            value = {'sourceId': source, 'request': request, 'outline': data.get('outline')}
            name = 'estimateParking'
        elif operation == 'parking_check':
            request = {'requestId': str(unit['id']), 'point': data['point']}
            value = {'sourceId': source, 'request': request, 'reviseMetres': data['reviseMetres']}
            name = 'checkParking'
        elif operation == 'trace':
            trace = data['section']['coordinates']
            request = {'requestId': str(unit['id']), 'point': trace[-1], 'trace': trace}
            value = {k: data[k] for k in ('sourceId', 'chunkId', 'section', 'first', 'last')} | {'request': request}
            value['comparisonRules'] = 7 if evidence_recipe(operation, data) == TRACE_RECIPE else 6
            name = 'alignGuideSection'
        else:
            start, end = data['section']['coordinates']
            route = {'from': start, 'to': end}
            if data.get('stubs') is True:
                route['stubs'] = True
            request = {'requestId': str(unit['id']), 'point': start, 'route': route}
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
            try:
                body = fetch_proof(source, request)
            except EvidenceTooLarge:
                if operation != 'parking_check':
                    raise
                # A check the owner cannot prove leaves the parking as it is, stated, instead of holding the climb.
                result = {'covered': False, 'unmeasured': 'approach_evidence_selection_too_large', 'way': None, 'road': None}
                return {'recipe': evidence_recipe(operation, data), 'dependencySha256': unit['input_key'], 'proofBlob': None,
                        'resultSha256': wire_digest(result), 'result': result}
            # The proof goes to the assembler as the bytes the owner sent; the engine never parses it.
            result = compiler(name, value, raw={'proof': body})
        # Proof expiry is checked now, before immutable retention. Replays reuse the committed calculation.
        return {'recipe': evidence_recipe(operation, data), 'dependencySha256': unit['input_key'], 'proofBlob': kept or blobs.put(body),
                'resultSha256': wire_digest(result), 'result': result}
    finally:
        body = None
        trim()


def commit(db, unit, result, *, dispatch=True):
    from .climb_assembly import request
    data = unit['input']
    operation = data.get('operation')
    if (operation not in RECIPES or result['recipe'] != evidence_recipe(operation, data)
            or result['dependencySha256'] != unit['input_key']
            or result['resultSha256'] != wire_digest(result['result'])):
        raise ValueError('approach_routing_receipt_mismatch')
    if operation == 'trace' and unit['input_key'] != wire_digest([evidence_recipe(operation, data), trace_input(data)]):
        raise ValueError('approach_routing_recipe_retired')
    if operation == 'trace' and result['recipe'] == TRACE_RECIPE:
        existing = db.execute('SELECT receipt FROM units WHERE id=%s FOR UPDATE', (unit['id'],)).fetchone()
        if not existing:
            raise ValueError('approach_routing_receipt_mismatch')
        if existing['receipt'] is not None:
            if existing['receipt'] != result:
                raise ValueError('approach_routing_receipt_immutable')
            return
    db.execute('UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL,retry_at=NULL WHERE id=%s',
               (Jsonb(result), unit['id']))
    from .progress import mark
    mark(db, 'approach_' + str(operation or 'unknown'), unit['id'])
    if dispatch:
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


def has_source_traces(candidate):
    return any((section := _single_free(r)) and section['path']['classification'] == 'UNVERIFIED'
               and any(s['kind'] == 'GUIDEBOOK' for s in section['path'].get('sources', []))
               for r in candidate.get('records', []) if 'fields' in r)


def assert_current_delivery(db, version_id, candidate):
    """No new current-rules seal may use a legacy TRACE calculation, including omitted paths."""
    from .climb_assembly import EvidenceChanged
    verified = set()
    for expected in candidate.get('traceReceipts', []):
        row = db.execute("SELECT input,receipt FROM units WHERE id=%s AND version_id=%s AND kind='climb_approach_route'",
                         (expected['assessmentId'], version_id)).fetchone()
        receipt = row['receipt'] if row else None
        if not receipt:
            raise EvidenceChanged('approach_comparison_recipe')
        if row['input'].get('operation') == 'trace':
            if (receipt.get('recipe') != TRACE_RECIPE or evidence_recipe('trace', row['input']) != TRACE_RECIPE
                    or expected['dependencySha256'] != wire_digest([TRACE_RECIPE, trace_input(row['input'])])
                    or expected['resultSha256'] != receipt.get('resultSha256')
                    or wire_digest(receipt['result']) != expected['resultSha256']):
                raise EvidenceChanged('approach_comparison_recipe')
            if comparison := receipt['result'].get('comparison'):
                verified.add(wire_digest(comparison))
    for record in candidate.get('records', []):
        if 'referenceRevision' not in record and record['fields']['kind'] == 'PATH_SEGMENT':
            for comparison in record['fields'].get('traceComparisons', []):
                if comparison['mode'] == 'TRACE' and wire_digest(comparison) not in verified:
                    raise EvidenceChanged('approach_comparison_recipe')
