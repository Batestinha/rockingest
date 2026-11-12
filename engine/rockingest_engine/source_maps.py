"""The guide's own maps of each place, for its Overview: the cropped figure, with the full printed page beside it.

User request and decisions 2026-11-10 (plan: ~/plans/source-maps-on-overview.md): a sector shows the original sketch
maps of that sector, an area those of that area; each place only its own maps; their visibility follows the place.

Calibrated map pages and their original neighbours are inventoried for explicit ownership, entire figure bounds,
printed pagination and drawing continuity. Publish each fully accounted-for page group independently, retaining
older images on unresolved groups. The
wire contract allows three complete figures per place, after spread assembly and deduplication. Full original
pages remain available alongside the figure crop. Legacy marker selection remains solely for retained adoptions.

Each place's set goes to RockDB (rockingest.source-map.v1, agreed with sidecar-94) as one delivery that replaces
the previous one. A new revision is made only when the set's content changes; a place that loses its maps sends an
empty set. Nothing is delivered for a place the owner does not hold.
"""
import base64
import hashlib
import io
import os

import httpx
from psycopg.types.json import Jsonb

from . import blobs
from .db import audit, connect, stable_id

CONTRACT = 'rockingest.source-map.v1'
PUBLICATION_RECIPE = 'source-map-publication-v3'
MAPS_PER_PLACE = 3
SECTOR_MINIMUM_MARKERS = 2
MARGIN = 0.08  # of the page, around the place's markers
RENDER_LONG_SIDE = 2400  # pixels of the full-page render
JPEG_QUALITY = 88
BATCH = 2
# RockDB's intake (sidecar-94, migration 051) and the owner's CATALOG media provider are live (2026-11-10).
DELIVERY_ENABLED = True
KINDS = {'sector': 'SECTOR', 'area': 'AREA'}


def _box(points):
    xs, ys = [p['x'] for p in points], [p['y'] for p in points]
    return min(xs), min(ys), max(xs), max(ys)


def crop_of(boxes, margin=MARGIN):
    """[x, y, w, h] in page fractions around the given marker boxes, or None without any."""
    boxes = [box for box in boxes if box]
    if not boxes:
        return None
    left, top = max(0.0, min(b[0] for b in boxes) - margin), max(0.0, min(b[1] for b in boxes) - margin)
    right, bottom = min(1.0, max(b[2] for b in boxes) + margin), min(1.0, max(b[3] for b in boxes) + margin)
    if right - left <= 0 or bottom - top <= 0:
        return None
    return [round(left, 4), round(top, 4), round(right - left, 4), round(bottom - top, 4)]


def _markers(db, version_id):
    """Each map marker on a page read as a map: (page id, page number, the marked entity, its kind, its parent, box)."""
    return db.execute("""SELECT m.page_id,p.number,e.key,e.kind,e.parent_key,m.value#>'{geometry,points}' AS points
        FROM facts m JOIN entities e ON e.key=m.subject_key JOIN pages p ON p.id=m.page_id
        JOIN source_map_calibrations c ON c.page_id=m.page_id AND coalesce((c.calibration->>'isMap')::boolean,false)
        WHERE m.version_id=%s AND m.field='map_position' AND m.subject_kind IN ('boulder','sector') AND NOT m.superseded AND NOT m.removed
        AND e.kind IN ('boulder','sector') AND (e.kind<>'boulder' OR m.value->>'label'=e.source_label)""", (version_id,)).fetchall()


