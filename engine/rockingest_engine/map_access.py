"""Access the guide's own linked maps draw for its places: where to park and which trail to walk.

A guide links each place's own online map from that place's page. Cabo da Roca, 2026-11-19: every
sector page has a "Location" button that opens a Google My Map. In the guide's words, that map
holds "pin points of the locations or parkings, the access trails". Each pin and trail is a
statement by the guide, and reading them needs no model:
- the page that links a map says which place the map is of. Its title names the place, and the
  map's own title says whether it is a sector's or an area's map;
- a trail ("Acesso ...") leads to the place its name names (the place itself, one of its rocks, or
  the longest place name it contains), unless it ends far from everything marked of that place.
  A trail whose name names no place leads to the sector whose marker on the same map its far end
  reaches. A sector's own map that names none of its trails for that sector draws the way to it
  under another name (a beach it is reached by), so a trail there that ends at the sector is its own;
- the trail starts at the map's parking pin nearest one of its ends, and that parking serves the
  sector the trail leads to.
A trail drawn in pieces (a branch that leaves a main trail) is read as one walk from the parking:
the main trail as far as the branch, then the branch.

Every fact cites the page, the link and the map feature it comes from. What the guide's text says
about access stays with the access reading, where a model reads the words. This module owns what
the maps draw, so the two never state the same trail twice.
"""
import math
import re
import unicodedata

from psycopg.types.json import Jsonb

RECIPE = 'linked-map-access-v1'
from .linked_maps import WHERE  # noqa: E402  the same phrase as a linked map's parking pin in the access reading
NOTE = "Read from the guide's own linked maps."
GONE = "the guide's linked maps no longer draw this"
REASON = "what the guide's linked maps draw for reaching its places"
PARKING_REACH_METRES = 400  # A trail starts at a parking pin this close to one of its ends (as access_reading).
PARKING_SAME_METRES = 30  # One parking pinned on two of the guide's maps.
PARKING_LINK_METRES = 1000  # A trail further than this from every pin of its map has no parking.
TRAIL_END_METRES = 250  # A trail ends at a marked place this close to its far end.
NAMED_REACH_METRES = 1000  # A trail's name names its place unless it ends this far from everything marked of it.
BRANCH_METRES = 30  # A trail starting this close to another trail of its map branches off it.
SAME_TRAIL_METRES = 30  # Two maps drawing one trail: both ends agree this closely.
CONTAINERS = ('REGION', 'AREA', 'SECTOR')
ROCKS = ('CLIFF', 'BOULDER')
MAP_KIND = re.compile(r'^\s*\d*\s*[-.]?\s*(sector|setor|área|area|zona|zone)\b\s*(.*)$', re.I)
TRAIL_WORDS = re.compile(r'\b(trilho|trilha|trail|percurso|caminho|acesso|access|path|approach|aproximação|aproximacao)\b', re.I)
TRAIL_FILLER = re.compile(r'\b(trilho|trilha|trail|percurso|caminho|acesso|access|path|approach|aproximação|aproximacao|'
                          r'para|ao|à|aos|até|ate|to|the|setor|sector|de|do|da|dos|das|o|a|e|of)\b|\[[^\]]*\]', re.I)


MARKER_PREFIX = re.compile(r'\s+-\s*|\s*-\s+|\s+(?:sector|setor)\s+', re.I)


def spelled(name):
    plain = unicodedata.normalize('NFD', name or '')
    return ''.join(char for char in plain if char.isalnum()).lower()


def plain_words(name):
    """A name's words without accents or punctuation: "Baía do Terror!" -> "baia do terror"."""
    plain = unicodedata.normalize('NFD', name or '')
    return ' '.join(''.join(char if char.isalnum() else ' ' for char in plain if not unicodedata.combining(char)).lower().split())


def trail_key(name):
    """A trail's or a place's name without the words a trail name adds ("Acesso", "Setor", "da")."""
    return spelled(TRAIL_FILLER.sub(' ', name or ''))


def metres(a, b):
    return math.hypot((a[0] - b[0]) * 111320 * math.cos(math.radians(a[1])), (a[1] - b[1]) * 110540)


