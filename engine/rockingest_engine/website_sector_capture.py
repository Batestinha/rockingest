"""Account for the original evidence of a named sector in a frozen website ZIP."""

from collections import Counter, defaultdict
from hashlib import sha256
from io import BytesIO
import json
import re
from urllib.parse import parse_qsl, urlsplit
from zipfile import BadZipFile

from bs4 import BeautifulSoup
from PIL import Image
from psycopg.types.json import Jsonb
from climbing_web_capture.html_extract import extract_html

from . import blobs, capture, original_signals, source_map_links, website_map_topo
from .db import digest, foreground_unit, stable_id
from .web_sector_reading import CATALOGUE_FIELDS, published_rows, sector_identity


SCHEMA = 'rockingest.website-sector-evidence.v1'
ELEMENTS = ('guidebook_map', 'location')
MAX_RESOURCES = 256
MAX_PAGINATION_BYTES = 48 * 1024 * 1024
MAX_TABLE_ROWS = 5_000
MAX_IMAGE_BYTES = 192 * 1024 * 1024
HASH = re.compile(r'[0-9a-f]{64}\Z')
COMPONENT_PAGE = re.compile(r'(comp-[a-zA-Z0-9-]+)_page\Z')
DATASET_PATH = re.compile(r'(?:/[a-z]{2}(?:-[a-z]{2})?)?/_api/cloud-data/v2/items/query\Z', re.I)


class MissingCaptureMember(KeyError):
    pass


def member(archive, counts, ref, limit):
    if not isinstance(ref, str) or not HASH.fullmatch(ref):
        raise ValueError('invalid_capture_digest')
    name = 'sha256/' + ref
    if not counts[name]:
        raise MissingCaptureMember(ref)
    entry = archive.getinfo(name)
    if counts[name] != 1 or not 0 < entry.file_size <= limit:
        raise ValueError('ambiguous_or_oversize_capture_member')
    raw = archive.read(entry)
    if sha256(raw).hexdigest() != ref:
        raise ValueError('capture_member_digest_mismatch')
    return raw


class PaginationHold(ValueError):
    def __init__(self, code, **evidence):
        super().__init__(code)
        self.details = {'code': code, **evidence}


class FrozenPageError(PaginationHold):
    """The primary evidence bytes themselves are unavailable or invalid."""


def rows(table):
    return table.select('tbody tr') or [row for row in table.select('tr') if row.select('td')]


def heading(table):
    return tuple(' '.join(cell.get_text(' ', strip=True).split()) for cell in
                 (table.select('thead th') or table.select('tr:first-child th')))


def cells(row):
    return tuple(cell.get_text(' ', strip=True) for cell in row.find_all(['td','th'], recursive=False))


