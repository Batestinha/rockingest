"""Maps a guide points to: its own positions for its sectors, boulders and climbs.

Guides often link a web map, by a clickable link or a printed address that leads to one, or link
each climb to a spot. A sketch with no scale can only be guessed at; these are where the guide
itself says things are. A map only counts once enough of its names match what the source states.
"""
from psycopg.types.json import Jsonb
import ctypes
import hashlib
import html
from html.parser import HTMLParser
import json
import os
import re
import unicodedata
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ElementTree

STAGE = 'linked_map'
UNIT_VERSION = 'linked-map-v4'  # Captured web hyperlinks and cliff identities.
AGENT = 'Rockingest/1 (reads maps its guides link to)'
MAP_ID = re.compile(r'[?&]mid=([\w-]{20,})')
SPOT = re.compile(r'google\.[a-z.]+/maps/@(-?\d+\.\d+),(-?\d+\.\d+)')
PRINTED_ADDRESS = re.compile(r'https?://[^\s<>)\]"\']+')
# A guide prints an address without its scheme ("climbyard.eu/croquis"); an e-mail address is not one.
BARE_ADDRESS = re.compile(r'(?<![\w@/.])((?:[a-z0-9-]+\.)+(?:eu|com|pt|org|net|es|fr|de|io|info|site|app|me)(?:/[^\s<>)\]"\']*)?)(?![\w@])', re.I)
# A map tags its markers with the sector they belong to: "Setor Barco [S1]", "[S1] Bloco 3".
TAG = re.compile(r'\[\s*([A-Za-z]{1,3}\d{1,3})\s*\]')
MOST_BYTES, MOST_SCRIPTS = 3_000_000, 24
MOST_CAPTURED_MAP_LINKS = 4096
MOST_CAPTURED_PAGES = 1024
MOST_CAPTURED_PAGE_BYTES = 32 * 1024 * 1024
MOST_CAPTURED_BYTES = 256 * 1024 * 1024
ROCK_KINDS = ('boulder', 'cliff')
PLACE_KINDS = ('sector', 'area', 'place', 'region')
KML = '{http://www.opengis.net/kml/2.2}'
MINIMUM_MATCHES, MINIMUM_SHARE = 3, 0.3
MAP_METRES, SPOT_METRES = 15.0, 60.0  # A marker someone placed, and the middle of a view they linked to.
SAME_ROCK_METRES = 60.0  # Marks for climbs on one rock should agree this closely.
NOTE = 'Where the map the guide links to puts it.'
# A linked map's parking pin says where it is by this phrase, ours, not the guide's. It stays in the parking claim, where it
# is part of a subject-less parking's identity, and the assembler never shows it as the parking's description
# (packages/climb-assembly LINKED_MAP_WHERE, pinned to this value by test; sidecar-e7, 2026-11-22: Parking Pirolita).
WHERE = 'on the map the guide links to'
BESIDE = 'the map the guide links to, which places others in this sector'


def spelled(name):
    plain = unicodedata.normalize('NFD', name or '')
    return ''.join(char for char in plain if char.isalnum()).lower()


def climb_name(name):
    """A marker's name without the grade and start type a map adds to it."""
    text = re.split(r'\bAKA\b', name or '', flags=re.I)[0]
    text = re.sub(r'\([^)]*\)|\[[^\]]*\]', ' ', text)
    text = re.sub(r'^\s*(setor|sector)\s+', ' ', text, flags=re.I)
    text = re.sub(r'^\s*\d+\s*[-–.]\s*', ' ', text)
    text = re.sub(r'\b(CS|SS|SD)\b|\bV(\d+\+?|B|\?)(?=\W|$)|\b\d[abc]\+?(?=\W|$)', ' ', text)
    return spelled(text)


# A grade or start type in a marker's own name: the map marks a climb there ("Anti social 6b+ CS").
CLIMB_MARK = re.compile(r'\b(CS|SS|SD)\b|\bV(\d+\+?|B|\?)(?=\W|$)|\b\d[abc]\+?(?=\W|$)', re.I)