class Places:
    """The source's places, by every spelling the guide uses for them."""
    def __init__(self, places):
        from .linked_maps import climb_name
        self.places = places
        self.by_name, self.by_trail, self.by_marker, self.words = {}, {}, {}, {}
        for key, place in places.items():
            names = [place['name'], *place.get('aliases', [])]
            parent = places.get(place.get('parent'))
            parents = [parent['name'], *parent.get('aliases', [])] if parent else []
            for name in filter(None, names):
                self.by_name.setdefault(spelled(name), set()).add(key)
                self.by_trail.setdefault(trail_key(name), set()).add(key)
                self.words.setdefault(trail_key(name), set()).add(plain_words(TRAIL_FILLER.sub(' ', name)))
                spellings = {climb_name(name)}
                found = re.match(r'^(bloco|boulder)\b[\s:-]*(.+)$', name, re.I)
                if found:
                    spellings.add(climb_name(('Boulder ' if found[1].lower() == 'bloco' else 'Bloco ') + found[2]))
                for prefix in filter(None, parents):
                    for separator in (' ', ' sector ', ' setor '):
                        spellings.add(climb_name(prefix + separator + name))
                for spelling in filter(None, spellings):
                    self.by_marker.setdefault(spelling, set()).add(key)

    def sector(self, key):
        """The sector a place is or is in; an area or region is in none."""
        seen = set()
        while key and key not in seen:
            seen.add(key)
            place = self.places.get(key)
            if not place:
                return None
            if place['kind'] == 'SECTOR':
                return key
            if place['kind'] not in ROCKS:
                return None
            key = place.get('parent')
        return None

    def named(self, name, kinds):
        return {key for key in self.by_name.get(spelled(name), ()) if self.places[key]['kind'] in kinds}

    def marker_sector(self, marker):
        """The sector a map marker is in, when every place its name can mean is in that one sector.

        A map names its markers "<sector> - <rock>" or "<sector> sector <rock>". When the rock is
        not one the source names, the sector its prefix names still holds the marker."""
        from .linked_maps import climb_name
        found = self.by_marker.get(climb_name(marker['name']), set())
        if not found:
            prefix = MARKER_PREFIX.split(marker['name'] or '', maxsplit=1)
            if len(prefix) == 2:
                found = {key for key in self.by_trail.get(trail_key(prefix[0]), set()) if self.places[key]['kind'] == 'SECTOR'}
        sectors = {self.sector(key) for key in found}
        return sectors.pop() if len(sectors) == 1 and None not in sectors else None

    def trail_sector(self, name):
        """The sector a trail's name names, itself or by one of its rocks.

        "Acesso Rappel Ponta Atlântica" and "Acesso Ponta Atlantica 1" name Ponta Atlântica: when
        no place has the trail's whole name, the longest place name it contains as whole words names it."""
        wanted = trail_key(name)
        found = self.by_trail.get(wanted, set())
        if not found and wanted:
            words = ' ' + plain_words(TRAIL_FILLER.sub(' ', name or '')) + ' '
            contained = [(len(key), key) for key in self.by_trail if len(key) >= 4 and key != wanted
                         and any(' ' + spelled_words + ' ' in words for spelled_words in self.words.get(key, ()))]
            if contained:
                longest = max(length for length, _ in contained)
                found = set().union(*(self.by_trail[key] for length, key in contained if length == longest))
        sectors = {self.sector(key) for key in found}
        sectors.discard(None)
        return sectors.pop() if len(sectors) == 1 else None


def map_kind(title):
    """What the map's own title says it is of: (SECTOR or AREA or None, the rest of its title)."""
    found = MAP_KIND.match(title or '')
    if not found:
        return None, (title or '').strip()
    return ('SECTOR' if found[1].lower() in ('sector', 'setor') else 'AREA'), found[2].strip()


def attribute(places, title, page_titles):
    """The place a map is of: named by the page that links it, of the kind the map's title says."""
    hint, rest = map_kind(title)
    kinds = (hint,) if hint else CONTAINERS
    titled = set().union(*(places.named(page, kinds) for page in page_titles)) if page_titles else set()
    if len(titled) == 1:
        return next(iter(titled))
    named = places.named(rest, kinds)
    both = titled & named if titled else named
    return next(iter(both)) if len(both) == 1 else None


def linking_pages(pages):
    """mapId -> the pages linking that map (with the link), in page order."""
    linked = {}
    for page in sorted(pages, key=lambda p: (p['number'] is None, p['number'] or 0, p['pageId'] or '')):
        for link in page['links']:
            if link['kind'] == 'my_map':
                linked.setdefault(link['mapId'], []).append((page, link))
    return linked


