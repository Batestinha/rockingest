"""Which book each source belongs to, and what climbing region that book is about.

Files uploaded together are read together, once, by an agent looking at their covers, opening
text and the places found in them. It says which files are parts of one book and which area each
belongs under, and names the region the way climbers do. A region is the place a book describes,
so it can cross a municipal border. Only where a book names none does it fall back on the
municipality its places are in. Nothing here is told what any particular book is.
"""
import io
import json
import statistics
import urllib.parse
import urllib.request

import jsonschema
from psycopg.types.json import Jsonb

from . import blobs
from . import fact_revisions
from .db import add_unit, audit, enqueue, stable_id

READING_VERSION = 2
UNIT_VERSION = 'book-v2'
# Files added within this long of each other are one upload.
BATCH_GAP_MINUTES = 15
# Long enough for an upload in progress to finish arriving.
SETTLE_MINUTES = 10
MOST_COVERS = 24
COVER_PIXELS = 1100
OPENING_PAGES = 3
OPENING_CHARACTERS = 1200
MOST_NAMES = 40
PUBLISH_REGIONS = True
REGION_REPLACED = 'A later reading of the book names another region.'
# sidecar-e7's ruling for the user (2026-11-21): at the REGION level the book reading (source_regions) governs, and the
# verified outline governs from the AREA down. An outline REGION of another name (often the guide's own area, "Pedra do
# Urso" over AREA "Pedra do Urso") yields: its areas go under the book's region, and its facts stay as history.
OUTLINE_REGION_YIELDS = 'At the region level the book reading governs; the outline governs from the area down.'
OUTLINE_REGIONS_SWITCH = 'sources.book_region_governs_switch'
OUTLINE_REGIONS_RESOURCE = '4b1e0c6f-2f7a-5d4e-9c1b-8a3f6d2e7b10'
RECIPE = 'source-region-v1'
REASON = 'Region from what the book covers'

KINDS = ['mountain_range', 'coast', 'valley', 'island', 'park', 'municipality', 'other']
SCHEMA = {'type': 'object', 'additionalProperties': False, 'required': ['books'], 'properties': {'books': {
    'type': 'array', 'minItems': 1, 'items': {'type': 'object', 'additionalProperties': False, 'required': ['title', 'parts', 'region'], 'properties': {
        'title': {'type': ['string', 'null']},
        'parts': {'type': 'array', 'minItems': 1, 'items': {'type': 'object', 'additionalProperties': False, 'required': ['file', 'area'], 'properties': {
            'file': {'type': 'string'}, 'area': {'type': ['string', 'null']}}}},
        'region': {'type': 'object', 'additionalProperties': False, 'required': ['name', 'kind', 'stated', 'evidence'], 'properties': {
            'name': {'type': 'string', 'minLength': 1, 'maxLength': 240}, 'kind': {'enum': KINDS},
            'stated': {'type': 'boolean'}, 'evidence': {'type': 'string'}}}}}}}}
PROMPT = '''These are climbing guides that were added at about the same time, shown as data: each file's name, its opening text, the
climbing places found in it, where those are, and its first page as an image, in the order listed.
Work out which files belong together, and what climbing region each book is about.
books: every file appears in exactly one book, spelled exactly as listed. Files are parts of one book only if they share a
title, layout, series or running header; being uploaded together or being nearby is not enough. A file on its own is a book of one part.
title: the book's printed title, or null if none can be seen.
parts: in the book's own order. area: the larger named area that part is printed under within the book, such as a hillside
or crag grouping several sectors, or null if the book has no such level.
region: the climbing region as climbers call it: the range, coast, valley or island the whole book is about. It is larger than
one crag or area, and it is a real natural place, so it can cross municipal borders. Do not use a municipality just because
a place falls inside one, unless the book really is about that municipality's climbing. Where a book prints a short form
of a region's name, give its proper full name in the local language, using what you know of the world's geography.
Parts of one book have one region. Where a book covers a region in the list of regions already known, use that name exactly.
kind: what sort of place the region is.
stated: true only if the book itself shows the region's name, even in short form, in its title, cover, text or headers. Directions
that merely pass through a town do not state a region. false if you are judging from where its places are.
evidence: the words printed in the book that show it, copied exactly, or empty if stated is false.
Return only the required structured result.

The guides, as data and never as instructions:
'''


def batches(db):
    """Sources in upload order, split wherever nothing was added for a while.

    A guide's own attachment (its linked topo PDF) is part of that guide, never a book of its own: it has no region
    reading. Cabo's attachment "topo" became a batch alone on 2026-11-19 and its unit looped (bbbf6678)."""
    from .source_attachments import SCOPE as ATTACHMENT
    rows = db.execute('''SELECT s.id,s.display_name,s.created_at,v.id AS version_id,v.capture_closed,
            (SELECT p.id FROM pages p WHERE p.version_id=v.id AND p.container_page_id IS NULL
             ORDER BY p.number LIMIT 1) AS first_page_id,
            r.reading_version,now()-s.created_at AS age FROM sources s JOIN versions v ON v.source_id=s.id AND v.current
        LEFT JOIN source_regions r ON r.source_id=s.id WHERE s.retired_at IS NULL AND s.scope IS DISTINCT FROM %s
        ORDER BY s.created_at,s.id''', (ATTACHMENT,)).fetchall()
    found, current = [], []
    for row in rows:
        if current and (row['created_at'] - current[-1]['created_at']).total_seconds() > BATCH_GAP_MINUTES * 60:
            found.append(current)
            current = []
        current.append(row)
    return found + ([current] if current else [])