def names_a_climb(name):
    """Whether a marker's name carries a climb's grade or start type: it then marks that climb, never a sector of its name."""
    return bool(CLIMB_MARK.search(re.sub(r'\([^)]*\)|\[[^\]]*\]', ' ', re.split(r'\bAKA\b', name or '', flags=re.I)[0])))


def marker_kind(name):
    if re.search(r'\((setor|sector)\)|^\s*(?:\[[^\]]*\]\s*)?(setor|sector)\b', name or '', re.I):
        return 'sector'
    if re.search(r'\((parking|estacionamento|parque)\)|^\s*(parking|estacionamento|parque de estacionamento)\b', name or '', re.I):
        return 'parking'
    return 'place'


def parse_map(text):
    """A map's name, its point markers and the lines drawn on it."""
    root = ElementTree.fromstring(text)
    title = root.find(f'.//{KML}Document/{KML}name')
    markers, lines = [], []
    for mark in root.iter(KML + 'Placemark'):
        name, point = mark.find(KML + 'name'), mark.find(f'{KML}Point/{KML}coordinates')
        drawn = mark.find(f'{KML}LineString/{KML}coordinates')
        if name is not None and name.text and drawn is not None and drawn.text:
            lines.append({'name': name.text.strip(), 'points': [[float(n) for n in pair.split(',')[:2]] for pair in drawn.text.split()]})
        if name is None or not name.text or point is None or not point.text:
            continue
        values = point.text.strip().split(',')
        markers.append({'name': name.text.strip(), 'kind': marker_kind(name.text), 'point': [float(values[0]), float(values[1])]})
    return {'name': title.text if title is not None else '', 'markers': markers, 'lines': lines}


def _get(url):
    request = urllib.request.Request(url, headers={'User-Agent': AGENT})
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read(MOST_BYTES).decode('utf-8', 'replace')


def map_ids_behind(url, get=_get):
    """Map ids in a link itself, or on the page it leads to and that page's own scripts."""
    found = set(MAP_ID.findall(url))
    if found or SPOT.search(url):
        return found
    try:
        page = get(url)
    except (OSError, ValueError):
        return found
    found |= set(MAP_ID.findall(html.unescape(page)))
    origin = urllib.parse.urlsplit(url)
    scripts = re.findall(r'<script[^>]+src="([^"]+)"', page)[:MOST_SCRIPTS]
    for script in scripts:
        address = urllib.parse.urljoin(url, html.unescape(script))
        if urllib.parse.urlsplit(address).netloc != origin.netloc:
            continue
        try:
            found |= set(MAP_ID.findall(get(address)))
        except (OSError, ValueError):
            continue
    return found


REOPEN_PAGES = 25


def document_links(path):
    """Each clickable link in a PDF: its page, address and the line of text beside it.

    pdfium's document caches (fonts, images) grow for as long as one document stays open: read across every page of the
    867 MiB Porto guide they passed the capture job's 768 MiB memory limit within seconds, on every recovery, and held
    every capture behind it (2026-11-21). The document is reopened every REOPEN_PAGES pages, and a page's text is read
    only when the page has a link."""
    import pypdfium2
    import pypdfium2.raw as raw
    links = []
    document = pypdfium2.PdfDocument(path)
    try:
        for index in range(len(document)):
            if index and index % REOPEN_PAGES == 0:
                document.close()
                document = pypdfium2.PdfDocument(path)
            page = document[index]
            text = None
            try:
                position, link = ctypes.c_int(0), raw.FPDF_LINK()
                while raw.FPDFLink_Enumerate(page.raw, ctypes.byref(position), ctypes.byref(link)):
                    action = raw.FPDFLink_GetAction(link)
                    size = raw.FPDFAction_GetURIPath(document.raw, action, None, 0) if action else 0
                    if not size:
                        continue
                    buffer = ctypes.create_string_buffer(size)
                    raw.FPDFAction_GetURIPath(document.raw, action, buffer, size)
                    box = raw.FS_RECTF()
                    raw.FPDFLink_GetAnnotRect(link, ctypes.byref(box))
                    if text is None:
                        text, width = page.get_textpage(), page.get_size()[0]
                    links.append({'page': index + 1, 'url': buffer.value.decode('latin1'),
                                  'line': ' '.join(text.get_text_bounded(0, box.bottom - 4, width, box.top + 4).split())[:200]})
            finally:
                if text is not None:
                    text.close()
                page.close()
    finally:
        document.close()
    return links


