"""Map links a source's captured pages carry, read from their exact hrefs.

A guide links its places' online maps: Google My Maps, Google Earth views, Google Maps pins or
directions, and track files. The href says which kind of link it is, and some forms literally
contain coordinates. Parsing is pure. Nothing here fetches a link or resolves a shortened one,
and nothing decides which place a link belongs to: the caller does that from the page that
carries it. Coordinates are [longitude, latitude] in WGS84, read in the axis order each URL
form documents.

The pinned ``source_coordinates.parse_map_payload`` stays the authority for the forms it covers
(q=, ll=, destination, geo:, OpenStreetMap, Apple Maps). It is part of the parser hash, so the
other forms live here.
"""
import json
import math
import re
from html.parser import HTMLParser
from urllib.parse import parse_qs, unquote_plus, urljoin, urlsplit

POLICY = 'source-map-links-v2'  # v2: QR codes decoded from page images, short map links resolved
GOOGLE = re.compile(r'^(?:www\.|maps\.)?google\.(?:[a-z]{2,3}|co\.[a-z]{2}|com\.[a-z]{2})$')
MY_MAP_ID = re.compile(r'^[\w-]{20,200}$')
NUMBER = r'[+-]?\d{1,3}(?:\.\d+)?'
EARTH_VIEW = re.compile(rf'^/web/@({NUMBER}),({NUMBER})(?:[,/]|$)')
EARTH_SEARCH = re.compile(r'^/web/search/([^/@]+)')
EARTH_PROJECT = re.compile(r'^/earth/d/([\w-]{10,200})')
PLACE_PIN = re.compile(rf'!3d({NUMBER})!4d({NUMBER})')
WAYPOINT_PIN = re.compile(rf'!1d({NUMBER})!2d({NUMBER})')
DECIMAL = re.compile(rf'^\s*({NUMBER})\s*,\s*({NUMBER})\s*$')
TRACK = re.compile(r'\.(kml|kmz|gpx)$', re.I)
DOCUMENT = re.compile(r'\.(pdf|jpe?g|png|webp)$', re.I)
SHORTENED = {'maps.app.goo.gl': '', 'goo.gl': '/maps', 'g.co': '/kgs'}
TRAVEL = {'w': 'walking', 'd': 'driving', 'b': 'bicycling', 'r': 'transit'}
MOST_HREF = 4096
MOST_TEXT = 240
MOST_PAGE_LINKS = 2048
MOST_WAYPOINTS = 32


def _point(latitude, longitude):
    latitude, longitude = float(latitude), float(longitude)
    if not (math.isfinite(latitude) and math.isfinite(longitude)) or not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
        return None
    return [longitude, latitude]


def _decimal(text):
    """A latitude,longitude pair written as a URL path segment or parameter."""
    match = DECIMAL.match(unquote_plus(text or ''))
    return _point(match[1], match[2]) if match else None


def _printed(text):
    """A stop written in degrees, minutes and seconds ("38°47'02.9\"N 9°29'30.1\"W")."""
    from climbing_ingest_worker.source_coordinates import parse_printed_coordinates
    plain = ' '.join(unquote_plus(text or '').split())
    if not plain or len(plain) > 200 or not re.search(r'\d\s*°', plain):
        return None
    try:
        parsed = parse_printed_coordinates(plain, datum='WGS84')
    except ValueError:
        return None
    return parsed['coordinates'] if parsed['status'] == 'coordinate_candidate' else None


def _stop(text):
    return _decimal(text) or _printed(text)


def _google_maps(url, query):
    path = url.path
    if path.startswith('/maps/d/'):
        mid = (query.get('mid') or [''])[0]
        return {'kind': 'my_map', 'mapId': mid} if MY_MAP_ID.match(mid) else None
    if not (path == '/maps' or path.startswith('/maps/') or path.startswith('/maps?')):
        return None
    pin = PLACE_PIN.search(path) or PLACE_PIN.search(url.query)
    segments = [segment for segment in path.split('/')[2:] if segment]
    if segments[:1] == ['dir'] or query.get('api') == ['1'] and ('destination' in query or 'origin' in query) \
            or 'daddr' in query or 'saddr' in query:
        return _directions(segments[1:] if segments[:1] == ['dir'] else [], url, query)
    if pin:
        point = _point(pin[1], pin[2])
        return {'kind': 'pin', 'point': point, 'semantics': 'place'} if point else None
    if segments[:1] in (['search'], ['place']) and len(segments) > 1:
        point = _stop(segments[1])
        if point:
            return {'kind': 'pin', 'point': point, 'semantics': 'explicit_pin'}
    return None


