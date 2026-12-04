"""Enumerate captured guide material independently of interpreted climb rows."""
from collections import Counter
from functools import lru_cache
from hashlib import sha256
from os import stat
import json
from urllib.parse import urlsplit
from zipfile import BadZipFile, ZipFile

from bs4 import BeautifulSoup
from fastapi import HTTPException

from . import blobs
from .db import canonical, digest
from .guide_observer_evidence import MAX_SOURCE_HTML, MAX_TEXT, sha

RECIPE = 'guide-capture-coverage-v1'
MAX_MANIFEST = 4 * 1024**2
MAX_INVENTORY = 12 * 1024**2
MAX_ITEMS = 2200
MAX_COLUMNS = 64
MAX_CELL = 3000
MAX_PDF_PAGES = 201


def invalid(code):
    return HTTPException(409,code)


def member_bytes(archive,name,limit):
    matches = [item for item in archive.infolist() if item.filename==name]
    if len(matches)!=1:
        raise invalid('coverage_archive_member_missing' if not matches else 'coverage_archive_member_ambiguous')
    member = matches[0]
    if not 0<member.file_size<=limit:
        raise HTTPException(413,'coverage_member_byte_limit')
    with archive.open(member) as stream:
        data = stream.read(limit+1)
    if len(data)!=member.file_size or name.startswith('sha256/') and sha256(data).hexdigest()!=name[7:]:
        raise invalid('coverage_archive_digest_mismatch')
    return data


def json_member(archive,name,limit):
    result = json.loads(member_bytes(archive,name,limit))
    if not isinstance(result,dict):
        raise invalid('coverage_archive_metadata_invalid')
    return result


def same_sector(url,section):
    parts,target = urlsplit(url),urlsplit(section)
    return (parts.scheme,parts.netloc,parts.query)==(target.scheme,target.netloc,target.query) and (
            parts.path==target.path or parts.path=='/en'+target.path)


def originals(manifest):
    found = {}
    counts = Counter(item.get('url') for item in manifest.get('originals',[]) if isinstance(item,dict) and item.get('image'))
    for item in manifest.get('originals',[]):
        if item.get('image') and counts[item.get('url')]==1 and sha(item.get('original')):
            found[item['url']] = item['original']
    return found


def limited_string(value,limit):
    return value if isinstance(value,str) and len(value)<=limit else None


def scope_of(page,block,inventory):
    return {'sourceUrl':page['url'],'language':page['language'],'sourceSha256':page['originalSha256'],
            'inventorySha256':inventory,'block':block['key'],'domPath':block.get('domPath'),
            'stateSha256':block.get('stateSha256'),'stateRow':block.get('stateRow'),
            'archiveGalleryRecovered':bool(block.get('archiveGalleryRecovered'))}


