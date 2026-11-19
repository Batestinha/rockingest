"""Deterministic facility assembly and delivery: one rocksuite.facility-contribution.v1 per venue.

Rockingest assembles every facility source's adopted reading (facility_reading.py) into one record per venue
(user, 2026-11-19: gyms become Rockingest-fed; it may set status and admission, its checked readings count as
verification, it may create venues keyed by explicit outside IDs, and operator site > directory > OSM):

- Statements merge ONLY through explicit IDs or links. Directory listings and OpenStreetMap elements are strong
  identities. An operator host or a social page is weak: it joins statements only when it points at one venue, and
  it never creates a venue alone (a venue only an operator website identifies waits for a listing that links it).
- Each value comes from the highest-precedence statement that states it; a lower one fills only what a higher one
  leaves unknown. verifiedAt is the capture time of the newest verified reading that established both status and
  admission. References are every page used, with its capture time.
- A venue attaches to an owner venue (the reviewed seed included) through the aliases in the owner's facility
  snapshot; with none it is created under a facility id minted from its establishing alias.
- A venue is re-delivered only when its content changes. An identical weekly capture keeps the delivered basis; the
  basis moves to the newest capture at least every REFRESH_DAYS (well inside the three-month verification window).
- WITHDRAW only when every source of a delivered venue is retired (SOURCE_RETIRED). A closure is status CLOSED.
- Anything unresolvable waits in facility_work with an explicit blocker and its automatic next step.

The ledger, receipts, idempotency, producer seal and revision lineage follow the climb deliveries
(climb_assembly.py); the owner validates and accepts under facility rules v1.
"""
import json
import logging
import os
import re
import time
from collections import defaultdict
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from pathlib import Path

import httpx
import jsonschema
from dbos import DBOS
from psycopg.types.json import Jsonb

from .db import audit, connect, enqueue, stable_id
from .delivery import owner_deliveries_paused, source_copy, token
from .fact_revisions import wire_digest
from .facility_reading import POLICY, iso, now

CONTRACT = 'rocksuite.facility-contribution.v1'
RECIPE = 'rocksuite-facility-assembly-v1'
RULES_VERSION = 1
SEAL_REQUEST = 'rocksuite.facility-seal.request.v1'
SEAL = 'rocksuite.facility-seal.v1'
RECEIPT = 'rocksuite.facility-receipt.v1'
SNAPSHOT = 'rocksuite.facility-snapshot.v1'
RANK = {'OPERATOR': 3, 'DIRECTORY': 2, 'OSM': 1}
LABEL = {'OPERATOR': 'Operator website', 'DIRECTORY': 'Directory listing', 'OSM': 'OpenStreetMap'}
WORDS = {'name': 'name', 'ids': 'listing', 'website': 'website', 'address': 'address', 'position': 'map position',
         'status': 'operating status', 'access': 'admission', 'openingHours': 'opening hours',
         'capabilities': 'climbing types', 'boards': 'boards'}
SOURCE_ORDER = ('ROCK_CLIMBING_PORTUGAL', 'OSM', 'BOARD_DIRECTORY', 'OPERATOR', 'OTHER')
CAPABILITY_FIELDS = ('bouldering', 'lead', 'topRope', 'autoBelay')
REFRESH_DAYS = 30
RECONCILE_SECONDS = 3600
RETRY_SECONDS = 300
SEAL_CHECK_SECONDS = 120
RESUME_AFTER_MINUTES = 10
MAX_REASSEMBLE = 3
MAX_REFERENCES = 32
MAX_EXTERNAL_IDS = 64
MAX_SOURCES = 64
# Refusals that the same content would meet again: held until the venue's inputs change.
HOLD_CODES = ('facility_identity_conflict', 'facility_rules_refused', 'invalid_climbing_request',
              'facility_payload_not_normalized', 'facility_parent_unavailable', 'facility_payload_invalid')
# Refusals a fresh owner snapshot answers: assembled again at once.
REASSEMBLE_CODES = ('facility_identity_mismatch', 'facility_revision_conflict', 'facility_withdrawal_without_head',
                    'facility_idempotency_conflict', 'REVISION_CONFLICT', 'DELIVERY_CONFLICT', 'SOURCE_REVISION_CONFLICT',
                    'facility_evidence_changed')
