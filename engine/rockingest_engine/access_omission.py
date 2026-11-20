"""A sector whose source states no approach: a verified verdict, delivered only to readers that know it.

Praia Adraga (Cabo da Roca, 2026-11-19): the guide gives the beach parking but no walk to the boulders beside it,
so its climbs waited for an approach the source never states. The sector's reading (sector_access) finds what
the readings say. That it found nothing is never an absence, because Rockingest is not ground truth. So here the
question is put to the full original pages: the sector's own, its qualifying sibling's and its parent area's
(climb_omission_evidence.shared_approach). It goes through the omission assessment: climb_assess, then an
independent climb_verify_absence. PRESENT recovers the directions through interpretation, and the sector is
then read again from them (sector_key changes). A verified ABSENT becomes the sector's
``approachNotStated {evidenceIds}`` (Rockexplorer 2.4.4, rules 6), and the owner computes the walk from the
placed parking.

Delivery is gated twice (contract session, 2026-11-20). The bundled contract must know the field: a 2.4.3
reader rejects it. And the operator switch (an audit row, default off) must be on, set once RockDB and Rockdev
run 2.4.4. Until both hold, the question and its verification run dark and the climbs stay held as before. A
parking the source does not state is never covered here: it stays visibly held.
"""
import json
import uuid
from functools import lru_cache
from pathlib import Path

POLICY = 'sector-access-omission-v1'
ELEMENT = 'approach'
FIELD = 'approachNotStated'
SWITCH = 'sector_access.omission_delivery'
# Every audit index leads with resource_id (audit_resource_action_time; ~1.6M rows, 2026-11-20): the switch has its own,
# so reading it from climb preparation is an index lookup, never a scan.
SWITCH_RESOURCE = str(uuid.uuid5(uuid.NAMESPACE_URL, 'rockingest:' + SWITCH))
VERDICT = 'access.sector_approach_not_stated'
# The approach codes a verified verdict answers. A parking is never among them.
CLEARED = ('approach', 'parking_connection', 'sector_border')
MOST_EVIDENCE = 64
READING_STAGES = ('sector_access', 'sector_access_verify', 'sector_access_geocode')
PACKAGE = Path(__file__).parent
SCHEMAS = ('rockexplorer.rocksuite_source_contribution_v2.schema.json', 'rockexplorer.climb_delivery.schema.json')
ASSEMBLER = PACKAGE / 'assembly' / 'assembler.mjs'


def _record_fields_know(schema):
    """Whether a record-fields object of this JSON schema declares FIELD beside a sector's container."""
    stack = [schema]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            properties = node.get('properties')
            if isinstance(properties, dict) and FIELD in properties and 'container' in properties:
                return True
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return False


@lru_cache(maxsize=1)
def contract_accepts():
    """Whether this build's contract knows FIELD: the schema copy and, in an image, the bundled core (2.4.4 or later)."""
    for name in SCHEMAS:
        try:
            if not _record_fields_know(json.loads((PACKAGE / 'contracts' / name).read_text())):
                return False
        except (OSError, ValueError):
            return False
    if ASSEMBLER.exists() and FIELD not in ASSEMBLER.read_text(errors='replace'):
        return False
    return True


def switched_on(db):
    """The operator switch: the latest SWITCH audit row says enabled. Default off."""
    row = db.execute('SELECT details FROM audit WHERE resource_id=%s AND action=%s ORDER BY created_at DESC LIMIT 1',
                     (SWITCH_RESOURCE, SWITCH)).fetchone()
    return bool(row and (row['details'] or {}).get('enabled') is True)


def delivery_enabled(db):
    return contract_accepts() and switched_on(db)


def reading_settled(db, version, node):
    """The sector's own reading has run and nothing of it is open: it was read (and any verification or lookup it owed
    finished), or there was nothing written for it to read (sector_access.not_stated). Its readings may state the walk."""
    from .sector_access import NOT_STATED, UNIT_VERSION
    return bool(db.execute('''SELECT NOT EXISTS(SELECT 1 FROM units WHERE version_id=%s AND kind='map_calibration'
            AND receipt IS NULL AND input->>'stage'=ANY(%s) AND input#>>'{context,sector,subject}'=%s)
        AND (EXISTS(SELECT 1 FROM units WHERE version_id=%s AND kind='map_calibration' AND input->>'stage'='sector_access'
                AND input#>>'{context,sector,subject}'=%s AND receipt IS NOT NULL)
             OR EXISTS(SELECT 1 FROM audit a WHERE a.resource_id=%s AND a.action=%s
                AND starts_with(a.details->>'key', %s))) AS settled''',
        (version['id'], list(READING_STAGES), node, version['id'], node, version['id'], NOT_STATED,
         f'{UNIT_VERSION}:{node}:')).fetchone()['settled'])


def owed(candidate, structure):
    """(sector record, outline node) when this climb's sector has its parking but no approach; else None."""
    access = candidate.get('access')
    if not access or not structure:
        return None
    missing = set(access.get('missing') or ())
    if ELEMENT not in missing or 'parking' in missing or access.get('approachIds'):
        return None
    sector = next((r for r in candidate.get('records', []) if r['id'] == access.get('sectorId')), None)
    if not sector:
        return None
    node = next((s['subjectId'] for s in sector['fields'].get('sources') or () if s['subjectId'] in structure['nodes']), None)
    return (sector, node) if node else None


