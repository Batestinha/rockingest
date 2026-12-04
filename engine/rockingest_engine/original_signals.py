"""What a source's ORIGINAL holds about where things are, independently of its text capture.

An omission check that reads only a capture's text shares that capture's blind
spots. On 2026-11-19 Cabo da Roca held an independently "verified" location
absence for a sector whose own page linked a map with a marker for each of its
rocks, a parking and an access path: the link targets live in the original HTML,
not in the page text both the assessor and its verifier were given.

This module never parses an original. It reads the version's map-links receipt
(one bounded read of every captured document and PDF link annotation, made by
source_map_links) and the linked-map receipt (the maps those links lead to), and
turns them into:

- ``annotate``: the ``originalLinks`` an omission question shows beside a page.
  A page whose original carries no map link is returned unchanged, so its
  question, manifest and requirement keep their identity.
- ``absence_blockers``: why a proposed absence cannot be accepted. Rockingest
  never declares information missing while its original holds it, nor before
  it has read the original's links at all.

Signals are deterministic attributes of the original, never agent-authored facts.
"""
import json
import re
import threading
import time
from collections import OrderedDict
from urllib.parse import unquote, urlsplit

from .linked_maps import UNIT_VERSION as MAPS_VERSION
from .source_map_links import READINGS as LINKS_VERSIONS, STAGE as LINKS_STAGE, UNIT_VERSION as LINKS_VERSION

POLICY = 'original-location-signals-v1'
# A link whose kind places something, read as the guide's own position for it.
POSITION_KINDS = frozenset(('pin', 'earth_view', 'view'))
# A link that names a route or a place to arrive at: access, not a climb's position.
ACCESS_KINDS = frozenset(('directions', 'track_file'))
# Elements an absence of which an original's map links can contradict.
LOCATION_ELEMENTS = frozenset(('location',))
# A sector's approach (access_omission): its original's links, and the maps they lead to, can draw the walk.
ACCESS_ELEMENTS = frozenset(('approach',))
# Elements an unread linked document of the source itself (an attachment's topo) can hold.
PICTURE_ELEMENTS = frozenset(('photograph', 'line'))
MOST_MARKERS, MOST_LINES = 200, 100
CACHE_ENTRIES = 16
_cache = OrderedDict()
_lock = threading.Lock()


def url_key(url):
    """One spelling of a captured page address: scheme, www, case of escapes and a final / don't matter."""
    if not url:
        return None
    parts = urlsplit(unquote(url.strip()))
    host = parts.netloc.lower().removeprefix('www.')
    return host + (parts.path.rstrip('/') or '/') + ('?' + parts.query if parts.query else '')


def _done(db, version_id, key):
    """The id of the version's finished unit for ``key``; its receipt is read only when not cached."""
    row = db.execute('''SELECT id FROM units WHERE version_id=%s AND kind='map_calibration'
        AND input_key=%s AND receipt IS NOT NULL ORDER BY ordinal DESC LIMIT 1''', (version_id, key)).fetchone()
    return str(row['id']) if row else None


def _receipt(db, unit_id):
    return db.execute('SELECT receipt FROM units WHERE id=%s', (unit_id,)).fetchone()['receipt']


def _links(db, version_id):
    """The map-links reading a version is judged by: the newest settled one, unless it is incomplete
    and an earlier reading is complete. An earlier reading stands while a newer one is pending."""
    settled = [unit for unit in (_done(db, version_id, key) for key in LINKS_VERSIONS) if unit]
    if len(settled) > 1 and not _receipt(db, settled[0]).get('complete'):
        return next((unit for unit in settled[1:] if _receipt(db, unit).get('complete')), settled[0])
    return settled[0] if settled else None


def _pending_unit(db, version_id, key):
    row = db.execute('''SELECT id FROM units WHERE version_id=%s AND kind='map_calibration'
        AND input_key=%s ORDER BY ordinal DESC LIMIT 1''', (version_id, key)).fetchone()
    return str(row['id']) if row else None


_needs = {}


def needs_links(db, version):
    """Only a captured web page or a PDF can hold a link an absence check must see (fixed per version)."""
    key = str(version['id'])
    if key not in _needs:
        row = db.execute("""SELECT EXISTS(SELECT 1 FROM captured_documents WHERE version_id=v.id) web,
            lower(coalesce(v.media_type,''))='application/pdf' pdf FROM versions v WHERE v.id=%s""", (key,)).fetchone()
        if len(_needs) > 4096:
            _needs.clear()
        _needs[key] = bool(row and (row['web'] or row['pdf']))
    return _needs[key]