def select(markers, places):
    """{place key: [{page_id, page, markers, crop}]} for each sector and area in `places` ({key: kind})."""
    by_place = {}
    for row in markers:
        parent = row['parent_key']
        if parent not in places:
            continue
        points = row['points'] or []
        entry = by_place.setdefault(parent, {}).setdefault(row['page_id'], {'page_id': row['page_id'], 'page': row['number'],
                                                                             'own': {}, 'sectors': {}})
        (entry['sectors'] if row['kind'] == 'sector' else entry['own'])[row['key']] = _box(points) if points else None
    chosen = {}
    for place, pages in by_place.items():
        kind = places[place]
        candidates = []
        for entry in pages.values():
            if kind == 'area' and entry['sectors']:
                marks, rank = entry['sectors'], (1, len(entry['sectors']))
            elif len(entry['own']) >= SECTOR_MINIMUM_MARKERS:
                marks, rank = entry['own'], (0, len(entry['own']))
            else:
                continue
            candidates.append((rank, -entry['page'], {'page_id': entry['page_id'], 'page': entry['page'], 'markers': len(marks),
                                                       'crop': crop_of(list(marks.values()))}))
        if kind == 'area' and any(rank[0] for rank, _, _ in candidates):
            candidates = [item for item in candidates if item[0][0]]  # its sectors' locator map before its own boulders
        candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
        if candidates:
            chosen[place] = [item[2] for item in candidates[:MAPS_PER_PLACE]]
    return chosen


def map_pages(version_id, meta):
    """Recover a retained render's exact footprint from its content-bound identity.

    Render identities bind a single page or adjacent pair to the original pixels.
    This also works for older renders without changing their sealed blob records.
    An unknown identity is preserved, never guessed from an image's aspect ratio.
    """
    number = meta['page']
    candidates = [[number], [number, number + 1]]
    sha = (meta['cropped'] or meta['full'])['imageSha256']
    for pages in candidates:
        if (isinstance(pages, list) and pages and all(type(page) is int and page > 0 for page in pages)
                and pages == sorted(set(pages)) and pages[0] == number
                and stable_id(version_id, 'source-map', '-'.join(map(str, pages)), sha) == meta['mapId']):
            return set(pages)
    return None


def reconcile(version_id, inventory, current, adopted=()):
    """Replace resolved page groups, including stale ownership, without losing unread maps."""
    chosen = inventory['places']
    if inventory['complete']:
        return {key: {'maps': maps} for key, maps in chosen.items()}
    complete = set(inventory['completePages'])
    preserve = set(adopted)
    retained, groups, blocked = {}, [], set()
    for key, row in current.items():
        if key in preserve:
            continue
        entries = []
        for meta, image in zip(row['payload']['maps'], row['images'], strict=True):
            pages = map_pages(version_id, meta)
            if pages is None:
                preserve.add(key)
                break
            entries.append((pages, {'page': meta['page'], 'retained': {'map': meta, 'images': image}}))
        if key in preserve:
            continue
        retained[key] = entries
        groups.extend(pages for pages, _ in entries)
        for pages, _ in entries:
            if not pages <= complete:
                blocked.update(pages)
    groups.extend(set(figure['spread']['pages']) for maps in chosen.values() for figure in maps)
    # Never replace one half of a retained spread while its other half is held.
    while True:
        connected = blocked | {page for pages in groups if pages & blocked for page in pages}
        if connected == blocked:
            break
        blocked = connected
    complete -= blocked
    result = {}
    for key in set(chosen) | set(current):
        if key in preserve:
            result[key] = {'maps': [], 'preserve': True}
            continue
        maps = [figure for figure in chosen.get(key, []) if set(figure['spread']['pages']) <= complete]
        old = [figure for pages, figure in retained.get(key, []) if not pages <= complete]
        if not maps and key in current and len(old) == len(current[key]['payload']['maps']):
            result[key] = {'maps': [], 'preserve': True}
            continue
        # The wire contract allows three figures. Do not evict an unresolved
        # original merely to make room during a partial replacement.
        result[key] = ({'maps': [], 'preserve': True} if old and len(maps) + len(old) > MAPS_PER_PLACE
                       else {'maps': maps + old})
    return result