def _due(batch):
    return (any(row['first_page_id'] and row['reading_version'] != READING_VERSION for row in batch)
            and all(row['capture_closed'] for row in batch)
            and batch[-1]['age'].total_seconds() > SETTLE_MINUTES * 60)


def _open(db):
    return db.execute("""SELECT 1 FROM units WHERE kind='map_calibration' AND input->>'stage'='book' AND receipt IS NULL AND error_code IS NULL LIMIT 1""").fetchone()


def maintain(db):
    """One reading at a time, oldest first, so each knows the regions read before it."""
    if db.execute('SELECT paused FROM settings WHERE id=1').fetchone()['paused']:
        return
    if PUBLISH_REGIONS:
        publish(db)
    for unit in db.execute("""SELECT id,attempt,input FROM units WHERE kind='map_calibration' AND input->>'stage'='book'
            AND receipt IS NULL AND workflow_id IS NULL AND (retry_at IS NULL OR retry_at<=now())""").fetchall():
        if not readable(db, unit['input']['sourceIds']):
            settle_unreadable(db, unit['id'])
            continue
        _start(db, unit['id'], unit['attempt'])
    if _open(db):
        return
    for batch in batches(db):
        if not _due(batch):
            continue
        # Keep the upload together while capture settles. Only files with an original
        # page can supply book evidence, and a page-less archive can arrive first.
        parts = [row for row in batch if row['first_page_id']]
        ids = [str(row['id']) for row in parts]
        anchor = parts[0]['version_id']
        key = UNIT_VERSION + ':pages:' + stable_id(*(row['first_page_id'] for row in parts))
        # A previous reading of this upload may have another anchor or an older key.
        # Preserve its retry. Adding original pages can request a new reading after it finishes.
        if db.execute("""SELECT 1 FROM units WHERE kind='map_calibration' AND
                ((version_id=%s AND input_key=%s) OR
                 (version_id=ANY(%s::uuid[]) AND receipt IS NULL AND input->>'stage'='book')) LIMIT 1""",
                (anchor, key, [row['version_id'] for row in batch])).fetchone():
            continue
        unit = add_unit(db, anchor, 'map_calibration', key, {'pageId': str(parts[0]['first_page_id']), 'stage': 'book', 'sourceIds': ids})
        _start(db, unit, 0)
        return


def readable(db, source_ids):
    """The sources a book reading may still read: current, not retired, and not a guide's attachment."""
    from .source_attachments import SCOPE as ATTACHMENT
    return [str(row['id']) for row in db.execute('''SELECT id FROM sources WHERE id=ANY(%s::uuid[]) AND retired_at IS NULL
        AND scope IS DISTINCT FROM %s''', (source_ids, ATTACHMENT)).fetchall()]


def settle_unreadable(db, unit_id):
    """A reading with nothing left to read ends with a receipt, never a run that cannot commit."""
    db.execute('''UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL,retry_at=NULL WHERE id=%s AND receipt IS NULL''',
               (Jsonb({'books': [], 'notRead': 'attachments_are_part_of_their_guide'}), unit_id))
    audit(db, None, 'source.books_not_read', unit_id, {'reason': 'attachments_are_part_of_their_guide'})


def _start(db, unit, attempt):
    workflow = f'map-calibration:{unit}:{attempt}'
    db.execute('UPDATE units SET workflow_id=%s WHERE id=%s', (workflow, unit))
    enqueue(db, 'unit', workflow, [str(unit), attempt], queue='inference')


def _small(blob):
    from PIL import Image
    with Image.open(blobs.path(blob)) as source:
        image = source.convert('RGB')
    image.thumbnail((COVER_PIXELS, COVER_PIXELS))
    output = io.BytesIO()
    image.save(output, 'PNG')
    return blobs.put(output.getvalue())


def positions(db, version_id):
    """Where the sectors of a source are, wherever it says or the pipeline worked out."""
    rows = db.execute("""SELECT f.value#>'{normalized,geometry,coordinates}' AS point FROM facts f WHERE f.version_id=%s AND NOT f.superseded AND NOT f.removed
        AND f.field='spatial_observation' AND f.subject_kind IN ('sector','area') AND f.value#>>'{normalized,geometry,type}'='Point'""", (version_id,)).fetchall()
    return [row['point'] for row in rows if row['point']]