def paged_datasets(entries, read, page_url):
    """Account for one sector's continuous publisher response and stable row identities."""
    offsets, identities, scopes = {}, set(), set()
    endpoint = urlsplit(page_url)
    for entry in entries:
        ref = entry['blob']
        url = urlsplit(entry['url'])
        endpoint_prefix = url.path.removesuffix('/_api/cloud-data/v2/items/query')
        if (origin(entry['url']) != origin(page_url) or url.query or not DATASET_PATH.fullmatch(url.path) or
                endpoint_prefix and not endpoint.path.startswith(endpoint_prefix+'/')):
            raise PaginationHold('sector_capture_foreign_dataset', sha256=ref)
        try:
            body = json.loads(read(ref))
        except KeyError:
            raise PaginationHold('sector_capture_missing_dataset', sha256=ref) from None
        except (BadZipFile, OSError, UnicodeError, ValueError):
            raise PaginationHold('sector_capture_invalid_dataset', sha256=ref) from None
        paging, records = body['pagingMetadata'], body['dataItems']
        offset, count, total = (paging[key] for key in ('offset','count','total'))
        if (not all(type(n) is int for n in (offset,count,total)) or not 0<=offset<offset+count<=total<=MAX_TABLE_ROWS or
                not isinstance(records,list) or len(records)!=count or (entry['count'],entry['total'])!=(count,total) or
                paging['hasNext'] is not (offset+count<total) or paging.get('tooManyToCount') is not False):
            raise PaginationHold('sector_capture_invalid_dataset_range', sha256=ref)
        if offset in offsets:
            raise PaginationHold('sector_capture_repeated_dataset_range', offset=offset)
        for item in records:
            data = item['data']
            identity, collection, scope = item['id'], item['dataCollectionId'], data['sector1']
            if (not all(isinstance(value,str) and 0<len(value)<=200 for value in (identity,collection,scope)) or
                    identity!=data['_id'] or not data.get('sector2') or 'viaNr' not in data):
                raise PaginationHold('sector_capture_invalid_dataset_row', sha256=ref)
            if identity in identities:
                raise PaginationHold('sector_capture_repeated_dataset_row', sha256=ref)
            identities.add(identity)
            scopes.add((entry['url'],collection,scope,total))
        offsets[offset] = (ref,body)
    if not offsets:
        return []
    if len(scopes)!=1:
        raise PaginationHold('sector_capture_mixed_dataset_scope')
    end = 0
    result = []
    for offset, (ref, body) in sorted(offsets.items()):
        if offset!=end:
            raise PaginationHold('sector_capture_dataset_range_gap', firstUncoveredOffset=end)
        end += len(body['dataItems'])
        result.append((ref,body))
    total = next(iter(scopes))[-1]
    if end!=total:
        raise PaginationHold('sector_capture_dataset_range_gap', firstUncoveredOffset=end)
    return result


def dataset_matches(dataset, table):
    headings = heading(table)
    if len(headings)!=len(CATALOGUE_FIELDS) or set(headings)!=CATALOGUE_FIELDS.keys():
        return False
    indexed = published_rows(dataset)
    ordered = {proof['sourceRowId']:tuple(values[key].strip() for key in headings)
               for group in indexed.values() for values,proof in group}
    dataset_rows = [ordered[item['id']] for _,body in dataset for item in body['dataItems']]
    return dataset_rows == [cells(row) for row in rows(table)]