def plan(db, version):
    """Reconcile verified page groups; marker ancestry is not map ownership."""
    places = {row['key']: row['kind'] for row in db.execute(
        "SELECT key,kind FROM entities WHERE version_id=%s AND kind IN ('sector','area')", (version['id'],)).fetchall()}
    adopted = [row['key'] for row in db.execute("""SELECT DISTINCT details#>>'{binding,subjectKey}' AS key FROM audit
        WHERE resource_id=%s AND action='source.map_spread_adopted'""", (version['id'],)).fetchall()]
    if adopted:
        from . import source_map_adoption, source_map_spreads
        legacy = select(_markers(db, version['id']), {key: places[key] for key in adopted if key in places})
        source_map_adoption.load_overrides(db, version['id'], legacy,
                                          source_map_spreads.contexts(db, version['id'], legacy))
    from .source_map_figures import publication
    inventory = publication(db, version['id'])
    current = {row['subject_key']: row for row in db.execute("""SELECT DISTINCT ON (subject_key) * FROM source_maps
        WHERE version_id=%s ORDER BY subject_key,revision DESC""", (version['id'],)).fetchall()}
    chosen = reconcile(version['id'], inventory, current, adopted)
    subjects = {row['entity_key']: str(row['source_subject_id']) for row in db.execute(
        'SELECT entity_key,source_subject_id FROM source_entity_bindings WHERE entity_key=ANY(%s)', (list(places),)).fetchall()}
    result = {key: {**place, 'kind': places.get(key),
                   'subject': subjects.get(key) or (current[key]['payload']['sourceSubjectId'] if key in current else None),
                   'maps': sorted(place['maps'], key=lambda m: (m['page'], repr(m.get('spread', {}).get('crops'))))[:MAPS_PER_PLACE]}
              for key, place in chosen.items()}
    # Exact reviewed adoptions have their own successor proof. Ordinary upkeep
    # must not replace or withdraw those sets when its inventory recipe changes.
    for key in adopted:
        result[key] = {'kind': places.get(key), 'subject': subjects.get(key), 'maps': [], 'preserve': True}
    return result


def held(db, version_id, key):
    """Whether Rockexplorer holds the place: one of its current statements was delivered."""
    return bool(db.execute("""SELECT 1 FROM facts f WHERE f.version_id=%s AND f.subject_key=%s AND NOT f.removed AND NOT f.superseded
        AND EXISTS(SELECT 1 FROM decisions d WHERE d.fact_id=f.id AND d.fact_sha256=f.fact_sha256 AND d.decision='approved') LIMIT 1""",
                           (version_id, key)).fetchone())


def _render(document, number):
    from PIL import Image
    page = document[number - 1]
    try:
        width, height = page.get_size()
        bitmap = page.render(scale=RENDER_LONG_SIDE / max(width, height))
        try:
            return bitmap.to_pil().convert('RGB')
        finally:
            bitmap.close()
    finally:
        page.close()


def _jpeg(image):
    buffer = io.BytesIO()
    image.save(buffer, 'JPEG', quality=JPEG_QUALITY, optimize=True)
    data = buffer.getvalue()
    return {'imageSha256': hashlib.sha256(data).hexdigest(), 'mimeType': 'image/jpeg', 'width': image.width, 'height': image.height}, data


def spread_crop(pages, sizes, crops):
    """Page-fraction figure boxes in the coordinates of a same-scale, left-to-right spread."""
    width, height = sum(sizes[page][0] for page in pages), max(sizes[page][1] for page in pages)
    boxes, offset = [], 0
    for page in pages:
        page_width, page_height = sizes[page]
        crop = crops.get(str(page))
        if crop is None:
            # Never lose an unlocated half by cropping to markers from the other page.
            crop = [0, 0, 1, 1]
        x, y, w, h = crop
        boxes.append(((offset + x * page_width) / width, y * page_height / height,
                      (offset + (x + w) * page_width) / width, (y + h) * page_height / height))
        offset += page_width
    return crop_of(boxes, margin=0)