def canonical_parkings(maps, preferred=()):
    """One entry per parking pinned on the guide's maps; the first pin of a place gives its point.

    Maps the access reading believes come first, in their order, so a parking pin that reading offers
    a model and the same pin read here are one parking, at one point."""
    kept = []
    first = [found for identifier in preferred for found in maps if found['id'] == identifier]
    for found in first + [found for found in maps if found['id'] not in set(preferred)]:
        for index, marker in enumerate(found.get('markers') or []):
            if marker['kind'] != 'parking' or not marker.get('point'):
                continue
            same = next((p for p in kept if metres(p['point'], marker['point']) < PARKING_SAME_METRES), None)
            if same:
                same['pins'].append((found['id'], index))
            else:
                kept.append({'name': marker['name'].strip(), 'point': marker['point'], 'pins': [(found['id'], index)],
                             'map': found['id'], 'mapName': found['name'], 'marker': index})
    return kept


def parking_value(parking):
    # The access reading names a linked map's parking pin the same way, so both readings of one pin are one parking.
    return {'name': parking['name'][:240], 'point': parking['point'], 'where': WHERE}


def _nearest_parking(line, parkings):
    found = min(((metres(end, parking['point']), at_end, number) for at_end, end in ((False, line[0]), (True, line[-1]))
                 for number, parking in enumerate(parkings)), default=None)
    return (found[0], found[1], parkings[found[2]]) if found else None


def _on(point, line):
    """The index of the vertex of a line nearest to a point, and how far that is."""
    distance, index = min((metres(point, vertex), index) for index, vertex in enumerate(line))
    return index, distance


# A guide may reach its maps through an address it prints, not a link on a page (Guia de Bloco da Penha, 2026-11-20: page 4
# prints www.climbyard.eu/croquis, which links the publisher's maps; its own "Climbyard - Bloco Penha" pins three
# parkings and draws "Percurso para Setor Barco", yet no page links it, so none of it was read and 22 climbs waited for a
# parking). Such a map is read when its origin is certain, the source printing exactly one address and capturing no web
# pages, and when it is this guide's: its own title names one of the source's places, and enough of its markers name
# places under that one.
NOT_A_MAP_PAGE = re.compile(r'^mailto:|google\.[a-z.]+/maps/(?:@|d/)|maps\.app\.goo\.gl|goo\.gl/maps', re.I)
BELIEVED_MARKERS = 2


def addressed_maps(db, version, maps, pages):
    """mapId -> (page, link) for the read maps no page links, reached by the one address the source prints."""
    from .linked_maps import printed_addresses
    linked = linking_pages(pages)
    unlinked = [found['id'] for found in maps if not linked.get(found['id'])]
    if not unlinked or db.execute('SELECT 1 FROM captured_documents WHERE version_id=%s LIMIT 1', (version['id'],)).fetchone():
        return {}
    printed = {}
    for row in db.execute('SELECT id::text page_id,number,title,url,text FROM pages WHERE version_id=%s ORDER BY number',
                          (version['id'],)).fetchall():
        for address in printed_addresses(row['text'] or ''):
            address = address.rstrip('.,;')
            if not NOT_A_MAP_PAGE.search(address):
                printed.setdefault(address, row)
    if len(printed) != 1:
        return {}
    address, row = next(iter(printed.items()))
    page = {'pageId': row['page_id'], 'number': row['number'], 'title': row['title'] or f"page {row['number']}", 'url': row['url']}
    return {identifier: (page, {'kind': 'address', 'mapId': identifier, 'href': address, 'text': address}) for identifier in unlinked}


def title_place(places, title):
    """The one place of this source a map's own title names as whole words ("Climbyard - Bloco Penha": Penha). One name
    held by a region and its area alike is the area's."""
    words = ' ' + plain_words(title) + ' '
    found = {}
    for key, place in places.places.items():
        if place['kind'] not in CONTAINERS:
            continue
        for name in filter(None, [place['name'], *place.get('aliases', [])]):
            plain = plain_words(name)
            if len(plain) >= 4 and ' ' + plain + ' ' in words:
                found.setdefault(plain, set()).add(key)
    if len(found) != 1:
        return None
    keys = next(iter(found.values()))
    for kind in ('SECTOR', 'AREA', 'REGION'):
        of = [key for key in keys if places.places[key]['kind'] == kind]
        if of:
            return of[0] if len(of) == 1 else None
    return None