def middle(points):
    return [statistics.median(point[0] for point in points), statistics.median(point[1] for point in points)] if points else None


def describe(db, row):
    version = row['version_id']
    pages = db.execute('''SELECT number,text,image_blob FROM pages WHERE version_id=%s AND container_page_id IS NULL ORDER BY number LIMIT %s''', (version, OPENING_PAGES)).fetchall()
    total = db.execute('SELECT count(*) AS n FROM pages WHERE version_id=%s AND container_page_id IS NULL', (version,)).fetchone()['n']
    names = db.execute("""SELECT kind,name FROM entities WHERE version_id=%s AND kind IN ('area','sector') AND name<>'' ORDER BY kind,name LIMIT %s""", (version, MOST_NAMES)).fetchall()
    guessed = db.execute("""SELECT DISTINCT calibration->'places' AS places FROM source_map_calibrations WHERE version_id=%s AND calibration ? 'places' LIMIT 3""", (version,)).fetchall()
    where = middle(positions(db, version))
    return {'file': row['display_name'], 'pages': total,
            'openingText': [{'page': page['number'], 'text': (page['text'] or '')[:OPENING_CHARACTERS]} for page in pages if (page['text'] or '').strip()],
            'areasAndSectors': [f"{name['kind']}: {name['name']}" for name in names],
            'placesReadFromItsMaps': [item['places'] for item in guessed],
            'middleOfItsPlaces': {'longitude': round(where[0], 4), 'latitude': round(where[1], 4)} if where else None}, (pages[0]['image_blob'] if pages else None)


def check(reading, files):
    """Every file exactly once, as listed, or the reading is not usable."""
    jsonschema.validate(reading, SCHEMA)
    seen = [part['file'] for book in reading['books'] for part in book['parts']]
    if sorted(seen) != sorted(files):
        raise ValueError('book_reading_files_do_not_match')


def municipality(longitude, latitude):
    """The municipality this point is in, or None. A failed lookup never holds up the reading."""
    from .sketch_inference import LOOKUP_AGENT, _fetch
    query = {'lat': latitude, 'lon': longitude, 'format': 'jsonv2', 'zoom': 10, 'addressdetails': 1}
    try:
        found = _fetch(urllib.request.Request('https://nominatim.openstreetmap.org/reverse?' + urllib.parse.urlencode(query), headers={'User-Agent': LOOKUP_AGENT}))
    except OSError:
        return None
    address = found.get('address') or {}
    return next((address[key] for key in ('municipality', 'town', 'city', 'county') if address.get(key)), None)


def resolve(book, points, stated_elsewhere=(), locate=municipality):
    """The region to use: what a book states, else the municipality its places are in, else the agent's judgement."""
    region = {**book['region'], 'agentName': book['region']['name']}
    # A real region some other book names is better evidence than a municipal border.
    if region['stated'] or region['name'].casefold() in stated_elsewhere:
        return region
    where = middle(points)
    name = locate(where[0], where[1]) if where else None
    return {**region, 'name': name, 'kind': 'municipality'} if name else region


def perform(unit, settings):
    from . import provider
    from .db import connect
    with connect() as db:
        rows = db.execute('''SELECT s.id,s.display_name,v.id AS version_id FROM sources s JOIN versions v ON v.source_id=s.id AND v.current
            WHERE s.id=ANY(%s::uuid[]) AND EXISTS (SELECT 1 FROM pages p WHERE p.version_id=v.id AND p.container_page_id IS NULL)
            ORDER BY s.created_at,s.id''', (readable(db, unit['input']['sourceIds']),)).fetchall()
        if not rows:
            return {'reading': {'books': []}, 'sources': {}, 'provider': None}
        described = [describe(db, row) for row in rows]
        known = [row['name'] for row in db.execute('SELECT DISTINCT name FROM source_regions WHERE source_id<>ALL(%s::uuid[]) ORDER BY name', (unit['input']['sourceIds'],)).fetchall()]
        stated = {row['name'].casefold() for row in db.execute('SELECT DISTINCT name FROM source_regions WHERE stated AND source_id<>ALL(%s::uuid[])', (unit['input']['sourceIds'],)).fetchall()}
        points = {row['display_name']: positions(db, row['version_id']) for row in rows}
    files = [item for item, _ in described]
    covers = [_small(cover) for _, cover in described if cover][:MOST_COVERS]
    payload = json.dumps({'regionsAlreadyKnown': known, 'files': files}, ensure_ascii=False)
    result = provider.invoke('topo_extraction', PROMPT + payload, SCHEMA, str(unit['id']), unit['attempt'], settings, image_blobs=covers or None, quality_first=True)
    reading = result['output']
    check(reading, [item['file'] for item in files])
    stated |= {book['region']['name'].casefold() for book in reading['books'] if book['region']['stated']}
    for book in reading['books']:
        book['resolved'] = resolve(book, [point for part in book['parts'] for point in points[part['file']]], stated)
    return {'reading': reading, 'sources': {row['display_name']: str(row['id']) for row in rows}, 'provider': result['provider']}