def render_map(document, chosen, cache=None):
    """One page or an evidence-backed spread, with identical scale on both halves."""
    from PIL import Image
    spread = chosen.get('spread') or {'pages': [chosen['page']], 'crops': {str(chosen['page']): chosen['crop']}}
    pages = spread['pages']
    cache_key = (tuple(pages), bool(spread.get('fullPagePresentation')), spread.get('classification'))
    if cache and cache.get('key') == cache_key:
        if cache.get('layout'):
            spread['presentationLayout'] = cache['layout']
        crop = (spread['crops'].get(str(pages[0])) if len(pages) == 1 else
                spread_crop(pages, cache['sizes'], spread['crops']))
        return cache['full'], None if spread.get('fullPagePresentation') else crop
    if cache and cache.get('full') is not None:
        cache.pop('full').close()
    if len(pages) == 1:
        full = _render(document, pages[0])
        if cache is not None:
            cache.update(key=cache_key, full=full, sizes={pages[0]: full.size}, layout=None)
        return full, None if spread.get('fullPagePresentation') else spread['crops'].get(str(pages[0]))
    sizes = {}
    for number in pages:
        page = document[number - 1]
        try:
            sizes[number] = page.get_size()
        finally:
            page.close()
    scale = RENDER_LONG_SIDE / max(max(size) for size in sizes.values())
    rendered = []
    try:
        for number in pages:
            page = document[number - 1]
            try:
                bitmap = page.render(scale=scale)
                try:
                    rendered.append(bitmap.to_pil().convert('RGB'))
                finally:
                    bitmap.close()
            finally:
                page.close()
        pixels = {number: image.size for number, image in zip(pages, rendered, strict=True)}
        if spread.get('fullPagePresentation'):
            from .guide_map_layout import assemble
            full, layout = assemble(rendered, continuous=spread.get('classification') == 'SPLIT')
            spread['presentationLayout'] = layout
            if cache is not None:
                cache.update(key=cache_key, full=full, sizes=pixels, layout=layout)
            return full, None
        full = Image.new('RGB', (sum(image.width for image in rendered), max(image.height for image in rendered)), 'white')
        offset = 0
        for image in rendered:
            full.paste(image, (offset, 0))
            offset += image.width
        if cache is not None:
            cache.update(key=cache_key, full=full, sizes=pixels, layout=None)
        return full, None if spread.get('fullPagePresentation') else spread_crop(pages, pixels, spread['crops'])
    finally:
        for image in rendered:
            image.close()


def citation(title, chosen):
    spread = chosen.get('spread') or {}
    pages = spread.get('printedPages') or spread.get('pages') or [chosen['page']]
    # A file index is never represented as a printed page label, even for one page.
    pdf = '' if spread.get('printedPages') else 'PDF '
    label = f'p. {pages[0]}' if len(pages) == 1 else f'pp. {pages[0]}–{pages[-1]}'
    return f'{title}, {pdf}{label} (original guide map)'[:2000]


