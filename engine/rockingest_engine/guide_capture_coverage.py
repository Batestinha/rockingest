"""Enumerate captured guide material independently of interpreted climb rows."""
from collections import Counter, defaultdict
from functools import lru_cache
from hashlib import sha256
from os import stat
import json
import re
from urllib.parse import urlsplit
from zipfile import BadZipFile, ZipFile

from bs4 import BeautifulSoup
from fastapi import HTTPException

from . import blobs, guide_capture_companions as companions
from .db import canonical, digest
from .guide_observer_evidence import MAX_SOURCE_HTML, MAX_TEXT, sha
from .guide_pdf_name_review import captured_page

RECIPE = 'guide-capture-coverage-v1'
MAX_MANIFEST = 4 * 1024**2
MAX_INVENTORY = 12 * 1024**2
MAX_ITEMS = 2200
MAX_COLUMNS = 64
MAX_CELL = 3000
MAX_PDF_PAGES = 201
HTML_SPACES = re.compile(r'[\t\n\f\r ]+')
ROW_IDENTITY_COLUMNS = frozenset(('#','Sub Sector','Route Name'))
CLASSIFICATION_COLUMNS = ('Style','Type')
INFORMATION_COLUMNS = ('Opened by','Date','Bolt Conditions','Rebolted')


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
    found = defaultdict(lambda:defaultdict(set))
    for item in manifest.get('originals',[]):
        if isinstance(item,dict) and item.get('image') and isinstance(item.get('url'),str) and sha(item.get('original')):
            acquisition = found[item['url']][item['original']]
            if sha(item['image']) and item['image']!=item['original']:
                acquisition.add(item['image'])
    return found


def stored_image(archive,member_counts,ref):
    name = 'sha256/'+ref
    member = archive.NameToInfo.get(name)
    return bool(member and member_counts[name]==1 and 0<member.file_size<=companions.MAX_SOURCE_IMAGE)


def frozen_provenance(parent,url,ref,encodings,*,rendition=False):
    distinctive = 'renditionSha256' if rendition else 'originalSha256'
    source = {'kind':'frozenArchive','archiveSha256':parent,'sourceUrl':url,distinctive:ref,'status':'bound'}
    if encodings:
        source['normalizedArchiveSha256s'] = sorted(encodings)
    return source


def publisher_renditions(archive,member_counts,parent,object_url,transforms,bodies):
    found = []
    identities = defaultdict(set)
    for url,transform in transforms.get(object_url,()):
        identity = digest(transform)
        for ref,encodings in sorted(bodies[url].items()):
            captured = frozen_provenance(parent,url,ref,encodings,rendition=True)
            captured['publisherTransform'] = transform
            identities[identity].add(ref)
            if not stored_image(archive,member_counts,ref):
                captured['status'] = 'capture_rendition_unverified'
            found.append((identity,captured))
    for key,captured in found:
        if captured['status']=='bound' and len(identities[key])>1:
            captured['status'] = 'capture_rendition_ambiguous'
        yield captured


def published_scope(page,section):
    if same_sector(page['url'],section):
        return True
    candidate,primary = urlsplit(page['url']),urlsplit(section)
    return (candidate.scheme,candidate.netloc,candidate.query)==(primary.scheme,primary.netloc,primary.query) and any(
        alt.get('language')=='x-default' and alt.get('url')==section for alt in page.get('alternates',[]))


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


def within_scope(edition,section,page):
    if edition['media_type']!='application/zip' or not published_scope(page,section):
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