def _under(places, key, ancestor):
    seen = set()
    while key and key not in seen:
        if key == ancestor:
            return True
        seen.add(key)
        key = (places.places.get(key) or {}).get('parent')
    return False


def _believed(places, found, place):
    sectors = [places.marker_sector(marker) for marker in found.get('markers') or () if marker['kind'] != 'parking']
    return sum(1 for sector in sectors if sector and _under(places, sector, place)) >= BELIEVED_MARKERS


def plan(maps, pages, places_by_key, preferred_maps=(), addressed=None):
    """What the guide's linked maps say about reaching its sectors.

    Returns {'parkings': [...], 'approaches': [...], 'skipped': [...], 'untied': [...]}. Each entry names its
    sector and carries what it needs for the fact and its citation. addressed (addressed_maps) gives the maps reached
    by a printed address with the page and address that reach them.
    """
    places = Places(places_by_key)
    linked = linking_pages(pages)
    own = {found['id']: attribute(places, found['name'], [page['title'] for page, _ in linked.get(found['id'], [])])
           for found in maps if linked.get(found['id'])}
    origins = {identifier: linked[identifier][0] for identifier in own}
    for found in maps:
        if found['id'] in own or found['id'] not in (addressed or {}):
            continue
        place = title_place(places, found['name'])
        if place and _believed(places, found, place):
            own[found['id']], origins[found['id']] = place, addressed[found['id']]
    # The sector a page's Google Earth view looks at, from the page's own map.
    views = []
    for page in pages:
        page_maps = [link['mapId'] for link in page['links'] if link['kind'] == 'my_map']
        owners = {own.get(identifier) for identifier in page_maps} - {None}
        place = owners.pop() if len(owners) == 1 else None
        if place and places.places[place]['kind'] == 'SECTOR':
            views += [(place, link['point']) for link in page['links'] if link['kind'] == 'earth_view']
    parkings = canonical_parkings([found for found in maps if found['id'] in own], preferred_maps)
    pin = {pin: parking for parking in parkings for pin in parking['pins']}
    approaches, served, skipped = [], {}, []
    for found in maps:
        if found['id'] not in own:
            continue
        place = own[found['id']]
        cited = origins[found['id']]
        map_parkings = []
        for index, marker in enumerate(found.get('markers') or []):
            if marker['kind'] == 'parking' and (found['id'], index) in pin and pin[(found['id'], index)] not in map_parkings:
                map_parkings.append(pin[(found['id'], index)])
        marked = [(places.marker_sector(marker), marker['point']) for marker in found.get('markers') or [] if marker['kind'] != 'parking']
        marked = [(sector, point) for sector, point in marked if sector] + views
        trails = []
        for index, line in enumerate(found.get('lines') or []):
            points = [list(point[:2]) for point in line.get('points') or []]
            if not TRAIL_WORDS.search(line.get('name') or '') or len(points) < 2:
                continue
            trails.append({'index': index, 'name': line['name'].strip(), 'points': points})
        for trail in trails:
            near = _nearest_parking(trail['points'], map_parkings)
            if near and near[1]:
                trail['points'] = list(reversed(trail['points']))
            trail['parking'] = near[2] if near and near[0] <= PARKING_LINK_METRES else None
            trail['startsAtParking'] = bool(near and near[0] <= PARKING_REACH_METRES)
        for trail in trails:
            # A branch: it starts on another trail of this map that itself starts at a parking.
            if trail['startsAtParking']:
                continue
            for main in trails:
                if main is trail or not main['startsAtParking']:
                    continue
                vertex, distance = _on(trail['points'][0], main['points'])
                if distance <= BRANCH_METRES and vertex > 0:
                    trail['branchOf'] = main['index']
                    trail['points'] = main['points'][:vertex + 1] + trail['points']
                    trail['parking'], trail['startsAtParking'] = main['parking'], True
                    break
        sector_map = place if place and places.places[place]['kind'] == 'SECTOR' else None
        for trail in trails:
            trail['named'] = places.trail_sector(trail['name'])
        # A sector's map whose trails name none of them for that sector draws the way to it under another name
        # (Cabo da Roca: Ursa's and Noiva's maps draw "Acesso Praia da Ursa", the beach they are reached by).
        own_named = any(trail['named'] == sector_map for trail in trails) if sector_map else True
        for trail in trails:
            far = trail['points'][-1]

            def distance(sector):
                return min((metres(far, point) for marked_sector, point in marked if marked_sector == sector), default=None)
            reached = min(((metres(far, point), sector) for sector, point in marked), default=None)
            reached = reached[1] if reached and reached[0] <= TRAIL_END_METRES else None
            own_distance = distance(sector_map) if sector_map else None
            named_distance = distance(trail['named']) if trail['named'] else None
            if sector_map and not own_named and own_distance is not None and own_distance <= TRAIL_END_METRES:
                sector, basis = sector_map, 'own_map'
            elif trail['named'] and (named_distance is None or named_distance <= NAMED_REACH_METRES):
                sector, basis = trail['named'], 'name'
            elif reached:
                sector, basis = reached, 'marker'
            else:
                skipped.append({'map': found['id'], 'line': trail['index'], 'name': trail['name'],
                                'reason': 'named_place_not_reached' if trail['named'] else 'no_place_reached'})
                continue
            approaches.append({**trail, 'sector': sector, 'map': found['id'], 'mapName': found['name'], 'mapPlace': place,
                               'basis': basis, 'page': cited[0], 'link': cited[1]})
        # A sector's own map marking one parking says where to park for it.
        if place and places.places[place]['kind'] == 'SECTOR' and len(map_parkings) == 1:
            served.setdefault((place, id(map_parkings[0])), {'sector': place, 'parking': map_parkings[0], 'map': found['id'],
                              'mapName': found['name'], 'page': cited[0], 'link': cited[1], 'basis': 'own_map'})
    kept = []
    # One trail drawn on several of the guide's maps (a sector's and its area's) is one approach: the sector's
    # own map's drawing, else the most detailed. Copies share their name and one of their ends.
    for trail in sorted(approaches, key=lambda t: (t['mapPlace'] != t['sector'], -len(t['points']), t['map'], t['index'])):
        same = next((k for k in kept if k['sector'] == trail['sector'] and trail_key(k['name']) == trail_key(trail['name'])
                     and (metres(k['points'][0], trail['points'][0]) <= SAME_TRAIL_METRES
                          or metres(k['points'][-1], trail['points'][-1]) <= SAME_TRAIL_METRES)), None)
        if same:
            same.setdefault('copies', []).append((trail['map'], trail['index']))
            continue
        kept.append(trail)
        if trail['parking'] and trail['startsAtParking']:
            served.setdefault((trail['sector'], id(trail['parking'])), {'sector': trail['sector'], 'parking': trail['parking'],
                              'map': trail['map'], 'mapName': trail['mapName'], 'page': trail['page'], 'link': trail['link'],
                              'basis': 'trail', 'trail': trail['name']})
    kept.sort(key=lambda t: (t['sector'], t['map'], t['index']))
    # An area's map pinning several parkings that ties none of them to a sector says nothing of where to park for it:
    # the sector stays held, and says so (user, 2026-11-20: Penha's Biodiversidade, held with a visible note).
    untied = []
    for found in maps:
        place = own.get(found['id'])
        if not place or places.places[place]['kind'] == 'SECTOR':
            continue
        pins = [parking for parking in parkings if any(pin[0] == found['id'] for pin in parking['pins'])]
        if len(pins) < 2:
            continue
        for key, other in sorted(places.places.items()):
            if other['kind'] == 'SECTOR' and _under(places, key, place) and not any(s['sector'] == key for s in served.values()) \
                    and not any(u['sector'] == key for u in untied):
                untied.append({'sector': key, 'pins': len(pins), 'map': found['id'], 'mapName': found['name']})
    return {'parkings': sorted(served.values(), key=lambda s: (s['sector'], s['parking']['name'], s['map'])),
            'approaches': kept, 'skipped': skipped, 'untied': untied}