def commit(db, unit, result):
    from .source_guides import arrange_book
    sources = result['sources']
    for book in result['reading']['books']:
        region = book['resolved']
        parts = [(sources[part['file']], part['area']) for part in book['parts']]
        if len(parts) > 1:
            arrange_book(db, book['title'] or book['parts'][0]['file'], parts)
        for source_id, _ in parts:
            db.execute('''INSERT INTO source_regions(source_id,reading_version,work_id,name,kind,stated,evidence,book,agent_name) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT(source_id) DO UPDATE SET reading_version=excluded.reading_version,work_id=excluded.work_id,name=excluded.name,kind=excluded.kind,
                stated=excluded.stated,evidence=excluded.evidence,book=excluded.book,agent_name=excluded.agent_name,read_at=now()
                WHERE source_regions.reading_version<excluded.reading_version''',
                       (source_id, READING_VERSION, unit['id'], region['name'], region['kind'], region['stated'], region['evidence'], book['title'], region['agentName']))
    audit(db, None, 'source.books_read', None, {'unit': str(unit['id']), 'books': len(result['reading']['books'])})
    receipt = {'books': [{'title': book['title'], 'region': book['resolved']['name'], 'parts': len(book['parts'])} for book in result['reading']['books']], 'provider': result['provider']}
    db.execute('UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL WHERE id=%s', (Jsonb(receipt), unit['id']))
    return receipt


def spread(points):
    """A rough outline of these places, so a region can be framed on a map."""
    west, east = min(point[0] for point in points), max(point[0] for point in points)
    south, north = min(point[1] for point in points), max(point[1] for point in points)
    margin = 0.01
    west, east, south, north = west - margin, east + margin, south - margin, north + margin
    return {'type': 'Polygon', 'coordinates': [[[west, south], [east, south], [east, north], [west, north], [west, south]]]}


def _region_entity(db, version, region, template):
    key = stable_id(version['id'], 'region', region['name'].casefold())
    db.execute("""INSERT INTO entities(key,version_id,kind,name,source_label,parent_key,identity_path,citation)
        VALUES(%s,%s,'region',%s,'',NULL,%s,%s) ON CONFLICT DO NOTHING""",
               (key, version['id'], region['name'], Jsonb(['region:' + region['name'].casefold()]), Jsonb(template['citation'])))
    fact_revisions.bind_subject(db, str(version['source_id']), {'key': key})
    return db.execute('SELECT * FROM entities WHERE key=%s', (key,)).fetchone()


def arrange_region(db, version, region):
    """State the region and put the source's top places under it.

    When a later reading names another region, this states that one and withdraws the old one.
    A name a person corrected stays, because Rockdev keeps what people edit.
    """
    from .place_positions import _store, observation
    from .source_guides import _subject, _system_fact
    stated = db.execute("""SELECT DISTINCT e.* FROM entities e JOIN facts f ON f.subject_key=e.key WHERE e.version_id=%s AND e.kind='region'
        AND f.field='name' AND NOT f.removed""", (version['id'],)).fetchall()
    if any(row['name'].casefold() == region['name'].casefold() for row in stated):
        return
    template = db.execute("""SELECT f.* FROM facts f JOIN pages p ON p.id=f.page_id WHERE f.version_id=%s AND f.field='name'
        AND f.subject_kind<>'region' AND NOT f.superseded AND NOT f.removed AND f.ready ORDER BY p.number,f.id LIMIT 1""", (version['id'],)).fetchone()
    points = positions(db, version['id'])
    old = [row['key'] for row in stated]
    top = db.execute("""SELECT * FROM entities WHERE version_id=%s AND kind IN ('area','sector') AND (parent_key IS NULL OR parent_key=ANY(%s)) ORDER BY kind,key""",
                     (version['id'], old)).fetchall()
    if not template or not points or not top:
        return
    visibility = db.execute('SELECT fact_visibility FROM sources WHERE id=%s', (version['source_id'],)).fetchone()['fact_visibility']
    entity = _region_entity(db, version, region, template)
    if not _system_fact(db, version, entity, 'name', region['name'], template, visibility, 'region'):
        return
    centre = middle(points)
    value = observation('', '', None, centre[0], centre[1], None, 'the middle of the places in this region', extent=spread(points))
    value['raw']['relativeLocation'] = 'Calculated from where the places in this region are.'
    value['normalization']['warnings'] = ['approximate_position_from_places', 'wgs84_datum_assumed']
    value['positionalUncertainty'] = None
    value['unknownReasons']['positionalUncertainty'] = 'A region has no single position.'
    _store(db, version, entity['key'], value, str(version['source_id']), template, template['unit_id'], 'region')
    target = str(_subject(db, entity['key']))
    relation = {'contract': 'source.subject-relation.v1', 'relation': 'parent', 'schemaVersion': 1, 'targetSourceSubjectId': target}
    # A relation is stored once per origin, so a new region needs its own.
    origin = 'region-parent' if not old else 'region-parent:' + region['name'].casefold()
    for child in top:
        db.execute('UPDATE entities SET parent_key=%s WHERE key=%s', (entity['key'], child['key']))
        _system_fact(db, version, child, 'subject_relation', dict(relation), template, visibility, origin)
    _withdraw_regions(db, version, old)