def build(db, version, planned):
    """Render and store each held place's set; returns how many sets got a new revision."""
    import pypdfium2
    title = db.execute('SELECT display_name FROM sources WHERE id=%s', (version['source_id'],)).fetchone()['display_name']
    current = {row['subject_key']: row for row in db.execute("""SELECT DISTINCT ON (subject_key) * FROM source_maps WHERE version_id=%s
        ORDER BY subject_key,revision DESC""", (version['id'],)).fetchall()}
    document = pypdfium2.PdfDocument(blobs.path(version['original_blob']))
    made, render_cache = 0, {}
    try:
        for key in sorted(set(planned) | set(current)):
            place = planned.get(key) or {'kind': None, 'subject': current[key]['payload']['sourceSubjectId'], 'maps': []}
            if place.get('preserve'):
                continue
            if not place['subject'] or not held(db, version['id'], key):
                continue
            maps, image_data = [], []
            for chosen in place['maps']:
                if 'retained' in chosen:
                    maps.append(chosen['retained']['map'])
                    image_data.append(chosen['retained'])
                    continue
                full, crop = render_map(document, chosen, render_cache)
                meta_full, data_full = _jpeg(full)
                meta_crop, data_crop = None, None
                if crop:
                    x, y, w, h = crop
                    cropped = full.crop((round(x * full.width), round(y * full.height), round((x + w) * full.width), round((y + h) * full.height)))
                    try:
                        meta_crop, data_crop = _jpeg(cropped)
                    finally:
                        cropped.close()
                page_key = '-'.join(str(n) for n in chosen.get('spread', {}).get('pages', [chosen['page']]))
                map_id = stable_id(version['id'], 'source-map', page_key, meta_crop['imageSha256'] if meta_crop else meta_full['imageSha256'])
                maps.append({'mapId': map_id, 'page': chosen['page'], 'citation': citation(title, chosen),
                             'crop': crop, 'markers': chosen['markers'], 'full': meta_full, 'cropped': meta_crop})
                image_data.append({'full': data_full, 'cropped': data_crop})
            content = hashlib.sha256(repr([(m['mapId'], m['crop'], m['full']['imageSha256']) for m in maps]).encode()).hexdigest()
            previous = current.get(key)
            if previous and previous['content_sha256'] == content and (
                    [m['citation'] for m in previous['payload']['maps']] == [m['citation'] for m in maps]):
                continue
            if not previous and not maps:
                continue
            images = [item['images'] if 'images' in item else {
                'full': blobs.put(item['full']), 'cropped': blobs.put(item['cropped']) if item['cropped'] else None}
                for item in image_data]
            revision = (previous['revision'] + 1) if previous else 1
            kind = KINDS.get(place['kind']) or (previous['payload']['subjectKind'] if previous else 'SECTOR')
            payload = {'schemaVersion': 1, 'contract': CONTRACT, 'sourceId': str(version['source_id']), 'sourceDocumentId': str(version['id']),
                       'sourceSubjectId': place['subject'], 'subjectKind': kind, 'revision': revision, 'maps': maps}
            db.execute("""INSERT INTO source_maps(id,version_id,subject_key,revision,content_sha256,payload,images)
                VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                       (stable_id(version['id'], 'source-maps', key, str(revision)), version['id'], key, revision, content, Jsonb(payload), Jsonb(images)))
            made += 1
    finally:
        if render_cache.get('full') is not None:
            render_cache['full'].close()
        document.close()
    return made


def lock_version(db, version_id):
    """Shared with exact reviewed adoption; never locks unrelated source versions."""
    db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('source-maps:' + str(version_id),))


def input_digest(db, version_id):
    from .source_map_figures import RECIPE
    return db.execute("""SELECT md5(concat_ws('/', %s::text, markers.sha,
            (SELECT string_agg(u.input_key||u.receipt::text,',' ORDER BY u.input_key) FROM units u
             WHERE u.version_id=%s AND u.input->>'stage' IN ('source_map_spread','source_map_inventory') AND u.receipt IS NOT NULL),
            (SELECT string_agg(a.details->>'planSha256',',' ORDER BY a.id) FROM audit a
             WHERE a.resource_id=%s AND a.action='source.map_spread_adopted'),
            (SELECT string_agg(c.page_id::text||coalesce(c.calibration->>'isMap','false'),',' ORDER BY c.page_id)
             FROM source_map_calibrations c WHERE c.version_id=%s),
            (SELECT string_agg(concat_ws(':',e.key,e.kind,e.name,e.parent_key,e.source_label),',' ORDER BY e.key)
             FROM entities e WHERE e.version_id=%s AND e.kind IN ('area','sector','boulder')),
            (SELECT string_agg(concat_ws(':',p.id,p.sha256,p.image_blob,p.width,p.height),',' ORDER BY p.id)
             FROM pages p WHERE p.version_id=%s),
            (SELECT string_agg(concat_ws(':',d.id,d.decision,d.fact_sha256),',' ORDER BY d.id)
             FROM decisions d JOIN facts f ON f.id=d.fact_id WHERE f.version_id=%s AND f.subject_kind IN ('area','sector')),
            (SELECT string_agg(b::text,',' ORDER BY b.entity_key) FROM source_entity_bindings b
             JOIN entities e ON e.key=b.entity_key WHERE e.version_id=%s))) AS sha
             FROM (SELECT string_agg(m.id::text||m.fact_sha256||coalesce(e.parent_key,''),',' ORDER BY m.id) AS sha
             FROM facts m JOIN entities e ON e.key=m.subject_key WHERE m.version_id=%s AND m.field='map_position' AND NOT m.superseded AND NOT m.removed) markers""",
                      (RECIPE + ':' + PUBLICATION_RECIPE, *([version_id] * 8))).fetchone()['sha']


def maintain(db):
    """Plan one finished version per pass whose map readings changed since its last plan."""
    for version in db.execute("""SELECT v.* FROM versions v JOIN sources s ON s.id=v.source_id
            WHERE v.current AND s.retired_at IS NULL AND s.kind='file'
            AND coalesce(s.auto_publish,s.kind='file') ORDER BY v.id""").fetchall():
        inputs = input_digest(db, version['id'])
        if not inputs:
            continue
        seen = db.execute('SELECT inputs_sha FROM source_map_plans WHERE version_id=%s', (version['id'],)).fetchone()
        if seen and seen['inputs_sha'] == inputs:
            continue
        lock_version(db, version['id'])
        # A reviewed adoption may have finished while this pass waited for its lock.
        inputs = input_digest(db, version['id'])
        seen = db.execute('SELECT inputs_sha FROM source_map_plans WHERE version_id=%s', (version['id'],)).fetchone()
        if seen and seen['inputs_sha'] == inputs:
            continue
        try:
            with db.transaction():
                planned = plan(db, version)
                if planned is None:
                    continue
                made = build(db, version, planned)
                detail = {'sets': made, 'classifications': [dict(place=key, **chosen['spread'])
                          for key, place in planned.items() for chosen in place['maps'] if 'spread' in chosen],
                          'retainedMaps': [chosen['retained']['map']['mapId']
                          for place in planned.values() for chosen in place['maps'] if 'retained' in chosen]}
        except Exception as error:
            # Do not acknowledge failed inputs: normal upkeep must retry them.
            audit(db, None, 'source.maps_plan_failed', version['source_id'], {'failed': type(error).__name__})
            continue
        db.execute("""INSERT INTO source_map_plans(version_id,inputs_sha,planned_at) VALUES(%s,%s,now())
            ON CONFLICT (version_id) DO UPDATE SET inputs_sha=excluded.inputs_sha,planned_at=now()""", (version['id'], inputs))
        audit(db, None, 'source.maps_planned', version['source_id'], detail)
        return made
    return None


class SourceMapRejected(RuntimeError):
    def __init__(self, status):
        self.status = status
        super().__init__(f'rockdb_{status}')


def send_set(row, send=None, *, before_send=None):
    """The existing source-map contract for one exact row, outside a DB transaction."""
    body = dict(row['payload'], maps=[])
    for meta, image in zip(row['payload']['maps'], row['images'], strict=True):
        item = {**meta, 'full': {**meta['full'], 'imageBase64': base64.b64encode(blobs.read(image['full'])).decode()}}
        if meta['cropped']:
            item['cropped'] = {**meta['cropped'], 'imageBase64': base64.b64encode(blobs.read(image['cropped'])).decode()}
        body['maps'].append(item)
    if before_send:
        before_send()
    if send:
        return send(body)
    origin, token_file = os.environ.get('ROCKDB_APPROVED_DELIVERY_ORIGIN'), os.environ.get('ROCKDB_APPROVED_DELIVERY_TOKEN_FILE')
    if not (DELIVERY_ENABLED and origin and token_file):
        raise RuntimeError('source_map_delivery_disabled')
    with open(token_file) as handle:
        token = handle.read().strip()
    response = httpx.post(origin + '/v2/catalog/source-maps', headers={'authorization': 'Bearer ' + token}, json=body,
                          timeout=120, follow_redirects=False)
    if response.status_code in (400, 409, 413):
        raise SourceMapRejected(response.status_code)
    response.raise_for_status()
    return response.json()


def deliver_pending(send=None):
    """Send ordinary waiting sets, with no transaction held over the network.

    Adoption lineage stays held even when ordinary maintenance creates a later
    revision. source_map_adoption.preview_delivery reviews that exact successor
    before its scoped sender can deliver it with a fresh external owner proof.
    """
    origin, token_file = os.environ.get('ROCKDB_APPROVED_DELIVERY_ORIGIN'), os.environ.get('ROCKDB_APPROVED_DELIVERY_TOKEN_FILE')
    if send is None and not (DELIVERY_ENABLED and origin and token_file):
        return 0
    with connect() as db:
        rows = db.execute("""SELECT s.* FROM source_maps s JOIN versions v ON v.id=s.version_id
            JOIN sources source ON source.id=v.source_id
            WHERE s.state='pending' AND (s.retry_at IS NULL OR s.retry_at<=now())
            AND v.current AND source.retired_at IS NULL AND coalesce(source.auto_publish,source.kind='file')
            AND NOT EXISTS(SELECT 1 FROM source_maps n WHERE n.version_id=s.version_id AND n.subject_key=s.subject_key AND n.revision>s.revision)
            AND NOT EXISTS(SELECT 1 FROM audit a WHERE a.resource_id=s.version_id AND a.action='source.map_spread_adopted'
                AND a.details#>>'{binding,subjectKey}'=s.subject_key)
            ORDER BY s.created_at LIMIT %s""", (BATCH,)).fetchall()
    sent = 0
    for row in rows:
        try:
            send_set(row, send, before_send=lambda: check_delivery_policy(row))
        except SourceMapRejected as error:
            with connect() as db:
                db.execute("UPDATE source_maps SET state='failed',error_code=%s,attempts=attempts+1 WHERE id=%s",
                           (f'rockdb_{error.status}', row['id']))
            continue
        except Exception as error:
            with connect() as db:
                db.execute("""UPDATE source_maps SET attempts=attempts+1,error_code=%s,
                    retry_at=now()+least(interval '6 hours',interval '5 minutes'*power(2,attempts)) WHERE id=%s""", (type(error).__name__[:100], row['id']))
            continue
        with connect() as db:
            db.execute("""UPDATE source_maps SET state=CASE WHEN id=%s THEN 'delivered' ELSE 'superseded' END,
                delivered_at=CASE WHEN id=%s THEN now() ELSE delivered_at END,error_code=NULL
                WHERE version_id=%s AND subject_key=%s AND state='pending' AND revision<=%s""",
                       (row['id'], row['id'], row['version_id'], row['subject_key'], row['revision']))
        sent += 1
    return sent


def check_delivery_policy(row):
    """Recheck current approval and source holds after image loading, before HTTP."""
    with connect() as db:
        allowed = db.execute("""SELECT 1 FROM versions v JOIN sources s ON s.id=v.source_id
            WHERE v.id=%s AND v.current AND s.retired_at IS NULL AND coalesce(s.auto_publish,s.kind='file')""",
            (row['version_id'],)).fetchone()
        if not allowed or not held(db, row['version_id'], row['subject_key']):
            raise RuntimeError('source_map_publication_held')