def printed_addresses(text):
    """Web addresses a page prints, with or without their scheme."""
    found = set(PRINTED_ADDRESS.findall(text or ''))
    plain = PRINTED_ADDRESS.sub(' ', text or '')
    found |= {'https://' + address for address in BARE_ADDRESS.findall(plain)}
    return found


class CapturedMapLinks(HTMLParser):
    """Read direct map hrefs, never scripts, interpreted facts or a fresh page."""
    def __init__(self, base_url):
        super().__init__(convert_charrefs=True)
        self.base_url, self.identifiers = base_url, set()

    def handle_starttag(self, tag, attrs):
        if tag not in ('a', 'base'):
            return
        href = dict(attrs).get('href')
        if not href:
            return
        try:
            url = urllib.parse.urljoin(self.base_url, href)
            parsed = urllib.parse.urlsplit(url)
        except ValueError:
            return  # A malformed source attribute supplies no usable map ID.
        if tag == 'base':
            if len(url) > 4096:
                raise ValueError('captured_map_link_invalid')
            self.base_url = url
        elif (parsed.scheme in ('http', 'https') and parsed.hostname in
                ('google.com', 'www.google.com', 'maps.google.com') and
                parsed.path.startswith('/maps/d/') and not parsed.username and not parsed.password):
            if len(url) > 4096:
                raise ValueError('captured_map_link_invalid')
            self.identifiers.update(MAP_ID.findall(url))
            if len(self.identifiers) > MOST_CAPTURED_MAP_LINKS:
                raise ValueError('captured_map_link_limit')


def captured_map_ids(db, version_id):
    """Recover hrefs from exact captured HTML, including old flattened inventories.

    The retained assembled HTML is the same authority used by source_links.
    Bound each read and the total; parse one document at a time without a DOM.
    Only direct My Maps links add requests, not another arbitrary website crawl.
    """
    from . import blobs
    rows = db.execute('''SELECT DISTINCT c.inventory_blob,p.blob FROM captured_documents c
        JOIN pages p ON p.id=c.id WHERE c.version_id=%s
        ORDER BY c.inventory_blob,p.blob LIMIT %s''',
        (version_id, MOST_CAPTURED_PAGES + 1)).fetchall()
    if len(rows) > MOST_CAPTURED_PAGES:
        raise ValueError('captured_map_page_limit')
    remaining = MOST_CAPTURED_BYTES

    def read(sha):
        nonlocal remaining
        size = blobs.path(sha).stat().st_size
        if size > MOST_CAPTURED_PAGE_BYTES or size > remaining:
            raise ValueError('captured_map_byte_limit')
        remaining -= size
        return blobs.read(sha)

    identifiers, seen = set(), set()
    for row in rows:
        inventory = json.loads(read(row['inventory_blob']))
        sha = inventory.get('assembledHtmlSha256') or row['blob']
        key = (sha, inventory['url'])
        if key in seen:
            continue
        seen.add(key)
        reader = CapturedMapLinks(inventory['url'])
        reader.feed(read(sha).decode('utf-8', 'replace')); reader.close()
        identifiers.update(reader.identifiers)
        if len(identifiers) > MOST_CAPTURED_MAP_LINKS:
            raise ValueError('captured_map_link_limit')
    return identifiers