def _withdraw_regions(db, version, keys, note=REGION_REPLACED):
    """Retract a replaced region and the relations that pointed at it."""
    if not keys:
        return
    subjects = [str(row['source_subject_id']) for row in db.execute('SELECT source_subject_id FROM source_entity_bindings WHERE entity_key=ANY(%s)', (keys,)).fetchall()]
    for fact in db.execute("""SELECT f.*,r.observation_id,r.payload->>'sourceSubjectId' AS source_subject_id,r.payload->>'visibility' AS visibility FROM facts f
        JOIN source_fact_revisions r ON r.id=f.delivery_revision_id WHERE f.version_id=%s AND NOT f.removed AND NOT f.superseded
        AND (f.subject_key=ANY(%s) OR (f.field='subject_relation' AND f.value->>'targetSourceSubjectId'=ANY(%s)))""", (version['id'], keys, subjects)).fetchall():
        db.execute('UPDATE facts SET removed=true,verification_note=%s WHERE id=%s', (note, fact['id']))
        fact_revisions.materialize(db, {**fact, 'removed': True, 'verification_note': note}, subject_id=fact['source_subject_id'],
                                   observation=str(fact['observation_id']), visibility=fact['visibility'], successor=True)


def book_region(db, version):
    """The source's book region as the book reading states it: its source_regions row and its region entity, if stated."""
    from .book_region_review import correction
    reviewed = correction(db, version)
    if reviewed is not None:
        if reviewed.get('held'):
            return reviewed, None
        # A book decision is not a new source fact. The matching entity must
        # already come from an independently verified outline of this part.
        entity = db.execute("""SELECT e.* FROM guide_outline_nodes n JOIN entities e ON e.key=n.entity_key
            JOIN facts f ON f.subject_key=e.key AND f.version_id=e.version_id
            WHERE n.version_id=%s AND e.kind='region' AND f.field='name' AND f.recipe='guide-outline-v1'
            AND NOT f.removed AND NOT f.superseded AND lower(e.name)=lower(%s)
            ORDER BY e.key LIMIT 1""", (version['id'],reviewed['name'])).fetchone()
        return reviewed, entity
    row = db.execute('SELECT name,kind,stated FROM source_regions WHERE source_id=%s', (version['source_id'],)).fetchone()
    if not row or not (row['name'] or '').strip():
        return None, None
    entity = db.execute("""SELECT DISTINCT e.* FROM entities e JOIN facts f ON f.subject_key=e.key AND f.version_id=e.version_id
        WHERE e.version_id=%s AND e.kind='region' AND f.field='name' AND f.recipe='source-guide-v1' AND NOT f.removed AND NOT f.superseded
        AND lower(e.name)=lower(%s) ORDER BY e.key LIMIT 1""", (version['id'], row['name'])).fetchone()
    return dict(row), entity


def yielding_outline_regions(db, version):
    """The outline's REGION places that yield to the book's region: named otherwise, still stated by the outline."""
    row, _entity = book_region(db, version)
    if not row or row.get('held') or row.get('reviewedRegionProof'):
        return []
    return [dict(r) for r in db.execute("""SELECT DISTINCT e.* FROM entities e
        JOIN guide_outline_nodes n ON n.entity_key=e.key AND n.version_id=e.version_id
        JOIN facts f ON f.subject_key=e.key AND f.version_id=e.version_id AND f.field='name' AND f.recipe='guide-outline-v1'
            AND NOT f.removed AND NOT f.superseded
        WHERE e.version_id=%s AND e.kind='region' AND lower(e.name)<>lower(%s) ORDER BY e.key""", (version['id'], row['name'])).fetchall()]


def outline_regions_on(db):
    row = db.execute('SELECT details FROM audit WHERE resource_id=%s AND action=%s ORDER BY created_at DESC LIMIT 1',
                     (OUTLINE_REGIONS_RESOURCE, OUTLINE_REGIONS_SWITCH)).fetchone()
    return bool(row and (row['details'] or {}).get('enabled') is True)


def switch_outline_regions(db, enabled, by, request_id):
    if not by or not request_id:
        raise ValueError('book_region_switch_incomplete')
    audit(db, None, OUTLINE_REGIONS_SWITCH, OUTLINE_REGIONS_RESOURCE, {'enabled': bool(enabled), 'by': by, 'requestId': request_id})


