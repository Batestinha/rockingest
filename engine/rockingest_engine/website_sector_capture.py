"""Account for the original evidence of a named sector in a frozen website ZIP."""

from collections import Counter, defaultdict
from hashlib import sha256
from io import BytesIO
import json
import re
from urllib.parse import urlsplit
from zipfile import BadZipFile

from PIL import Image
from psycopg.types.json import Jsonb

from . import blobs, capture, original_signals, source_map_links, website_map_topo
from .db import digest, foreground_unit, stable_id
from .web_sector_reading import sector_identity


SCHEMA = 'rockingest.website-sector-evidence.v1'
ELEMENTS = ('guidebook_map', 'location')
MAX_RESOURCES = 256
MAX_IMAGE_BYTES = 192 * 1024 * 1024
HASH = re.compile(r'[0-9a-f]{64}\Z')


def member(archive, counts, ref, limit):
    if not isinstance(ref, str) or not HASH.fullmatch(ref):
        raise ValueError('invalid_capture_digest')
    name = 'sha256/' + ref
    entry = archive.getinfo(name)
    if counts[name] != 1 or not 0 < entry.file_size <= limit:
        raise ValueError('ambiguous_or_oversize_capture_member')
    raw = archive.read(entry)
    if sha256(raw).hexdigest() != ref:
        raise ValueError('capture_member_digest_mismatch')
    return raw


def frozen_page(archive, record):
    """The regular page reader must not fall through to a new browser session."""
    counts = Counter(archive.namelist())
    page = json.loads(member(archive, counts, record['inventory'], capture.MAX_HTML))
    coverage = page['coverage']
    browser = coverage['browser']
    if (page['url'] != record['url'] or page['language'] != record['language'] or
            coverage.get('complete') is not True or browser.get('complete') is not True or
            page.get('nextLinks') or browser.get('required') and not page.get('assembledHtmlSha256')):
        raise ValueError('incomplete_frozen_sector_page')
    details = [*browser.get('states', ()), *browser.get('datasets', ())]
    tables = browser.get('tables', ())
    if len(details) > MAX_RESOURCES or any(table['rows'] != table['declaredRows'] or
            table['pages'] != table['declaredPages'] for table in tables):
        raise ValueError('incomplete_frozen_sector_browser_inventory')
    if browser.get('required'):
        if not tables:
            raise ValueError('missing_frozen_sector_browser_table')
        for table in tables:
            states = [state for state in browser['states'] if state['table'] == table['index']]
            if (sorted(state['page'] for state in states) != list(range(1,table['pages']+1)) or
                    sum(state['rows'] for state in states) != table['rows']):
                raise ValueError('incomplete_frozen_sector_browser_states')
    if any(entry['count'] != entry['total'] for entry in browser.get('datasets', ())):
        raise ValueError('incomplete_frozen_sector_dataset')
    for ref in dict.fromkeys(entry['blob'] for entry in details):
        member(archive, counts, ref, capture.MAX_HTML)
    return page


def origin(url):
    parts = urlsplit(url)
    if parts.scheme in ('http', 'https') and parts.hostname and not (parts.username or parts.password or parts.fragment):
        return parts.scheme, parts.netloc
    return None