def perform(unit, settings):
    from . import blobs
    from .db import connect
    from .sketch_inference import LookupUnavailable
    with connect() as db:
        version = db.execute('SELECT original_blob FROM versions WHERE id=%s', (unit['version_id'],)).fetchone()
        pages = db.execute('SELECT number,text FROM pages WHERE version_id=%s', (unit['version_id'],)).fetchall()
        ids = captured_map_ids(db, unit['version_id'])
    # Only a PDF original carries document links. A web source's original is its captured archive: opening it
    # as a PDF failed every attempt (Cabo da Roca: 584 attempts by 2026-11-12); its pages' printed addresses remain.
    path = blobs.path(version['original_blob']) if version and version['original_blob'] else None
    with open(path, 'rb') if path else open(os.devnull, 'rb') as handle:
        is_pdf = bool(path) and handle.read(5) == b'%PDF-'
    links = document_links(path) if is_pdf else []
    addresses = {link['url'] for link in links if link['url'].startswith('http')}
    for page in pages:
        addresses |= printed_addresses(page['text'])
    for address in sorted(addresses):
        ids |= map_ids_behind(address.rstrip('.,;'))
    maps = []
    try:
        for identifier in sorted(ids):
            found = parse_map(_get(f'https://www.google.com/maps/d/kml?mid={urllib.parse.quote(identifier)}&forcekml=1'))
            maps.append({'id': identifier, **found})
    except OSError as error:
        raise LookupUnavailable(str(error)) from error
    except ElementTree.ParseError:
        pass
    spots = []
    for link in links:
        match = SPOT.search(link['url'])
        if match:
            spots.append({'page': link['page'], 'line': link['line'], 'point': [float(match[2]), float(match[1])]})
    return {'maps': maps, 'spots': spots}


def commit(db, unit, result):
    from psycopg.types.json import Jsonb
    receipt = {'maps': result['maps'], 'spots': result['spots']}
    db.execute('UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL WHERE id=%s', (Jsonb(receipt), unit['id']))
    # Absences that waited for the maps the original links to can now be judged (original_signals).
    from .original_signals import links_read
    links_read(db, unit['version_id'])
    return {'maps': len(result['maps']), 'spots': len(result['spots'])}


def due(db, version_id):
    # A reading of an earlier version is replaced by this one: it settles instead of retrying forever.
    db.execute("""UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL,retry_at=NULL
        WHERE version_id=%s AND kind='map_calibration' AND input->>'stage'=%s AND input_key<>%s AND receipt IS NULL""",
               (Jsonb({'replacedBy': UNIT_VERSION}), version_id, STAGE, UNIT_VERSION))
    if db.execute("SELECT 1 FROM units WHERE version_id=%s AND input_key=%s", (version_id, UNIT_VERSION)).fetchone():
        return None
    return {'key': UNIT_VERSION, 'input': {'stage': STAGE}}


def subject_spellings(row):
    """Literal names, optionally qualified by their recorded parent's name.

    Maps write "Ultramar - Parede do Arpão" where the source names the cliff
    "Parede do Arpão" under Ultramar. The parent is evidence, not a guessed
    prefix. A Portuguese bloco and an English boulder are the same rock type.
    Every spelling still shares the normal ambiguity check across subjects.
    """
    originals = {row['name']}
    if row['kind'] == 'boulder':
        found = re.match(r'^(bloco|boulder)\b[\s:-]*(.+)$', row['name'], re.I)
        if found:
            other = 'Boulder' if found[1].lower() == 'bloco' else 'Bloco'
            originals.add(other + ' ' + found[2])
        else:
            # A map names a boulder with its type: Cabo's Espinhaço map says "Boulder Moedinhas" for the guide's boulder
            # "Moedinhas" (2026-11-22). Only for boulders; a shared spelling stays ambiguous as any other.
            originals.update({'Boulder ' + row['name'], 'Bloco ' + row['name']})
    spellings = {climb_name(name) for name in originals}
    for parent in row.get('parent_names') or []:
        for name in originals:
            for separator in (' ', ' sector ', ' setor '):
                spellings.add(climb_name(parent + separator + name))
    return spellings