def check_browser(page, raw, assembled, read):
    browser = page['coverage']['browser']
    states, datasets, tables = (browser.get(key,[]) for key in ('states','datasets','tables'))
    links = page['nextLinks']
    if page['coverage'].get('complete') is not True or browser.get('complete') is not True:
        raise PaginationHold('sector_capture_pagination_declared_incomplete')
    if not browser.get('required'):
        if links or states or datasets or tables or page.get('assembledHtmlSha256'):
            raise PaginationHold('sector_capture_unresolved_pagination_link' if links else 'sector_capture_invalid_static_browser_inventory')
        return [], []
    if not page.get('assembledHtmlSha256') or not tables or len(states)+len(datasets)>MAX_RESOURCES:
        raise PaginationHold('sector_capture_invalid_browser_inventory')
    original_tables, assembled_tables = raw.select('table'), assembled.select('table')
    if ([table['index'] for table in tables]!=list(range(len(tables))) or
            len(original_tables)!=len(tables) or len(assembled_tables)!=len(tables)):
        raise PaginationHold('sector_capture_browser_table_identity_mismatch')
    coordinates = {(step['table'],step['page']):step for step in states}
    if len(coordinates)!=len(states) or len({step['blob'] for step in states})!=len(states):
        raise PaginationHold('sector_capture_repeated_browser_state')
    dataset = paged_datasets(datasets,read,page['url'])
    backed = [idx for idx,table in enumerate(assembled_tables) if dataset and dataset_matches(dataset,table)]
    if dataset and len(backed)!=1:
        raise PaginationHold('sector_capture_dataset_rows_mismatch')
    if links:
        source = urlsplit(page['url'])
        if len(links)!=1 or len(backed)!=1 or len(tables)!=1 or tables[0]['pages']<2:
            raise PaginationHold('sector_capture_unresolved_pagination_link', linkCount=len(links))
        target = urlsplit(links[0])
        params = parse_qsl(target.query,keep_blank_values=True,max_num_fields=16)
        if ((origin(links[0]),target.path)!=(origin(page['url']),source.path) or source.query or
                len(params)!=1 or params[0][1]!='2' or not (component:=COMPONENT_PAGE.fullmatch(params[0][0])) or
                len(raw.find_all(id=component[1]))!=1):
            raise PaginationHold('sector_capture_unresolved_pagination_link', linkCount=len(links))
    missing = []
    for table, initial, rendered in zip(tables,original_tables,assembled_tables,strict=True):
        index, pages, total = (table[key] for key in ('index','pages','rows'))
        if (type(pages) is not int or type(total) is not int or not 1<=pages<=MAX_RESOURCES or
                not 0<total<=MAX_TABLE_ROWS or table.get('declaredPages')!=pages or
                table.get('declaredRows',total) not in (None,total)):
            raise PaginationHold('sector_capture_invalid_browser_totals', table=index)
        published = rows(rendered)
        first = rows(initial)
        if (len(published)!=total or not first or heading(initial)!=heading(rendered) or
                [cells(row) for row in first]!=[cells(row) for row in published[:len(first)]]):
            raise PaginationHold('sector_capture_browser_table_bytes_mismatch', table=index)
        seen, start = set(), 0
        for number in range(1,pages+1):
            step = coordinates.pop((index,number),None)
            if not step or type(step['rows']) is not int or not 1<=step['rows']<=total-start:
                raise PaginationHold('sector_capture_browser_state_range_gap', table=index, page=number)
            ref, count = step['blob'],step['rows']
            part = published[start:start+count]
            if (not HASH.fullmatch(ref) or any(row.get('data-capture-state-sha')!=ref or
                    row.get('data-capture-row')!=str(pos) for pos,row in enumerate(part))):
                raise PaginationHold('sector_capture_browser_row_locator_mismatch', table=index, page=number)
            signature = tuple(cells(row) for row in part)
            if signature in seen:
                raise PaginationHold('sector_capture_repeated_browser_state', table=index, page=number)
            seen.add(signature)
            state = None
            try:
                state = BeautifulSoup(read(ref),'html.parser')
            except KeyError:
                issue = 'sector_capture_missing_browser_state'
            except (BadZipFile, OSError, ValueError):
                issue = 'sector_capture_invalid_browser_state'
            if state is None:
                hold = {'code':issue,'table':index,'page':number,'sha256':ref}
                if index not in backed:
                    raise PaginationHold(issue,table=index,page=number,sha256=ref)
                missing.append(hold)
            else:
                expected = state.select('table')
                for row in part:
                    del row['data-capture-state-sha'],row['data-capture-row']
                if (len(expected)!=1 or heading(expected[0])!=heading(rendered) or
                        [str(row) for row in rows(expected[0])]!=[str(row) for row in part]):
                    raise PaginationHold('sector_capture_browser_state_bytes_mismatch', table=index, page=number)
            start += count
        if start!=total:
            raise PaginationHold('sector_capture_browser_state_range_gap', table=index, firstUncoveredRow=start)
    if coordinates:
        raise PaginationHold('sector_capture_foreign_browser_state')
    return dataset, missing