def compact_map(found):
    """A linked map as an omission question shows it: every marker, and each line's ends."""
    if not found:
        return None
    markers = [{'name': m['name'], 'kind': m.get('kind', 'place'), 'point': m['point']}
               for m in (found.get('markers') or [])[:MOST_MARKERS]]
    lines = [{'name': l['name'], 'start': l['points'][0], 'end': l['points'][-1], 'points': len(l['points'])}
             for l in (found.get('lines') or [])[:MOST_LINES] if l.get('points')]
    return {'name': found.get('name') or '', 'markers': markers, 'lines': lines,
            **({'truncated': True} if len(found.get('markers') or []) > MOST_MARKERS
               or len(found.get('lines') or []) > MOST_LINES else {})}


def shown_link(link, maps):
    """One original link as evidence: its own words and target, and what a linked map holds."""
    entry = {'kind': link['kind'], 'text': link.get('text') or '', 'href': (link.get('href') or '')[:500]}
    for field in ('point', 'semantics', 'waypoints', 'format', 'mapId', 'projectId', 'host'):
        if link.get(field) is not None:
            entry[field] = link[field]
    if link['kind'] == 'my_map':
        found = (maps or {}).get(link.get('mapId'))
        entry['map'] = compact_map(found) if found else None
        if not found:
            # None: the maps have not been read yet. False: read, and this one could not be.
            entry['mapRead'] = None if maps is None else False
    return entry


def index(db, version):
    """Links per captured page, or None while the original's links have not been read."""
    links, maps = _links(db, version['id']), _done(db, version['id'], MAPS_VERSION)
    if not links:
        return None
    key = (str(version['id']), links, maps)
    with _lock:
        cached = _cache.get(key)
        if cached is not None:
            _cache.move_to_end(key)
            return cached
    receipt = _receipt(db, links)
    found = None if not maps else {m['id']: m for m in (_receipt(db, maps).get('maps') or []) if m.get('id')}
    documents, by_page, by_url, by_number = [], {}, {}, {}
    for page in receipt.get('pages') or []:
        shown = [shown_link(l, found) for l in page.get('links') or [] if l.get('kind')]
        if not shown:
            continue
        # One document, however many of its blocks or language copies a question cites.
        document = {'id': len(documents), 'links': shown}
        documents.append(document)
        if page.get('pageId'):
            by_page[str(page['pageId'])] = document
        if page.get('url'):
            by_url.setdefault(url_key(page['url']), document)
        elif page.get('number') is not None:
            by_number.setdefault(int(page['number']), document)
    value = {'complete': bool(receipt.get('complete')), 'unit': links, 'maps': maps, 'documents': documents,
             'byPage': by_page, 'byUrl': by_url, 'byNumber': by_number}
    with _lock:
        _cache[key] = value
        while len(_cache) > CACHE_ENTRIES:
            _cache.popitem(last=False)
    return value


def annotate(db, version, pages):
    """Pages with their original's map links; each document's links appear once, on its first page here."""
    if not pages:
        return pages
    found = index(db, version)
    if not found or not found['documents']:
        return pages
    shown, result = set(), []
    for page in pages:
        document = (found['byPage'].get(str(page['id']))
                    or (found['byUrl'].get(url_key(page['url'])) if page.get('url')
                        else found['byNumber'].get(page.get('number'))))
        if document and document['id'] not in shown:
            shown.add(document['id'])
            page = {**page, 'originalLinks': document['links']}
        result.append(page)
    return result


GEOMETRY_CRS = 'WGS 84'  # KML coordinates are WGS 84 longitude, latitude by definition.


def marker_geometry(point):
    """A linked map marker's exact geometry text, which a location claim copies literally."""
    return json.dumps({'type': 'Point', 'coordinates': [point[0], point[1]]}, separators=(',', ':'))


def source_link(link):
    """A page's original link in the shape of a captured sourceLink, with what its map holds."""
    item = {'text': link['text'], 'url': link['href'], 'sourceHref': link['href'], 'scope': 'page'}
    found = link.get('map')
    if link['kind'] == 'my_map' and found:
        item['linkedMap'] = {'name': found['name'], 'crs': GEOMETRY_CRS, 'axisOrder': 'longitude_latitude',
            'markers': [{'name': m['name'], 'kind': m['kind'], 'geometryText': marker_geometry(m['point'])}
                        for m in found['markers']],
            'lines': found['lines'],  # Each by its name, ends and point count (compact_map).
            **({'truncated': True} if found.get('truncated') else {})}
    return item