def owns(db, version):
    """Whether this module reads the version's linked maps for access.

    That is when the source's verified outline is adopted and its map links are read. The access
    reading then leaves drawn trails to this module."""
    from . import guide_outline, source_map_links
    found = source_map_links.receipt(db, version['id'])
    return bool(found and found.get('complete') and guide_outline.enabled(db, version['id'])
                and guide_outline.adopted(db, version['id']))


def outline_places(db, version):
    """The verified outline's places by entity key, with every name the outline gives them."""
    from . import guide_outline
    row = guide_outline.adopted(db, version['id'])
    if not row:
        return {}, None
    nodes = {node['id']: node for node in row['outline']['nodes']}
    bound = {r['node_id']: r for r in db.execute('SELECT node_id,entity_key,subject_id FROM guide_outline_nodes WHERE version_id=%s',
                                                 (version['id'],)).fetchall()}
    places = {}
    for node_id, node in nodes.items():
        entity = bound.get(node_id)
        if not entity:
            continue
        parent = bound.get(node['parentId']) if node.get('parentId') else None
        places[entity['entity_key']] = {'kind': node['kind'], 'name': node.get('name') or '', 'aliases': node.get('aliases') or [],
                                        'parent': parent['entity_key'] if parent else None, 'subject': str(entity['subject_id'])}
    return places, row['structure']