def contents(block):
    if block.get('kind')=='row':
        cells,headers = block.get('cellValues'),block.get('headers')
        # Older frozen inventories retain the original ordered cells as a
        # definition list. Reopen that exact list without flattening columns
        # by label, which would lose empty or repeated columns.
        if cells is None and (markup:=limited_string(block.get('html'),64*1024)) and isinstance(headers,list):
            root = BeautifulSoup(markup,'html.parser').find('dl')
            pairs = root.find_all(['dt','dd'],recursive=False) if root else []
            if len(pairs)%2==0 and 0<len(pairs)<=2*MAX_COLUMNS and all(
                    label.name=='dt' and cell.name=='dd' and label.get_text(' ',strip=True)==(
                    headers[i-1] if i<=len(headers) else str(i))
                    for i,(label,cell) in enumerate(zip(pairs[::2],pairs[1::2]),1)):
                cells = [cell.get_text(' ',strip=True) for cell in pairs[1::2]]
        if not (isinstance(cells,list) and isinstance(headers,list) and 0<len(cells)<=MAX_COLUMNS and len(headers)<=MAX_COLUMNS):
            return 'tableRow',{'row':block.get('rowIndex'),'tablePath':block.get('tablePath'),'status':'table_cells_unverified'}
        columns = [{'column':i,'label':limited_string(headers[i-1],240) if i<=len(headers) else None,
                    'text':limited_string(cell,MAX_CELL),'status':'captured' if isinstance(cell,str) and len(cell)<=MAX_CELL else
                    'cell_text_unavailable'} for i,cell in enumerate(cells,1)]
        accounted = {c['label']:c['text'] for c in columns if c['label']}
        return 'tableRow',{'row':block.get('rowIndex'),'tablePath':block.get('tablePath'),'cells':columns,
                'place':accounted.get('Sub Sector'),'number':accounted.get('#'),'name':accounted.get('Route Name') or accounted.get('Name'),
                'status':'captured' if all(c['status']=='captured' for c in columns) else 'some_cells_unverified'}
    if gallery := block.get('galleryItem'):
        slot = gallery.get('index')
        title = limited_string(gallery.get('title'),MAX_CELL)
        caption = limited_string(gallery.get('caption'),16_000)
        bound = type(slot) is int and 0<=slot<=10000 and isinstance(gallery.get('binding'),list) and bool(gallery['binding'])
        return 'gallery',{'slot':slot+1 if bound else None,'componentId':gallery.get('componentId'),
                          'binding':gallery.get('binding'),'slug':gallery.get('slug'),
                          'title':title,'caption':caption,'status':'captured' if bound and title is not None and caption is not None
                          else 'gallery_caption_binding_unverified'}
    if block.get('kind') in ('heading','text'):
        text = limited_string(block.get('text'),MAX_CELL)
        if text or text is None:
            return 'sectionText',{'text':text,'status':'captured' if text is not None else 'section_text_byte_limit',
                                  'role':block['kind'],'headings':[name[:240] for name in block.get('headings',[])[:12]
                                                                  if isinstance(name,str)]}
    if block.get('kind')=='image':
        return 'uncataloguedImage',{'status':'capture_image_has_no_gallery_binding','imageCount':len(block.get('assets',[]))}
    return None,None


def within_scope(edition,section,source):
    if edition['media_type']!='application/zip' or not same_sector(source,section):
        raise invalid('coverage_source_scope_mismatch')


def document(archive,record):
    inventory = record.get('inventory')
    if not sha(inventory):
        raise invalid('coverage_inventory_digest_missing')
    page = json_member(archive,'sha256/'+inventory,MAX_INVENTORY)
    if ((page.get('url'),page.get('language'))!=(record.get('url'),record.get('language')) or
            not sha(page.get('originalSha256')) or not isinstance(page.get('blocks'),list)):
        raise invalid('coverage_inventory_binding_mismatch')
    return inventory,page


@lru_cache(maxsize=6)
def recovered_gallery(path,archive_marker,inventory):
    from .web_inventory import inventory as capture_inventory

    with ZipFile(path) as archive:
        page = json_member(archive,'sha256/'+inventory,MAX_INVENTORY)
        original = page['originalSha256']
        member_bytes(archive,'sha256/'+original,MAX_SOURCE_HTML)
        rendition = page.get('assembledHtmlSha256') or original
        if not sha(rendition):
            raise invalid('coverage_capture_representation_invalid')
        data = member_bytes(archive,'sha256/'+rendition,MAX_SOURCE_HTML)
    captured = capture_inventory(data,page['url'],original_sha=original,browser=page['coverage'].get('browser'))
    return tuple({**block,'archiveGalleryRecovered':True} for block in captured['blocks'] if block.get('galleryItem'))


def gallery_rows(archive,inventory,page):
    if any(block.get('galleryItem') for block in page['blocks']):
        return ()
    path = archive.filename
    metadata = stat(path)
    return recovered_gallery(path,(metadata.st_size,metadata.st_mtime_ns,metadata.st_ino),inventory)