NEXT_STEP = {
    'facility_position_unknown': 'No map link places it and no source prints an address found at street level; assembled '
                                 'again whenever any of its sources is read again (weekly checks).',
    'facility_geocode_pending': 'Its printed address is being looked up on the map; a lookup that fails is retried with '
                                'backoff.',
    'facility_identity_weak': 'Only an operator website or a social page identifies it, which cannot create a venue; waits '
                              'for a directory or OpenStreetMap listing that links it, assembled again on every reading.',
    'facility_identity_missing': 'No explicit outside ID identifies it; assembled again whenever its source is read again.',
    'facility_identity_ambiguous': 'Its only identity points at several venues; assembled again whenever a source is read again.',
    'facility_identity_conflict': 'Its IDs belong to two owner venues; a person merges them in Rockdev. Checked against the '
                                  'owner snapshot every hour.',
    'facility_identity_split': 'Another statement group holds the same venue; assembled again on every reading.',
    'facility_rules_refused': 'The owner refused this content; assembled again when its readings change.',
    'invalid_climbing_request': 'The owner refused the envelope; assembled again when its readings change.',
    'facility_payload_not_normalized': 'The owner refused the envelope form; assembled again when its readings change.',
    'facility_parent_unavailable': 'The owner refused its parent; assembled again when its readings change.',
    'facility_payload_invalid': 'The producer rules refused the envelope; assembled again when its readings change.',
    'facility_person_owned': 'People created this venue in Rockdev and it stays theirs; Rockingest does not update it. '
                             'Checked against the owner snapshot every hour.',
    'facility_merge_withdrawal_pending': 'People merged this venue with another that a facility of ours holds; that '
                                         'facility is withdrawn first, then this one is delivered.',
    'facility_owner_conflict_repeated': 'The owner refused this content several times; checked against the owner snapshot '
                                        'every hour.',
    'facility_evidence_missing': 'No current reading states this delivered venue; its last revision stays. Assembled again '
                                 'when its sources are read again; withdrawn only when every source is retired.',
    'facility_withdrawal_unavailable': 'Every source is retired but the last accepted revision or the retirement request is '
                                       'missing; checked every hour.',
}
UUID = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
HEX64 = re.compile(r'^[a-f0-9]{64}$')
EXTERNAL_FORMS = {
    'ROCK_CLIMBING_PORTUGAL': re.compile(r'^[a-z0-9]+(-[a-z0-9]+)*$'),
    'OSM': re.compile(r'^(node|way|relation)/[1-9][0-9]*$'),
    'OPERATOR': re.compile(r'^(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+|instagram:[a-z0-9._]{1,30})$'),
    'BOARD_DIRECTORY': re.compile(r'^[a-z0-9-]+:\S(?:.*\S)?$'),
    'OTHER': re.compile(r'^[a-z0-9-]+:\S(?:.*\S)?$'),
}
FACT_FIELDS = ('name', 'website', 'address', 'status', 'access', 'accessNotes', 'openingHours', 'capabilities', 'boards')
DATETIME = re.compile(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$')


CONTRACTS = Path(__file__).with_name('contracts')
_validators = {}


def schema_errors(name, value):
    """Structural errors against the owner's generated JSON schema (package 2.2.0, vendored under contracts/)."""
    if name not in _validators:
        _validators[name] = jsonschema.Draft7Validator(json.loads((CONTRACTS / f'rockexplorer.{name}.schema.json').read_text()))
    return sorted({'schema:' + ('/'.join(str(p) for p in error.absolute_path) or '$')[:200]
                   for error in _validators[name].iter_errors(value)})[:20]


class EvidenceChanged(ValueError):
    def __init__(self, check):
        super().__init__('facility_evidence_changed')
        self.check = check


def alias(source, identifier):
    """The owner alias of an explicit ID: facility:<SOURCE>:<encodeURIComponent(id)>."""
    return 'facility:' + source + ':' + quote(identifier, safe="!~*'()")


def request(db):
    """Readings, retirements and delivery outcomes ask for one more pass over the whole facility catalogue."""
    db.execute('UPDATE facility_assembly_state SET generation=generation+1 WHERE id=1')


# --- Statements -------------------------------------------------------------------------------------------------

def source_readings(db):
    """Per current facility source, its settled readings newest first (light rows, no venue bodies)."""
    rows = db.execute('''SELECT r.id,r.version_id,r.source_id,r.evidence_sha256,r.recipe,r.state,r.verify_unit_id,
            r.checked_at,v.number,v.sha256
        FROM facility_readings r JOIN versions v ON v.id=r.version_id JOIN sources s ON s.id=r.source_id
        WHERE s.reading_policy=%s AND s.retired_at IS NULL ORDER BY r.source_id,v.number DESC''', (POLICY,)).fetchall()
    readings = defaultdict(list)
    for row in rows:
        readings[str(row['source_id'])].append(row)
    return readings


def runs(readings):
    """Each source's content reading and its trailing run of readings with identical evidence.

    The content reading is the newest one with evidence: a failed capture states nothing, and a reading the independent
    check rejected wholesale does not erase what an earlier verified reading established (it is read again later)."""
    result = {}
    for source_id, rows in readings.items():
        with_evidence = [r for r in rows if r['state'] not in ('no_evidence', 'unverified')]
        if not with_evidence:
            continue
        content = with_evidence[0]
        run = []
        for row in with_evidence:
            if row['evidence_sha256'] != content['evidence_sha256'] or row['recipe'] != content['recipe']:
                break
            run.append(row)
        result[source_id] = {'content': content, 'run': run}
    return result


def bodies(db, ids):
    return {str(r['id']): r for r in db.execute('SELECT id,venues,pages FROM facility_readings WHERE id=ANY(%s::uuid[])',
                                                ([str(i) for i in ids],)).fetchall()}


def statements_for(source_id, content, basis, body, basis_body):
    """What one source states about each of its venues, with the basis reading's provenance and capture times."""
    times = {p['number']: p['capturedAt'] for p in basis_body['pages']}
    urls = {p['number']: p['url'] for p in basis_body['pages']}
    result = []
    for venue in body['venues']:
        cited = sorted({n for numbers in venue['pages'].values() for n in numbers})
        result.append({**venue, 'sourceId': source_id, 'readingId': str(basis['id']), 'versionId': str(basis['version_id']),
                       'sha256': basis['sha256'], 'verifyUnitId': str(basis['verify_unit_id']) if basis['verify_unit_id'] else None,
                       'times': {n: times[n] for n in cited if n in times}, 'urls': {n: urls[n] for n in cited if n in urls},
                       'checkedAt': max((times[n] for n in cited if n in times), default=iso(basis['checked_at']))})
    return result


def strong(statement, banned=frozenset()):
    return sorted(alias(i['source'], i['id']) for i in statement['ids'] if i['strong'] and alias(i['source'], i['id']) not in banned)


def weak(statement, banned=frozenset()):
    return sorted(alias(i['source'], i['id']) for i in statement['ids'] if not i['strong'] and alias(i['source'], i['id']) not in banned)


def _merge(statements, banned, anchored, venues=None):
    parent = list(range(len(statements)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(a, b):
        a, b = find(a), find(b)
        if a != b:
            parent[max(a, b)] = min(a, b)
    owner = {}
    for index, statement in enumerate(statements):
        for name in strong(statement, banned):
            if name in owner:
                union(index, owner[name])
            else:
                owner[name] = index
    # One owner venue's aliases are linked explicitly: a person merged them, or they came in together.
    held = {}
    for index, statement in enumerate(statements):
        for name in strong(statement, banned) + weak(statement, banned):
            record = (venues or {}).get(name)
            if record is None:
                continue
            if record in held:
                union(index, held[record])
            else:
                held[record] = index
    strong_root = {i: find(i) for i, s in enumerate(statements) if strong(s, banned)}
    holders = defaultdict(list)
    for index, statement in enumerate(statements):
        for name in weak(statement, banned):
            holders[name].append(index)
    culprits = set()
    for name, members in holders.items():
        roots = {strong_root[i] for i in members if i in strong_root}
        if len(roots) > 1:
            culprits.add(name)  # One operator host or page for several listed venues identifies none of them.
        elif roots or name in anchored:
            # A weak identity joins its holders to the one listed venue holding it, or to the one owner venue it names.
            # Statements sharing only an unanchored weak identity stay apart: a host may run several venues.
            for index in members[1:]:
                union(members[0], index)
    # A weak identity that ends up joining two strong groups points at several venues: it identifies none of them.
    groups = defaultdict(list)
    for index in range(len(statements)):
        groups[find(index)].append(index)
    for members in groups.values():
        roots = {strong_root[i] for i in members if i in strong_root}
        if len(roots) > 1:
            culprits.update(name for i in members for name in weak(statements[i], banned))
    return [sorted(m) for m in sorted(groups.values())], culprits


def merge(statements, venues=None):
    """Components of statements joined only through explicit IDs or links. Returns (components, banned weak aliases).

    ``venues`` maps each alias that names exactly one owner venue to that venue: those aliases are linked."""
    banned = set()
    venues = venues or {}
    while True:
        components, culprits = _merge(statements, banned, set(venues), venues)
        if not culprits:
            return [[statements[i] for i in members] for members in components], banned
        banned |= culprits


def order(statement):
    return (-RANK[statement['relation']], -datetime.fromisoformat(statement['checkedAt'].replace('Z', '+00:00')).timestamp(),
            statement['sourceId'], statement['key'])


# --- Identity ---------------------------------------------------------------------------------------------------

def owner_index(owner):
    by_alias = defaultdict(set)
    for facility in owner.get('facilities', []):
        for name in facility.get('aliases', []):
            by_alias[name].add(facility['id'])
    heads = {h['facilityId']: h for h in owner.get('heads', [])}
    # Heads name the canonical venue. When people merged two venues that each carry a facility of ours, the venue keeps
    # the most established one (highest revision, then lowest id); the others are withdrawn as IDENTITY_ERROR.
    live = defaultdict(list)
    for head in owner.get('heads', []):
        if head['operation'] == 'UPSERT':
            live[head['recordId']].append(head)
    by_record = {}
    for head in owner.get('heads', []):
        current = by_record.get(head['recordId'])
        if current is None or (head['operation'] == 'UPSERT', head['revision'], [-ord(c) for c in head['facilityId']]) > \
                (current['operation'] == 'UPSERT', current['revision'], [-ord(c) for c in current['facilityId']]):
            by_record[head['recordId']] = head
    shared = {record: sorted(h['facilityId'] for h in heads_ if h['facilityId'] != by_record[record]['facilityId'])
              for record, heads_ in live.items() if len(heads_) > 1}
    records = {f['id']: f for f in owner.get('facilities', [])}
    # Gyms people created in Rockdev stay theirs (user, 2026-11-19): Rockingest never updates them.
    human = {f['id'] for f in owner.get('facilities', []) if f.get('createdByHuman')}
    return {'aliases': by_alias, 'heads': heads, 'byRecord': by_record, 'records': records, 'shared': shared, 'human': human}


def establishing(aliases):
    def rank(name):
        source = name.split(':', 2)[1]
        return (SOURCE_ORDER.index(source) if source in SOURCE_ORDER else len(SOURCE_ORDER), name)
    return min(aliases, key=rank)


def identify(component, banned, index, identities, taken, records=frozenset()):
    """(facility_id, record_id, None) for a venue, or (None, None, blocker). ``taken`` and ``records`` hold the facility
    ids and owner records earlier statement groups of this pass already hold."""
    names = sorted({n for s in component for n in strong(s, banned) + weak(s, banned)})
    strong_names = sorted({n for s in component for n in strong(s, banned)})
    if not names:
        ambiguous = any(alias(i['source'], i['id']) in banned for s in component for i in s['ids'])
        return None, None, {'code': 'facility_identity_ambiguous' if ambiguous else 'facility_identity_missing'}
    matched = sorted({record for n in names for record in index['aliases'].get(n, ())})
    if len(matched) > 1:
        return None, None, {'code': 'facility_identity_conflict',
                            'detail': {n: sorted(index['aliases'][n]) for n in names if n in index['aliases']}}
    mine = sorted({identities[n] for n in names if n in identities} - set(taken))
    if matched:
        record_id = matched[0]
        head = index['byRecord'].get(record_id)
        facility_id = head['facilityId'] if head else mine[0] if mine else stable_id('rocksuite-facility', establishing(names))
    elif mine:
        facility_id = mine[0]
        head = index['heads'].get(facility_id)
        record_id = head['recordId'] if head else facility_id
    elif strong_names:
        facility_id = stable_id('rocksuite-facility', establishing(strong_names))
        record_id = facility_id
    else:
        return None, None, {'code': 'facility_identity_weak', 'detail': {'aliases': names}}
    if facility_id in taken or record_id in records:
        return None, None, {'code': 'facility_identity_split', 'detail': {'facilityId': facility_id, 'recordId': record_id}}
    if record_id in index.get('human', ()):
        return facility_id, record_id, {'code': 'facility_person_owned', 'detail': {'recordId': record_id}}
    return facility_id, record_id, None


# --- Record -----------------------------------------------------------------------------------------------------

def build(component, banned, record_id, completed_at, geocodes=None):
    """The assembled record content of one venue, or (None, blocker).

    The position is a map link's point where any statement has one (by precedence), otherwise the geocoded printed
    address of the highest-precedence statement whose address was found at street level or finer."""
    from .facility_reading import address_key
    stmts = sorted(component, key=order)
    geocodes = geocodes or {}

    def first(predicate):
        return next((s for s in stmts if predicate(s)), None)
    name = first(lambda s: s['name'])
    position = first(lambda s: s['position'])
    if position:
        point = {'point': position['position']['point'], 'uncertaintyMetres': position['position']['uncertaintyMetres']}
    else:
        position = first(lambda s: s['address'] and (geocodes.get(address_key(s['address'])) or {}).get('status') == 'found')
        if not position:
            pending = [s['address'] for s in stmts if s['address'] and address_key(s['address']) not in geocodes]
            return None, {'code': 'facility_geocode_pending' if pending else 'facility_position_unknown'}
        found = geocodes[address_key(position['address'])]
        point = {'point': found['point'], 'uncertaintyMetres': found['uncertainty_metres']}
    website = first(lambda s: s['website'])
    address = first(lambda s: s['address'])
    status = first(lambda s: s['status'] != 'UNKNOWN')
    access = first(lambda s: s['access'] != 'UNKNOWN')
    hours = first(lambda s: s['openingHours'])
    capabilities, capability_statements = {}, []
    for field in CAPABILITY_FIELDS:
        chosen = first(lambda s, field=field: s['capabilities'][field] is not None)
        capabilities[field] = chosen['capabilities'][field] if chosen else None
        if chosen:
            capability_statements.append(chosen)
    boards_statement = first(lambda s: s['boards'])
    boards = list(boards_statement['boards']) if boards_statement else []
    if boards and capabilities['bouldering'] is False:
        boards, boards_statement = [], None  # A board offers bouldering: a higher source excluding it wins.
    references = {}
    for statement in stmts:
        for number, url in statement['urls'].items():
            fields = [f for f, numbers in statement['pages'].items() if number in numbers]
            entry = references.setdefault(url, {'url': url, 'checkedAt': statement['times'][number], 'fields': [],
                                                'relation': statement['relation']})
            entry['checkedAt'] = max(entry['checkedAt'], statement['times'][number])
            entry['fields'] += [f for f in fields if f not in entry['fields']]
            if RANK[statement['relation']] > RANK[entry['relation']]:
                entry['relation'] = statement['relation']
    ordered = sorted(references.values(), key=lambda r: (-RANK[r['relation']], r['url']))[:MAX_REFERENCES]
    times = {r['url']: r['checkedAt'] for r in ordered}
    verified = [max(times[s['urls'][n]] for n in s['pages']['status'] + s['pages']['access'] if s['urls'].get(n) in times)
                for s in stmts if s['status'] != 'UNKNOWN' and s['access'] != 'UNKNOWN'
                and any(s['urls'].get(n) in times for n in s['pages']['status'] + s['pages']['access'])]
    ids = {(i['source'], i['id']) for s in stmts for i in s['ids'] if alias(i['source'], i['id']) not in banned}
    external = sorted(ids, key=lambda i: (SOURCE_ORDER.index(i[0]), i[1]))[:MAX_EXTERNAL_IDS]
    readings = lambda *items: sorted({s['readingId'] for s in items if s})
    evidence = readings(*stmts)
    facts = {'name': readings(name), 'website': readings(website), 'address': readings(address),
             'status': readings(status), 'access': readings(access),
             'accessNotes': readings(access) if access and access['accessNote'] else [],
             'openingHours': readings(hours), 'capabilities': readings(*capability_statements),
             'boards': readings(boards_statement)}
    facility = {
        'status': status['status'] if status else 'UNKNOWN', 'access': access['access'] if access else 'UNKNOWN',
        'accessNotes': access['accessNote'] if access else '', 'address': address['address'] if address else '',
        'website': website['website'] if website else None, 'openingHours': hours['openingHours'] if hours else '',
        **capabilities, 'boards': boards, 'verifiedAt': max(verified) if verified else None,
        'references': [{'url': r['url'], 'checkedAt': r['checkedAt'],
                        'note': f"{LABEL[r['relation']]}: {_words(r['fields'])}."} for r in ordered],
        'externalIds': [{'source': s, 'id': i} for s, i in external]}
    fields = {'kind': 'CLIMBING_FACILITY', 'name': name['name'].strip()[:240], 'description': '', 'parentId': None,
              'visibility': 'PUBLIC', 'stage': 'DEVELOPMENT_STARTED', 'generated': False,
              'spatial': {'point': {'type': 'Point', 'coordinates': point['point']}, 'footprint': None,
                          'horizontalUncertaintyMetres': point['uncertaintyMetres'],
                          'precision': 'APPROXIMATE', 'evidenceIds': [position['readingId']]},
              'sources': [], 'characteristics': [], 'media': [], 'establishment': [], 'grade': None,
              'facility': facility, 'sectorIds': [], 'sectorId': None, 'parkingId': None, 'segmentIds': [], 'line': None}
    sources = sorted({(s['sourceId'], s['versionId'], s['sha256']) for s in stmts}, key=lambda s: (s[1], s[0]))[:MAX_SOURCES]
    content = {'recordId': record_id, 'fields': fields, 'aliases': sorted(alias(s, i) for s, i in external),
               'evidenceIds': evidence, 'factEvidence': {k: v for k, v in facts.items() if v},
               'sources': [{'sourceId': a, 'sourceDocumentId': b, 'sha256': c} for a, b, c in sources]}
    assessments = sorted({s['verifyUnitId'] for s in stmts if s['verifyUnitId']})
    return {'content': content, 'assessmentIds': assessments,
            'statements': [{'sourceId': s['sourceId'], 'readingId': s['readingId'], 'key': s['key']} for s in stmts]}, None


def _words(fields):
    words = [WORDS[f] for f in WORDS if f in fields]
    if not words:
        return 'venue identity'
    return words[0] if len(words) == 1 else ', '.join(words[:-1]) + ' and ' + words[-1]


# --- Producer rules (a Python mirror of facility rules v1, until the shared package's validator is pinned) --------------

def _datetime(value):
    if not isinstance(value, str) or not DATETIME.match(value):
        return None
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None


def _web(value):
    from .facility_reading import _url
    return isinstance(value, str) and value == value.strip() and len(value) <= 2048 and _url(value)[0] is not None


def rules_errors(payload):
    """Envelope shape plus facility rules v1; [] when the owner's rules should accept it."""
    errors = schema_errors('rocksuite_facility_contribution_v1', payload)
    if errors:
        return ['facility_schema_invalid', *errors]
    keys = {'schemaVersion', 'contract', 'idempotencyKey', 'facilityId', 'revision', 'revisionId', 'previousRevisionId',
            'operation', 'assembly', 'record', 'sources', 'approvals'}
    withdraw = payload.get('operation') == 'WITHDRAW'
    if set(payload) != keys | ({'withdrawal'} if withdraw else set()):
        return ['envelope_keys']
    if payload['schemaVersion'] != 1 or payload['contract'] != CONTRACT or payload['operation'] not in ('UPSERT', 'WITHDRAW'):
        errors.append('envelope_contract')
    if not all(isinstance(payload[k], str) and UUID.match(payload[k]) for k in ('idempotencyKey', 'facilityId', 'revisionId')):
        errors.append('envelope_ids')
    revision = payload['revision']
    if type(revision) is not int or revision < 1 or (payload['previousRevisionId'] is None) != (revision == 1) or (
            withdraw and revision < 2):
        errors.append('facility_revision_lineage')
    assembly = payload['assembly']
    if set(assembly) != {'id', 'recipe', 'rulesVersion', 'dependencySha256', 'completedAt', 'assessmentIds'} or \
            assembly['rulesVersion'] != RULES_VERSION or not UUID.match(str(assembly['id'])) or \
            not HEX64.match(str(assembly['dependencySha256'])) or not _datetime(assembly['completedAt']) or \
            not all(isinstance(a, str) and UUID.match(a) for a in assembly['assessmentIds']):
        return errors + ['facility_rules_version_required']
    record = payload['record']
    if set(record) != {'id', 'revision', 'fields', 'aliases', 'evidenceIds', 'factEvidence'} or record['revision'] != revision:
        return errors + ['record_shape']
    sources = payload['sources']
    if not 1 <= len(sources) <= MAX_SOURCES or len({s.get('sourceDocumentId') for s in sources}) != len(sources) or any(
            set(s) != {'sourceId', 'sourceDocumentId', 'sha256'} or not UUID.match(str(s['sourceId'])) or
            not UUID.match(str(s['sourceDocumentId'])) or not HEX64.match(str(s['sha256'])) for s in sources):
        errors.append('sources_shape')
    if withdraw:
        w = payload['withdrawal']
        if set(w) != {'kind', 'requestId', 'actorId', 'reason'} or w['kind'] not in ('SOURCE_RETIRED', 'IDENTITY_ERROR') or \
                not UUID.match(str(w['requestId'])) or not UUID.match(str(w['actorId'])) or not 1 <= len(w['reason']) <= 2000:
            errors.append('withdrawal_shape')
        return errors  # WITHDRAW skips the facility rules: it resends the last accepted record.
    return errors + facility_errors(record, assembly['completedAt'])


def bundle_errors(payload):
    """The owner's own facility rules v1: validateFacilityContribution of the pinned shared package 2.2.0, run through the
    assembler bundle. [] when they accept the envelope, else its named refusal."""
    from .climb_assembly import CompilerFailure, compiler
    try:
        compiler('validateFacility', payload)
    except CompilerFailure as error:
        found = re.search(r'facility_rules_refused:([a-z_]+)', error.detail or '')
        return ['facility_rules_refused:' + found[1] if found else 'facility_contract_invalid']
    return []


def facility_errors(record, completed_at):
    fields, errors = record['fields'], []
    completed = _datetime(completed_at)
    shape = {'kind': 'CLIMBING_FACILITY', 'description': '', 'visibility': 'PUBLIC', 'stage': 'DEVELOPMENT_STARTED',
             'generated': False, 'media': [], 'sources': [], 'establishment': [], 'characteristics': [], 'grade': None,
             'line': None, 'sectorIds': [], 'segmentIds': [], 'sectorId': None, 'parkingId': None}
    if any(fields.get(k, object()) != v for k, v in shape.items()) or set(fields) != set(shape) | {'name', 'parentId', 'spatial', 'facility'}:
        errors.append('facility_record_shape')
    if not isinstance(fields.get('name'), str) or not fields['name'] or fields['name'] != fields['name'].strip() or len(fields['name']) > 240:
        errors.append('facility_name_required')
    if fields.get('parentId') is not None and not isinstance(fields['parentId'], str):
        errors.append('facility_parent_unavailable')
    evidence = record['evidenceIds']
    if not evidence or len(set(evidence)) != len(evidence):
        errors.append('facility_evidence_unbound')
    spatial = fields.get('spatial') or {}
    point = (spatial.get('point') or {}).get('coordinates')
    if not (isinstance(point, list) and len(point) == 2 and -180 <= point[0] <= 180 and -90 <= point[1] <= 90) or \
            spatial.get('precision') not in ('PRECISE', 'APPROXIMATE') or spatial.get('horizontalUncertaintyMetres') is None:
        errors.append('facility_position_required')
    if not spatial.get('evidenceIds') or not set(spatial['evidenceIds']) <= set(evidence):
        errors.append('facility_position_evidence_required')
    facility = fields.get('facility') or {}
    errors += details_errors(facility)
    references = facility.get('references') or []
    if not references:
        errors.append('facility_reference_required')
    if any(not _datetime(r.get('checkedAt')) or (completed and _datetime(r['checkedAt']) > completed) for r in references):
        errors.append('facility_reference_time_invalid')
    external = facility.get('externalIds') or []
    if not external:
        errors.append('facility_external_id_required')
    if any(not EXTERNAL_FORMS.get(i.get('source'), re.compile('$^')).match(str(i.get('id'))) for i in external):
        errors.append('facility_external_id_format')
    if sorted(record['aliases']) != sorted(alias(i['source'], i['id']) for i in external) or \
            len(set(record['aliases'])) != len(record['aliases']):
        errors.append('facility_alias_not_explicit')
    facts = record['factEvidence']
    if set(facts) - set(FACT_FIELDS) or any(not ids or not set(ids) <= set(evidence) for ids in facts.values()):
        errors.append('facility_evidence_unbound')
    if facility.get('status') != 'UNKNOWN' and not facts.get('status'):
        errors.append('facility_status_evidence_required')
    if facility.get('access') != 'UNKNOWN' and not facts.get('access'):
        errors.append('facility_access_evidence_required')
    verified = facility.get('verifiedAt')
    if verified is not None and (facility.get('status') == 'UNKNOWN' or facility.get('access') == 'UNKNOWN' or
                                 not facts.get('status') or not facts.get('access') or
                                 verified not in {r.get('checkedAt') for r in references} or
                                 not _datetime(verified) or (completed and _datetime(verified) > completed)):
        errors.append('facility_verification_unsupported')
    return errors


def details_errors(facility):
    """FacilityDetailsSchema (vendored as rockexplorer.climbing_facility.schema.json) and its refinements."""
    from .facility_reading import ACCESSES, BOARDS, STATUSES
    keys = {'status', 'access', 'accessNotes', 'address', 'website', 'openingHours', 'bouldering', 'lead', 'topRope',
            'autoBelay', 'boards', 'verifiedAt', 'references', 'externalIds'}
    if set(facility) != keys:
        return ['facility_details_invalid']
    errors = []
    if facility['status'] not in STATUSES or facility['access'] not in ACCESSES:
        errors.append('facility_details_invalid')
    for key, bound in (('accessNotes', 2000), ('address', 1000), ('openingHours', 1000)):
        if not isinstance(facility[key], str) or len(facility[key]) > bound:
            errors.append('facility_details_invalid')
    if facility['website'] is not None and not _web(facility['website']):
        errors.append('facility_details_invalid')
    if any(facility[k] not in (True, False, None) for k in CAPABILITY_FIELDS):
        errors.append('facility_details_invalid')
    boards = facility['boards']
    if len(boards) > 7 or len(set(boards)) != len(boards) or any(b not in BOARDS for b in boards) or (
            boards and facility['bouldering'] is False):
        errors.append('facility_details_invalid')
    references = facility['references']
    if len(references) > MAX_REFERENCES or any(set(r) != {'url', 'checkedAt', 'note'} or not _web(r['url']) or
                                               not isinstance(r['note'], str) or len(r['note']) > 2000 for r in references):
        errors.append('facility_details_invalid')
    external = facility['externalIds']
    identities = [(i.get('source'), i.get('id')) for i in external]
    if len(external) > MAX_EXTERNAL_IDS or len(set(identities)) != len(identities) or any(
            set(i) != {'source', 'id'} or not isinstance(i['id'], str) or i['id'] != i['id'].strip() or
            not 1 <= len(i['id']) <= 512 for i in external):
        errors.append('facility_details_invalid')
    if facility['verifiedAt'] is not None and not _datetime(facility['verifiedAt']):
        errors.append('facility_details_invalid')
    return sorted(set(errors))


# --- Assembly pass ----------------------------------------------------------------------------------------------

def delivered_rows(db):
    """Per facility, its newest delivered UPSERT envelope (the last accepted record and its basis)."""
    return {str(r['facility_id']): r for r in db.execute('''SELECT DISTINCT ON (facility_id) * FROM facility_outbox
        WHERE state='delivered' AND operation='UPSERT' ORDER BY facility_id,delivered_at DESC,created_at DESC''').fetchall()}


def keep_basis(delivered, head, component_sources, source_runs, at):
    """The delivered sources' readings when every one is still current evidence, younger than REFRESH_DAYS, and the
    owner still holds that revision; otherwise None (the newest captures are the basis)."""
    if not delivered or not head or head['operation'] != 'UPSERT' or head['revisionId'] != delivered['payload']['revisionId']:
        return None
    basis = {s['sourceId']: s['sourceDocumentId'] for s in delivered['payload']['sources']}
    if set(basis) != set(component_sources):
        return None
    chosen = {}
    for source_id, version_id in basis.items():
        row = next((r for r in source_runs[source_id]['run'] if str(r['version_id']) == version_id), None)
        if row is None or row['checked_at'] < at - timedelta(days=REFRESH_DAYS):
            return None
        chosen[source_id] = row
    return chosen


def assemble(db, owner, at=None):
    """One deterministic pass over every facility source. Writes only what changed."""
    at = at or now()
    completed = iso(at)
    readings = source_readings(db)
    source_runs = runs(readings)
    body = bodies(db, [r['content']['id'] for r in source_runs.values()])
    statements = []
    for source_id, entry in source_runs.items():
        statements += statements_for(source_id, entry['content'], entry['content'], body[str(entry['content']['id'])],
                                     body[str(entry['content']['id'])])
    index = owner_index(owner)
    components, banned = merge(statements, {name: next(iter(records)) for name, records in index['aliases'].items()
                                            if len(records) == 1})
    from .facility_reading import address_key
    geocodes = {r['query_sha256']: r for r in db.execute('SELECT * FROM facility_geocodes WHERE query_sha256=ANY(%s)',
                ([address_key(s['address']) for s in statements if s['address'] and not s['position']],)).fetchall()}
    identities = {r['origin_alias']: str(r['facility_id']) for r in db.execute('SELECT * FROM facility_identities').fetchall()}
    delivered = delivered_rows(db)
    taken, records, results, unidentified = set(), set(), {}, {}
    for component in sorted(components, key=lambda c: min(order(s) for s in c)):
        facility_id, record_id, blocker = identify(component, banned, index, identities, taken, records)
        if blocker and facility_id:
            taken.add(facility_id)
            records.add(record_id)
            results[facility_id] = {'recordId': record_id, 'built': None, 'blocker': blocker, 'head': None, 'shared': [],
                                    'names': [s['name'] for s in component],
                                    'aliases': sorted({n for s in component for n in strong(s, banned) + weak(s, banned)})}
            continue
        if blocker:
            key = 'unidentified:' + wire_digest(sorted([s['sourceId'], s['key'], s['name']] for s in component))[:32]
            unidentified[key] = {'blocker': blocker, 'statements': [{'sourceId': s['sourceId'], 'readingId': s['readingId'],
                                                                     'key': s['key'], 'name': s['name']} for s in component]}
            continue
        taken.add(facility_id)
        records.add(record_id)
        head = index['heads'].get(facility_id)
        basis = keep_basis(delivered.get(facility_id), head, {s['sourceId'] for s in component}, source_runs, at)
        if basis:
            extra = bodies(db, [r['id'] for r in basis.values()])
            component = [s for source_id, row in basis.items()
                         for s in statements_for(source_id, source_runs[source_id]['content'], row,
                                                 body[str(source_runs[source_id]['content']['id'])], extra[str(row['id'])])
                         if any(s['key'] == c['key'] and s['sourceId'] == c['sourceId'] for c in component)]
        built, blocker = build(component, banned, record_id, completed, geocodes)
        results[facility_id] = {'recordId': record_id, 'built': built, 'blocker': blocker, 'head': head,
                                'shared': index['shared'].get(record_id, []),
                                'names': [s['name'] for s in component],
                                'aliases': sorted({n for s in component for n in strong(s, banned) + weak(s, banned)})}
    for facility_id, result in results.items():
        if not db.execute('SELECT 1 FROM facility_identities WHERE facility_id=%s', (facility_id,)).fetchone() and \
                facility_id == stable_id('rocksuite-facility', establishing(result['aliases'])):
            db.execute('INSERT INTO facility_identities(facility_id,origin_alias) VALUES(%s,%s) ON CONFLICT DO NOTHING',
                       (facility_id, establishing(result['aliases'])))
        place(db, facility_id, result, delivered.get(facility_id), completed)
    handled = withdraw_retired(db, index, results, delivered, completed)
    # A venue assembled before that no statement group holds any more, and that was never delivered, is forgotten.
    for row in db.execute('''SELECT work_key FROM facility_work w WHERE w.facility_id IS NOT NULL
            AND NOT (w.facility_id::text=ANY(%s)) AND NOT EXISTS(SELECT 1 FROM facility_outbox o WHERE o.facility_id=w.facility_id)''',
                          (sorted(set(results) | handled),)).fetchall():
        db.execute('DELETE FROM facility_work WHERE work_key=%s', (row['work_key'],))
    _record_unidentified(db, unidentified)
    return {'facilities': len(results), 'unidentified': len(unidentified), 'statements': len(statements),
            'bannedAliases': sorted(banned)}


def _work(db, key, facility_id, record_id, state, blocker, candidate, dependency):
    blockers = [blocker] if blocker else []
    step = NEXT_STEP.get(blocker['code']) if blocker else None
    db.execute('''INSERT INTO facility_work(work_key,facility_id,record_id,state,blocker,next_step,candidate,dependency_sha256)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(work_key) DO UPDATE SET record_id=excluded.record_id,state=excluded.state,
        blocker=excluded.blocker,next_step=excluded.next_step,candidate=excluded.candidate,
        dependency_sha256=excluded.dependency_sha256,updated_at=now()
        WHERE (facility_work.record_id,facility_work.state,facility_work.blocker,facility_work.next_step,facility_work.candidate,
               facility_work.dependency_sha256) IS DISTINCT FROM
              (excluded.record_id,excluded.state,excluded.blocker,excluded.next_step,excluded.candidate,excluded.dependency_sha256)''',
               (key, facility_id, record_id, state, Jsonb(blockers), step, Jsonb(candidate), dependency))


def _record_unidentified(db, unidentified):
    stale = [r['work_key'] for r in db.execute("SELECT work_key FROM facility_work WHERE work_key LIKE 'unidentified:%%'").fetchall()
             if r['work_key'] not in unidentified]
    if stale:
        db.execute('DELETE FROM facility_work WHERE work_key=ANY(%s)', (stale,))
    for key, entry in unidentified.items():
        _work(db, key, None, None, 'waiting', entry['blocker'], {'statements': entry['statements']},
              wire_digest(entry))


def dependency_of(facility_id, content_sha, head, shared=()):
    return wire_digest({'recipe': RECIPE, 'rulesVersion': RULES_VERSION, 'facilityId': facility_id,
                        'contentSha256': content_sha, 'headRevisionId': head['revisionId'] if head else None,
                        'sharedWith': sorted(shared)})


def place(db, facility_id, result, delivered, completed):
    """Record the venue's assembly; queue a delivery when its content changed and nothing holds it."""
    if result['blocker']:
        candidate = {'names': result['names'], 'aliases': result['aliases']}
        state = 'held' if result['blocker']['code'] == 'facility_person_owned' else 'waiting'
        _work(db, facility_id, facility_id, result['recordId'], state, result['blocker'], candidate, wire_digest(candidate))
        return
    built = result['built']
    content_sha = wire_digest(built['content'])
    head = result['head']
    shared = [f for f in result.get('shared', []) if f != facility_id]
    dependency = dependency_of(facility_id, content_sha, head, shared)
    candidate = {**built, 'contentSha256': content_sha}
    if shared:
        # The owner refuses this venue while a merged-away facility of ours still holds it; that one is withdrawn first.
        _work(db, facility_id, facility_id, result['recordId'], 'waiting',
              {'code': 'facility_merge_withdrawal_pending', 'detail': {'facilityIds': shared}}, candidate, dependency)
        return
    unchanged = delivered and head and head['operation'] == 'UPSERT' and head['revisionId'] == delivered['payload']['revisionId'] \
        and delivered['content_sha256'] == content_sha
    if unchanged:
        _work(db, facility_id, facility_id, result['recordId'], 'delivered', None, candidate, dependency)
        return
    superseded = db.execute('''SELECT error_code,count(*) n FROM facility_outbox WHERE facility_id=%s AND dependency_sha256=%s
        AND state='superseded' GROUP BY error_code''', (facility_id, dependency)).fetchall()
    held = next((r['error_code'] for r in superseded if r['error_code'] in HOLD_CODES), None)
    repeated = sum(r['n'] for r in superseded if r['error_code'] in REASSEMBLE_CODES) >= MAX_REASSEMBLE
    if held or repeated:
        detail = db.execute('''SELECT detail FROM facility_outbox WHERE facility_id=%s AND dependency_sha256=%s AND state='superseded'
            ORDER BY created_at DESC LIMIT 1''', (facility_id, dependency)).fetchone()
        code = held or 'facility_owner_conflict_repeated'
        _work(db, facility_id, facility_id, result['recordId'], 'held', {'code': code, 'detail': detail and detail['detail']},
              candidate, dependency)
        return
    errors = facility_errors({**{k: built['content'][k] for k in ('aliases', 'evidenceIds', 'factEvidence')},
                              'fields': built['content']['fields']}, completed)
    if errors:
        _work(db, facility_id, facility_id, result['recordId'], 'held',
              {'code': 'facility_payload_invalid', 'detail': {'errors': errors}}, candidate, dependency)
        return
    _work(db, facility_id, facility_id, result['recordId'], 'queued', None, candidate, dependency)
    if db.execute("SELECT 1 FROM facility_outbox WHERE facility_id=%s AND state IN ('pending','waiting')", (facility_id,)).fetchone():
        return  # One unresolved revision at a time; its seal check notices this newer assembly.
    queue(db, facility_id, result['recordId'], built, content_sha, dependency, head, completed)


def delivery_key(db, identifier):
    while (prior := db.execute('SELECT state FROM facility_outbox WHERE id=%s', (identifier,)).fetchone()):
        if prior['state'] != 'superseded':
            break
        identifier = stable_id(identifier, 'superseded')
    return identifier


def queue(db, facility_id, record_id, built, content_sha, dependency, head, completed):
    revision = int(head['revision']) + 1 if head else 1
    assembly_id = stable_id('rocksuite-facility-assembly', facility_id, dependency)
    key = delivery_key(db, stable_id(assembly_id, 'delivery', revision))
    content = built['content']
    payload = {'schemaVersion': 1, 'contract': CONTRACT, 'idempotencyKey': key, 'facilityId': facility_id,
               'revision': revision, 'revisionId': stable_id(key, 'revision'),
               'previousRevisionId': head['revisionId'] if head else None, 'operation': 'UPSERT',
               'assembly': {'id': assembly_id, 'recipe': RECIPE, 'rulesVersion': RULES_VERSION, 'dependencySha256': dependency,
                            'completedAt': completed, 'assessmentIds': built['assessmentIds']},
               'record': {'id': record_id, 'revision': revision, 'fields': content['fields'], 'aliases': content['aliases'],
                          'evidenceIds': content['evidenceIds'], 'factEvidence': content['factEvidence']},
               'sources': content['sources'], 'approvals': []}
    errors = rules_errors(payload) or bundle_errors(payload)
    if errors:
        _work(db, facility_id, facility_id, record_id, 'held', {'code': 'facility_payload_invalid', 'detail': {'errors': errors}},
              {**built, 'contentSha256': content_sha}, dependency)
        return
    _insert(db, payload, record_id, dependency, content_sha)


def _insert(db, payload, record_id, dependency, content_sha):
    db.execute('''INSERT INTO facility_outbox(id,facility_id,record_id,revision,operation,payload,payload_sha256,dependency_sha256,
        content_sha256) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
        (payload['idempotencyKey'], payload['facilityId'], record_id, payload['revision'], payload['operation'],
         Jsonb(payload), wire_digest(payload), dependency, content_sha))
    from .climb_execution import DELIVERY
    enqueue(db, 'deliver_facility', f"deliver-facility:{payload['idempotencyKey']}:0", [payload['idempotencyKey'], 0],
            queue=DELIVERY)
    audit(db, None, 'rocksuite.facility_delivery.queued', payload['facilityId'],
          {'deliveryId': payload['idempotencyKey'], 'revision': payload['revision'], 'operation': payload['operation'],
           'recordId': record_id})


def retirement(db, source_ids):
    """The newest retirement request among a venue's sources, when every one of them is retired."""
    rows = db.execute('''SELECT s.id,s.retired_at,w.id AS request_id,w.actor_id,w.reason,w.created_at FROM sources s
        LEFT JOIN climb_withdrawal_requests w ON w.source_id=s.id WHERE s.id=ANY(%s::uuid[])''', (list(source_ids),)).fetchall()
    if len(rows) != len(set(source_ids)) or any(r['retired_at'] is None for r in rows):
        return None, False
    requested = [r for r in rows if r['request_id']]
    if not requested:
        return None, True
    newest = max(requested, key=lambda r: (r['created_at'], str(r['request_id'])))
    return {'kind': 'SOURCE_RETIRED', 'requestId': str(newest['request_id']), 'actorId': str(newest['actor_id']),
            'reason': newest['reason'][:2000]}, True


# The producer itself withdraws a merged-away facility: no person or source retirement asked for it.
SYSTEM_ACTOR = stable_id('rockingest', 'facility-feed', 'automatic-identity')


def withdraw_retired(db, index, results, delivered, completed):
    """A delivered venue no current reading states: withdrawn once every one of its sources is retired. A facility whose
    venue people merged into one another facility of ours holds is withdrawn as an identity error."""
    handled = set()
    merged = {f: record for record, facilities in index['shared'].items() for f in facilities}
    for facility_id, head in index['heads'].items():
        if head['operation'] != 'UPSERT' or (facility_id in results and facility_id not in merged):
            continue
        prior = delivered.get(facility_id)
        if not prior:
            continue  # Not a venue this producer delivered from this database.
        handled.add(facility_id)
        sources = {s['sourceId'] for s in prior['payload']['sources']}
        candidate = {'recordId': head['recordId'], 'lastRevision': head['revision'], 'sources': sorted(sources)}
        if facility_id in merged:
            keeper = index['byRecord'][merged[facility_id]]['facilityId']
            withdrawal = {'kind': 'IDENTITY_ERROR', 'requestId': stable_id('rocksuite-facility-identity-error', facility_id,
                          head['revisionId']), 'actorId': SYSTEM_ACTOR,
                          'reason': f'People merged this venue; facility {keeper} carries it, so this duplicate is withdrawn.'}
            retired = True
        else:
            withdrawal, retired = retirement(db, sources)
        if not retired:
            _work(db, facility_id, facility_id, head['recordId'], 'waiting', {'code': 'facility_evidence_missing'}, candidate,
                  wire_digest(candidate))
            continue
        if not withdrawal or head['revisionId'] != prior['payload']['revisionId']:
            _work(db, facility_id, facility_id, head['recordId'], 'held', {'code': 'facility_withdrawal_unavailable'},
                  candidate, wire_digest(candidate))
            continue
        dependency = wire_digest({'recipe': RECIPE, 'withdrawal': withdrawal, 'headRevisionId': head['revisionId']})
        if db.execute("SELECT 1 FROM facility_outbox WHERE facility_id=%s AND (state IN ('pending','waiting') OR dependency_sha256=%s)",
                      (facility_id, dependency)).fetchone():
            continue
        payload = deepcopy(prior['payload'])
        revision = int(head['revision']) + 1
        key = delivery_key(db, stable_id('rocksuite-facility-withdrawal', facility_id, withdrawal['requestId'], revision))
        payload.update(idempotencyKey=key, revision=revision, revisionId=stable_id(key, 'revision'),
                       previousRevisionId=head['revisionId'], operation='WITHDRAW', approvals=[], withdrawal=withdrawal)
        payload['record']['revision'] = revision
        # The owner's canonical venue: after people merged venues, the surviving id (heads name it), never the merged one.
        payload['record']['id'] = head['recordId']
        payload['assembly'] = {**payload['assembly'], 'id': stable_id('rocksuite-facility-assembly', facility_id, dependency),
                               'dependencySha256': dependency, 'completedAt': completed}
        _work(db, facility_id, facility_id, head['recordId'], 'queued', None, {**candidate, 'withdrawal': withdrawal}, dependency)
        _insert(db, payload, head['recordId'], dependency, prior['content_sha256'])
    return handled


# --- Owner wire -------------------------------------------------------------------------------------------------

def _origin():
    return os.environ['ROCKDB_APPROVED_DELIVERY_ORIGIN']


def _headers():
    return {'authorization': 'Bearer ' + token('ROCKDB_APPROVED_DELIVERY_TOKEN_FILE')}


def snapshot():
    with httpx.Client(timeout=30, follow_redirects=False) as client:
        response = client.get(_origin() + '/v1/climbing/facility-snapshot', headers=_headers())
    if not response.is_success or len(response.content) > 32 * 1024 * 1024:
        raise RuntimeError('facility_snapshot_unavailable')
    body = response.json()
    if body.get('contract') != SNAPSHOT or body.get('schemaVersion') != 1 or body.get('rulesVersion') != RULES_VERSION:
        raise RuntimeError('facility_snapshot_invalid')
    return body


def refusal(response):
    if len(response.content) > 65536 or not response.headers.get('content-type', '').startswith('application/json'):
        return {}
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def seal(row):
    at = now()
    unsigned = {'schemaVersion': 1, 'contract': SEAL, 'idempotencyKey': str(row['id']), 'payloadSha256': row['payload_sha256'],
                'assemblyId': row['payload']['assembly']['id'], 'dependencySha256': row['payload']['assembly']['dependencySha256'],
                'generatedAt': iso(at), 'expiresAt': iso(at + timedelta(seconds=SEAL_CHECK_SECONDS))}
    return {**unsigned, 'evidenceSha256': wire_digest(unsigned)}


def proof(db, body, *, recent=True):
    """The producer seal for one queued facility delivery, after verifying it again.

    The delivery verifies everything just before posting and records that check; the owner's seal request for the
    same payload and dependency within the seal lifetime then answers at once (``recent``)."""
    if not isinstance(body, dict) or set(body) != {'schemaVersion', 'contract', 'idempotencyKey', 'payloadSha256'} or \
            body['contract'] != SEAL_REQUEST or body['schemaVersion'] != 1:
        raise ValueError('invalid_facility_seal_request')
    row = db.execute('SELECT * FROM facility_outbox WHERE id::text=%s AND payload_sha256=%s',
                     (str(body['idempotencyKey']), str(body['payloadSha256']))).fetchone()
    if not row or row['state'] == 'superseded' or wire_digest(row['payload']) != row['payload_sha256']:
        raise ValueError('facility_seal_unavailable')
    if recent and db.execute('''SELECT 1 FROM facility_seal_checks WHERE outbox_id=%s AND payload_sha256=%s
            AND dependency_sha256=%s AND checked_at>now()-%s*interval '1 second' ''',
            (row['id'], row['payload_sha256'], row['dependency_sha256'], SEAL_CHECK_SECONDS)).fetchone():
        return seal(row)
    if rules_errors(row['payload']):
        raise ValueError('facility_payload_invalid')
    payload = row['payload']
    work = db.execute('SELECT dependency_sha256 FROM facility_work WHERE facility_id=%s', (row['facility_id'],)).fetchone()
    if row['operation'] == 'WITHDRAW':
        if payload['withdrawal']['kind'] == 'IDENTITY_ERROR':
            # Only the producer's latest assembly asks for an identity withdrawal: it must still want this one.
            if payload['withdrawal']['actorId'] != SYSTEM_ACTOR or not work or work['dependency_sha256'] != row['dependency_sha256']:
                raise EvidenceChanged('withdrawal')
            return seal(row)
        withdrawal, retired = retirement(db, {s['sourceId'] for s in payload['sources']})
        if not retired or withdrawal != payload['withdrawal']:
            raise EvidenceChanged('withdrawal')
        return seal(row)
    if not work or work['dependency_sha256'] != row['dependency_sha256']:
        raise EvidenceChanged('assembly')
    used = db.execute('''SELECT r.id,v.sha256,s.retired_at FROM facility_readings r JOIN versions v ON v.id=r.version_id
        JOIN sources s ON s.id=r.source_id WHERE r.id=ANY(%s::uuid[])''', (payload['record']['evidenceIds'],)).fetchall()
    if len(used) != len(payload['record']['evidenceIds']) or any(r['retired_at'] for r in used):
        raise EvidenceChanged('readings')
    versions = {str(r['id']): r['sha256'] for r in db.execute('SELECT id,sha256 FROM versions WHERE id=ANY(%s::uuid[])',
                                                              ([s['sourceDocumentId'] for s in payload['sources']],)).fetchall()}
    if any(versions.get(s['sourceDocumentId']) != s['sha256'] for s in payload['sources']):
        raise EvidenceChanged('sources')
    return seal(row)


def accepted(db, row, receipt):
    """Record the owner's acceptance; the caller asks for assembly once this has committed."""
    payload = row['payload']
    expected = {'idempotencyKey': payload['idempotencyKey'], 'payloadSha256': row['payload_sha256'],
                'facilityId': payload['facilityId'], 'recordId': payload['record']['id'], 'revision': payload['revision'],
                'revisionId': payload['revisionId'], 'operation': payload['operation']}
    if not isinstance(receipt, dict) or schema_errors('rocksuite_facility_receipt_v1', receipt) or \
            receipt.get('contract') != RECEIPT or receipt.get('schemaVersion') != 1 or \
            any(receipt.get(k) != v for k, v in expected.items()) or receipt.get('outcome') not in (
            'CREATED', 'UPDATED', 'UNCHANGED', 'WITHDRAWN'):
        raise RuntimeError('facility_receipt_mismatch')
    db.execute('''UPDATE facility_outbox SET state='delivered',receipt=%s,error_code=NULL,detail=NULL,delivered_at=now()
        WHERE id=%s AND state<>'delivered' ''', (Jsonb(receipt), row['id']))
    db.execute('''UPDATE facility_work SET state=%s,blocker='[]',next_step=NULL,updated_at=now()
        WHERE facility_id=%s AND dependency_sha256=%s''',
               ('withdrawn' if payload['operation'] == 'WITHDRAW' else 'delivered', row['facility_id'], row['dependency_sha256']))
    audit(db, None, 'rocksuite.facility_delivery.accepted', row['facility_id'],
          {'deliveryId': str(row['id']), 'outcome': receipt['outcome'], 'published': receipt.get('published'),
           'revision': payload['revision'], 'recordId': payload['record']['id']})


def wake():
    try:
        with connect() as db:
            db.execute("SET LOCAL statement_timeout='20s'")
            request(db)
    except Exception as error:
        logging.getLogger(__name__).warning('facility assembly wake deferred: %s', type(error).__name__)


def supersede(row, code, detail=None):
    with connect() as db:
        db.execute("UPDATE facility_outbox SET state='superseded',error_code=%s,detail=%s WHERE id=%s AND state<>'delivered'",
                   (code[:200], Jsonb(detail) if detail is not None else None, row['id']))
        audit(db, None, 'rocksuite.facility_delivery.superseded', row['facility_id'],
              {'deliveryId': str(row['id']), 'reason': code, **({'detail': detail} if detail is not None else {})})
        if code in HOLD_CODES:
            db.execute('''UPDATE facility_work SET state='held',blocker=%s,next_step=%s,updated_at=now()
                WHERE facility_id=%s AND dependency_sha256=%s''',
                       (Jsonb([{'code': code, 'detail': detail}]), NEXT_STEP.get(code), row['facility_id'], row['dependency_sha256']))
    wake()


def retry_delay(code, attempt):
    if code in ('source_copy_pending',):
        return 5
    return min(3600, 30 * 2 ** min(attempt, 7))


@DBOS.step(name='deliver_rocksuite_facility_once')
def deliver_once(delivery_id, attempt):
    with connect() as db:
        row = db.execute('SELECT * FROM facility_outbox WHERE id=%s', (delivery_id,)).fetchone()
        if not row or row['state'] in ('delivered', 'superseded'):
            return
        if owner_deliveries_paused(db):
            from .climb_execution import DELIVERY
            enqueue(db, 'deliver_facility', f'deliver-facility:{delivery_id}:held:{int(time.time()) // 300}', [delivery_id, attempt],
                    queue=DELIVERY, delay=300)
            return
    try:
        # A lost acknowledgement is reconciled first; a receipt proves past acceptance, never a new check.
        with httpx.Client(timeout=30, follow_redirects=False) as client:
            response = client.get(f'{_origin()}/v1/climbing/facility-deliveries/{delivery_id}/receipt',
                                  params={'payloadSha256': row['payload_sha256']}, headers=_headers())
        if response.status_code == 200:
            with connect() as db:
                accepted(db, row, response.json())
            wake()
            return
        if response.status_code == 409 and refusal(response).get('error') == 'facility_idempotency_conflict':
            supersede(row, 'facility_idempotency_conflict', refusal(response).get('detail'))
            return
        if response.status_code != 404:
            raise RuntimeError('facility_receipt_lookup_pending')
        errors = rules_errors(row['payload']) or bundle_errors(row['payload'])
        if errors:
            supersede(row, 'facility_payload_invalid', {'errors': errors})
            return
        with connect() as db:
            proof(db, {'schemaVersion': 1, 'contract': SEAL_REQUEST, 'idempotencyKey': delivery_id,
                       'payloadSha256': row['payload_sha256']}, recent=False)
            db.execute('''INSERT INTO facility_seal_checks(outbox_id,payload_sha256,dependency_sha256) VALUES(%s,%s,%s)
                ON CONFLICT(outbox_id) DO UPDATE SET payload_sha256=excluded.payload_sha256,
                dependency_sha256=excluded.dependency_sha256,checked_at=now()''',
                       (delivery_id, row['payload_sha256'], row['dependency_sha256']))
            missing = None
            if row['operation'] == 'UPSERT':
                missing = db.execute('''SELECT v.* FROM versions v WHERE v.id=ANY(%s::uuid[])
                    AND NOT EXISTS(SELECT 1 FROM source_copy_receipts r WHERE r.version_id=v.id) ORDER BY v.id LIMIT 1''',
                                     ([s['sourceDocumentId'] for s in row['payload']['sources']],)).fetchone()
        if missing:
            receipt = source_copy(missing)
            if receipt:
                with connect() as db:
                    db.execute('INSERT INTO source_copy_receipts(version_id,receipt) VALUES(%s,%s) ON CONFLICT DO NOTHING',
                               (missing['id'], Jsonb(receipt)))
            raise RuntimeError('source_copy_pending')
        with httpx.Client(timeout=120, follow_redirects=False) as client:
            response = client.post(_origin() + '/v1/climbing/facility-deliveries', headers=_headers(), json=row['payload'])
        if response.status_code in (400, 409, 422):
            body = refusal(response)
            code = body.get('error') or f'facility_delivery_{response.status_code}'
            if code in HOLD_CODES or code in REASSEMBLE_CODES:
                supersede(row, code, {k: body[k] for k in ('reason', 'detail') if k in body} or None)
                return
            if response.status_code == 400:
                supersede(row, 'invalid_climbing_request', {'error': code})
                return
        if response.status_code != 200 or len(response.content) > 65536:
            raise RuntimeError('facility_delivery_unavailable' if response.status_code >= 500 else
                               f'facility_delivery_{response.status_code}')
        with connect() as db:
            accepted(db, row, response.json())
        wake()
    except EvidenceChanged as error:
        supersede(row, 'facility_evidence_changed', {'check': error.check})
    except Exception as error:
        code = str(error) if isinstance(error, (ValueError, RuntimeError)) else 'facility_service_unavailable'
        if code in ('facility_payload_invalid', 'facility_seal_unavailable'):
            supersede(row, 'facility_payload_invalid', {'check': code})
            return
        if not re.match(r'^[a-z][a-z0-9_]{0,99}$', code):
            code = 'facility_service_unavailable'
        with connect() as db:
            db.execute("UPDATE facility_outbox SET state='waiting',attempt=%s,error_code=%s WHERE id=%s AND state<>'delivered'",
                       (attempt + 1, code, delivery_id))
            from .climb_execution import DELIVERY
            enqueue(db, 'deliver_facility', f'deliver-facility:{delivery_id}:{attempt + 1}', [delivery_id, attempt + 1],
                    queue=DELIVERY, delay=retry_delay(code, attempt))


@DBOS.workflow(name='deliver_facility', max_recovery_attempts=None)
def delivery_workflow(delivery_id: str, attempt: int):
    deliver_once(delivery_id, attempt)


@DBOS.step(name='assemble_rocksuite_facilities_once')
def assemble_once(generation):
    try:
        owner = snapshot()
    except Exception as error:
        code = str(error) if isinstance(error, RuntimeError) else 'facility_snapshot_unavailable'
        with connect() as db:
            prior = db.execute('SELECT failure FROM facility_assembly_state WHERE id=1').fetchone()
            db.execute('''UPDATE facility_assembly_state SET retry_at=now()+%s*interval '1 second',failure=%s WHERE id=1''',
                       (RETRY_SECONDS, code[:200]))
            if not prior or prior['failure'] != code:
                audit(db, None, 'facility.assembly_deferred', None, {'reason': code, 'retrySeconds': RETRY_SECONDS})
        return
    with connect(120000) as db:
        db.execute("SELECT pg_advisory_xact_lock(hashtext('rockingest-facility-assembly'))")
        summary = assemble(db, owner)
        db.execute('''UPDATE facility_assembly_state SET completed_generation=greatest(completed_generation,%s),checked_at=now(),
            retry_at=NULL,failure=NULL WHERE id=1''', (generation,))
        logging.getLogger(__name__).info('facility assembly %s: %s venues, %s waiting without identity', generation,
                                         summary['facilities'], summary['unidentified'])


@DBOS.workflow(name='assemble_facilities', max_recovery_attempts=None)
def assemble_workflow(generation: int):
    assemble_once(generation)


def work_view(db, limit=200):
    """Read-only: every venue's state, blocker and next step, with its last delivery outcome."""
    rows = db.execute('''SELECT w.work_key,w.facility_id,w.record_id,w.state,w.blocker,w.next_step,w.updated_at,
            coalesce(w.candidate#>>'{content,fields,name}',w.candidate#>>'{names,0}',w.candidate#>>'{statements,0,name}') AS name,
            (SELECT jsonb_build_object('revision',o.revision,'operation',o.operation,'state',o.state,'errorCode',o.error_code,
                'outcome',o.receipt->>'outcome','published',o.receipt->'published','at',coalesce(o.delivered_at,o.created_at))
             FROM facility_outbox o WHERE o.facility_id=w.facility_id ORDER BY o.created_at DESC LIMIT 1) AS delivery
        FROM facility_work w ORDER BY w.state,w.updated_at DESC LIMIT %s''', (limit,)).fetchall()
    counts = {r['state']: r['n'] for r in db.execute('SELECT state,count(*) n FROM facility_work GROUP BY state').fetchall()}
    readings = {r['state']: r['n'] for r in db.execute('''SELECT r.state,count(*) n FROM facility_readings r
        JOIN versions v ON v.id=r.version_id AND v.current GROUP BY r.state''').fetchall()}
    state = db.execute('SELECT generation,completed_generation,checked_at,failure FROM facility_assembly_state WHERE id=1').fetchone()
    return {'items': [{'key': r['work_key'], 'facilityId': str(r['facility_id']) if r['facility_id'] else None,
                       'recordId': r['record_id'], 'name': r['name'], 'state': r['state'], 'blocker': r['blocker'],
                       'nextStep': r['next_step'], 'updatedAt': iso(r['updated_at']), 'lastDelivery': r['delivery']} for r in rows],
            'counts': counts, 'currentReadings': readings,
            'assembly': {'generation': state['generation'], 'completed': state['completed_generation'],
                         'checkedAt': iso(state['checked_at']) if state['checked_at'] else None, 'failure': state['failure']}}


def resume_deliveries(db):
    """Every pending or waiting facility delivery keeps a scheduled attempt."""
    rows = db.execute('''SELECT id,attempt FROM facility_outbox WHERE state IN ('pending','waiting')
        AND created_at<now()-%s*interval '1 minute' ORDER BY created_at LIMIT 64''', (RESUME_AFTER_MINUTES,)).fetchall()
    if not rows:
        return  # The usual case: nothing to look up in the workflow table.
    active = {w['workflow_uuid'].split(':')[1] for w in db.execute('''SELECT workflow_uuid FROM dbos.workflow_status
        WHERE name='deliver_facility' AND status IN ('ENQUEUED','PENDING','DELAYED')''').fetchall()}
    window = int(time.time()) // (RESUME_AFTER_MINUTES * 60)
    from .climb_execution import DELIVERY
    for row in rows:
        if str(row['id']) in active:
            continue
        enqueue(db, 'deliver_facility', f"deliver-facility:{row['id']}:{row['attempt']}:resumed:{window}",
                [str(row['id']), row['attempt']], queue=DELIVERY)


def maintain(db):
    """Ask for an assembly pass when readings changed, a failed pass is due again, or the hourly owner check is due."""
    if not db.execute('SELECT 1 FROM sources WHERE reading_policy=%s LIMIT 1', (POLICY,)).fetchone() and \
            not db.execute('SELECT 1 FROM facility_outbox LIMIT 1').fetchone():
        return
    state = db.execute('SELECT *,now() AS at FROM facility_assembly_state WHERE id=1').fetchone()
    due = state['generation'] > state['queued_generation'] or \
        (state['completed_generation'] < state['queued_generation'] and (state['retry_at'] is None or state['retry_at'] <= state['at'])) or \
        state['checked_at'] is None or state['checked_at'] < state['at'] - timedelta(seconds=RECONCILE_SECONDS)
    if due and not db.execute('''SELECT 1 FROM dbos.workflow_status WHERE name='assemble_facilities'
            AND status IN ('ENQUEUED','PENDING','DELAYED') LIMIT 1''').fetchone():
        from .climb_execution import DELIVERY
        enqueue(db, 'assemble_facilities', f"assemble-facilities:{state['generation']}:{int(time.time()) // RETRY_SECONDS}",
                [state['generation']], queue=DELIVERY)
        db.execute('UPDATE facility_assembly_state SET queued_generation=%s,checked_at=coalesce(checked_at,now()) WHERE id=1',
                   (state['generation'],))
    resume_deliveries(db)