def _directions(segments, url, query):
    """Stops of a directions link, in order: coordinates where the link states them, else None."""
    stops = []
    for segment in segments:
        if segment.startswith('@') or segment.startswith('data='):
            break
        stops.append(segment)
    if query.get('api') == ['1'] or 'origin' in query or 'destination' in query:
        stops = [*(query.get('origin') or ['']), *'|'.join(query.get('waypoints') or []).split('|'),
                 *(query.get('destination') or [''])]
        stops = [stop for stop in stops if stop]
    elif 'saddr' in query or 'daddr' in query:
        stops = [*(query.get('saddr') or []), *' to:'.join(query.get('daddr') or []).split(' to:')]
    stops = stops[:MOST_WAYPOINTS]
    waypoints = [_stop(stop) for stop in stops]
    # A named stop keeps its coordinates in the link's data, one !1d<lon>!2d<lat> per named stop.
    # They are used only when there is exactly one for each unnamed stop, in order.
    named = [_point(lat, lon) for lon, lat in WAYPOINT_PIN.findall(url.path + '?' + url.query)]
    missing = [index for index, point in enumerate(waypoints) if point is None]
    if missing and len(named) == len(missing) and all(named):
        for index, point in zip(missing, named):
            waypoints[index] = point
    if len(waypoints) < 2 and not any(waypoints):
        return None
    mode = (query.get('travelmode') or [None])[0] or TRAVEL.get((query.get('dirflg') or [''])[0])
    if not mode:
        found = re.search(r'!3e(\d)', url.path)
        mode = {'0': 'driving', '1': 'bicycling', '2': 'walking', '3': 'transit'}.get(found[1]) if found else None
    return {'kind': 'directions', 'waypoints': waypoints, 'travelMode': mode}


def _earth(url):
    view = EARTH_VIEW.match(url.path)
    if view:
        point = _point(view[1], view[2])
        return {'kind': 'earth_view', 'point': point} if point else None
    search = EARTH_SEARCH.match(url.path)
    if search:
        point = _stop(search[1])
        if point:
            return {'kind': 'pin', 'point': point, 'semantics': 'explicit_pin'}
    project = EARTH_PROJECT.match(url.path)
    if project:
        return {'kind': 'earth_project', 'projectId': project[1]}
    return None


def _delegated(href):
    """The forms the pinned source coordinate parser reads."""
    from climbing_ingest_worker.source_coordinates import parse_map_payload
    try:
        parsed = parse_map_payload(href)
    except ValueError:
        return None
    coordinates = parsed.get('coordinates')
    point = _point(coordinates[1], coordinates[0]) if coordinates else None
    if parsed['status'] == 'coordinate_candidate' and point:
        return {'kind': 'pin', 'point': point,
                'semantics': 'route_destination' if parsed['semantics'] == 'route_destination' else 'explicit_pin'}
    if parsed['semantics'] == 'camera_center' and point:
        return {'kind': 'view', 'point': point}
    return None


def parse_link(href, base_url=None):
    """What one href is as a map link, or None when it is not one."""
    href = (href or '').strip()
    if not href or len(href) > MOST_HREF:
        return None
    try:
        absolute = urljoin(base_url, href) if base_url else href
        if absolute.lower().startswith('geo:'):
            found = _delegated(absolute)
            return {**found, 'href': absolute} if found else None
        url = urlsplit(absolute)
    except ValueError:
        return None
    if url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password:
        return None
    host = url.hostname.casefold().rstrip('.')
    try:
        query = parse_qs(url.query, keep_blank_values=False)
    except ValueError:
        return None
    found = None
    if host in SHORTENED and url.path.startswith(SHORTENED[host]) and url.path.strip('/'):
        found = {'kind': 'shortened', 'host': host}
    elif host == 'earth.google.com':
        found = _earth(url)
    elif GOOGLE.match(host):
        found = _google_maps(url, query) or _delegated(absolute)
    elif host in ('openstreetmap.org', 'www.openstreetmap.org', 'osm.org', 'maps.apple.com'):
        found = _delegated(absolute)
    if found is None and TRACK.search(url.path):
        found = {'kind': 'track_file', 'format': TRACK.search(url.path)[1].lower()}
    return {**found, 'href': absolute} if found else None


