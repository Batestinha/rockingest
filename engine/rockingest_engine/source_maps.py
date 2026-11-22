"""Prepare every applicable original guide map for RockSuite Climb delivery.

Sector, area and region maps retain their source ownership, full original pages,
figure crops and verified spread layout. Web images remain independent originals.
Each asset is staged individually. Publication retains the previous complete set until the replacement is ready.
These internal sets are staged as immutable assets and travel with a climb's
connected context. The former parent-only publication endpoint remains retired.
"""
import hashlib
import io
import json

from psycopg.types.json import Jsonb

from . import blobs
from .operation_modes import unattended_sql
from .db import audit, connect, stable_id

CONTRACT = 'rockingest.source-map.v1'
PUBLICATION_RECIPE = 'source-map-publication-v5'
SECTOR_MINIMUM_MARKERS = 2
MARGIN = 0.08  # of the page, around the place's markers
PDF_RENDER_SCALE = 3  # one scale for the entire document, 216 dpi in PDF page units
JPEG_QUALITY = 88
KINDS = {'sector': 'SECTOR', 'area': 'AREA', 'region': 'REGION'}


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
            chosen[place] = [item[2] for item in candidates]
    return chosen


def map_pages(version_id, meta):
    """Recover a retained render's exact footprint from its content-bound identity.

    Render identities bind a single page or adjacent pair to the original pixels.
    This also works for older renders without changing their sealed blob records.
    An unknown identity is preserved, never guessed from an image's aspect ratio.
    """
    number = meta['page']
    candidates = [meta.get('pages'), [number], [number, number + 1]]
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
    # Once a complete edition exists the reader must never see a hybrid of two
    # sets. A newly resolved place can still appear during first ingestion.
    complete = set(inventory['completePages'])
    held_pages = set()
    for row in current.values():
        for meta in row['payload']['maps']:
            pages = map_pages(version_id, meta)
            if pages and not pages <= complete:
                held_pages.update(pages)
    return {key: ({'maps': [], 'preserve': True} if key in current or key in adopted else
                  {'maps': [m for m in chosen.get(key, []) if set(m['spread']['pages']) <= complete
                            and not held_pages.intersection(m['spread']['pages'])]})
            for key in set(chosen) | set(current)}