def publisher_classifications(item,rows,*,columns=CLASSIFICATION_COLUMNS):
    """Preserve literal cells when another field differs only in HTML whitespace."""
    from .web_sector_reading import CATALOGUE_FIELDS

    if item.get('kind')!='tableRow' or item.get('status')!='captured':
        return None
    cells = {c['label']:c for c in item.get('cells',())}
    if len(cells)!=len(item.get('cells',())) or not CATALOGUE_FIELDS.keys()<=cells.keys():
        return None
    candidates = rows.get((item.get('place'),item.get('number')),())
    # Do not let a matching presentation row select between duplicate publisher
    # records. Every retained witness for the printed identity must agree.
    identities = {(p['collection'],p['sourceSectorId'],p['sourceRowId']) for _,p in candidates}
    if len(identities)!=1:
        return None
    if any(not all(cells[k]['text']==values[k].strip() if k in ROW_IDENTITY_COLUMNS else
                   rendered_cell(cells[k]['text'])==rendered_cell(values[k]) for k in CATALOGUE_FIELDS)
           for values,_ in candidates):
        return None
    columns = [{'column':cells[k]['column'],'label':k,'quote':cells[k]['text']} for k in columns
               if cells[k]['status']=='captured' and all(cells[k]['text']==v[k].strip() for v,_ in candidates)]
    if columns:
        return {'publisherRecord':dict(zip(('collection','sourceSectorId','sourceRowId'),identities.pop(),strict=True))
                | {'datasetShas':sorted({p['datasetSha256'] for _,p in candidates})},'columns':columns}


def rendered_cell(text):
    return HTML_SPACES.sub(' ',text).strip(' ') if isinstance(text,str) else text


def rendered_row(cells,columns=CLASSIFICATION_COLUMNS):
    exact = ROW_IDENTITY_COLUMNS.union(columns)
    return [(v['column'],v['label'],v['status'],v['text'] if v['label'] in exact else rendered_cell(v['text'])) for v in cells]


def native_row(block):
    state,ordinal,path = block.get('stateSha256'),block.get('stateRow'),block.get('domPath')
    return (state,ordinal,path) if sha(state) and type(ordinal) is int and ordinal>=0 and path else None


def retained_classification_rows(archive,page):
    from .web_inventory import inventory as capture_inventory

    original,rendition = page['originalSha256'],page.get('assembledHtmlSha256')
    if not sha(rendition):
        return {}
    member_bytes(archive,'sha256/'+original,MAX_SOURCE_HTML)
    raw = member_bytes(archive,'sha256/'+rendition,MAX_SOURCE_HTML)
    rendered = capture_inventory(raw,page['url'],original_sha=original,browser=page['coverage'].get('browser'))
    rows = defaultdict(list)
    for block in rendered['blocks']:
        if block['kind']=='row' and (key:=native_row(block)):
            rows[key].append(contents(block)[1].get('cells',[]))
    return rows


def website(edition,section,db=None):
    path = blobs.path(edition['original_blob'])
    registrations,overflow = companions.registrations(db,edition,section)
    return website_capture(str(edition['id']),section,path,companions.marker(path),edition['original_blob'],registrations,overflow)