def with_page_links(db, version_id, packet):
    """Interpretation input with each document's page-level map links on one of its anchors.

    Block capture keeps only the links inside a captured block. A page's map buttons sit
    outside every block, so native recovery could never cite the map the page links to.
    Each document's links go once, on its first target text anchor (else its first text
    anchor), and never repeat a link a block already carries. Idempotent."""
    found = index(db, {'id': version_id})
    if not found or not found['documents'] or not packet.get('anchors'):
        return packet
    targets, chosen = set(packet.get('targets') or []), {}
    for position, anchor in enumerate(packet['anchors']):
        if anchor.get('kind') != 'text':
            continue
        document = (found['byPage'].get(str(anchor.get('pageId')))
                    or (found['byUrl'].get(url_key(anchor['sourceUrl'])) if anchor.get('sourceUrl') else None))
        if document is None:
            continue
        current = chosen.get(document['id'])
        if current is None or anchor['id'] in targets and packet['anchors'][current]['id'] not in targets:
            chosen[document['id']] = position
    if not chosen:
        return packet
    carried = {link.get('url') for anchor in packet['anchors'] for link in anchor.get('sourceLinks') or []}
    anchors = list(packet['anchors'])
    for document, position in sorted(chosen.items()):
        added = [source_link(link) for link in found['documents'][document]['links'] if link['href'] not in carried]
        if added:
            anchors[position] = {**anchors[position], 'sourceLinks': [*(anchors[position].get('sourceLinks') or []), *added]}
    return {**packet, 'anchors': anchors}


def marker_shapes(anchors, refs):
    """(geometryText, crs) of every linked map marker on the cited anchors."""
    return {(marker['geometryText'], link['linkedMap']['crs']) for ref in refs
            for link in (anchors.get(ref) or {}).get('sourceLinks') or [] if link.get('linkedMap')
            for marker in link['linkedMap']['markers']}


# Words that name a kind of place, never a place: a marker "Placa" or "Bloco" names no rock.
GENERIC_NAMES = frozenset(('placa', 'bloco', 'boulder', 'setor', 'sector', 'parede', 'wall', 'cliff', 'falesia', 'fissura',
                           'diedro', 'via', 'pedra', 'rocha', 'rock', 'praia', 'beach', 'norte', 'sul', 'este', 'oeste'))
SEGMENTS = re.compile(r'\s+[-–—|/]\s+|\s*[|/:]\s*|,\s*')
PRINTED_PAIR = re.compile(r'(-?\d{1,2}[.,]\d{3,})\s*[,;]?\s+(-?\d{1,3}[.,]\d{3,})|(-?\d{1,2}\.\d{3,}),(-?\d{1,3}\.\d{3,})')


def fold(value):
    """A name folded for comparison, as climb identity folds it (case, accents, punctuation, annotations)."""
    from .climb_inventory import _identity
    return _identity(value or '')


def names(label, name):
    """Whether a label names this place: its FULL folded name as a whole segment ("Ponta Atlântica - Placa Sul"
    names Placa Sul). Never a generic word alone, never an "Unnamed ..." placeholder."""
    wanted = fold(name)
    if len(wanted) < 3 or wanted in GENERIC_NAMES or wanted.startswith('unnamed'):
        return False
    return wanted in {fold(part) for part in SEGMENTS.split(label or '') if fold(part)}


def location_identity(climb, rocks=()):
    """What a location signal must name to be this climb's: the climb, its non-numeric printed label, or its rock."""
    return {'name': (climb or {}).get('name') or '', 'printedLabel': (climb or {}).get('printedLabel'),
            'rocks': [rock for rock in rocks if rock]}


def attributable(label, identity):
    if not identity:
        return False
    printed = identity.get('printedLabel')
    return bool(names(label, identity.get('name')) or printed and not fold(printed).isdigit() and names(label, printed)
                or any(names(label, rock) for rock in identity.get('rocks') or []))


def position_signals(evidence, identity=None):
    """Positions an evidence slice's originals give, each marked whether it is THIS climb's.

    A marker, pin, view or QR payload, by its label; a printed coordinate pair, by the line it is printed on.
    Only an attributable one can contradict this climb's location absence: a sector's view or another place's
    marker never places this climb (a climb takes its ROCK's position, never its sector's). Deterministic."""
    signals = []
    for original in evidence:
        for link in original.get('originalLinks') or []:
            if link['kind'] in POSITION_KINDS and link.get('point'):
                label = link.get('text') or ''
                signals.append({'page': original['id'], 'kind': link['kind'], 'text': label, 'attributable': attributable(label, identity)})
            elif link['kind'] == 'my_map' and link.get('map'):
                for marker in link['map']['markers']:
                    if marker['kind'] != 'parking':
                        signals.append({'page': original['id'], 'kind': 'my_map', 'text': marker['name'],
                                        'attributable': link.get('targetScope') != 'sector' and attributable(marker['name'], identity)})
        for line in (original.get('text') or '').splitlines():
            if PRINTED_PAIR.search(line):
                signals.append({'page': original['id'], 'kind': 'printed', 'text': line.strip()[:200],
                                'attributable': any(attributable(part, identity) for part in [line, *re.split(r'[.;:]', line)])})
    return signals


def refused(element, evidence, identity=None):
    """Codes for a stored verdict: an absence its own evidence contradicts for THIS climb."""
    if element not in LOCATION_ELEMENTS:
        return []
    signals = [signal for signal in position_signals(evidence, identity) if signal['attributable']]
    return ['original_location_signal:%d' % len(signals)] if signals else []