def plan(db, version):
    """Reconcile verified page groups; marker ancestry is not map ownership."""
    places = {row['key']: row['kind'] for row in db.execute(
        "SELECT key,kind FROM entities WHERE version_id=%s AND kind IN ('sector','area','region')", (version['id'],)).fetchall()}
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
    def order(figure):
        page = figure['page']
        spread = figure.get('spread', {})
        box = spread.get('crops', {}).get(str(page)) or [0, 0]
        return page, box[1], box[0]
    result = {key: {**place, 'kind': places.get(key),
                   'subject': subjects.get(key) or (current[key]['payload']['sourceSubjectId'] if key in current else None),
                   'maps': sorted(place['maps'], key=order)}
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
    if isinstance(document,dict):
        with Image.open(io.BytesIO(blobs.read(document[number]['image_blob']))) as original:
            if original.width*original.height>80_000_000:raise ValueError('source_map_pixel_bound')
            image=original.convert('RGB')
        return image
    page = document[number - 1]
    try:
        width, height = page.get_size()
        if width*height*PDF_RENDER_SCALE**2 > 80_000_000: raise ValueError('source_map_pixel_bound')
        bitmap = page.render(scale=PDF_RENDER_SCALE)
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
    if isinstance(document,dict):
        raise ValueError('web_map_spread_requires_original_document')
    sizes = {}
    for number in pages:
        page = document[number - 1]
        try:
            sizes[number] = page.get_size()
        finally:
            page.close()
    scale = PDF_RENDER_SCALE
    if sum(size[0] for size in sizes.values())*max(size[1] for size in sizes.values())*scale**2 > 80_000_000:
        raise ValueError('source_map_spread_pixel_bound')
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


def build(db, version, planned, *, only=None):
    """Render and store each held place's set; returns how many sets got a new revision."""
    import pypdfium2
    source = db.execute('SELECT display_name,kind FROM sources WHERE id=%s', (version['source_id'],)).fetchone()
    title=source['display_name']
    current = {row['subject_key']: row for row in db.execute("""SELECT DISTINCT ON (subject_key) * FROM source_maps WHERE version_id=%s
        ORDER BY subject_key,revision DESC""", (version['id'],)).fetchall()}
    document = pypdfium2.PdfDocument(blobs.path(version['original_blob'])) if version['media_type']=='application/pdf' else {
        row['number']:row for row in db.execute('SELECT number,image_blob,url FROM pages WHERE version_id=%s AND image_blob IS NOT NULL',(version['id'],)).fetchall()}
    made, render_cache = 0, {}
    try:
        keys=set(planned) | set(current) if only is None else set(only)
        for key in sorted(keys):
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
                source_citation = (title+', '+str(document[chosen['page']]['url'] or 'captured source image')+' (original guide map)')[:2000] if isinstance(document,dict) else citation(title, chosen)
                maps.append({'mapId': map_id, 'page': chosen['page'], 'citation': source_citation,
                             'crop': crop, 'markers': chosen['markers'], 'full': meta_full, 'cropped': meta_crop})
                originals = []
                numbers = chosen.get('spread', {}).get('pages', [chosen['page']])
                labels = chosen.get('spread', {}).get('printedPages') or []
                if len(numbers) > 1:
                    for index, number in enumerate(numbers):
                        with _render(document, number) as original:
                            image, data = _jpeg(original)
                        originals.append({'page': number, 'image': image, 'blob': blobs.put(data),
                                          **({'printedPage': labels[index]} if labels else {})})
                    maps[-1].update(pages=numbers, joins=chosen['spread']['joins'],
                                    originals=[{k:v for k,v in o.items() if k!='blob'} for o in originals])
                elif labels:
                    maps[-1]['printedPage'] = labels[0]
                image_data.append({'full': data_full, 'cropped': data_crop, 'originals': [o['blob'] for o in originals]})
            content = hashlib.sha256(repr([(m['mapId'], m['crop'], m['full']['imageSha256']) for m in maps]).encode()).hexdigest()
            previous = current.get(key)
            if previous and previous['content_sha256'] == content and previous['payload']['maps'] == maps:
                continue
            if not previous and not maps:
                continue
            images = [item['images'] if 'images' in item else {
                'full': blobs.put(item['full']), 'cropped': blobs.put(item['cropped']) if item['cropped'] else None,
                **({'originals':item['originals']} if item.get('originals') else {})}
                for item in image_data]
            revision = (previous['revision'] + 1) if previous else 1
            kind = KINDS.get(place['kind']) or (previous['payload']['subjectKind'] if previous else 'SECTOR')
            payload = {'schemaVersion': 1, 'contract': CONTRACT, 'sourceId': str(version['source_id']), 'sourceDocumentId': str(version['id']),
                       'sourceSubjectId': place['subject'], 'subjectKind': kind, 'revision': revision, 'maps': maps}
            db.execute("""INSERT INTO source_maps(id,version_id,subject_key,revision,content_sha256,payload,images)
                VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                       (stable_id(version['id'], 'source-maps', key, str(revision)), version['id'], key, revision, content, Jsonb(payload), Jsonb(images)))
            from .climb_assembly import request
            request(db,version['id'],subjects=[payload['sourceSubjectId']])
            made += 1
    finally:
        if render_cache.get('full') is not None:
            render_cache['full'].close()
        if not isinstance(document,dict):document.close()
    return made


def lock_version(db, version_id):
    """Shared with exact reviewed adoption; never locks unrelated source versions."""
    db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('source-maps:' + str(version_id),))


def input_digest(db, version_id):
    # Read through indexes (ingestion speed, 2026-11-20): source maps' units are map_calibration units (both producers
    # read them back so), and each fact's decisions are probed by fact id. Joined by version, the planner read all
    # 266k decisions for every current version on every maintain pass (~12 full scans a minute) and Cabo's units
    # input of all 56k units (2.5-5.5 s a digest). Same rows, so the same digest: nothing is re-planned.
    from .source_map_figures import RECIPE
    return db.execute("""SELECT md5(concat_ws('/', %s::text, markers.sha,
            (SELECT string_agg(u.input_key||u.receipt::text,',' ORDER BY u.input_key) FROM units u
             WHERE u.version_id=%s AND u.kind='map_calibration'
               AND u.input->>'stage' IN ('source_map_spread','source_map_inventory') AND u.receipt IS NOT NULL),
            (SELECT string_agg(a.details->>'planSha256',',' ORDER BY a.id) FROM audit a
             WHERE a.resource_id=%s AND a.action='source.map_spread_adopted'),
            (SELECT string_agg(c.page_id::text||coalesce(c.calibration->>'isMap','false'),',' ORDER BY c.page_id)
             FROM source_map_calibrations c WHERE c.version_id=%s),
            (SELECT string_agg(concat_ws(':',e.key,e.kind,e.name,e.parent_key,e.source_label),',' ORDER BY e.key)
             FROM entities e WHERE e.version_id=%s AND e.kind IN ('region','area','sector','boulder')),
            (SELECT string_agg(concat_ws(':',p.id,p.sha256,p.image_blob,p.width,p.height),',' ORDER BY p.id)
             FROM pages p WHERE p.version_id=%s),
            (SELECT string_agg(concat_ws(':',d.id,d.decision,d.fact_sha256),',' ORDER BY d.id)
             FROM facts f CROSS JOIN LATERAL (SELECT d.id,d.decision,d.fact_sha256 FROM decisions d WHERE d.fact_id=f.id OFFSET 0) d
             WHERE f.version_id=%s AND f.subject_kind IN ('region','area','sector')),
            (SELECT string_agg(b::text,',' ORDER BY b.entity_key) FROM source_entity_bindings b
             JOIN entities e ON e.key=b.entity_key WHERE e.version_id=%s))) AS sha
             FROM (SELECT string_agg(m.id::text||m.fact_sha256||coalesce(e.parent_key,''),',' ORDER BY m.id) AS sha
             FROM facts m JOIN entities e ON e.key=m.subject_key WHERE m.version_id=%s AND m.field='map_position' AND NOT m.superseded AND NOT m.removed) markers""",
                      (RECIPE + ':' + PUBLICATION_RECIPE, *([version_id] * 8))).fetchone()['sha']


# A version's digest is read again only when a write touched its inputs (token_changes, 19f) or its map-spread adoption
# audit moved, and at most every DIGEST_FULL_SECONDS regardless: reading it for every current version on every pass
# detoasted every map reading's receipt (2026-11-22, units TOAST ~0.7 GB in 180 s with the positions tokens).
DIGEST_FULL_SECONDS = 1800
_digests = {}


def cached_input_digest(db, version_id, *, clock=None):
    """input_digest, kept while the version's change marker and its spread-adoption audit stand still."""
    import time
    from . import token_changes
    now = (clock or time.monotonic)()
    key = str(version_id)
    marks = token_changes.markers(db, [key])
    if marks is None:
        return input_digest(db, version_id)
    adopted = db.execute('''SELECT max(id) AS last FROM audit WHERE resource_id=%s AND action='source.map_spread_adopted' ''',
                         (key,)).fetchone()['last']
    stamp = (marks.get(key), adopted)
    hit = _digests.get(key)
    from .place_positions import recheck_offset
    if hit and hit[0] == stamp and now - hit[2] < DIGEST_FULL_SECONDS + recheck_offset(key):
        return hit[1]
    digest = input_digest(db, version_id)
    _digests[key] = (stamp, digest, now)
    return digest


def _decisions(planned):
    """What a plan decides: its spread classifications and retained maps (the sets build makes follow from these)."""
    return {'classifications': [dict(place=key, **chosen['spread'])
                                for key, place in planned.items() for chosen in place['maps'] if 'spread' in chosen],
            'retainedMaps': [chosen['retained']['map']['mapId']
                             for place in planned.values() for chosen in place['maps'] if 'retained' in chosen]}


def _comparable(details):
    return (sorted(json.dumps(c, sort_keys=True, default=str) for c in details.get('classifications') or []),
            sorted(str(m) for m in details.get('retainedMaps') or []))


def already_planned(db, version, planned):
    """True when this source's last applied plan decided exactly this, with no failed plan after it.

    The digest moves constantly on a guide still being read (its entities, decisions and bindings), while what its
    maps plan decides stays the same. b9, 2026-11-19: Cabo was re-planned 22 times in 70 min with an identical plan,
    each time under its version lock, rewriting the plan and an audit."""
    if planned is None:
        return False
    last = db.execute("""SELECT action,details FROM audit WHERE resource_id=%s
        AND action IN ('source.maps_planned','source.maps_plan_failed') ORDER BY id DESC LIMIT 1""",
        (version['source_id'],)).fetchone()
    return bool(last and last['action'] == 'source.maps_planned'
                and _comparable(last['details'] or {}) == _comparable(_decisions(planned)))


# After a restart _digests is empty, so the first pass digested every current version's map readings' receipts at once (19f+h's
# start, 2026-11-22 13:40: units TOAST read 4.7 GB/min, outside place_positions' FIRST_CHECKS_PER_PASS). At most this many versions
# with no cached digest are read per pass, never planned and oldest planned first; the rest keep their stored plans until their turn.
FIRST_DIGESTS_PER_PASS = 20
# Restart passes come seconds apart, so the per-pass cap alone still read every first digest within the first minute (19g's
# start, 14:55: units TOAST 4.7 GB/min, b9). At most FIRST_DIGESTS_PER_MINUTE in any 60 s as well (19j).
FIRST_DIGESTS_PER_MINUTE = 20
_first_digests = []


def _first_digest_room(now):
    while _first_digests and now - _first_digests[0] >= 60:
        _first_digests.pop(0)
    return FIRST_DIGESTS_PER_MINUTE - len(_first_digests)


def maintain(db, *, clock=None):
    """Plan one finished version per pass whose map readings changed since its last plan."""
    import time
    now = (clock or time.monotonic)()
    first = 0
    for version in db.execute("""SELECT v.* FROM versions v JOIN sources s ON s.id=v.source_id
            WHERE v.current AND s.retired_at IS NULL
            AND """+unattended_sql()+"""
            ORDER BY (SELECT p.planned_at FROM source_map_plans p WHERE p.version_id=v.id) NULLS FIRST, v.id""").fetchall():
        if str(version['id']) not in _digests:
            if first >= FIRST_DIGESTS_PER_PASS or _first_digest_room(now) <= 0:
                continue  # Its stored plan stands; its first digest comes on a following pass.
            first += 1
            _first_digests.append(now)
        inputs = cached_input_digest(db, version['id'])
        if not inputs:
            continue
        seen = db.execute('SELECT inputs_sha FROM source_map_plans WHERE version_id=%s', (version['id'],)).fetchone()
        if seen and seen['inputs_sha'] == inputs:
            continue
        # A version planned before, whose maps would be planned exactly as last time, only records the inputs it was
        # read with: no version lock, no rebuild, no audit. The plan itself only reads.
        if seen and already_planned(db, version, plan(db, version)):
            db.execute('UPDATE source_map_plans SET inputs_sha=%s WHERE version_id=%s', (inputs, version['id']))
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
                detail = {'sets': made, **_decisions(planned)}
        except Exception as error:
            # Do not acknowledge failed inputs: normal upkeep must retry them.
            audit(db, None, 'source.maps_plan_failed', version['source_id'], {'failed': type(error).__name__})
            continue
        db.execute("""INSERT INTO source_map_plans(version_id,inputs_sha,planned_at) VALUES(%s,%s,now())
            ON CONFLICT (version_id) DO UPDATE SET inputs_sha=excluded.inputs_sha,planned_at=now()""", (version['id'], inputs))
        audit(db, None, 'source.maps_planned', version['source_id'], detail)
        return made
    return None


def send_set(row, send=None, *, before_send=None):
    raise RuntimeError("raw_fact_delivery_retired")


def deliver_pending(send=None):
    """Compatibility entry point. Original maps are published by sealed climb assembly."""
    return 0