def _outline_sector(structure, subject):
    """The outline sector an earlier reading's access belongs to (as climb_work.outline_evidence maps it)."""
    nodes = structure['nodes']
    place = subject if subject in nodes else structure.get('legacyRocks', {}).get(subject) or structure['legacy'].get(subject)
    node = nodes.get(place) if place else None
    if node and node['kind'] in ROCKS:
        place, node = node['parentSubjectId'], nodes.get(node['parentSubjectId'])
    return place if node and node['kind'] == 'SECTOR' else None


def already_drawn(db, version, structure):
    """Trails the access reading already states with a drawn line: outline sector subject -> lines."""
    from .access_reading import RECIPE as READING
    drawn = {}
    for row in db.execute("""SELECT b.source_subject_id,f.value FROM facts f JOIN source_entity_bindings b ON b.entity_key=f.subject_key
            WHERE f.version_id=%s AND f.recipe=%s AND f.field='approach_route' AND NOT f.superseded AND NOT f.removed
            AND f.value->>'lineOrigin'='linked-map'""", (version['id'], READING)).fetchall():
        sector = _outline_sector(structure, str(row['source_subject_id']))
        line = ((row['value'] or {}).get('line') or {}).get('coordinates')
        if sector and line and len(line) >= 2:
            drawn.setdefault(sector, []).append(line)
    return drawn


def _same_line(a, b):
    ends = ((a[0], a[-1]), (a[-1], a[0]))
    return any(metres(x, b[0]) <= SAME_TRAIL_METRES and metres(y, b[-1]) <= SAME_TRAIL_METRES for x, y in ends)


def _quote(text):
    return '“' + (text or '').strip() + '”'


def _source(entry):
    page, link = entry['page'], entry['link']
    return (f"the guide's linked map {_quote(entry['mapName'])} ({link['href']}), linked as {_quote(link['text'] or 'map')} "
            f"from its page {_quote(page['title'])}" + (f" ({page['url']})" if page.get('url') else ''))


def citation(version_id, entry, feature):
    """Where the guide states it: the page, the link it carries and the map feature."""
    from .fact_revisions import wire_digest
    page, link = entry['page'], entry['link']
    locator = {'policy': RECIPE, 'target': 'linked-map:' + entry['map'], 'sourceUrl': page.get('url'), 'href': link['href'],
               'linkText': link['text'], 'mapId': entry['map'], 'mapName': entry['mapName'], 'feature': feature}
    text = f"{link['text'] or 'Map'} → {entry['mapName'].strip()}: {feature['name']}"
    return {'sourceDocumentId': str(version_id), 'pageId': page['pageId'], 'pageNumber': page['number'],
            'sourceText': text[:16000], 'imageUrl': None, 'locator': locator,
            'evidenceSha256': wire_digest({'policy': RECIPE, 'page': page['pageId'], 'href': link['href'], 'feature': feature})}