def unattributed_note(evidence, identity):
    """The words an accepted location absence adds: the positions its originals give for OTHER places."""
    others = [s for s in position_signals(evidence, identity) if not s['attributable']]
    if not others:
        return ''
    views = sorted({s['text'] or s['kind'] for s in others if s['kind'] in POSITION_KINDS})
    markers = sorted({s['text'] for s in others if s['kind'] == 'my_map'})
    printed = sorted({s['text'] for s in others if s['kind'] == 'printed'})
    parts = ([f"views ({'; '.join(views[:4])})"] if views else []) + \
            ([f"markers of other places ({'; '.join(markers[:12])}{' and more' if len(markers) > 12 else ''})"] if markers else []) + \
            ([f"printed coordinates of other places ({'; '.join(printed[:3])})"] if printed else [])
    return "\nThe source's own maps and coordinates place the sector and other places, not this climb: " + ', '.join(parts)[:900] + '.'


def location_state(db, version, climb):
    """recheck: an attributable signal holds this climb and its readings were never re-checked for it;
    parked: re-checked once and still unplaced. Woken when its rock gets a position or the map changes."""
    return 'parked' if db.execute('''SELECT 1 FROM audit WHERE resource_id=%s AND action='climb.location_signal_recheck'
        AND details->>'climbId'=%s LIMIT 1''', (str(version['id']), str(climb))).fetchone() else 'recheck'


def request_location_recheck(db, version, candidate, evidence, identity):
    """Once per climb: re-read its rock's (or its own) readings, saying which marker of the source's map names it."""
    from .climb_recovery import recheck
    from .current_publications import active_sql
    from .db import audit, stable_id
    named = [s for s in position_signals(evidence, identity) if s['attributable']]
    if not named or location_state(db, version, candidate['id']) == 'parked':
        return False
    places = [r for r in candidate['records'] if r['fields']['kind'] in ('BOULDER', 'CLIFF')] or candidate['records'][:1]
    subjects = sorted({source['subjectId'] for record in places for source in record['fields'].get('sources', [])})
    reason = ('The source links its own map, which places this climb\'s rock (or the climb) at: '
              + '; '.join(f"{s['kind']} {s['text']!r}" for s in named[:6])
              + '. Read that position from the cited original (spatial basis source_geometry from the linked map marker, or '
                'map_link), never from the marker of another place.')
    requested = 0
    for row in db.execute('''SELECT p.interpretation_id,array_agg(DISTINCT p.target) targets FROM interpretation_publications p
            JOIN facts f ON f.id=p.fact_id JOIN source_entity_bindings b ON b.entity_key=f.subject_key
            WHERE f.version_id=%s AND NOT f.superseded AND NOT f.removed AND b.source_subject_id=ANY(%s::uuid[]) AND ''' + active_sql() + '''
            GROUP BY p.interpretation_id ORDER BY p.interpretation_id LIMIT 8''', (version['id'], subjects)).fetchall():
        asked = recheck(db, row['interpretation_id'], sorted(row['targets']), reason,
                        stable_id('location-signal-recheck', str(candidate['id']), str(row['interpretation_id'])), climb_id=str(candidate['id']))
        requested += asked is not None
    audit(db, None, 'climb.location_signal_recheck', version['id'], {'climbId': str(candidate['id']), 'signals': [s['text'] for s in named[:12]],
          'requested': requested, 'policy': POLICY})
    return True


DOCUMENT_STATE_SECONDS = 60  # The longest a version row may carry its documents' states.
DOCUMENTS = '_ownLinkedDocuments'  # Where a completion's version row carries them.
UNREADABLE_ATTEMPTS = 4  # A capture that fails this often is held as unreadable on our side, whatever its code.
# The website itself says the document is no longer there: the only failure that is the source's gap, not ours.
GONE = frozenset(('website_http_404', 'website_http_410'))
MOST_NOTED = 3


def _document_state(row):
    """(state, reason) of one own linked document, split by WHO failed (review 2026-11-19):

    - read: the parent has read its current version;
    - gone: the website says it is no longer there (HTTP 404/410). That is the source's gap: an absence
      beside it is accepted and names it;
    - unreadable: WE could not read it (our adoption failed, a bot challenge, a type no reader opens, a
      capture failing again and again). That is never evidence the source lacks it: the absence is held,
      and the document is fetched again with backoff (source_attachments.refetch_unreadable);
    - unread: not read yet."""
    from .recovery import execution_wait
    if not row['child_id']:
        return ('unreadable', 'adoption_failed') if row['adoption_failed'] else ('unread', None)
    if row['complete'] and row['extended'] and row['done'] >= row['units'] and not row['refused']:
        return 'read', None
    failing = row['failing']
    if failing in GONE:
        return 'gone', failing
    if row['refused']:
        return 'unreadable', row['refused']
    if failing and not execution_wait(failing) and (failing.startswith('website_') or (row['attempts'] or 0) >= UNREADABLE_ATTEMPTS):
        return 'unreadable', failing
    return 'unread', None