def document_link(href, base_url=None):
    """A document a page links by its own address: a PDF or an image file.

    A link with a query string is a proxy or a rendition (an image service), never the document
    itself. Embedded images and frames are not links to a document: callers use this for <a href> only."""
    href = (href or '').strip()
    if not href or len(href) > MOST_HREF:
        return None
    try:
        absolute = urljoin(base_url, href) if base_url else href
        url = urlsplit(absolute)
    except ValueError:
        return None
    if url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password or url.query:
        return None
    found = DOCUMENT.search(url.path)
    if not found:
        return None
    return {'kind': 'document', 'format': 'jpg' if found[1].lower() == 'jpeg' else found[1].lower(), 'href': absolute}


class PageLinks(HTMLParser):
    """Map links in one captured HTML document, and the documents it links, with the text each one is labelled by.

    Only href and src attributes are read, never scripts or a fresh page. A <base> element
    changes how later relative links resolve.
    """
    def __init__(self, base_url):
        super().__init__(convert_charrefs=True)
        self.base_url, self.links, self._open = base_url, [], []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == 'base' and values.get('href'):
            try:
                self.base_url = urljoin(self.base_url, values['href'])
            except ValueError:
                pass
            return
        target = values.get('href') if tag in ('a', 'area') else values.get('src') if tag == 'iframe' else None
        found = parse_link(target, self.base_url) if target else None
        if tag == 'a' and target and not found:
            found = document_link(target, self.base_url)
        if tag == 'a':
            label = values.get('aria-label') or values.get('title') or ''
            self._open.append({'found': found, 'text': [], 'label': label})
        elif found:
            self._add(found, values.get('aria-label') or values.get('title') or values.get('alt') or '')

    def handle_data(self, data):
        for anchor in self._open:
            anchor['text'].append(data)

    def handle_endtag(self, tag):
        if tag == 'a' and self._open:
            anchor = self._open.pop()
            if anchor['found']:
                self._add(anchor['found'], ' '.join(''.join(anchor['text']).split()) or anchor['label'])

    def close(self):
        super().close()
        while self._open:
            self.handle_endtag('a')

    def _add(self, found, text):
        if len(self.links) >= MOST_PAGE_LINKS:
            raise ValueError('captured_map_link_limit')
        self.links.append({**found, 'text': ' '.join((text or '').split())[:MOST_TEXT]})


def links_in(html_text, base_url):
    """Distinct map links of one document, in document order."""
    reader = PageLinks(base_url)
    reader.feed(html_text)
    reader.close()
    seen, result = set(), []
    for link in reader.links:
        key = (link['href'], link['text'])
        if key not in seen:
            seen.add(key)
            result.append(link)
    return result


def captured_rows(db, version_id):
    """What a reading of a version's map links needs from the database, read before any original is."""
    from .linked_maps import MOST_CAPTURED_PAGES
    captured = db.execute('''SELECT c.id,c.inventory_blob,p.blob,p.number,p.url,p.title FROM captured_documents c
        JOIN pages p ON p.id=c.id WHERE c.version_id=%s ORDER BY p.number,c.id LIMIT %s''',
        (version_id, MOST_CAPTURED_PAGES + 1)).fetchall()
    if len(captured) > MOST_CAPTURED_PAGES:
        raise ValueError('captured_map_page_limit')
    version = db.execute('SELECT original_blob FROM versions WHERE id=%s', (version_id,)).fetchone()
    pages = [] if captured else db.execute('SELECT id,number,url,title FROM pages WHERE version_id=%s', (version_id,)).fetchall()
    from . import source_qr
    codes = source_qr.results(db, version_id)
    _, bounded = source_qr.plan(db, version_id)
    shown = sorted({page[key] for chunk in codes for image in chunk.get('images') or [] for page in image['pages']
                    for key in ('pageId', 'containerPageId') if page.get(key)})
    places = {str(row['id']): row for row in db.execute('SELECT id,number,url,title FROM pages WHERE id=ANY(%s::uuid[])',
                                                        (shown,)).fetchall()} if shown else {}
    return {'captured': captured, 'original': version['original_blob'] if version else None, 'pages': pages,
            'qr': codes, 'qrBounded': bounded, 'qrPages': places}