def wanted_facts(version_id, planned, drawn=None, sector_subjects=None):
    """(sector key, field, identity, value, citation) for everything the linked maps state."""
    wanted = []
    for entry in planned['parkings']:
        parking = entry['parking']
        how = (f"the trail {_quote(entry['trail'])} starts at it" if entry['basis'] == 'trail'
               else 'it is the one parking that map marks')
        feature = {'kind': 'parking', 'name': parking['name'], 'point': parking['point'], 'map': parking['map'], 'marker': parking['marker']}
        wanted.append((entry['sector'], 'served_by_parking', f"{entry['sector']}|parking|{parking['map']}|{parking['marker']}", {
            'schemaVersion': 1, 'parking': parking_value(parking),
            'evidence': f"The parking pin {_quote(parking['name'])} on {_source(entry)}; {how}."[:10000]},
            citation(version_id, entry, feature)))
    for entry in planned['approaches']:
        subject = (sector_subjects or {}).get(entry['sector'])
        if drawn and subject and any(_same_line(line, entry['points']) for line in drawn.get(subject, ())):
            continue  # The access reading already states this trail with its line; it is not stated twice.
        feature = {'kind': 'trail', 'name': entry['name'], 'map': entry['map'], 'line': entry['index'], 'basis': entry['basis'],
                   **({'branchOf': entry['branchOf']} if 'branchOf' in entry else {}),
                   **({'copies': [list(copy) for copy in entry['copies']]} if entry.get('copies') else {})}
        wanted.append((entry['sector'], 'approach_route', f"{entry['sector']}|trail|{entry['map']}|{entry['index']}", {
            'schemaVersion': 1, 'name': entry['name'][:240],
            'parking': parking_value(entry['parking']) if entry['parking'] else None,
            'directions': None, 'minutes': None, 'metres': None, 'steepnessStars': None, 'safetyStars': None,
            'line': {'type': 'LineString', 'coordinates': entry['points']}, 'lineOrigin': 'linked-map'},
            citation(version_id, entry, feature)))
    from .climbing_core import validate_claim
    for _sector, field, _identity, value, _citation in wanted:
        validate_claim('sector', field, value)
    return wanted


def _receipts(db, version):
    from . import linked_maps, source_map_links
    pages = source_map_links.receipt(db, version['id'])
    maps = db.execute('SELECT id,receipt FROM units WHERE version_id=%s AND input_key=%s AND receipt IS NOT NULL',
                      (version['id'], linked_maps.UNIT_VERSION)).fetchone()
    if not pages or not pages.get('complete') or not maps:
        return None, None
    return maps['receipt'].get('maps') or [], pages