def build(archive, manifest, version, section, docs, checked_map, *, map_bundle=None,
          map_attachments=(), overview_images=()):
    """Read exact retained resources. A missing resource is a cited hold, even if some originals can be read."""
    counts = Counter(archive.namelist())
    manifest_member = archive.getinfo('manifest.json')
    if counts['manifest.json'] != 1 or not 0 < manifest_member.file_size <= capture.MAX_HTML:
        raise ValueError('invalid_sector_capture_manifest')
    edition = version['sha256']
    if edition != version['original_blob'] or not origin(section):
        raise ValueError('invalid_sector_capture_edition')
    holds, pages, resources = [], [], []
    records = {record['url']:record for record in manifest['documents'] if not record.get('alias')}
    if len(records) != sum(not record.get('alias') for record in manifest['documents']):
        raise ValueError('ambiguous_sector_capture_document')
    captured_urls = {doc['url'] for _,doc in docs}
    maps = {checked_map[1]['id']:checked_map[1]} if checked_map else {}
    expected_images = defaultdict(set)
    for number, doc in docs:
        url = doc['url']
        ref = records[url]['inventory']
        if origin(url) != origin(section) or sector_identity(doc) != section:
            raise ValueError('invalid_sector_capture_page_identity')
        for alternate in doc['alternates']:
            if alternate['url'] not in captured_urls:
                holds.append({'code':'sector_capture_missing_alternate','pageUrl':url,'url':alternate['url']})
        html_sha = doc.get('assembledHtmlSha256') or doc['originalSha256']
        links = []
        for raw_ref in dict.fromkeys((doc['originalSha256'], html_sha)):
            raw = member(archive, counts, raw_ref, capture.MAX_HTML)
            for link in source_map_links.links_in(raw.decode('utf-8', 'replace'), url):
                if link not in links:
                    links.append(link)
        for asset in set(doc['assets']) | {b['galleryItem']['assetUrl'] for b in doc['blocks'] if b.get('galleryItem')}:
            expected_images[asset].add(url)
        shown = []
        for link in links:
            if link['kind'] == 'document' and link['format'] in ('jpg','png','gif','webp','avif'):
                expected_images[link['href']].add(url)
            elif (link['kind'] in ('shortened','track_file','delegated','document') or
                    link['kind'] == 'my_map' and link.get('mapId') not in maps):
                holds.append({'code':'sector_capture_unread_link','pageUrl':url,'url':link['href'],'kind':link['kind']})
            signal = original_signals.shown_link(link, maps)
            if maps.get(link.get('mapId'), {}).get('scope') == 'sector_access':
                signal['targetScope'] = 'sector'
            shown.append(signal)
        if any((link.get('map') or {}).get('truncated') for link in shown):
            holds.append({'code':'sector_capture_link_features_truncated','pageUrl':url})
        text = '\n'.join(block['text'] for block in doc['blocks'])
        pages.append({'url':url,'language':doc['language'],'page':number,'textSha256':sha256(text.encode()).hexdigest(),
                      'sha256':doc['originalSha256'],'assembledHtmlSha256':html_sha,
                      'inventorySha256':ref,'links':shown})
    if section not in captured_urls or len(captured_urls) != len(docs):
        raise ValueError('missing_or_ambiguous_sector_capture_primary')
    if len(expected_images) > MAX_RESOURCES:
        holds.append({'code':'sector_capture_image_limit','count':len(expected_images)})

    archived = defaultdict(set)
    for item in manifest['originals']:
        if item.get('image') and item['url'] in expected_images:
            archived[item['url']].add(item['original'])
    from .website_sector_overview import same_asset
    attached = defaultdict(list)
    for item in overview_images:
        if (item['sourceArchiveSha256'],item['section']) != (edition, section):
            continue
        bindings = [(item['url'],item)]
        bindings.extend((url,item) for url in item.get('linkUrls',()) if item.get('requestedUrl')==url and url!=item['url'])
        bindings.extend((r['url'],r) for r in item.get('renditions',()))
        for url, reading in bindings:
            if url not in expected_images or not expected_images[url] <= set(item['pageUrls']):
                continue
            aliases = {url,*item.get('authoredLinkUrls',())} if reading is item else {url}
            requested, final, hops = (reading.get(key) for key in ('requestedUrl','finalUrl','redirectUrls'))
            if (not isinstance(requested,str) or requested not in aliases or not isinstance(hops,list)
                    or not 1<=len(hops)<=8 or hops[0]!=requested or hops[-1]!=final
                    or any(not same_asset(requested,hop) for hop in hops)):
                holds.append({'code':'sector_capture_overview_url_proof_missing','url':url,
                              'pageUrls':sorted(expected_images[url])})
                continue
            proof = {'requestedUrl':requested,'finalUrl':final,'redirectUrls':hops}
            if supplement := item.get('supplementSha256'):
                proof['supplementSha256'] = supplement
            attached[url].append({'sha256':reading['sha256'],'acquisition':proof})
    remaining = MAX_IMAGE_BYTES
    seen = {}
    for url, page_urls in sorted(expected_images.items())[:MAX_RESOURCES]:
        refs = archived[url] | {item['sha256'] for item in attached[url]}
        code = 'sector_capture_missing_image' if not refs else 'sector_capture_ambiguous_image'
        if len(refs) == 1:
            ref, = refs
            try:
                if ref not in seen:
                    limit = min(remaining, capture.MAX_IMAGE)
                    if ref in archived[url]:
                        raw = member(archive, counts, ref, limit)
                    else:
                        with blobs.path(ref).open('rb') as stream:
                            raw = stream.read(limit+1)
                    if not raw or len(raw) > limit or sha256(raw).hexdigest() != ref:
                        raise ValueError('invalid_sector_image_bytes')
                    with Image.open(BytesIO(raw)) as image:
                        if image.width * image.height > website_map_topo.MAX_PIXELS:
                            raise ValueError('oversize_sector_image')
                        image.verify()
                    if not blobs.path(ref).exists():
                        blobs.put(raw)
                    seen[ref] = True
                    remaining -= len(raw)
                acquisition = attached[url][0]['acquisition'] if attached[url] else None
                resources.append({'url':url,'sha256':ref,'pageUrls':sorted(page_urls),
                                  **({'acquisition':acquisition} if acquisition else {})})
                continue
            except (BadZipFile, KeyError, OSError, TypeError, ValueError, Image.DecompressionBombError):
                code = 'sector_capture_invalid_image'
        holds.append({'code':code,'url':url,'pageUrls':sorted(page_urls), 'originalSha256s':sorted(refs)})
    if checked_map:
        from .website_map_capture import kml_root
        map_counts = Counter(map_bundle.namelist()) if map_bundle else None
        for index, (marker, urls, _) in enumerate(website_map_topo.placemarks(kml_root(checked_map[4]))):
            map_sha = checked_map[0]['sha256']
            if index >= website_map_topo.MAX_DESCRIPTIONS or len(urls)>MAX_RESOURCES:
                holds.append({'code':'sector_capture_placemark_limit','mapSha256':map_sha})
                break
            for url in urls:
                matches = [item['attachment'] for item in map_attachments if item.get('marker') == marker and
                           item['attachment']['requestedUrl'] == url and item['mapSha256'] == map_sha and
                           item['sourceArchiveSha256'] == edition and item['sectorPage'] == section]
                if len(matches) != 1 or map_bundle is None:
                    holds.append({'code':'sector_capture_missing_placemark_image','url':url,
                                  'mapSha256':map_sha,'marker':marker})
                    continue
                image, = matches
                ref = image['sha256']
                try:
                    raw = member(map_bundle,map_counts,ref,min(remaining,capture.MAX_IMAGE))
                    if len(raw) != image['bytes']:
                        raise ValueError('oversize_sector_placemark_image')
                    if not blobs.path(ref).exists():
                        blobs.put(raw)
                    resources.append({'url':url,'sha256':ref,'pageUrls':sorted(captured_urls),'mapSha256':map_sha})
                    remaining -= len(raw)
                except (BadZipFile, KeyError, OSError, TypeError, ValueError):
                    holds.append({'code':'sector_capture_invalid_placemark_image','url':url,
                                  'mapSha256':map_sha,'marker':marker})
    body = {'schema':SCHEMA,'originalSha256':edition,'section':section,'pages':pages,'images':resources,
            'manifestSha256':sha256(archive.read(manifest_member)).hexdigest(),
            'mapSha256':checked_map[0]['sha256'] if checked_map else None,
            'mapAttachments':list(map_attachments),'complete':not holds,'holds':holds}
    return {**body,'evidenceSha256':digest(body)}