def captured_page_links(captured):
    """Each captured document's map links, from its retained assembled HTML.

    That is the same authority source_links and linked_maps use. The read is bounded per document
    and in total, one document at a time, with no DOM. It reads every original, so it belongs in a
    worker unit, not in the engine's scheduling pass. Returns (documents examined, pages with links).
    """
    from . import blobs
    from .linked_maps import MOST_CAPTURED_BYTES, MOST_CAPTURED_PAGE_BYTES
    remaining = MOST_CAPTURED_BYTES

    def read(sha):
        nonlocal remaining
        size = blobs.path(sha).stat().st_size
        if size > MOST_CAPTURED_PAGE_BYTES or size > remaining:
            raise ValueError('captured_map_byte_limit')
        remaining -= size
        return blobs.read(sha)

    pages = []
    for row in captured:
        inventory = json.loads(read(row['inventory_blob']))
        sha = inventory.get('assembledHtmlSha256') or row['blob']
        url = inventory.get('url') or row['url']
        links = links_in(read(sha).decode('utf-8', 'replace'), url)
        if links:
            pages.append({'pageId': str(row['id']), 'number': row['number'], 'url': url,
                          'title': (inventory.get('title') or row['title'] or '').strip(), 'links': links})
    return len(captured), pages


def document_page_links(rows, path):
    """A PDF original's clickable map links, by the page that carries them."""
    from .linked_maps import document_links
    numbered = {row['number']: row for row in rows}
    import pypdfium2
    document = pypdfium2.PdfDocument(path)
    try:
        documents = len(document)
    finally:
        document.close()
    pages = {}
    for link in document_links(path):
        found = parse_link(link['url'])
        if not found:
            continue
        row = numbered.get(link['page'])
        page = pages.setdefault(link['page'], {'pageId': str(row['id']) if row else None, 'number': link['page'],
                                               'url': row['url'] if row else None,
                                               'title': ((row['title'] if row else '') or '').strip(), 'links': []})
        if len(page['links']) >= MOST_PAGE_LINKS:
            raise ValueError('captured_map_link_limit')
        entry = {**found, 'text': ' '.join((link.get('line') or '').split())[:MOST_TEXT]}
        if entry not in page['links']:
            page['links'].append(entry)
    return documents, [pages[number] for number in sorted(pages)]


STAGE = 'map_links'
UNIT_KIND = 'map_calibration'
UNIT_VERSION = 'map-links-v2'
PREVIOUS = ('map-links-v1',)  # Earlier readings stand until this one settles.
READINGS = (UNIT_VERSION, *PREVIOUS)  # newest first


def due(db, version_id):
    """What a closed capture still needs for one reading of its map links: its images' QR chunks
    first, then the reading itself. It never repeats."""
    from . import source_qr
    version = db.execute('SELECT capture_closed FROM versions WHERE id=%s', (version_id,)).fetchone()
    if not version or not version['capture_closed']:
        return []
    if db.execute('SELECT 1 FROM units WHERE version_id=%s AND input_key=%s', (version_id, UNIT_VERSION)).fetchone():
        return []
    chunks = source_qr.due(db, version_id)
    if chunks or source_qr.pending(db, version_id):
        return chunks
    return [{'key': UNIT_VERSION, 'input': {'stage': STAGE}}]