def subjects_by_name(db, version_id):
    rows = db.execute("""SELECT DISTINCT e.key,e.kind,e.parent_key,n.value#>>'{}' AS name,p.kind AS parent_kind,
        EXISTS(SELECT 1 FROM guide_outline_nodes g WHERE g.entity_key=e.key) AS outline_node,
        ARRAY(SELECT DISTINCT pn.value#>>'{}' FROM facts pn WHERE pn.version_id=e.version_id
            AND pn.subject_key=e.parent_key AND pn.field='name' AND jsonb_typeof(pn.value)='string'
            AND NOT pn.superseded AND NOT pn.removed) AS parent_names
        FROM entities e LEFT JOIN entities p ON p.key=e.parent_key
        JOIN facts n ON n.subject_key=e.key AND n.field='name' AND jsonb_typeof(n.value)='string' AND NOT n.superseded AND NOT n.removed
        WHERE e.version_id=%s AND e.kind IN ('sector','area','place','region','boulder','cliff','problem','route')""", (version_id,)).fetchall()
    names = {}
    for row in rows:
        for spelling in subject_spellings(row):
            names.setdefault(spelling, {}).setdefault(row['kind'], {})[row['key']] = row
    return names


def _one(found):
    return next(iter(found.values())) if found and len(found) == 1 else None


def _sector(found):
    """The one sector a name means. Penoita (2026-11-20): every sector exists twice, as the reading that named it and as
    the adopted outline's place for it, so its map's "Anti social" meant two sectors and positioned none. One outline
    place among them is that sector; two outline places sharing the name still say nothing."""
    one = _one(found)
    if one or not found:
        return one
    outline = [row for row in found.values() if row.get('outline_node')]
    return outline[0] if len(outline) == 1 else None


def sector_scopes(markers, names):
    """What each tag on the map stands for: the sector its own marker resolves to."""
    scopes = {}
    for marker in markers:
        tag = TAG.search(marker['name'] or '')
        if tag and marker['kind'] == 'sector':
            sector = _one(names.get(climb_name(marker['name']), {}).get('sector'))
            if sector:
                scopes[tag[1].upper()] = sector['key']
    return scopes


def resolve(marker, names, scopes=None, eligible_subjects=None):
    """The sector or rock a marker gives a position for. A name two things share says nothing,
    unless the map tags the marker with a sector and only one of them is in that sector."""
    found = names.get(climb_name(marker['name']), {})
    if marker['kind'] == 'sector':
        sector = _sector(found.get('sector'))
        return sector['key'] if sector else None
    tag = TAG.search(marker['name'] or '')
    scope = scopes.get(tag[1].upper()) if tag and scopes else None
    def within(kind):
        candidates = found.get(kind) or {}
        if scope and len(candidates) > 1:
            candidates = {key: row for key, row in candidates.items() if row['parent_key'] == scope}
        return _one(candidates)
    rock_candidates = {key: row for kind in ROCK_KINDS for key, row in (found.get(kind) or {}).items()}
    kinds = {key: kind for kind in ROCK_KINDS for key in (found.get(kind) or {})}
    rocks = rock_candidates
    if scope:
        rocks = {key: row for key, row in rocks.items() if row['parent_key'] == scope}
    # As for sectors (_sector): a rock that is both a reading's and the adopted outline's place is that one place
    # (Cabo da Roca, 2026-11-22: "Boulder Moedinhas" on the Espinhaço map met the reading's rock 42e4e8d3 and the outline's
    # 2c207882, positioned neither, and the climb on it waited on pending_work:location after its recovery ran). The kind
    # is where the name was found: callers' rows need not carry it.
    rock = _sector(rocks) if rocks and len({kinds[key] for key in rocks}) == 1 else _one(rocks)
    if rock:
        return rock['key']
    if rock_candidates:
        return None  # Different rock kinds do not make a shared name unambiguous.
    climb = within('problem') or within('route')
    if climb and eligible_subjects is not None and climb['key'] not in eligible_subjects:
        return None
    # A route can share the area's name. Its general map marker does not then
    # identify the particular rock that happens to contain that route.
    if climb and climb['parent_kind'] in ROCK_KINDS and not any(found.get(kind) for kind in PLACE_KINDS):
        return climb['parent_key']
    if names_a_climb(marker['name']):
        # A graded marker marks a climb (Penoita, 2026-11-22: "Anti social 6b+ CS" beside the sector's own "Anti social"
        # resolved to the sector too, the two points disagreed, and the sector stayed unplaced; so did four others). It
        # gives its rock's position when the climb is known, and nothing else: never a sector that shares the name.
        return climb['parent_key'] if climb and climb['parent_kind'] in ROCK_KINDS else None
    sector = _sector(found.get('sector'))
    return sector['key'] if sector else None