def location_proof(scope, entry, authored, gap, parent):
    """Bind the actual face even when the deterministic location reading found competing signals."""
    if not scope or not scope['complete'] or not scope['mapSha256'] or not authored or not parent:
        return None
    title = authored['panel']
    photo = authored['rows'][entry['label']]['photo']['originalSha256']
    sheet = title['originalSha256']
    images = {image['sha256'] for image in scope['images']}
    pages = {page['language']:page['sha256'] for page in scope['pages']}
    if (set(pages)!={'pt','en'} or len(scope['pages'])!=2 or not {photo,sheet}<=images or
            authored['rows'][entry['label']]['name']!=entry['name'] or
            parent['kind']!='cliff' or parent['name']!=authored['name']):
        return None
    sources = [reading['publisherRecord']['sourceRowId'] for reading in entry['table']]
    if len(set(sources))!=1:
        return None
    body = {**pages,'map':scope['mapSha256'],'photo':photo,'sheet':sheet,'rockName':authored['name'],
            'nativeReading':'text_map_gap_observed' if gap and gap.get('authoredCliff') else 'unresolved'}
    body.update(routeName=entry['name'],printedNumber=entry['label'],sourceRowId=sources[0],
                rockSubjectId=parent['sourceSubjectId'],headingBox=title['heading']['box'],
                imageSize=title['pixels'],scopeSha256=scope['evidenceSha256'])
    return {**body,'proofSha256':digest(body)}