def gallery_sources(archive,member_counts,parent,section,locator,report,gallery,primary,unique,bodies,transforms,registered,overflow):
    if report['slot'] is None:
        return {'originalStatus':'capture_gallery_placement_unverified'},[]
    media_urls = companions.media_urls(gallery)
    renditions = list(publisher_renditions(archive,member_counts,parent,companions.publisher_object(gallery),transforms,bodies))
    rendition_urls = {r['sourceUrl'] for r in renditions}
    pictures = [frozen_provenance(parent,url,ref,encodings) for url in sorted(media_urls-rendition_urls)
                for ref,encodings in sorted(bodies.get(url,{}).items())]
    supplemental = list(companions.candidates(gallery,primary,unique,section,registered))
    if not pictures and not supplemental:
        # A capture of the exact archived display URL is still the input read
        # by a legacy placement. Keep its explicit transformation provenance.
        for version in renditions:
            if version['sourceUrl'] not in media_urls:
                continue
            prior = {k:v for k,v in version.items() if k!='renditionSha256'}
            pictures.append({**prior,'originalSha256':version['renditionSha256']})
    for pic in pictures:
        # Presence and size are cheap. If a separate capture could conflict,
        # verify the original member before comparing the two raw identities.
        try:
            if not stored_image(archive,member_counts,pic['originalSha256']):
                raise invalid('coverage_original_byte_limit')
            if supplemental or len(pictures)>1:
                companions.image_bytes(archive,pic['originalSha256'])
        except (HTTPException,OSError,RuntimeError,KeyError,BadZipFile):
            pic['status'] = 'capture_frozen_image_unverified'
    # A bad manifest cannot select any neighbour's slot. Record it for this
    # sector only where the importer associated the archive with this section.
    missing_issue = next((issue for _,scopes,images,issue in registered if issue and scopes==(section,) and not images),None)
    verified = [pic for pic in (*pictures,*supplemental) if pic['status']=='bound']
    variants = [*pictures,*supplemental]
    identifiers = {v['originalSha256'] for v in verified}
    pending = next((v['status'] for v in variants if v['status']!='bound'),None)
    if len(identifiers)>1 or len({v['archiveSha256'] for v in supplemental})>1:
        status = 'capture_original_ambiguous'
    elif pending:
        status = pending
    elif overflow or missing_issue:
        status = ('capture_companion_limit' if overflow else missing_issue) if not pictures else 'bound'
    elif verified:
        status = 'bound'
    else:
        status = 'capture_original_not_retained'
    selected = verified[0] if status=='bound' else None
    provenance = {'originalStatus':status}
    if selected:
        provenance.update(originalSha256=selected['originalSha256'],originalProvenance=selected)
    if len(variants)>1 or variants and not selected:
        provenance['originalVariants'] = variants[:companions.MAX_COMPANIONS]
        if len(variants)>companions.MAX_COMPANIONS:
            provenance['additionalOriginalVariants'] = len(variants)-companions.MAX_COMPANIONS
    if renditions:
        provenance['renditions'] = renditions[:companions.MAX_COMPANIONS]
        provenance['renditionStatus'] = 'ambiguous' if any(r['status']=='capture_rendition_ambiguous' for r in renditions) else (
            'bound' if any(r['status']=='bound' for r in renditions) else 'capture_rendition_unverified')
        if len(renditions)>companions.MAX_COMPANIONS:
            provenance['additionalRenditions'] = len(renditions)-companions.MAX_COMPANIONS
    specs = []
    candidates = [selected] if selected else verified[:companions.MAX_COMPANIONS]
    for candidate in candidates:
        specs.append({'kind':'source-preview' if selected else companions.VARIANT_PREVIEW,
                      'originalSha256':candidate['originalSha256'],'slot':report['slot'],'galleryProvenance':candidate,
                      'section':section,'locator':locator,'representation':{'frame':'full-original','maximumEdge':1280}})
    for rendition in renditions[:companions.MAX_COMPANIONS]:
        if rendition['status']=='capture_rendition_unverified' or (
                selected and rendition['sourceUrl']==selected['sourceUrl'] and
                rendition['renditionSha256']==selected['originalSha256']):
            continue
        specs.append({'kind':companions.RENDITION_PREVIEW,'renditionSha256':rendition['renditionSha256'],
                      'slot':report['slot'],'galleryProvenance':rendition,'section':section,'locator':locator,
                      'representation':{'frame':'publisher-rendition','maximumEdge':1280}})
    return provenance,specs