def believable(markers, names):
    """Whether this map is about this source: a list of maps can include others from the same author."""
    places = [marker for marker in markers if marker['kind'] != 'parking']
    scopes = sector_scopes(markers, names)
    matched = sum(1 for marker in places if resolve(marker, names, scopes))
    return matched >= MINIMUM_MATCHES and matched / max(1, len(places)) >= MINIMUM_SHARE


def spot_targets(spots, names, eligible_subjects=None):
    """A spot linked beside a climb's line in the text is where that climb's rock is."""
    targets = {}
    for spot in spots:
        words = re.sub(r'^\s*\d+\s*[-–]\s*', '', spot.get('line') or '')
        key = resolve({'name': words, 'kind': 'place'}, names, eligible_subjects=eligible_subjects)
        if key:
            targets.setdefault(key, []).append(spot['point'])
    return targets


def _metres(a, b):
    import math
    return math.hypot((a[0] - b[0]) * 111320 * math.cos(math.radians(a[1])), (a[1] - b[1]) * 110540)


def agreed_point(points):
    """Where a rock's marks agree, their middle; marks far apart name something else, so they say nothing."""
    middle = [sum(p[0] for p in points) / len(points), sum(p[1] for p in points) / len(points)]
    return middle if all(_metres(p, middle) <= SAME_ROCK_METRES for p in points) else None


def _position(lon, lat, metres, method):
    from .place_positions import observation
    value = observation('', '', None, lon, lat, metres, method)
    value['raw'].update(basis='map_link', relativeLocation=NOTE)
    value['positionalUncertainty']['method'] = method
    value['normalization']['warnings'] = []
    value['unknownReasons']['sourcePrecision'] = 'A web map states no measurement precision.'
    return value


def apply(db, version, eligible_subjects=None):
    """Position only subjects individually identified on the guide's linked map."""
    from .place_positions import _approved, _store
    rows = db.execute("""SELECT id,receipt FROM units WHERE version_id=%s AND input_key=%s AND receipt IS NOT NULL""", (version['id'], UNIT_VERSION)).fetchall()
    if not rows:
        return []
    names = subjects_by_name(db, version['id'])
    unit, receipt = rows[0]['id'], rows[0]['receipt']
    stored, placed, source = [], {}, str(version['source_id'])
    def put(key, point, metres, method, origin):
        if eligible_subjects is not None and key not in eligible_subjects:
            return
        if not _approved(db, version['id'], key):
            return
        citation = db.execute("""SELECT * FROM facts WHERE version_id=%s AND subject_key=%s AND NOT superseded AND NOT removed ORDER BY field='name' DESC LIMIT 1""", (version['id'], key)).fetchone()
        if citation:
            stored.append(_store(db, version, key, _position(point[0], point[1], metres, method), source, citation, unit, origin))
    for found in receipt.get('maps') or []:
        if not believable(found['markers'], names):
            continue
        marks, scopes = {}, sector_scopes(found['markers'], names)
        for marker in found['markers']:
            key = marker['kind'] != 'parking' and resolve(marker, names, scopes, eligible_subjects)
            if key:
                marks.setdefault(key, []).append(marker['point'])
        for key, points in marks.items():
            point = agreed_point(points)
            if point:
                placed[key] = point
                put(key, point, MAP_METRES, f"the map the guide links to: {found['name']}"[:200], 'linked-map:' + found['id'])
    for key, points in spot_targets(receipt.get('spots') or [], names, eligible_subjects).items():
        point = agreed_point(points)
        if point and key not in placed:
            placed[key] = point
            put(key, point, SPOT_METRES, 'a map view the guide links beside this climb', 'linked-spot')
    return stored