def stage_images(db, version, scope):
    """Give absence questions native evidence pages for authenticated images beyond climb facts."""
    db.execute('SELECT 1 FROM versions WHERE id=%s FOR NO KEY UPDATE',(version['id'],))
    first = db.execute('SELECT least(coalesce(min(number),0),0) AS number FROM pages WHERE version_id=%s',
                       (version['id'],)).fetchone()['number']
    for image in scope['images']:
        ref, url = image['sha256'], image['url']
        unit = foreground_unit(db, version['id'], 'website_sector_image', digest([url,ref]), {'url':url,'sha256':ref})
        page = stable_id(version['id'], 'website-sector-image', url, ref)
        first -= 1
        db.execute('''INSERT INTO pages(id,version_id,unit_id,number,title,text,url,blob,sha256,image_blob)
                      VALUES (%s,%s,%s,%s,%s,'',%s,%s,%s,%s) ON CONFLICT DO NOTHING''',
                   (page,version['id'],unit,first,url,url,ref,ref,ref))


def current(db, version, candidate):
    """An exact current inventory binds a climb or sourced sector to its assessment scope."""
    if version.get('media_type') != 'application/zip' or version['sha256'] != version.get('original_blob'):
        return None
    fields = candidate['records'][0]['fields']
    if fields['kind'] == 'SECTOR':
        subjects = [item['subjectId'] for item in fields['sources'] if item['sourceId'] == str(version['source_id'])]
        if len(subjects) != 1:
            return None
        criterion, value = "u.input->>'sectorSubjectId'=%s", subjects[0]
    elif fields['kind'] in ('ROUTE','PITCH','PROBLEM') and candidate.get('subjectId'):
        criterion, value = "u.input->'entries' @> %s", Jsonb([{'subjectId':candidate['subjectId']}])
    else:
        return None
    rows = db.execute('''SELECT u.input->'captureScope' AS scope FROM source_import_sections s
        JOIN units u ON u.id=s.inventory_id AND u.version_id=s.version_id
        JOIN versions v ON v.id=s.version_id AND v.current
        WHERE s.version_id=%s AND u.input->'captureScope'->>'originalSha256'=v.original_blob
        AND u.input->'captureScope'->>'section'=s.section AND ''' + criterion + ' LIMIT 2',
        (version['id'],value)).fetchall()
    if len(rows) == 1 and rows[0]['scope'].get('schema') == SCHEMA:
        return rows[0]['scope']
    return None


def question(db, version, scope, original):
    """Add the authenticated pages and their map links, keeping climb-specific evidence."""
    edition = str(version['id'])
    documents = {stable_id(edition,'published-page',page['url']):page for page in scope['pages']}
    images = {stable_id(edition,'website-sector-image',image['url'],image['sha256']):image for image in scope['images']}
    rows = db.execute('''SELECT id,number,sha256,image_blob,text,title,url FROM pages
                         WHERE version_id=%s AND id=ANY(%s::uuid[]) ORDER BY number,id''',
                      (edition,[*documents,*images])).fetchall()
    holds = list(scope['holds'])
    known = documents | images
    original_hashes = {item['sha256'] for item in known.values()}
    pages = {}
    for page in original['pages']:
        if page['sha256'] in original_hashes:
            pages[str(page['id'])] = page
        else:
            holds.append({'code':'sector_capture_citation_outside_scope','pageId':str(page['id']),'sha256':page['sha256']})
    included = {p['sha256'] for p in pages.values() if p.get('image_blob')}
    found = set()
    for row in rows:
        key = str(row['id'])
        source = known[key]
        if row['sha256'] != source['sha256'] or row['url'] != source['url']:
            continue
        found.add(key)
        if key in documents:
            pages[key] = {**row,'originalLinks':source['links']}
        elif row['sha256'] not in included:
            pages[key] = row
            included.add(row['sha256'])
    for key in sorted(known.keys()-found):
        holds.append({'code':'sector_capture_page_not_staged','url':known[key]['url']})
    accounting = {'section':scope['section'],'originalSha256':scope['originalSha256'],
                  'evidenceSha256':scope['evidenceSha256'],'complete':scope['complete'] and not holds,'holds':holds}
    return {**original,'pages':sorted(pages.values(),key=lambda page:(page['number'],str(page['id']))),
            'sectorCapture':accounting}