def frozen_page(archive, record):
    """Read immutable HTML and pagination without falling through to a browser session."""
    from .web_inventory import inventory

    counts = Counter(archive.namelist())
    location = {'pageUrl':record['url'],'inventorySha256':record['inventory']}

    def page_member(ref, component):
        try:
            return member(archive,counts,ref,capture.MAX_HTML)
        except MissingCaptureMember:
            reason = 'sector_capture_missing_page_evidence'
        except (BadZipFile, OSError, ValueError):
            reason = 'sector_capture_invalid_page_evidence'
        raise FrozenPageError(reason,**location,component=component,sha256=ref)

    try:
        previous = json.loads(page_member(record['inventory'],'inventory'))
        if (previous['url'],previous['language'])!=(record['url'],record['language']):
            raise FrozenPageError('sector_capture_invalid_page_identity',**location)
        original = previous['originalSha256']
        raw = page_member(original,'originalHtml')
        rendition = previous.get('assembledHtmlSha256')
        assembled = page_member(rendition,'assembledHtml') if rendition else raw
        page = inventory(assembled,record['url'],original_sha=original,browser=previous['coverage']['browser'])
        if page['language']!=record['language']:
            raise FrozenPageError('sector_capture_invalid_page_identity',**location)
    except FrozenPageError:
        raise
    except (AttributeError, KeyError, TypeError, ValueError):
        raise FrozenPageError('sector_capture_invalid_page_metadata',**location) from None
    budget = MAX_PAGINATION_BYTES

    def read(ref):
        nonlocal budget
        content = member(archive,counts,ref,min(budget,capture.MAX_HTML))
        budget -= len(content)
        return content

    page['originalSha256'] = original
    page['browserPdfChoices'] = previous.get('browserPdfChoices',[])
    if rendition:
        page['assembledHtmlSha256'] = rendition
    try:
        original_html = BeautifulSoup(raw,'html.parser')
        next_links = extract_html(raw,record['url']).next_links
        if (page['nextLinks']!=previous.get('nextLinks',[]) or page['nextLinks']!=next_links or
                record.get('coverage',previous['coverage'])!=previous['coverage']):
            raise PaginationHold('sector_capture_pagination_metadata_mismatch')
        data, holds = check_browser({**page,'coverage':previous['coverage']},original_html,
                                    BeautifulSoup(assembled,'html.parser') if rendition else original_html,read)
        usable = True
    except PaginationHold as error:
        data, holds, usable = [], [error.details], False
    except (AttributeError,KeyError,TypeError,ValueError):
        data, holds, usable = [], [{'code':'sector_capture_invalid_pagination_metadata'}], False
    page['frozenCaptureHolds'] = [{**hold,'pageUrl':page['url']} for hold in holds]
    page['frozenCatalogueUsable'] = usable
    return page, data


def origin(url):
    parts = urlsplit(url)
    if parts.scheme in ('http', 'https') and parts.hostname and not (parts.username or parts.password or parts.fragment):
        return parts.scheme, parts.netloc
    return None


def build(archive, manifest, version, section, docs, checked_map, *, map_bundle=None,
          map_attachments=(), overview_images=(), page_holds=()):
    """Read exact retained resources. A missing resource is a cited hold, even if some originals can be read."""
    counts = Counter(archive.namelist())
    manifest_member = archive.getinfo('manifest.json')
    if counts['manifest.json'] != 1 or not 0 < manifest_member.file_size <= capture.MAX_HTML:
        raise ValueError('invalid_sector_capture_manifest')
    edition = version['sha256']
    if edition != version['original_blob'] or not origin(section):
        raise ValueError('invalid_sector_capture_edition')
    holds, pages, resources = list(page_holds), [], []
    records = {record['url']:record for record in manifest['documents'] if not record.get('alias')}
    if len(records) != sum(not record.get('alias') for record in manifest['documents']):
        raise ValueError('ambiguous_sector_capture_document')
    captured_urls = {doc['url'] for _,doc in docs}
    failed_pages = {hold['pageUrl']:hold for hold in page_holds}
    accounted_urls = captured_urls | failed_pages.keys()
    if (section not in accounted_urls or len(captured_urls)!=len(docs) or
            captured_urls & failed_pages.keys() or len(failed_pages)!=len(page_holds) or
            any(url not in records or origin(url)!=origin(section) or
                (records[url]['inventory'],records[url]['language'])!=(hold['inventorySha256'],hold['language'])
                for url,hold in failed_pages.items())):
        raise ValueError('missing_or_ambiguous_sector_capture_primary')
    maps = {checked_map[1]['id']:checked_map[1]} if checked_map else {}
    expected_images = defaultdict(set)
    for number, doc in docs:
        url = doc['url']
        ref = records[url]['inventory']
        if origin(url) != origin(section) or sector_identity(doc) != section:
            raise ValueError('invalid_sector_capture_page_identity')
        holds.extend(doc.get('frozenCaptureHolds', ()))
        for alternate in doc['alternates']:
            if alternate['url'] not in accounted_urls:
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
    if failed_pages:
        body['unreadablePages'] = sorted(failed_pages)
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