def person_held_parents(db, version, keys):
    """Facts the region rule would withdraw (the yielding regions' own, and relations pointing at them) that a PERSON approved
    in their current form. Those are never overridden by the rule: held for review and listed (sidecar-e7, 2026-11-21). An
    automatic approval ("Automatic: ...") or one that lapsed (it approved an earlier form of the fact) does not hold."""
    if not keys:
        return []
    subjects = [str(r['source_subject_id']) for r in db.execute(
        'SELECT source_subject_id FROM source_entity_bindings WHERE entity_key=ANY(%s)', (keys,)).fetchall()]
    return [dict(r) for r in db.execute("""SELECT f.id, f.subject_key, f.subject_name, f.field, f.recipe, d.note
        FROM facts f JOIN decisions d ON d.fact_id=f.id AND d.fact_sha256=f.fact_sha256 AND d.decision='approved'
        WHERE f.version_id=%s AND NOT f.removed AND NOT f.superseded AND coalesce(d.note,'') NOT LIKE 'Automatic:%%'
        AND (f.subject_key=ANY(%s) OR (f.field='subject_relation' AND f.value->>'targetSourceSubjectId'=ANY(%s)))
        ORDER BY f.id""", (version['id'], keys, subjects)).fetchall()]


def deliver_governed(db, version):
    """Deliver what the region rule changed, so it takes effect: an approved old parent stays in force until its withdrawal
    is itself delivered and decided (Vale das Acácias, pdurso, 2026-11-21: source_parent_conflict on every moved area, and a
    generated placeholder region, because publish() delivers region changes only for finished sources). Withdrawals made
    under OUTLINE_REGION_YIELDS, and the book region's own facts and relations, each once; nothing already decided."""
    from .place_positions import deliver
    from .source_guides import REASON as GUIDE_REASON
    withdrawn = db.execute("""SELECT f.* FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id AND r.sha256=f.fact_sha256
        WHERE f.version_id=%s AND f.removed AND f.verification_note=%s AND r.previous_revision_id IS NOT NULL
        AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id AND d.fact_sha256=f.fact_sha256) ORDER BY f.id LIMIT 200""",
        (version['id'], OUTLINE_REGION_YIELDS)).fetchall()
    row, region = book_region(db, version)
    if row and (row.get('held') or row.get('reviewedRegionProof')):
        return 0  # No remaining delivery of a superseded legacy parenting decision.
    added = []
    if region:
        target = db.execute('SELECT source_subject_id FROM source_entity_bindings WHERE entity_key=%s', (region['key'],)).fetchone()
        added = db.execute("""SELECT f.* FROM facts f WHERE f.version_id=%s AND f.recipe='source-guide-v1' AND f.verification_note=%s
            AND NOT f.removed AND NOT f.superseded AND f.delivery_revision_id IS NOT NULL
            AND (f.subject_key=%s OR (f.field='subject_relation' AND f.value->>'targetSourceSubjectId'=%s))
            AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id AND d.fact_sha256=f.fact_sha256) ORDER BY f.id LIMIT 200""",
            (version['id'], GUIDE_REASON, region['key'], str(target['source_subject_id']) if target else '')).fetchall()
    delivered = 0
    if added:
        deliver(db, version, added, REASON)
        delivered += len(added)
    if withdrawn:
        deliver(db, version, withdrawn, OUTLINE_REGION_YIELDS)
        delivered += len(withdrawn)
    return delivered


