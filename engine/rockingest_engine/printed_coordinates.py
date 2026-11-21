"""A coordinate read as printed must be printed on the page it cites (contract session, 2026-11-20).

3. Dinossauros, Monte da Cruz.pdf: a vision reading gave "designated parking lot" the coordinate 38°46'57.9"N
9°26'07.4"W, citing page 4 (book page 88). Independent review accepted it, and parking A landed 3.1 km from both
sectors. The page prints Placas' and El Dorado's coordinates, not that one. Rockingest is not ground truth: an accepted,
positioned fact can still be invented.

First a cheap test: the coordinate's seconds (or its decimal digits) are in the cited page's OCR. A page whose OCR
holds no coordinate at all (a map, a photo) cannot decide, and neither can a garbled one. Then an independent check of
the page image, asking only whether that exact coordinate is printed there. Not printed: the fact becomes uncertain,
with NOTE, in a successor revision. It's a doubt, never a position, and its climbs are judged again without it.
"""
import re
import uuid

from psycopg.types.json import Jsonb

STAGE = 'coordinate_check'
UNIT_VERSION = 'coordinate-check-v1'
NOTE = 'coordinate not found on its cited page'
RECIPE = 'source-understanding-v3'
MOST_PER_PASS = 10
SECONDS = re.compile(r"(\d{1,3})\s*[°º]\s*(\d{1,2})\s*['’′]\s*(\d{1,2}(?:[.,]\d+)?)")
DECIMAL = re.compile(r'-?\d{1,3}[.,]\d{4,}')
# A map link is not printed degrees, even when its URL carries decimal ones (@38.79,-9.43 or !3d38.79!4d-9.43): this check
# cannot answer it, and asking cost 12 of 25 Grok cancels on 2026-11-21 (75 link checks settled not-applicable). A link is
# read by its own recipe (map-link-resolution-v1); only what is printed beside it is checked here.
LINK = re.compile(r'(?i)(?:https?://|www\.|goo\.gl/|maps\.app\.goo\.gl/|earth\.google\.)\S*')
CHECKED = 'positions.coordinate_checked'
# Corrections wait for this audited switch (default off): the first verdicts are read before anything changes.
SWITCH = 'positions.coordinate_corrections'
SWITCH_RESOURCE = str(uuid.uuid5(uuid.NAMESPACE_URL, 'rockingest:' + SWITCH))
NOT_PRINTED = 'positions.coordinate_not_on_page'
SCHEMA = {'type': 'object', 'additionalProperties': False, 'required': ['printed', 'seen'], 'properties': {
    'printed': {'type': 'boolean'}, 'seen': {'type': 'string', 'maxLength': 300}}}
PROMPT = '''Look at this one guidebook page. Is this exact coordinate printed on it?

    {coordinate}

Answer printed=true only if these same degrees, minutes and seconds (or the same position in decimal degrees) are
printed on this page as a coordinate; the symbols for degrees, minutes and seconds may differ, and it may be split
over two lines. Text that shows through from the other side of the paper counts only if you can read every digit.
Answer printed=false if the page prints other coordinates, or none. In "seen", copy exactly the coordinate text you
read where it is printed, or the coordinates the page does print, or nothing.'''


def _plain(text):
    return re.sub(r'\s+', '', (text or '').replace(',', '.').replace('’', "'").replace('′', "'").replace('º', '°'))


def printed_part(coordinate):
    """The coordinate text without its map links: what a page can print as degrees."""
    return re.sub(r'\s+', ' ', LINK.sub(' ', coordinate or '')).strip()


def checkable(coordinate):
    """Something this check can ask about: printed degrees or decimal degrees once links are left out."""
    return bool(tokens(printed_part(coordinate)))


def tokens(coordinate):
    """What must be on the page: each seconds value, or else the leading digits of each decimal degree."""
    seconds = [_plain(m.group(3)) for m in SECONDS.finditer(coordinate or '')]
    return seconds or [d.replace(',', '.')[:-1] for d in DECIMAL.findall(coordinate or '')]


def on_page(coordinate, page_text):
    """True when the page's OCR carries the coordinate; None when it cannot say (no coordinate in it at all, or none
    to look for); False when it carries other coordinates but not this one."""
    wanted = tokens(coordinate)
    if not wanted:
        return None
    text = _plain(page_text)
    if all(token in text for token in wanted):
        return True
    return False if SECONDS.search(page_text or '') or DECIMAL.search(page_text or '') else None