def _qr_entries(found, pages):
    """Every decoded QR code, as a link of the page that shows it, with where it is printed.

    A payload that is a map link is that link, so everything that reads links reads it, with its
    'qr' details beside it. A decoded payload that is no map link is kind 'qr', a kind no position
    reader counts. A detection that decodes to nothing is no link at all: OpenCV finds such shapes
    in photographs. Its region is kept in the summary."""
    from . import source_qr
    summary = {'policy': source_qr.DETECTOR, 'complete': not found.get('qrBounded'), 'chunks': len(found.get('qr') or []),
               'images': 0, 'codes': 0, 'undecoded': 0, 'detections': [], 'issues': []}
    by_id = {page['pageId']: page for page in pages if page.get('pageId')}
    for chunk in found.get('qr') or []:
        if not chunk.get('complete'):
            summary['complete'] = False
            summary['issues'].append(chunk.get('error') or 'qr_chunk_incomplete')
            continue
        summary['opencv'] = chunk.get('opencv')
        for image in chunk.get('images') or []:
            summary['images'] += 1
            if image.get('issue'):
                summary['issues'].append(image['issue'])
            for shown in image['pages']:
                for code in image['codes']:
                    details = {'payloadSha256': code.get('payloadSha256'), 'region': code['region'], 'polygon': code['polygon'],
                               'recipe': code['recipe'], 'image': image['image']}
                    if not code['decoded'] or not code.get('payload'):
                        summary['undecoded'] += 1
                        if len(summary['detections']) < 200:
                            summary['detections'].append({'pageId': shown['pageId'], **details, 'issues': code.get('issues') or []})
                        continue
                    page = by_id.get(shown['pageId'])
                    if page is None:
                        row = found['qrPages'].get(shown['pageId']) or {}
                        container = found['qrPages'].get(shown.get('containerPageId') or '') or {}
                        page = by_id[shown['pageId']] = {
                            'pageId': shown['pageId'], 'number': shown['number'], 'url': container.get('url') or row.get('url'),
                            'title': ((container.get('title') or row.get('title')) or '').strip(),
                            **({'containerPageId': shown['containerPageId']} if shown.get('containerPageId') else {}), 'links': []}
                        pages.append(page)
                    link = parse_link(code['payload'])
                    qr = {'payload': code['payload'], **details}
                    page['links'].append({**link, 'text': '', 'qr': qr} if link else
                                         {'kind': 'qr', 'href': None, 'text': '', 'qr': qr})
                    summary['codes'] += 1
    summary['issues'] = sorted(set(summary['issues']))[:50]
    pages.sort(key=lambda page: (page['number'] is None, page['number'] or 0, page['pageId'] or ''))
    return summary


def _resolved(link, outcome):
    """A short map link with what its redirect said: the map link it leads to, or why it leads nowhere."""
    via = {'href': link['href'], 'policy': outcome['policy'], 'redirects': outcome.get('redirects', []),
           'evidenceSha256': outcome.get('evidenceSha256'), 'failure': outcome.get('failure')}
    if outcome.get('link') and not outcome.get('failure'):
        return {**outcome['link'], 'href': outcome['final'], 'text': link.get('text') or '',
                **({'qr': link['qr']} if 'qr' in link else {}), 'shortened': via}
    return {**link, 'resolution': via}


def resolve_short_links(pages, resolve_all=None):
    """Each short map link the pages carry, linked or printed as a QR code, resolved once."""
    from . import source_map_resolution
    short = [link for page in pages for link in page['links'] if link['kind'] == 'shortened']
    if not short:
        return {'policy': source_map_resolution.POLICY, 'links': 0, 'resolved': 0, 'unresolved': 0}
    outcomes = (resolve_all or source_map_resolution.resolve_all)(short)
    for page in pages:
        page['links'] = [_resolved(link, outcomes[link['href']]) if link['kind'] == 'shortened' and link['href'] in outcomes else link
                         for link in page['links']]
    return {'policy': source_map_resolution.POLICY, 'links': len(outcomes),
            'resolved': sum(1 for outcome in outcomes.values() if outcome.get('link') and not outcome.get('failure')),
            'unresolved': len({link['href'] for link in short}) - len(outcomes)}