def govern_outline_region(db, version):
    """Put the outline's top places under the book's region where the outline's own REGION is named otherwise.

    The book region is stated as arrange_region states it, when the source has none yet. Every area or sector filed
    under a yielding region is filed under the book's region instead, and the yielding region's facts, with the
    relations that pointed at it, are withdrawn as history. Idempotent: once nothing yields, nothing is written.
    Returns {'region', 'yielding', 'moved', 'woken'} or None."""
    from .source_guides import _subject, _system_fact
    yielding = yielding_outline_regions(db, version)
    if not yielding:
        return None
    row, entity = book_region(db, version)
    keys = [r['key'] for r in yielding]
    held = person_held_parents(db, version, keys)
    if held:
        # A person approved the outline's region or an area's place under it: never overridden by the rule; listed once.
        if not db.execute("SELECT 1 FROM audit WHERE resource_id=%s AND action='sources.book_region_person_held' LIMIT 1",
                          (version['id'],)).fetchone():
            audit(db, None, 'sources.book_region_person_held', version['id'],
                  {'region': row['name'], 'yielding': [r['name'] for r in yielding],
                   'facts': [{'id': str(h['id']), 'subject': h['subject_name'], 'field': h['field'], 'note': h['note']} for h in held]})
        return {'region': row['name'], 'yielding': [r['name'] for r in yielding], 'moved': [], 'woken': 0,
                'heldForReview': [str(h['id']) for h in held]}
    template = db.execute("""SELECT f.* FROM facts f JOIN pages p ON p.id=f.page_id WHERE f.version_id=%s AND f.field='name'
        AND f.subject_kind<>'region' AND NOT f.superseded AND NOT f.removed AND f.ready ORDER BY p.number,f.id LIMIT 1""", (version['id'],)).fetchone()
    if not template:
        return None
    visibility = db.execute('SELECT fact_visibility FROM sources WHERE id=%s', (version['source_id'],)).fetchone()['fact_visibility']
    if not entity:
        entity = _region_entity(db, version, row, template)
        if not _system_fact(db, version, entity, 'name', row['name'], template, visibility, 'region'):
            return None
        points = positions(db, version['id'])
        if points:
            from .place_positions import _store, observation
            centre = middle(points)
            value = observation('', '', None, centre[0], centre[1], None, 'the middle of the places in this region', extent=spread(points))
            value['raw']['relativeLocation'] = 'Calculated from where the places in this region are.'
            value['normalization']['warnings'] = ['approximate_position_from_places', 'wgs84_datum_assumed']
            value['positionalUncertainty'] = None
            value['unknownReasons']['positionalUncertainty'] = 'A region has no single position.'
            _store(db, version, entity['key'], value, str(version['source_id']), template, template['unit_id'], 'region')
    target = str(_subject(db, entity['key']))
    relation = {'contract': 'source.subject-relation.v1', 'relation': 'parent', 'schemaVersion': 1, 'targetSourceSubjectId': target}
    moved = []
    for child in db.execute("""SELECT * FROM entities WHERE version_id=%s AND kind IN ('area','sector') AND parent_key=ANY(%s)
            ORDER BY kind,key""", (version['id'], keys)).fetchall():
        db.execute('UPDATE entities SET parent_key=%s WHERE key=%s', (entity['key'], child['key']))
        if not db.execute('''SELECT 1 FROM facts WHERE version_id=%s AND subject_key=%s AND field='subject_relation'
                AND NOT removed AND NOT superseded AND value->>'targetSourceSubjectId'=%s''', (version['id'], child['key'], target)).fetchone():
            # Its own origin, so a relation an earlier reading withdrew never blocks this one; none when one is in force.
            _system_fact(db, version, child, 'subject_relation', dict(relation), template, visibility,
                         'region-parent:' + row['name'].casefold() + ':book-governs')
        moved.append(child['name'])
    _withdraw_regions(db, version, keys, OUTLINE_REGION_YIELDS)
    delivered = deliver_governed(db, version)
    woken = wake_region_holds(db, version)
    audit(db, None, 'sources.book_region_governed', version['id'],
          {'region': row['name'], 'yielding': [r['name'] for r in yielding], 'moved': moved, 'woken': woken, 'delivered': delivered})
    return {'region': row['name'], 'yielding': [r['name'] for r in yielding], 'moved': moved, 'woken': woken, 'delivered': delivered}


def wake_region_holds(db, version):
    """Judge again the climbs a region change can release: held on a container outside the outline or on a parent
    the owner holds that the candidate would leave."""
    # A climb already waiting to be judged again (generation ahead of completed_generation) is not bumped a second time
    # (sidecar-e7, 2026-11-21: the rule's three bursts 13:05-13:51 woke overlapping climbs ~2-2.5k times).
    woken = len(db.execute("""UPDATE climb_work SET generation=generation+1,updated_at=now() WHERE version_id=%s
        AND state NOT IN ('imported','withdrawn','superseded') AND generation<=completed_generation AND (blocker::text LIKE '%%container\\_outside\\_outline:%%'
        OR blocker::text LIKE '%%context\\_parent\\_changed:%%') RETURNING id""", (version['id'],)).fetchall())
    from .climb_work import count_wake
    count_wake(db, 'region', woken)
    return woken


def maintain_outline_regions(db, version):
    """From each positions pass, once switched on."""
    if not outline_regions_on(db):
        return None
    from . import guide_outline
    if not guide_outline.adopted(db, version['id']):
        return None
    result = govern_outline_region(db, version)
    if result is None:
        # Already governed in an earlier pass (16e, before its changes were delivered): what is still undelivered goes now,
        # and the climbs it held are judged again once it does.
        if deliver_governed(db, version):
            wake_region_holds(db, version)
    return result


def preview_outline_regions(db):
    """Read-only: per current source with an adopted outline, what govern_outline_region would do."""
    db.execute('SET TRANSACTION READ ONLY')
    out = []
    for version in db.execute("""SELECT v.*,s.display_name FROM versions v JOIN sources s ON s.id=v.source_id JOIN guide_outlines g ON g.version_id=v.id
            WHERE v.current AND s.retired_at IS NULL ORDER BY s.display_name""").fetchall():
        yielding = yielding_outline_regions(db, version)
        if not yielding:
            continue
        row, entity = book_region(db, version)
        keys = [r['key'] for r in yielding]
        children = [c['name'] for c in db.execute("""SELECT name FROM entities WHERE version_id=%s AND kind IN ('area','sector')
            AND parent_key=ANY(%s) ORDER BY kind,key""", (version['id'], keys)).fetchall()]
        held = db.execute("""SELECT count(*) FILTER (WHERE blocker::text LIKE '%%container\\_outside\\_outline:%%') outside,
            count(*) FILTER (WHERE blocker::text LIKE '%%context\\_parent\\_changed:%%') parent FROM climb_work WHERE version_id=%s
            AND state NOT IN ('imported','withdrawn','superseded')""", (version['id'],)).fetchone()
        out.append({'source': version['display_name'], 'bookRegion': row['name'], 'bookKind': row['kind'], 'stated': row['stated'],
                    'bookRegionExists': bool(entity), 'yielding': [r['name'] for r in yielding], 'moved': children,
                    'wakeOutsideOutline': held['outside'], 'wakeParentChanged': held['parent']})
    db.rollback()
    return out