def _key(fact):
    return f"{UNIT_VERSION}:{fact['id']}:{fact['fact_sha256']}"


def due(db, version_id):
    """Image checks owed: ready, certain printed coordinates the page's OCR does not confirm, at most MOST_PER_PASS."""
    rows = db.execute('''SELECT f.id,f.fact_sha256,f.page_id,f.value#>>'{raw,coordinateText}' coordinate,p.text,p.image_blob
        FROM facts f JOIN pages p ON p.id=f.page_id
        WHERE f.version_id=%s AND f.field='spatial_observation' AND f.recipe=%s AND f.ready AND NOT f.uncertain
        AND NOT f.superseded AND NOT f.removed AND f.value#>>'{raw,coordinateText}' ~ '[°º]|[0-9]{1,3}[.,][0-9]{4,}'
        AND p.image_blob IS NOT NULL
        AND NOT EXISTS(SELECT 1 FROM units u WHERE u.version_id=f.version_id AND u.input_key=
            %s||':'||f.id::text||':'||f.fact_sha256)
        ORDER BY f.id LIMIT 2000''', (version_id, RECIPE, UNIT_VERSION)).fetchall()
    owed = []
    for row in rows:
        printed = printed_part(row['coordinate'])
        if not checkable(printed) or on_page(printed, row['text']):
            continue
        owed.append({'key': _key(row), 'input': {'stage': STAGE, 'factId': str(row['id']), 'factSha256': row['fact_sha256'],
                     'pageId': str(row['page_id']), 'coordinate': printed[:300]}})
        if len(owed) >= MOST_PER_PASS:
            break
    return owed


def perform(unit, settings):
    from . import provider
    from .db import connect
    import jsonschema
    with connect() as db:
        page = db.execute('SELECT image_blob FROM pages WHERE id=%s', (unit['input']['pageId'],)).fetchone()
    result = provider.invoke('topo_extraction', PROMPT.format(coordinate=unit['input']['coordinate']), SCHEMA, str(unit['id']),
                             unit['attempt'], settings, image_blobs=[page['image_blob']], quality_first=True)
    jsonschema.validate(result['output'], SCHEMA)
    return {'printed': result['output']['printed'], 'seen': result['output']['seen'], 'provider': result['provider']}


def commit(db, unit, result):
    from .db import audit
    receipt = {'printed': result['printed'], 'seen': result['seen'][:300], 'provider': result['provider']}
    db.execute('UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL WHERE id=%s', (Jsonb(receipt), unit['id']))
    audit(db, None, CHECKED, unit['version_id'], {'factId': unit['input']['factId'], 'printed': result['printed'],
          'coordinate': unit['input']['coordinate'], 'seen': result['seen'][:300], 'policy': UNIT_VERSION})
    return receipt


def switched_on(db):
    row = db.execute('SELECT details FROM audit WHERE resource_id=%s AND action=%s ORDER BY created_at DESC LIMIT 1',
                     (SWITCH_RESOURCE, SWITCH)).fetchone()
    return bool(row and (row['details'] or {}).get('enabled') is True)


def switch(db, enabled, by, request_id):
    from .db import audit
    if not str(by or '').strip() or not str(request_id or '').strip():
        raise ValueError('coordinate_corrections_request_incomplete')
    audit(db, None, SWITCH, SWITCH_RESOURCE, {'enabled': bool(enabled), 'by': by, 'requestId': request_id})


UNANSWERED_AFTER = 3
UNANSWERED = 'positions.coordinate_check_unanswered'