def publisher_rows(archive,page,record):
    from .web_sector_reading import published_rows

    browser = page.get('coverage',{}).get('browser',{})
    declared = record.get('coverage',{}).get('browser',{})
    sources = browser.get('datasets') or []
    if not sources or len(sources)>24 or sources!=declared.get('datasets'):
        return {}
    refs = {item.get('blob') for item in sources}
    if not all(sha(ref) for ref in refs):
        return {}
    budget = 8*1024**2
    data = []
    for ref in sorted(refs):
        body = member_bytes(archive,'sha256/'+ref,budget)
        budget -= len(body)
        data.append((ref,json.loads(body)))
    return published_rows(data)


def publisher_binding(item,rows):
    from .web_sector_reading import CATALOGUE_FIELDS

    if item.get('kind')!='tableRow' or not item.get('cells'):
        return None
    cells = {c['label']:c['text'] for c in item['cells']}
    if len(cells)!=len(item['cells']) or not CATALOGUE_FIELDS.keys()<=cells.keys():
        return None
    matches = [proof for values,proof in rows.get((item.get('place'),item.get('number')),())
               if all(cells[k]==values[k].strip() for k in CATALOGUE_FIELDS)]
    identities = {(p['collection'],p['sourceSectorId'],p['sourceRowId']) for p in matches}
    if len(identities)!=1:
        return None
    proof = dict(zip(('collection','sourceSectorId','sourceRowId'),next(iter(identities)),strict=True))
    return {**proof,'datasetShas':sorted({p['datasetSha256'] for p in matches})}


def website(edition,section):
    path = blobs.path(edition['original_blob'])
    marker = stat(path)
    return website_capture(str(edition['id']),section,path,(marker.st_dev,marker.st_ino,marker.st_size,marker.st_mtime_ns))


@lru_cache(maxsize=6)
def website_capture(edition,section,path,archive_marker):
    with ZipFile(path) as archive:
        manifest = json_member(archive,'manifest.json',MAX_MANIFEST)
        bodies = originals(manifest)
        result = []
        for record in manifest.get('documents',[]):
            if record.get('alias') or not same_sector(record['url'],section):
                continue
            inventory,page = document(archive,record)
            try:
                publisher = publisher_rows(archive,page,record)
            except (HTTPException,OSError,ValueError,TypeError,KeyError,AttributeError):
                publisher = {}
            try:
                recovered = gallery_rows(archive,inventory,page)
            except (HTTPException,OSError,ValueError,TypeError,KeyError):
                recovered = ()
                location = {'sourceUrl':page['url'],'sourceSha256':page['originalSha256'],'inventorySha256':inventory}
                result.append(({'key':digest([edition,section,RECIPE,location,'galleryRecovery']),
                    'kind':'captureHold','locator':location,'status':'capture_gallery_metadata_not_retained'},[]))
            for block in [*page['blocks'],*recovered]:
                kind,report = contents(block)
                if kind is None:
                    continue
                loc = scope_of(page,block,inventory)
                key = digest([edition,section,RECIPE,loc,kind])
                evidence = [{'kind':'capture-block','recordKind':kind,'section':section,'locator':loc}]
                original = None
                if kind=='gallery':
                    gallery = block['galleryItem']
                    matches = {bodies[url] for url in (gallery.get('assetUrl'),gallery.get('declaredUrl')) if url in bodies}
                    original = next(iter(matches)) if len(matches)==1 else None
                    if original:
                        evidence.append({'kind':'source-preview','originalSha256':original,'slot':report['slot'],
                                         'representation':{'frame':'full-original','maximumEdge':1280}})
                    report['originalStatus'] = 'bound' if original else ('capture_original_ambiguous' if matches else 'capture_original_not_retained')
                entry = {'key':key,'kind':kind,'locator':loc,'originalSha256':original,**report}
                if proof:=publisher_binding(entry,publisher):
                    entry['publisherRecord'] = proof
                    entry['publisherLanguageGroup'] = next((alt['url'] for alt in page.get('alternates',[])
                                                             if alt.get('language')=='x-default'),None)
                result.append((entry,evidence))
                if len(result)>MAX_ITEMS:
                    raise HTTPException(422,'coverage_item_limit')
        if not result:
            raise HTTPException(404,'coverage_sector_capture_not_retained')
    return result