def links(found, resolve=True, resolve_all=None):
    """The receipt: every map link the source's originals carry, by page.

    Reads originals and, for short map links only, their redirects; no database."""
    from . import blobs
    documents, pages = captured_page_links(found['captured'])
    kind = 'web'
    if not documents:
        # Only a PDF original carries document links; a web source's original is its captured archive.
        kind = 'none'
        path = blobs.path(found['original']) if found['original'] else None
        if path:
            with open(path, 'rb') as handle:
                is_pdf = handle.read(5) == b'%PDF-'
            if is_pdf:
                kind = 'pdf'
                documents, pages = document_page_links(found['pages'], path)
    qr = _qr_entries(found, pages)
    resolution = resolve_short_links(pages, resolve_all) if resolve else None
    return {'policy': POLICY, 'complete': True, 'kind': kind, 'documents': documents,
            'linkCount': sum(len(page['links']) for page in pages), 'qr': qr,
            **({'resolution': resolution} if resolution else {}), 'pages': pages}


MOST_UNVISITED = 64


def unvisited(db, limit=MOST_UNVISITED):
    """Closed current captures with no interpretation run whose map links are not read yet.
    Interpreted versions are read in their own positions pass."""
    return db.execute('''SELECT v.id AS version_id FROM versions v JOIN sources s ON s.id=v.source_id
        WHERE v.current AND s.retired_at IS NULL AND v.capture_closed
        AND NOT EXISTS(SELECT 1 FROM interpretation_runs r WHERE r.version_id=v.id)
        AND NOT EXISTS(SELECT 1 FROM units u WHERE u.version_id=v.id AND u.input_key=%s AND u.receipt IS NOT NULL)
        ORDER BY v.id LIMIT %s''', (UNIT_VERSION, limit)).fetchall()


def undispatched(db, version_id):
    """The version's map-link and QR readings that wait for their turn on the inference queue."""
    from . import source_qr
    return [row['id'] for row in db.execute('''SELECT id FROM units WHERE version_id=%s AND kind=%s AND receipt IS NULL
        AND workflow_id IS NULL AND (retry_at IS NULL OR retry_at<=now()) AND (input_key=%s OR input_key LIKE %s) ORDER BY ordinal''',
        (version_id, UNIT_KIND, UNIT_VERSION, source_qr.UNIT_VERSION + ':%')).fetchall()]


def read(db, version_id, resolve=False):
    """The reading, without its network step unless asked: for checks and dry runs."""
    return links(captured_rows(db, version_id), resolve=resolve)


def perform(unit, settings):
    import psycopg
    from .db import connect
    try:
        # The originals are read after the database session is released: a large source must not hold
        # an idle transaction open while its documents are read.
        with connect() as db:
            found = captured_rows(db, unit['version_id'])
        return {'receipt': links(found)}
    except psycopg.OperationalError:
        raise  # The database being away is not a property of the source; the unit is retried.
    except Exception as error:
        # A bound, a missing or unreadable original: the reading settles saying so, never retried forever.
        return {'receipt': {'policy': POLICY, 'complete': False, 'error': f'{type(error).__name__}: {error}'[:500]}}


def commit(db, unit, result):
    from psycopg.types.json import Jsonb
    from .climb_work import changed, enabled
    db.execute('UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL,retry_at=NULL WHERE id=%s',
               (Jsonb(result['receipt']), unit['id']))
    # Climb work that waits on this reading names this unit and wakes now. Nothing else is
    # reassembled: positions and access read the receipt on their own pass.
    if enabled(db, unit['version_id']):
        changed(db, unit['version_id'], unit_id=unit['id'])
    # Absences that waited for the original's links can now be judged (original_signals).
    from .original_signals import links_read
    links_read(db, unit['version_id'])
    return {'complete': result['receipt']['complete'], 'links': result['receipt'].get('linkCount', 0)}


def receipt(db, version_id):
    """The settled reading of a version's map links, with its unit id, or None while none is settled.

    The newest complete reading wins; an earlier one stands while a newer one is pending."""
    keys = list(READINGS)
    rows = {row['input_key']: row for row in db.execute('''SELECT id,input_key,receipt FROM units WHERE version_id=%s
        AND input_key=ANY(%s) AND receipt IS NOT NULL''', (version_id, keys)).fetchall()}
    settled = [rows[key] for key in keys if key in rows]
    row = next((row for row in settled if row['receipt'].get('complete')), settled[0] if settled else None)
    return {**row['receipt'], 'unitId': str(row['id'])} if row else None
