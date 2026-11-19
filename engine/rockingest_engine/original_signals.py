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
import threading
from collections import OrderedDict
from urllib.parse import unquote, urlsplit

from .linked_maps import UNIT_VERSION as MAPS_VERSION
from .source_map_links import STAGE as LINKS_STAGE, UNIT_VERSION as LINKS_VERSION

POLICY = 'original-location-signals-v1'
# A link whose kind places something, read as the guide's own position for it.
POSITION_KINDS = frozenset(('pin', 'earth_view', 'view'))
# A link that names a route or a place to arrive at: access, not a climb's position.
ACCESS_KINDS = frozenset(('directions', 'track_file'))
# Elements an absence of which an original's map links can contradict.
LOCATION_ELEMENTS = frozenset(('location',))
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
    links, maps = _done(db, version['id'], LINKS_VERSION), _done(db, version['id'], MAPS_VERSION)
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


def position_signals(evidence):
    """Original links in an evidence slice that give a position for something in it.

    Deterministic, from the slice alone, so a stored verdict and a later check agree."""
    signals = []
    for original in evidence:
        for link in original.get('originalLinks') or []:
            if link['kind'] in POSITION_KINDS and link.get('point'):
                signals.append({'page': original['id'], 'kind': link['kind'], 'text': link['text']})
            elif link['kind'] == 'my_map' and link.get('map') and any(
                    m['kind'] != 'parking' for m in link['map']['markers']):
                signals.append({'page': original['id'], 'kind': 'my_map', 'text': link['map']['name'] or link['text']})
    return signals


def refused(element, evidence):
    """Codes for a stored verdict: an absence its own evidence contradicts."""
    if element not in LOCATION_ELEMENTS:
        return []
    signals = position_signals(evidence)
    return ['original_location_signal:%d' % len(signals)] if signals else []


def unread_documents(db, version, evidence):
    """Documents of the source itself that the slice's pages link and the parent has not yet read.

    A third-party document is outside the source. An own one is unread until the parent's run holds
    finished units for its attachment's current version (source_attachments.extend)."""
    from . import source_attachments as attachments
    pages = sorted({str(original['id']) for original in evidence})
    if not pages:
        return []
    linked = db.execute('''SELECT DISTINCT d.id,d.url,coalesce(d.decision,'pending') decision,d.child_id
        FROM pages p JOIN pdf_referrers r ON r.page_url=p.url JOIN discovered_pdfs d ON d.id=r.pdf_id
        JOIN versions v ON v.id=p.version_id AND d.source_id=v.source_id
        WHERE p.id=ANY(%s::uuid[])''', (pages,)).fetchall()
    if not linked:
        return []
    source = db.execute('SELECT s.url FROM versions v JOIN sources s ON s.id=v.source_id WHERE v.id=%s',
                        (version['id'],)).fetchone()
    known = attachments.accounts(db, version['id'], source['url'])
    unread = []
    for row in linked:
        if row['decision'] == 'ignore' or not attachments.own(row['url'], source['url'], known):
            continue
        current = row['child_id'] and db.execute('''SELECT v.id FROM versions v WHERE v.source_id=%s AND v.current
            AND v.complete_at IS NOT NULL''', (row['child_id'],)).fetchone()
        read = current and db.execute('''SELECT count(*) n, count(*) FILTER (WHERE state IN ('complete','excluded')) done
            FROM interpretation_units WHERE version_id=%s AND source_key LIKE %s''',
            (version['id'], attachments.unit_key(current['id'], '%'))).fetchone()
        if not read or not read['n'] or read['done'] < read['n']:
            unread.append(row['url'])
    return sorted(set(unread))


def absence_blockers(db, version, element, evidence):
    """Why an absence of ``element`` cannot be accepted from this slice now; empty when nothing stands against it.

    - ``original_links_pending``: the original's links, or the maps they lead to, are not read yet.
      Their units wake the climb (``links_read``); a slice with links then changes, and is asked again.
    - ``original_links_unread``: the links read ended without a complete result.
    - ``original_location_signal:N``: the slice's originals hold N position signals; the
      position must be recovered, never declared missing.
    """
    if element in PICTURE_ELEMENTS:
        unread = unread_documents(db, version, evidence)
        return ['original_linked_document:%d' % len(unread)] if unread else []
    if element not in LOCATION_ELEMENTS or not needs_links(db, version):
        return []
    found = index(db, version)
    if found is None or any(link['kind'] == 'my_map' and 'mapRead' in link and link['mapRead'] is None
                            for original in evidence for link in original.get('originalLinks') or []):
        return ['original_links_pending']
    if not found['complete']:
        return ['original_links_unread']
    return refused(element, evidence)


def links_read(db, version_id):
    """Called when a links or linked-map receipt is committed: wake every climb its absence waited on."""
    db.execute("""UPDATE climb_work SET generation=generation+1,updated_at=now() WHERE version_id=%s
        AND EXISTS(SELECT 1 FROM jsonb_array_elements_text(blocker) code WHERE code LIKE 'original\\_%%')""",
        (version_id,))


def waiting_work(db, version):
    """The units whose result can change an absence verdict: the links read and the maps they lead to."""
    return [u for u in (_pending_unit(db, version['id'], LINKS_VERSION),
                        _pending_unit(db, version['id'], MAPS_VERSION)) if u]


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