def pdf(db,edition):
    records = db.execute("""SELECT p.id,p.number,p.sha256,p.blob,p.image_blob,
        p.geometry->'imageRegions' AS regions,u.receipt->>'imageSha256' AS image_sha,
        u.receipt->>'textSha256' AS captured_sha
        FROM pages p JOIN units u ON u.id=p.unit_id AND u.version_id=p.version_id
        WHERE p.version_id=%s ORDER BY p.number LIMIT %s""",(edition['id'],MAX_PDF_PAGES)).fetchall()
    if not records:
        raise HTTPException(404,'coverage_pdf_capture_not_retained')
    if len(records)>=MAX_PDF_PAGES:
        raise HTTPException(422,'coverage_pdf_page_limit')
    result = []
    for row in records:
        locator = {'page':row['number'],'pageId':str(row['id']),'expectedTextSha256':row['sha256']}
        image_bound = sha(row['image_blob']) and row['image_sha']==row['image_blob']
        evidence = [{'kind':'page-text',**locator,'quote':None,'region':None}]
        if image_bound:
            evidence.append({'kind':'page-image',**locator,'quote':None,'region':None})
        capture = {key:row[key] for key in ('blob','captured_sha','regions')}
        result.append(({'kind':'pdfPage','key':digest([str(edition['id']),RECIPE,locator]),'locator':locator,
                        'status':'captured','imageStatus':'bound' if image_bound else 'capture_page_render_unverified',
                        '_capture':capture},evidence))
    return result


def coverage(db,edition,section):
    try:
        if edition['media_type']=='application/pdf':
            return pdf(db,edition)
        return website(edition,section)
    except FileNotFoundError as error:
        raise HTTPException(404,'coverage_archive_not_retained') from error
    except (OSError,BadZipFile,ValueError,TypeError,KeyError,AttributeError) as error:
        raise invalid('coverage_archive_unverified') from error


def block_evidence(edition,spec):
    loc = spec['locator']
    within_scope(edition,spec['section'],loc['sourceUrl'])
    try:
        with ZipFile(blobs.path(edition['original_blob'])) as archive:
            inventory = loc['inventorySha256']
            if not sha(inventory):
                raise invalid('coverage_inventory_digest_missing')
            page = json_member(archive,'sha256/'+inventory,MAX_INVENTORY)
            if (page['url'],page['language'],page['originalSha256'])!=(loc['sourceUrl'],loc['language'],loc['sourceSha256']):
                raise invalid('coverage_inventory_binding_mismatch')
            blocks = gallery_rows(archive,inventory,page) if loc['archiveGalleryRecovered'] else page['blocks']
            matches = [block for block in blocks if scope_of(page,block,inventory)==loc]
            if len(matches)!=1:
                raise invalid('coverage_block_locator_unverified')
            kind,data = contents(matches[0])
            if kind!=spec['recordKind']:
                raise invalid('coverage_block_kind_changed')
            body = canonical({'kind':kind,'locator':loc,**data})
            if len(body)>MAX_TEXT:
                raise HTTPException(413,'evidence_byte_limit')
            return body,'application/json',loc['sourceSha256']
    except FileNotFoundError as error:
        raise HTTPException(404,'coverage_archive_not_retained') from error
    except (OSError,BadZipFile,ValueError,TypeError,KeyError,AttributeError) as error:
        raise invalid('coverage_archive_unverified') from error
