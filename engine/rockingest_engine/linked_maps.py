"""Maps a guide points to: its own positions for its sectors, boulders and climbs.

Guides often link a web map, by a clickable link or a printed address that leads to one, or link
each climb to a spot. A sketch with no scale can only be guessed at; these are where the guide
itself says things are. A map only counts once enough of its names match what the source states.
"""
import ctypes
import hashlib
import html
import json
import os
import re
import unicodedata
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ElementTree

STAGE = 'linked_map'
UNIT_VERSION = 'linked-map-v2'
AGENT = 'Rockingest/1 (reads maps its guides link to)'
MAP_ID = re.compile(r'[?&]mid=([\w-]{20,})')
SPOT = re.compile(r'google\.[a-z.]+/maps/@(-?\d+\.\d+),(-?\d+\.\d+)')
PRINTED_ADDRESS = re.compile(r'https?://[^\s<>)\]"\']+')
MOST_BYTES, MOST_SCRIPTS = 3_000_000, 24
KML = '{http://www.opengis.net/kml/2.2}'
MINIMUM_MATCHES, MINIMUM_SHARE = 3, 0.3
MAP_METRES, SPOT_METRES = 15.0, 60.0  # A marker someone placed, and the middle of a view they linked to.
SAME_ROCK_METRES = 60.0  # Marks for climbs on one rock should agree this closely.
NOTE = 'Where the map the guide links to puts it.'
BESIDE = 'the map the guide links to, which places others in this sector'


def spelled(name):
    plain = unicodedata.normalize('NFD', name or '')
    return ''.join(char for char in plain if char.isalnum()).lower()


def climb_name(name):
    """A marker's name without the grade and start type a map adds to it."""
    text = re.split(r'\bAKA\b', name or '', flags=re.I)[0]
    text = re.sub(r'\([^)]*\)|\[[^\]]*\]', ' ', text)
    text = re.sub(r'^\s*\d+\s*[-–.]\s*', ' ', text)
    text = re.sub(r'\b(CS|SS|SD)\b|\bV(\d+\+?|B|\?)(?=\W|$)|\b\d[abc]\+?(?=\W|$)', ' ', text)
    return spelled(text)


def marker_kind(name):
    if re.search(r'\((setor|sector)\)', name or '', re.I):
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


def document_links(path):
    """Each clickable link in a PDF: its page, address and the line of text beside it."""
    import pypdfium2
    import pypdfium2.raw as raw
    links = []
    document = pypdfium2.PdfDocument(path)
    for index in range(len(document)):
        page = document[index]
        text = page.get_textpage()
        width = page.get_size()[0]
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
            links.append({'page': index + 1, 'url': buffer.value.decode('latin1'),
                          'line': ' '.join(text.get_text_bounded(0, box.bottom - 4, width, box.top + 4).split())[:200]})
        text.close()
        page.close()
    document.close()
    return links


def perform(unit, settings):
    from . import blobs
    from .db import connect
    from .sketch_inference import LookupUnavailable
    with connect() as db:
        version = db.execute('SELECT original_blob FROM versions WHERE id=%s', (unit['version_id'],)).fetchone()
        pages = db.execute('SELECT number,text FROM pages WHERE version_id=%s', (unit['version_id'],)).fetchall()
    links = document_links(blobs.path(version['original_blob'])) if version and version['original_blob'] else []
    addresses = {link['url'] for link in links if link['url'].startswith('http')}
    for page in pages:
        addresses |= set(PRINTED_ADDRESS.findall(page['text'] or ''))
    ids = set()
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
    return {'maps': len(result['maps']), 'spots': len(result['spots'])}


def due(db, version_id):
    if db.execute("SELECT 1 FROM units WHERE version_id=%s AND input_key=%s", (version_id, UNIT_VERSION)).fetchone():
        return None
    return {'key': UNIT_VERSION, 'input': {'stage': STAGE}}


def subjects_by_name(db, version_id):
    rows = db.execute("""SELECT e.key,e.kind,e.parent_key,n.value#>>'{}' AS name,p.kind AS parent_kind FROM entities e LEFT JOIN entities p ON p.key=e.parent_key
        JOIN facts n ON n.subject_key=e.key AND n.field='name' AND jsonb_typeof(n.value)='string' AND NOT n.superseded AND NOT n.removed
        WHERE e.version_id=%s AND e.kind IN ('sector','boulder','problem','route')""", (version_id,)).fetchall()
    names = {}
    for row in rows:
        names.setdefault(climb_name(row['name']), {}).setdefault(row['kind'], {})[row['key']] = row
    return names


def _one(found):
    return next(iter(found.values())) if found and len(found) == 1 else None