DOCUMENTS_SQL = '''WITH linked AS (
        SELECT DISTINCT p.id page_id,d.id pdf_id,d.url,d.child_id FROM pdf_referrers r
        JOIN pages p ON p.version_id=r.version_id AND p.url=r.page_url JOIN discovered_pdfs d ON d.id=r.pdf_id
        WHERE r.version_id=%(version)s AND d.decision<>'ignore'),
    children AS (
        SELECT c.id child_id,c.scope,c.retired_at IS NOT NULL retired,cv.complete_at IS NOT NULL complete,cv.id::text current,
            (SELECT u.receipt->'refused'->>'code' FROM units u WHERE u.version_id=cv.id AND u.receipt ? 'refused' LIMIT 1) refused,
            (SELECT u.error_code FROM units u WHERE u.version_id=cv.id AND u.receipt IS NULL AND u.error_code IS NOT NULL
             AND u.kind=ANY(%(capture)s) ORDER BY u.attempt DESC LIMIT 1) failing,
            (SELECT max(u.attempt) FROM units u WHERE u.version_id=cv.id AND u.receipt IS NULL AND u.error_code IS NOT NULL
             AND u.kind=ANY(%(capture)s)) attempts,
            EXISTS(SELECT 1 FROM audit a WHERE a.resource_id=%(version)s AND a.action='interpretation.attachment_extended'
                   AND a.details->>'attachmentVersion'=cv.id::text) extended
        FROM sources c LEFT JOIN versions cv ON cv.source_id=c.id AND cv.current
        WHERE c.id IN (SELECT child_id FROM linked)),
    read AS (
        SELECT split_part(source_key,':',2) current,count(*) units,count(*) FILTER(WHERE state IN ('complete','excluded')) done
        FROM interpretation_units WHERE version_id=%(version)s AND source_key LIKE %(prefix)s GROUP BY 1)
    SELECT l.page_id,l.url,l.child_id,c.current current_version,c.scope,coalesce(c.retired,false) retired,coalesce(c.complete,false) complete,
        c.refused,c.failing,c.attempts,coalesce(c.extended,false) extended,coalesce(r.units,0) units,coalesce(r.done,0) done,
        CASE WHEN l.child_id IS NULL THEN (SELECT a.details->>'error' FROM audit a WHERE a.resource_id=l.pdf_id
            AND a.action='source.attachment_failed' ORDER BY a.created_at DESC LIMIT 1) END adoption_failed
    FROM linked l LEFT JOIN children c ON c.child_id=l.child_id LEFT JOIN read r ON r.current=c.current
    ORDER BY l.page_id,l.url'''


def linked_documents(db, version):
    """page id -> the source's own documents that page links, each {'url', 'state', 'reason'?}.

    A document of the source itself (an attachment, source_attachments) is 'read' once the parent has
    read its current version, even one with nothing in it to read. It is 'unreadable' when it can
    never be read as it is: a refused or failed adoption or download (a type no reader opens), a dead
    or refused link, a bot challenge, or a capture failing again and again; the reason says which.
    Otherwise it is 'unread'. Third-party documents, and documents ingested as sources of their own,
    are not this source's to read and never appear. Read once per completion: the photo/line guard
    asks per climb, element and slice, and every slice of one completion holds the same version row
    (at most a minute, should a row be kept)."""
    from . import source_attachments as attachments
    key = str(version['id'])
    now = time.monotonic()
    held = version.get(DOCUMENTS) if isinstance(version, dict) else None
    if held and held[0] > now:
        return held[1]
    source = db.execute('SELECT s.url FROM versions v JOIN sources s ON s.id=v.source_id WHERE v.id=%s', (key,)).fetchone()
    found = {}
    if source and source['url']:
        known = attachments.accounts(db, key, source['url'])
        seen = set()
        for row in db.execute(DOCUMENTS_SQL, {'version': key, 'prefix': attachments.UNIT_PREFIX + '%', 'capture': list(attachments.CAPTURE_KINDS)}).fetchall():
            if row['retired'] or (row['child_id'] and row['scope'] != attachments.SCOPE):
                continue
            if not attachments.own(row['url'], source['url'], known):
                continue
            # One file served at two addresses (the site's and its upload host's) is one document.
            document = (str(row['page_id']), str(row['child_id'] or row['url']))
            if document in seen:
                continue
            seen.add(document)
            state, reason = _document_state(row)
            found.setdefault(str(row['page_id']), []).append({'url': row['url'], 'state': state,
                **({'reason': reason} if reason else {}), **({'version': row['current_version']} if state == 'read' else {})})
    if any(d['state'] == 'read' for documents in found.values() for d in documents):
        loose = loose_lines(db, key)
        for documents in found.values():
            for document in documents:
                if document['state'] == 'read' and loose.get(str(document.get('version'))):
                    document['loose'] = loose[str(document['version'])]
    if isinstance(version, dict):
        version[DOCUMENTS] = (now + DOCUMENT_STATE_SECONDS, found)
    return found