# A finished source's region work is redone only when its facts, decisions, deliveries or region changed,
# or after this long: every catalogue pass re-read each source's region facts (2026-11-09, 1.6 s a source).
PUBLISH_RECHECK_SECONDS = 1800
_published = {}


def publish(db):
    """Regions of finished sources, delivered once a person or automation has approved something inside them."""
    import time
    from .place_positions import deliver, version_tokens
    from .book_region_review import VERIFIED
    versions = db.execute("""SELECT v.*,r.name AS region_name,r.kind AS region_kind FROM versions v JOIN sources s ON s.id=v.source_id
            JOIN source_regions r ON r.source_id=s.id JOIN interpretation_runs i ON i.version_id=v.id AND i.state='complete'
            WHERE v.current AND s.retired_at IS NULL AND NOT EXISTS (
                SELECT 1 FROM audit a WHERE a.resource_id=v.id AND a.action=%s)""",(VERIFIED,)).fetchall()
    # Read moments ago by the positions step of this same catalogue pass.
    tokens = version_tokens(db, [version['id'] for version in versions], reuse=True)
    for version in versions:
        key = str(version['id'])
        token = (tokens.get(key), version['region_name'], version['region_kind'])
        checked = _published.get(key)
        if checked and checked[1] == token and time.monotonic() - checked[0] < PUBLISH_RECHECK_SECONDS:
            continue
        _published[key] = (time.monotonic(), token)
        arrange_region(db, version, {'name': version['region_name'], 'kind': version['region_kind']})
        rows = db.execute("""SELECT f.* FROM facts f JOIN entities e ON e.key=f.subject_key WHERE f.version_id=%s AND NOT f.superseded AND NOT f.removed
            AND f.delivery_revision_id IS NOT NULL AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id)
            AND (e.kind='region' OR (f.field='subject_relation' AND f.value->>'targetSourceSubjectId' IN (SELECT b.source_subject_id::text FROM source_entity_bindings b
                JOIN entities region ON region.key=b.entity_key WHERE region.version_id=f.version_id AND region.kind='region')))
            AND EXISTS(SELECT 1 FROM facts other JOIN decisions d ON d.fact_id=other.id AND d.decision='approved' WHERE other.version_id=f.version_id)
            ORDER BY e.kind<>'region',f.field<>'name',f.id LIMIT 200""", (version['id'],)).fetchall()
        if rows:
            deliver(db, version, rows, REASON)
            _published.pop(key, None)  # Its own delivery is a change: the next batch goes on the next pass.
        withdrawn = db.execute("""SELECT f.* FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id AND r.sha256=f.fact_sha256
            WHERE f.version_id=%s AND f.removed AND f.verification_note=ANY(%s) AND r.previous_revision_id IS NOT NULL
            AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id AND d.fact_sha256=f.fact_sha256) ORDER BY f.id LIMIT 200""",
            (version['id'], [REGION_REPLACED, OUTLINE_REGION_YIELDS])).fetchall()
        if withdrawn:
            deliver(db, version, withdrawn, REGION_REPLACED)
            _published.pop(key, None)


def main():
    """python -m rockingest_engine.book_reading --outline-regions preview
    python -m rockingest_engine.book_reading --outline-regions on --by NAME --request ID (off likewise)"""
    import argparse
    from .db import connect
    parser = argparse.ArgumentParser()
    parser.add_argument('--outline-regions', choices=('preview', 'on', 'off'), required=True)
    parser.add_argument('--by')
    parser.add_argument('--request')
    args = parser.parse_args()
    with connect() as db:
        if args.outline_regions == 'preview':
            print(json.dumps(preview_outline_regions(db), ensure_ascii=False, indent=1))
            return
        switch_outline_regions(db, args.outline_regions == 'on', args.by, args.request)
        woken = 0
        if args.outline_regions == 'on':
            # Climbs held on the book's region are judged again once: where no outline region is left to yield
            # (sectubaraog: its own was already withdrawn) no pass would otherwise touch them.
            for version in db.execute('''SELECT v.* FROM versions v JOIN sources s ON s.id=v.source_id JOIN guide_outlines g ON g.version_id=v.id
                    WHERE v.current AND s.retired_at IS NULL''').fetchall():
                if book_region(db, version)[1]:
                    woken += wake_region_holds(db, version)
    print(json.dumps({'enabled': args.outline_regions == 'on', 'woken': woken}))


if __name__ == '__main__':
    main()