@lru_cache(maxsize=6)
def website_capture(edition,section,path,archive_marker,parent,registrations,overflow):
    with ZipFile(path) as archive:
        manifest = json_member(archive,'manifest.json',MAX_MANIFEST)
        bodies = originals(manifest)
        transforms = defaultdict(list)
        for url in sorted(bodies):
            if transform:=companions.rendition_url(url):
                transforms[transform['publisherObjectUrl']].append((url,transform))
        member_counts = Counter(info.filename for info in archive.infolist())
        registered = tuple(companions.archives(parent,section,registrations))
        result = []
        records = [record for record in manifest.get('documents',[]) if not record.get('alias')]
        exact = [record for record in records if record['url']==section]
        primary_record = exact[0] if len(exact)==1 else None
        primary_page = document(archive,primary_record)[1] if primary_record else {}
        alternates = {a['url'] for a in primary_page.get('alternates',[]) if isinstance(a.get('url'),str)}
        ordered = ([primary_record] if primary_record else []) + [r for r in records if r is not primary_record]
        primary_gallery = defaultdict(list)
        for record in ordered:
            if not (same_sector(record['url'],section) or record['url'] in alternates):
                continue
            inventory,page = document(archive,record)
            if not published_scope(page,section):
                continue
            try:
                publisher = publisher_rows(archive,page,record)
            except (HTTPException,OSError,ValueError,TypeError,KeyError,AttributeError):
                publisher = {}
            rendered_rows = None
            try:
                recovered = gallery_rows(archive,inventory,page)
            except (HTTPException,OSError,ValueError,TypeError,KeyError):
                recovered = ()
                location = {'sourceUrl':page['url'],'sourceSha256':page['originalSha256'],'inventorySha256':inventory}
                result.append(({'key':digest([edition,section,RECIPE,location,'galleryRecovery']),
                    'kind':'captureHold','locator':location,'status':'capture_gallery_metadata_not_retained'},[]))
            blocks = [*page['blocks'],*recovered]
            local = defaultdict(list)
            for block in blocks:
                gallery = block.get('galleryItem')
                if gallery and type(gallery.get('index')) is int and isinstance(gallery.get('slug'),str):
                    local[gallery['index'],gallery['slug']].append(gallery)
            if record is primary_record:
                primary_gallery = local
                available = {(index+1,slug) for (index,slug),matches in local.items() if len(matches)==1}
                checked = []
                for ref,sections,images,issue in registered:
                    claims = {(image['slot'],image['slug']) for image in images}
                    missing = bool(claims and not claims<=available)
                    if sections==(section,) and (issue or missing):
                        provenance = {'kind':'galleryCompanion','archiveSha256':ref,'section':section}
                        status = issue or 'capture_companion_exact_placement_unverified'
                        result.append(({'key':digest([edition,section,RECIPE,provenance]),'kind':'captureHold',
                                        'locator':{'sourceUrl':section},'status':status,'captureProvenance':provenance},[]))
                    checked.append((ref,sections,images,issue or (
                        'capture_companion_exact_placement_unverified' if missing else None)))
                registered = tuple(checked)
            for block in blocks:
                kind,report = contents(block)
                if kind is None:
                    continue
                loc = scope_of(page,block,inventory)
                key = digest([edition,section,RECIPE,loc,kind])
                evidence = [{'kind':'capture-block','recordKind':kind,'section':section,'locator':loc}]
                original = None
                if kind=='gallery':
                    gallery = block['galleryItem']
                    placement = gallery.get('index'),gallery.get('slug')
                    peers = primary_gallery.get(placement,[]) if all(isinstance(v,(int,str)) for v in placement) else []
                    proven,extra = gallery_sources(archive,member_counts,parent,section,loc,report,gallery,
                        peers[0] if len(peers)==1 else None, bool(peers and len(local[placement])==1),
                        bodies,transforms,registered,overflow)
                    report.update(proven)
                    evidence.extend(extra)
                entry = {'key':key,'kind':kind,'locator':loc,'originalSha256':original,**report}
                if proof:=publisher_binding(entry,publisher):
                    entry['publisherRecord'] = proof
                    entry['publisherLanguageGroup'] = next((alt['url'] for alt in page.get('alternates',[])
                                                             if alt.get('language')=='x-default'),None)
                if proof:=publisher_classifications(entry,publisher,columns=(*CLASSIFICATION_COLUMNS,*INFORMATION_COLUMNS)):
                    if rendered_rows is None:
                        try:
                            rendered_rows = retained_classification_rows(archive,page)
                        except (HTTPException,OSError,ValueError,TypeError,KeyError):
                            rendered_rows = {}
                    archived = rendered_rows.get(native_row(block),())
                    if len(archived)==1:
                        for key,columns in (('_publisherClassifications',CLASSIFICATION_COLUMNS),
                                            ('_publisherInformation',INFORMATION_COLUMNS)):
                            proven = [cell for cell in proof['columns'] if cell['label'] in columns]
                            if proven and rendered_row(archived[0],columns)==rendered_row(entry['cells'],columns):
                                entry[key] = {**proof,'columns':proven}
                result.append((entry,evidence))
                if len(result)>MAX_ITEMS:
                    raise HTTPException(422,'coverage_item_limit')
        if not result:
            raise HTTPException(404,'coverage_sector_capture_not_retained')
        gallery_basis = digest([[item['key'],item.get('originalProvenance'),item.get('originalVariants'),
                                 item.get('originalStatus'),item.get('captureProvenance'),item.get('renditions')]
                                for item,_ in result
                                if item['kind']=='gallery' or item.get('captureProvenance')])
        for _,refs in result:
            for ref in refs:
                if 'galleryProvenance' in ref:
                    ref['galleryBasis'] = gallery_basis
    return result