SHOWN_PICTURES = 8  # A question shows a linked document's pictures whole up to this many (cost, ingestion speed).
ACCOUNTED_KINDS = ('route_line', 'rock_photo', 'topo_reference')


def attachment_pages(db, version, page_ids):
    """The pictures of the source's own READ documents these pages link, once each, in link order; or none
    when together they exceed SHOWN_PICTURES (never a partial set: see absence_blockers)."""
    documents = linked_documents(db, version)
    versions = []
    for page in page_ids:
        for document in documents.get(str(page), []):
            if document['state'] == 'read' and document.get('version') and document['version'] not in versions:
                versions.append(document['version'])
    if not versions:
        return []
    pictures = db.execute('''SELECT id,number,sha256,image_blob,text,title,url FROM pages
        WHERE version_id=ANY(%s::uuid[]) AND image_blob IS NOT NULL
        ORDER BY array_position(%s::uuid[],version_id),number,id LIMIT %s''',
        (versions, versions, SHOWN_PICTURES + 1)).fetchall()
    return pictures if len(pictures) <= SHOWN_PICTURES else []


LOOSE_SQL = '''SELECT split_part(i.source_key,':',2) attachment,f.feature_key,f.label,f.kind,i.id unit,i.revision_id::text revision,i.state
    FROM interpretation_units i JOIN topo_features f ON f.interpretation_id=i.id AND f.revision_id=i.revision_id
    WHERE i.version_id=%(version)s AND i.source_key LIKE %(prefix)s AND NOT f.superseded AND f.kind=ANY(%(kinds)s)
    AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements_text(coalesce(f.relationships->'subjectKeys','[]'::jsonb)) k(key)
        JOIN source_entity_bindings b ON b.entity_key=k.key)
    ORDER BY 1,f.feature_key LIMIT 2001'''


def loose_lines(db, parent_version_id):
    """attachment version -> the lines, photos or topo references the parent's reading of it found but did not
    tie to any identified place or climb, each {feature, label, kind, unit, revision, state}."""
    from .source_attachments import UNIT_PREFIX
    found = {}
    for row in db.execute(LOOSE_SQL, {'version': str(parent_version_id), 'prefix': UNIT_PREFIX + '%',
                                      'kinds': list(ACCOUNTED_KINDS)}).fetchall():
        found.setdefault(row['attachment'], []).append({k: (str(row[k]) if k == 'unit' else row[k])
                                                        for k in ('feature_key', 'label', 'kind', 'unit', 'revision', 'state')})
    return found


def plain(text):
    """Comparable words: case, accents and spacing never decide a match."""
    import unicodedata
    text = unicodedata.normalize('NFKD', text or '')
    return ' '.join(''.join(c for c in text if not unicodedata.combining(c)).casefold().split())


def could_be(label, identity):
    """Whether a topo feature's printed label could be this climb's: its printed number, or its name."""
    mark = plain(label)
    if not mark or not identity:
        return False
    printed = plain(identity.get('printedLabel') or '')
    name = plain(identity.get('name') or '')
    return bool(printed and mark == printed or len(name) >= 4 and (name in mark or len(mark) >= 4 and mark in name))


def matched_loose(db, version, evidence, identity):
    """The loose features on the slice's read own documents that could be this climb's line."""
    return [feature for document in slice_documents(db, version, evidence, 'read')
            for feature in document.get('loose', []) if could_be(feature['label'], identity)]


def _asked(db, version, feature, action):
    """The latest re-check of this feature's attachment unit that covered it (one per unit and revision)."""
    row = db.execute('''SELECT details FROM audit WHERE resource_id=%s AND action=%s AND details->>'unit'=%s
        AND details->'features' ? %s ORDER BY id DESC LIMIT 1''',
        (str(version['id']), action, str(feature['unit']), feature['feature_key'])).fetchone()
    return row['details'] if row else None


def _reviewed(feature, asked):
    """Whether the re-check asked has been answered: a newer complete revision, or none could be asked."""
    return not asked.get('requested') or feature['state'] == 'complete' and feature['revision'] != asked.get('revision')


def loose_state(db, version, feature, climb=None):
    """request: its page was never re-checked for untied lines; pending: a re-check has not been reviewed yet;
    escalate: re-checked and still untied, and a stronger (escalation) route is configured;
    parked: re-checked (and escalated, when a route existed) and still untied.

    A line labelled for a climb on the source's own topo is strong evidence the line EXISTS, so that climb's
    absence is never accepted (contract decision 2026-11-19). Parked stays visible and is judged again when
    the line's binding changes, the attachment changes, or an escalation route is configured. Re-checks are
    per attachment unit and revision, covering all its untied lines at once (ingestion speed, cost)."""
    from .topo_cleanup_recovery import escalation_route
    first = _asked(db, version, feature, 'climb.loose_line_recheck')
    if not first:
        return 'request'
    if not _reviewed(feature, first):
        return 'pending'
    escalated = _asked(db, version, feature, 'climb.loose_line_escalated')
    if not escalated:
        return 'escalate' if escalation_route(db) else 'parked'
    return 'parked' if _reviewed(feature, escalated) else 'pending'