def cleared(candidate, sector, entry):
    """Apply a verified verdict: the sector states FIELD and its access no longer misses an approach."""
    evidence = sorted(set(sector.get('evidenceIds') or ()))[:MOST_EVIDENCE]
    if not evidence:
        return False  # The owner needs the verdict's evidence among the delivery's; without it the climb stays held.
    access = candidate['access']
    sector['fields'][FIELD] = {'evidenceIds': evidence}
    access['missing'] = [m for m in access['missing'] if m not in CLEARED]
    access['complete'] = not access['missing']
    candidate.setdefault('accessOmissions', []).append(entry)
    return True


def noted(db, version, sector, node, entry, delivered):
    """Audit each verdict once per delivery state, on its version (indexed), naming its assessment."""
    from .db import audit
    if db.execute('''SELECT 1 FROM audit WHERE resource_id=%s AND action=%s AND details->>'assessmentId'=%s
            AND (details->>'delivered')::boolean=%s LIMIT 1''', (version['id'], VERDICT, entry['assessmentId'], delivered)).fetchone():
        return
    audit(db, None, VERDICT, version['id'], {'assessmentId': entry['assessmentId'], 'sector': sector['id'], 'subjectId': node,
          'name': sector['fields'].get('name', ''), 'reason': entry['reason'][:2000], 'delivered': delivered, 'policy': POLICY})


def settle(db, version, candidate, structure):
    """Ask this climb's sector's approach question, and apply its verified verdict where delivery is enabled.

    Called by climb_preparation.prepare after routing, before the sector's access is copied into its container.
    Returns the verdict entry when it is applied, else None (asked, pending, dark or not owed)."""
    found = owed(candidate, structure)
    if not found or not version.get('capture_closed'):
        return None
    sector, node = found
    from . import sector_access
    if not sector_access.enabled(db, version) or not reading_settled(db, version, node):
        return None  # The sector's own reading comes first: its readings may state the walk.
    from .climb_assessment import ask
    from .climb_omission_evidence import shared_approach
    try:
        question = shared_approach(db, version, structure, sector, node)
        entry = ask(db, version, candidate, question) if question else None
    except ValueError as error:
        if not str(error).endswith('_bound'):
            raise
        # Too many originals to ask in one question: the climb stays held, and says why, never fails its preparation.
        candidate['errors'] = sorted({*candidate.get('errors', []), 'sector_approach_question_bound:' + sector['id']})
        return None
    if entry is None:
        return None
    if not delivery_enabled(db):
        noted(db, version, sector, node, entry, False)
        return None
    if not cleared(candidate, sector, entry):
        return None
    noted(db, version, sector, node, entry, True)
    return entry


def verdicts(db, source_id=None):
    """Read-only: every verified 'approach not stated' verdict, newest state per sector, and the gate."""
    rows = db.execute('''SELECT DISTINCT ON (a.resource_id,a.details->>'sector') a.resource_id,a.details,a.created_at FROM audit a
        WHERE a.resource_id=ANY(ARRAY(SELECT v.id FROM versions v WHERE v.current AND (%s::uuid IS NULL OR v.source_id=%s::uuid)))
        AND a.action=%s ORDER BY a.resource_id,a.details->>'sector',a.created_at DESC''',
        (source_id, source_id, VERDICT)).fetchall()
    return {'contractAccepts': contract_accepts(), 'switchedOn': switched_on(db),
            'verdicts': [{'versionId': str(r['resource_id']),
                          **{k: r['details'][k] for k in ('assessmentId', 'sector', 'name', 'delivered', 'reason')},
                          'at': r['created_at'].isoformat()} for r in rows]}


def switch(db, enabled, by, request_id):
    """Turn delivery on or off. On is refused while this build's contract does not know the field."""
    from .db import audit
    if enabled and not contract_accepts():
        raise ValueError('access_omission_contract_too_old: the vendored contract does not accept ' + FIELD)
    audit(db, None, SWITCH, SWITCH_RESOURCE, {'enabled': bool(enabled), 'by': by, 'requestId': request_id})
    if enabled:
        # Every climb its verdict waited on is prepared again.
        db.execute('''UPDATE climb_work SET generation=generation+1,updated_at=now() WHERE state NOT IN ('imported','withdrawn','superseded')
            AND EXISTS(SELECT 1 FROM jsonb_array_elements_text(blocker) code WHERE code LIKE 'sector\\_access\\_incomplete:%%approach%%')''')


def main(argv=None):
    import argparse
    from .db import connect
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--source')
    parser.add_argument('--enable', action='store_true')
    parser.add_argument('--disable', action='store_true')
    parser.add_argument('--by')
    parser.add_argument('--request')
    args = parser.parse_args(argv)
    with connect() as db:
        if args.enable or args.disable:
            if not args.by or not args.request:
                parser.error('--by and --request are required to switch')
            switch(db, args.enable, args.by, args.request)
        print(json.dumps(verdicts(db, args.source), indent=2, ensure_ascii=False, default=str))


if __name__ == '__main__':
    main()