def pdf(db,edition):
    records = db.execute("""SELECT p.id,p.number,p.sha256,p.blob,p.image_blob,
        p.geometry->'imageRegions' AS regions, p.width,p.height,
        encode(sha256(convert_to(p.geometry::text,'UTF8')),'hex') AS geometry_sha, u.receipt->>'imageSha256' AS image_sha,
        u.receipt->>'textSha256' AS captured_sha,u.kind AS capture_kind,
        CASE WHEN jsonb_typeof(p.geometry->'layers')='array'
             THEN jsonb_array_length(p.geometry->'layers')=1 AND p.geometry->>'imageSha256'=p.image_blob
             ELSE false END AS native_geometry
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
        capture = {**captured_page(row)['_capture'],'regions':row['regions'],
                   'geometrySha256':row.get('geometry_sha'),'frameSize':[row.get('width'),row.get('height')]}
        result.append(({'kind':'pdfPage','key':digest([str(edition['id']),RECIPE,locator]),'locator':locator,
                        'status':'captured','imageStatus':'bound' if image_bound else 'capture_page_render_unverified',
                        '_capture':capture},evidence))
    return result


def coverage(db,edition,section):
    try:
        if edition['media_type']=='application/pdf':
            return pdf(db,edition)
        return website(edition,section,db)
    except FileNotFoundError as error:
        raise HTTPException(404,'coverage_archive_not_retained') from error
    except (OSError,BadZipFile,ValueError,TypeError,KeyError,AttributeError) as error:
        raise invalid('coverage_archive_unverified') from error


def current_gallery_evidence(db,edition,section,item,spec):
    if spec.get('section')!=section:
        raise invalid('coverage_source_scope_mismatch')
    for entry,refs in website(edition,section,db):
        if entry['key']==item and any({**ref,'id':digest([item,ref])}==spec for ref in refs):
            return
    raise invalid('coverage_gallery_evidence_stale')


def block_evidence(edition,spec):
    loc = spec['locator']
    if edition['media_type']!='application/zip':
        raise invalid('coverage_source_scope_mismatch')
    try:
        with ZipFile(blobs.path(edition['original_blob'])) as archive:
            inventory = loc['inventorySha256']
            if not sha(inventory):
                raise invalid('coverage_inventory_digest_missing')
            page = json_member(archive,'sha256/'+inventory,MAX_INVENTORY)
            within_scope(edition,spec['section'],page)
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