def request_loose_recheck(db, version, feature, climb, identity, *, escalation=False):
    """One native re-check of an attachment page for ALL its untied lines (then, at most once, on the
    escalation route): tie each to the climb the source shows, or say none. Once per unit, revision and step."""
    from .climb_recovery import recheck
    from .db import audit, stable_id
    action = 'climb.loose_line_escalated' if escalation else 'climb.loose_line_recheck'
    if db.execute('''SELECT 1 FROM audit WHERE resource_id=%s AND action=%s AND details->>'unit'=%s
            AND details->>'revision'=%s LIMIT 1''', (str(version['id']), action, str(feature['unit']), feature['revision'])).fetchone():
        return False
    lines = sorted({(f['feature_key'], f['kind'], f['label']) for d in linked_documents(db, version).values() for doc in d
                    for f in doc.get('loose', []) if str(f['unit']) == str(feature['unit']) and f['revision'] == feature['revision']}
                   | {(feature['feature_key'], feature['kind'], feature['label'])})
    listed = '; '.join(f'{kind} labelled {label!r}' for _key, kind, label in lines[:40])
    reason = (f"The source's own linked document has untied features on this page: {listed}. Tie each to the place or "
              f"climb the source shows it belongs to (one is likely {identity.get('name') or identity.get('printedLabel')!r}), "
              'or say it belongs to none; never tie one on its label alone.')
    keys = [key for key, _kind, _label in lines]
    request = stable_id('loose-line-recheck', str(feature['unit']), feature['revision'], 'escalated' if escalation else 'native')
    asked = recheck(db, feature['unit'], ['feature:' + key for key in keys], reason, request, climb_id=str(climb),
                    escalation=escalation)
    audit(db, None, action, version['id'], {'unit': str(feature['unit']), 'revision': feature['revision'], 'features': keys,
          'climbId': str(climb), 'requested': asked is not None, 'policy': POLICY})
    return True


def slice_documents(db, version, evidence, state):
    """The own linked documents of a slice's pages in one state, once each, in address order."""
    documents = linked_documents(db, version)
    chosen = {}
    for original in evidence:
        for document in documents.get(str(original['id']), []):
            if document['state'] == state:
                chosen.setdefault(document['url'], document)
    return [chosen[url] for url in sorted(chosen)]


def unread_documents(db, version, evidence):
    """Documents of the source itself that the slice's pages link and the parent has not yet read."""
    return [document['url'] for document in slice_documents(db, version, evidence, 'unread')]


def unreadable_documents(db, version, element, evidence):
    """The slice's own linked documents the website says are gone (HTTP 404/410): the only kind an
    absence may be accepted beside, and it says so, with which document and why. A document WE could
    not read holds the absence instead (absence_blockers)."""
    if element not in PICTURE_ELEMENTS:
        return []
    noted = [{'url': d['url'], 'reason': 'no longer available from the source: ' + (d.get('reason') or 'gone')}
             for d in slice_documents(db, version, evidence, 'gone')]
    for document in slice_documents(db, version, evidence, 'read'):
        if document.get('loose'):
            labels = ', '.join(sorted({f['label'] for f in document['loose']})[:12])
            noted.append({'url': document['url'], 'reason': f'read; untied lines labelled {labels}'[:200]})
    return noted


def unreadable_note(unreadable):
    """The words an accepted absence adds about the source's own documents it could not read (at most 700)."""
    documents = list({d['url']: d for d in unreadable}.values())
    if not documents:
        return ''
    listed = '; '.join(f"{d['url'][:200]} ({d['reason'][:80]})" for d in documents[:MOST_NOTED])
    more = f' and {len(documents) - MOST_NOTED} more' if len(documents) > MOST_NOTED else ''
    return f"\nThe source's own linked documents beside this absence: {listed}{more}."


def remember_unreadable(db, version, climb, element, unreadable):
    """An absence accepted beside an unreadable own document: asked again once that document is read."""
    from .db import audit
    documents = sorted(d['url'] for d in unreadable)
    if not documents or db.execute('''SELECT 1 FROM audit WHERE resource_id=%s AND action='climb.absence_beside_unreadable_document'
            AND details->>'climbId'=%s AND details->>'element'=%s AND details->'documents'=%s::jsonb LIMIT 1''',
            (str(version['id']), str(climb), element, json.dumps(documents))).fetchone():
        return False
    audit(db, None, 'climb.absence_beside_unreadable_document', version['id'],
          {'climbId': str(climb), 'element': element, 'documents': documents,
           'reasons': {d['url']: d['reason'] for d in unreadable}, 'policy': POLICY})
    return True