def resolve(marker, names):
    """The sector or boulder a marker gives a position for. A name two things share says nothing."""
    found = names.get(climb_name(marker['name']), {})
    if marker['kind'] == 'sector':
        sector = _one(found.get('sector'))
        return sector['key'] if sector else None
    boulder = _one(found.get('boulder'))
    if boulder:
        return boulder['key']
    climb = _one(found.get('problem') or found.get('route'))
    if climb and climb['parent_kind'] == 'boulder':
        return climb['parent_key']
    sector = _one(found.get('sector'))
    return sector['key'] if sector else None


def believable(markers, names):
    """Whether this map is about this source: a list of maps can include others from the same author."""
    places = [marker for marker in markers if marker['kind'] != 'parking']
    matched = sum(1 for marker in places if resolve(marker, names))
    return matched >= MINIMUM_MATCHES and matched / max(1, len(places)) >= MINIMUM_SHARE


def spot_targets(spots, names):
    """A spot linked beside a climb's line in the text is where that climb's rock is."""
    targets = {}
    for spot in spots:
        words = re.sub(r'^\s*\d+\s*[-–]\s*', '', spot.get('line') or '')
        key = resolve({'name': words, 'kind': 'place'}, names)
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


def apply(db, version):
    """Position what the guide's own map locates, and what is in the same sector beside it. Returns the facts it stands behind."""
    from .place_positions import BESIDE_EXACT_METRES, ROUGH_METRES, _approved, _store, spread
    rows = db.execute("""SELECT id,receipt FROM units WHERE version_id=%s AND input_key=%s AND receipt IS NOT NULL""", (version['id'], UNIT_VERSION)).fetchall()
    if not rows:
        return []
    names = subjects_by_name(db, version['id'])
    unit, receipt = rows[0]['id'], rows[0]['receipt']
    stored, placed, source = [], {}, str(version['source_id'])
    def put(key, point, metres, method, origin):
        if not _approved(db, version['id'], key):
            return
        citation = db.execute("""SELECT * FROM facts WHERE version_id=%s AND subject_key=%s AND NOT superseded AND NOT removed ORDER BY field='name' DESC LIMIT 1""", (version['id'], key)).fetchone()
        if citation:
            stored.append(_store(db, version, key, _position(point[0], point[1], metres, method), source, citation, unit, origin))
    for found in receipt.get('maps') or []:
        if not believable(found['markers'], names):
            continue
        marks = {}
        for marker in found['markers']:
            key = marker['kind'] != 'parking' and resolve(marker, names)
            if key:
                marks.setdefault(key, []).append(marker['point'])
        for key, points in marks.items():
            point = agreed_point(points)
            if point:
                placed[key] = point
                put(key, point, MAP_METRES, f"the map the guide links to: {found['name']}"[:200], 'linked-map:' + found['id'])
    for key, points in spot_targets(receipt.get('spots') or [], names).items():
        point = agreed_point(points)
        if point and key not in placed:
            placed[key] = point
            put(key, point, SPOT_METRES, 'a map view the guide links beside this climb', 'linked-spot')
    if not placed:
        return stored
    # What the map doesn't name still belongs near what it does in the same sector, rather than where a sketch was guessed.
    entities = {row['key']: row for row in db.execute("SELECT key,kind,parent_key FROM entities WHERE version_id=%s AND kind IN ('boulder','sector')", (version['id'],)).fetchall()}
    anchors = {}
    for key, point in placed.items():
        entity = entities.get(key)
        sector = key if entity and entity['kind'] == 'sector' else entity and entity['parent_key']
        if sector:
            anchors.setdefault(sector, []).append(point)
    for row in db.execute("""SELECT e.key,e.parent_key,min(coalesce((f.value#>>'{positionalUncertainty,horizontalMetres}')::float8,CASE WHEN f.value#>>'{raw,basis}'='printed_coordinates' THEN 0 ELSE 1e9 END)) AS metres
        FROM entities e LEFT JOIN facts f ON f.subject_key=e.key AND f.field='spatial_observation' AND NOT f.superseded AND NOT f.removed AND f.value#>>'{raw,basis}'<>'map_link'
        WHERE e.version_id=%s AND e.kind='boulder' GROUP BY 1,2""", (version['id'],)).fetchall():
        points = anchors.get(row['parent_key'])
        if not points or row['key'] in placed or (row['metres'] is not None and row['metres'] < ROUGH_METRES):
            continue
        centre = sum(p[0] for p in points) / len(points), sum(p[1] for p in points) / len(points)
        x, y = spread(*centre, int(hashlib.sha256(str(row['key']).encode()).hexdigest()[:6], 16) % 200, spacing=6.0)
        put(row['key'], (x, y), BESIDE_EXACT_METRES, BESIDE, 'linked-beside')
    return stored