def failed(db, unit, code):
    """A check that keeps failing settles, visibly, as unanswered after UNANSWERED_AFTER failed calls.

    It was split into text extraction (retired at once by the interpretation manifest), so it closed with no reading and
    was never asked again: 9 checks on 2026-11-21. Retried as it was, it would ask hourly forever. Its receipt is
    {'printed': None, 'unanswered': code}; apply() acts only on printed=false, so the fact stays as it is and the guard
    (quality) sees which positions were never checked. A wait for a slot or host capacity is not a failure here."""
    from .recovery import execution_wait
    if execution_wait(code):
        return False
    calls = db.execute("SELECT count(*) n FROM agent_attempts WHERE unit_id=%s AND state IN ('failed','partial')",
                       (unit['id'],)).fetchone()['n']
    if calls < UNANSWERED_AFTER:
        return False
    from .db import audit
    receipt = {'printed': None, 'unanswered': code, 'failedCalls': calls, 'policy': UNIT_VERSION}
    db.execute('UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL,retry_at=NULL WHERE id=%s',
               (Jsonb(receipt), unit['id']))
    audit(db, None, UNANSWERED, unit['version_id'], {'unitId': str(unit['id']), 'factId': unit['input'].get('factId'),
          'coordinate': unit['input'].get('coordinate'), 'reason': code, 'failedCalls': calls, 'policy': UNIT_VERSION})
    return True


def verdicts(db, source_id=None):
    """Read-only: every image verdict, with the coordinate asked and what the page prints, and the switch."""
    rows = db.execute('''SELECT a.resource_id,a.details,a.created_at FROM audit a WHERE a.action=%s
        AND a.resource_id=ANY(ARRAY(SELECT v.id FROM versions v WHERE v.current AND (%s::uuid IS NULL OR v.source_id=%s::uuid)))
        ORDER BY a.created_at''', (CHECKED, source_id, source_id)).fetchall()
    return {'correcting': switched_on(db), 'verdicts': [{'versionId': str(r['resource_id']), **r['details'],
                                                        'at': r['created_at'].isoformat()} for r in rows]}


def apply(db, version):
    """Each checked coordinate the page does not print: its fact, while still this exact reading, becomes uncertain in a
    successor revision, and its subject's climbs are judged again, once the switch is on. Returns the facts changed."""
    if not switched_on(db):
        return []
    from . import fact_revisions
    from .climb_assembly import request
    from .db import audit
    rows = db.execute('''SELECT f.*,u.receipt,u.input unit_input,r.observation_id,r.payload->>'sourceSubjectId' source_subject_id,
        r.payload->>'visibility' visibility FROM units u
        JOIN facts f ON f.id=(u.input->>'factId')::uuid AND f.fact_sha256=u.input->>'factSha256'
        JOIN source_fact_revisions r ON r.id=f.delivery_revision_id
        WHERE u.version_id=%s AND u.kind='map_calibration' AND u.input->>'stage'=%s AND u.receipt IS NOT NULL
        AND (u.receipt->>'printed')::boolean IS FALSE AND NOT f.uncertain AND NOT f.superseded AND NOT f.removed
        ORDER BY f.id LIMIT 200''', (version['id'], STAGE)).fetchall()
    changed, subjects = [], set()
    for row in rows:
        note = f"{NOTE}: {row['unit_input']['coordinate'][:200]}"
        fact = db.execute('UPDATE facts SET uncertain=true,verification_note=%s WHERE id=%s AND fact_sha256=%s RETURNING *',
                          (note, row['id'], row['fact_sha256'])).fetchone()
        if not fact:
            continue
        fact_revisions.materialize(db, fact, subject_id=str(row['source_subject_id']), observation=str(row['observation_id']),
                                   visibility=row['visibility'] or 'MEMBERS', successor=True, reason=NOTE)
        audit(db, None, NOT_PRINTED, version['id'], {'factId': str(row['id']), 'coordinate': row['unit_input']['coordinate'],
              'seen': (row['receipt'] or {}).get('seen', ''), 'policy': UNIT_VERSION})
        changed.append(str(row['id']))
        subjects.add(str(row['source_subject_id']))
    if subjects:
        request(db, version['id'], subjects=sorted(subjects))
    return changed


def main(argv=None):
    import argparse
    import json
    from .db import connect
    parser = argparse.ArgumentParser(description='Printed-coordinate checks: their verdicts, and the corrections switch.')
    parser.add_argument('--source')
    parser.add_argument('--enable', action='store_true')
    parser.add_argument('--disable', action='store_true')
    parser.add_argument('--by')
    parser.add_argument('--request')
    args = parser.parse_args(argv)
    with connect() as db:
        if args.enable or args.disable:
            switch(db, args.enable, args.by, args.request)
        print(json.dumps(verdicts(db, args.source), indent=2, ensure_ascii=False, default=str))


if __name__ == '__main__':
    main()