def absence_blockers(db, version, element, evidence, identity=None, climb=None):
    """Why an absence of ``element`` cannot be accepted from this slice now; empty when nothing stands against it.

    - ``original_links_pending``: the original's links, or the maps they lead to, are not read yet.
      Their units wake the climb (``links_read``); a slice with links then changes, and is asked again.
    - ``original_links_unread``: the links read ended without a complete result.
    - ``original_location_signal:N``: the slice's originals hold N position signals; the
      position must be recovered, never declared missing.
    - ``original_linked_document:N`` (photograph, line): the slice's pages link N documents of the
      source itself (its topos) that the parent has not read yet.
    - ``original_linked_document_unreadable:<code>``: one we could not read (our side). Held and fetched
      again with backoff; never an absence.
    - ``original_linked_document_unbound:N``: read, but its verified reading left N untied lines labelled for
      this climb; one native re-check is owed or under review.
    - ``original_linked_document_unbound_parked:N``: re-checked and still untied. Never accepted as absent;
      woken when the line's binding, the attachment or the routing changes. Only a document the website says is gone does not wait:
      the accepted absence names it (unreadable_documents).
    """
    if element in PICTURE_ELEMENTS:
        unread = unread_documents(db, version, evidence)
        # Our failure to read the source's own topo is never its absence: held, and fetched again.
        ours = sorted({d.get('reason') or 'unreadable' for d in slice_documents(db, version, evidence, 'unreadable')})
        # Read, but its reading left a line it did not tie, labelled like THIS climb: never an absence. One
        # native re-check first (request_loose_recheck); still untied, it stays held, parked and visible.
        # Untied lines labelled for no climb hold no one; an accepted absence lists them.
        states = [loose_state(db, version, f, climb) for f in matched_loose(db, version, evidence, identity)] if climb is not None else []
        owed, parked = sum(state != 'parked' for state in states), sum(state == 'parked' for state in states)
        return ((['original_linked_document:%d' % len(unread)] if unread else []) +
                ['original_linked_document_unreadable:' + code for code in ours] +
                (['original_linked_document_unbound:%d' % owed] if owed else []) +
                (['original_linked_document_unbound_parked:%d' % parked] if parked else []))
    if element not in LOCATION_ELEMENTS | ACCESS_ELEMENTS or not needs_links(db, version):
        return []
    found = index(db, version)
    if found is None or any(link['kind'] == 'my_map' and 'mapRead' in link and link['mapRead'] is None
                            for original in evidence for link in original.get('originalLinks') or []):
        return ['original_links_pending']
    if not found['complete']:
        return ['original_links_unread']
    held = refused(element, evidence, identity)
    if held and climb is not None and location_state(db, version, climb) == 'parked':
        return [code.replace('original_location_signal:', 'original_location_signal_parked:') for code in held]
    return held


def links_read(db, version_id):
    """Called when a links or linked-map receipt is committed: wake every climb its absence waited on."""
    db.execute("""UPDATE climb_work SET generation=generation+1,updated_at=now() WHERE version_id=%s
        AND EXISTS(SELECT 1 FROM jsonb_array_elements_text(blocker) code WHERE code LIKE 'original\\_%%')""",
        (version_id,))


def waiting_work(db, version):
    """The units whose result can change an absence verdict: the links read and the maps they lead to."""
    links = next((unit for unit in (_pending_unit(db, version['id'], key) for key in LINKS_VERSIONS) if unit), None)
    return [u for u in (links, _pending_unit(db, version['id'], MAPS_VERSION)) if u]


def report(db, version_id):
    """Read-only: how much of the original's location evidence the page text carries (capture loss)."""
    version = db.execute('SELECT * FROM versions WHERE id=%s', (version_id,)).fetchone()
    found = index(db, version)
    if found is None:
        return {'version': str(version_id), 'linksRead': False}
    text = {}
    for row in db.execute('SELECT id,url,text FROM pages WHERE version_id=%s', (version_id,)).fetchall():
        if row['url']:
            text[url_key(row['url'])] = text.get(url_key(row['url']), '') + ' ' + (row['text'] or '')
    urls = {document['id']: key for key, document in found['byUrl'].items()}
    kinds, in_text = {}, 0
    for document in found['documents']:
        for link in document['links']:
            kinds[link['kind']] = kinds.get(link['kind'], 0) + 1
            in_text += bool(link['href'] and link['href'] in text.get(urls.get(document['id']), ''))
    return {'version': str(version_id), 'linksRead': True, 'complete': found['complete'],
            'documentsWithLinks': len(found['documents']), 'links': kinds, 'linksInPageText': in_text,
            'unreadMaps': sum(1 for d in found['documents'] for l in d['links'] if l.get('mapRead') is False)}

if __name__ == '__main__':
    import sys
    from .db import connect
    with connect() as db:
        print(json.dumps(report(db, sys.argv[1]), indent=1))