def apply(db, version, eligible_subjects=None):
    """Keep the access the guide's linked maps draw current, and deliver what changed.

    With eligible_subjects (a branch pass while the source is still being read), only those sectors
    are written or withdrawn."""
    from . import fact_revisions
    from .db import stable_id
    from .place_positions import _approved, _subject, deliver
    if not owns(db, version):
        return []
    maps, pages = _receipts(db, version)
    if maps is None:
        return []
    places, structure = outline_places(db, version)
    from .access_reading import _believed_maps
    planned = plan(maps, pages['pages'], places, [found['id'] for found in _believed_maps(db, version['id'])],
                   addressed_maps(db, version, maps, pages['pages']))
    if eligible_subjects is None:
        record_untied(db, version, planned['untied'], places)
    subjects = {key: place['subject'] for key, place in places.items()}
    wanted = wanted_facts(version['id'], planned, already_drawn(db, version, structure), subjects)
    unit_id, source = pages['unitId'], str(version['source_id'])
    keep, written = set(), []
    for sector_key, field, identity, value, cited in wanted:
        if eligible_subjects is not None and sector_key not in eligible_subjects:
            continue
        if not _approved(db, version['id'], sector_key):
            continue
        subject = _subject(db, sector_key)
        if not subject:
            continue
        identifier = stable_id(version['id'], sector_key, RECIPE, field, identity)
        keep.add(str(identifier))
        observation = fact_revisions.observation_id(db, source, str(subject['source_subject_id']), f'map-access:{field}:{identity}')
        found = db.execute('SELECT * FROM facts WHERE id=%s', (identifier,)).fetchone()
        if not found:
            db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,citation,
                fact_sha256,evidence_sha256,uncertain,verification_note,ready,recipe) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,false,%s,true,%s)''',
                (identifier, version['id'], cited['pageId'], unit_id, sector_key, subject['kind'], subject['name'], field, Jsonb(value),
                 Jsonb(cited), stable_id(identifier, 'draft').replace('-', '') * 2, cited['evidenceSha256'], NOTE, RECIPE))
            found = db.execute('SELECT * FROM facts WHERE id=%s', (identifier,)).fetchone()
            fact_revisions.materialize(db, found, subject_id=str(subject['source_subject_id']), observation=str(observation), visibility='MEMBERS')
            written.append(identifier)
        elif found['value'] != value or found['removed'] or found['citation'] != cited:
            db.execute('UPDATE facts SET value=%s,citation=%s,evidence_sha256=%s,removed=false WHERE id=%s',
                       (Jsonb(value), Jsonb(cited), cited['evidenceSha256'], identifier))
            found = db.execute('SELECT * FROM facts WHERE id=%s', (identifier,)).fetchone()
            fact_revisions.materialize(db, found, subject_id=str(subject['source_subject_id']), observation=str(observation),
                                       visibility='MEMBERS', successor=True)
            written.append(identifier)
    for fact in db.execute('''SELECT f.*,r.observation_id FROM facts f JOIN source_fact_revisions r ON r.id=f.delivery_revision_id
            WHERE f.version_id=%s AND f.recipe=%s AND NOT f.removed AND NOT f.superseded AND NOT f.id=ANY(%s::uuid[])
            AND (%s::text[] IS NULL OR f.subject_key=ANY(%s::text[]))''',
            (version['id'], RECIPE, sorted(keep), *([sorted(eligible_subjects)] * 2 if eligible_subjects is not None else [None, None]))).fetchall():
        subject = _subject(db, fact['subject_key'])
        db.execute('UPDATE facts SET removed=true,verification_note=%s WHERE id=%s', (GONE, fact['id']))
        fact_revisions.materialize(db, {**fact, 'removed': True, 'verification_note': GONE}, subject_id=str(subject['source_subject_id']),
                                   observation=str(fact['observation_id']), visibility='MEMBERS', successor=True, reason=GONE)
        written.append(fact['id'])
    pending = db.execute("""SELECT f.* FROM facts f WHERE f.version_id=%s AND f.recipe=%s AND f.ready AND NOT f.superseded
        AND f.delivery_revision_id IS NOT NULL AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id AND d.fact_sha256=f.fact_sha256)
        ORDER BY f.id LIMIT 200""", (version['id'], RECIPE)).fetchall()
    deliver(db, version, pending, REASON)
    return written


UNTIED = 'access.map_parkings_untied'


def record_untied(db, version, untied, places):
    """Keep the version's untied sectors (by outline subject) as one audited statement; when it changes, the climbs held
    for a parking are judged again, so they say it."""
    from .db import audit
    value = sorted(({'subject': places[u['sector']]['subject'], 'pins': u['pins'], 'map': u['map'], 'mapName': u['mapName']}
                    for u in untied if places.get(u['sector'], {}).get('subject')), key=lambda u: (u['subject'], u['map']))
    if value == untied_sectors(db, version['id'], raw=True):
        return False
    audit(db, None, UNTIED, version['id'], {'policy': RECIPE, 'untied': value})
    db.execute('''UPDATE climb_work SET generation=generation+1,updated_at=now() WHERE version_id=%s
        AND state NOT IN ('imported','withdrawn','superseded')
        AND EXISTS(SELECT 1 FROM jsonb_array_elements_text(blocker) code WHERE code LIKE 'sector\\_access\\_incomplete:%%parking%%')''',
        (version['id'],))
    return True


def untied_sectors(db, version_id, raw=False):
    """The latest untied statement: outline subject -> its entry (raw: the stored list)."""
    row = db.execute('SELECT details FROM audit WHERE resource_id=%s AND action=%s ORDER BY created_at DESC LIMIT 1',
                     (version_id, UNTIED)).fetchone()
    value = ((row or {}).get('details') or {}).get('untied') or []
    return value if raw else {entry['subject']: entry for entry in value}


def untied_note(db, version, candidate):
    """A climb held for its sector's parking whose area's map pins several and ties none to the sector says so:
    sector_parking_untied:<pins>:<sector>. It stays held; the note says why."""
    access = candidate.get('access') or {}
    held = [code for code in candidate.get('errors', []) if code.startswith('sector_access_incomplete:')
            and 'parking' in code.split(':')[1].split(',')]
    if not held:
        return None
    sector = next((r for r in candidate.get('records', []) if r['id'] == access.get('sectorId')), None)
    subjects = [s['subjectId'] for s in ((sector or {}).get('fields') or {}).get('sources') or ()]
    untied = untied_sectors(db, version['id'])
    entry = next((untied[s] for s in subjects if s in untied), None)
    if not entry:
        return None
    code = f"sector_parking_untied:{entry['pins']}:{sector['id']}"
    candidate['errors'] = sorted({*candidate['errors'], code})
    return code


def due(db, version_id):
    """The map-link readings a version still needs (its QR chunks, then the reading itself)."""
    from . import source_map_links
    return source_map_links.due(db, version_id)
