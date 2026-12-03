"""Seal the normal web intake in the same archive format the deterministic reader consumes."""
from collections import deque
from io import BytesIO

from PIL import Image
from psycopg.types.json import Jsonb

from . import blobs, capture, web_documents, website_map_capture
from .db import canonical, connect, foreground_unit, stable_id
from .source_imports import submit_current
from .web_inventory import RECIPE
from .workflows import pdf_link
from urllib.parse import urlsplit


def captured(version,kind,url,read):
    key=stable_id(version,'deterministic-capture-v1',kind,url)
    with connect() as db:
        row=db.execute('SELECT receipt FROM units WHERE id=%s',(stable_id(version,kind,key),)).fetchone()
    existing=(row or {}).get('receipt')
    if existing is not None and not existing.get('skipped') and (
            'document' not in existing or existing['document']['coverage']['complete']):
        return existing
    receipt=read(url)
    if receipt.get('skipped') or ('document' in receipt and not receipt['document']['coverage']['complete']):
        return receipt
    with connect() as db:
        identifier=foreground_unit(db,version,kind,key,{'url':url})
        db.execute("""UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s AND
                      (receipt IS NULL OR receipt ? 'skipped' OR receipt#>>'{document,coverage,complete}'='false')""",
                   (Jsonb(receipt),identifier))
        return db.execute('SELECT receipt FROM units WHERE id=%s',(identifier,)).fetchone()['receipt']


def document(url, *, submitted=False):
    response=capture.fetch(url,submitted_page=True) if submitted else capture.fetch(url)
    if 'pdfBlob' in response:
        return {'pdfCapture':{'requestedUrl':url,'finalUrl':response['url'],'sha256':response['pdfBlob'],
                              'sizeBytes':response['sizeBytes'],'pages':response['pages']}}
    if 'pdf' in response:
        return {'url':url,'skipped':'linked_pdf','linkedPdf':response['pdf']}
    if 'data' not in response:
        return {'url':url,'skipped':response['skipped']}
    original=blobs.put(response['data'])
    result=web_documents.capture_page({'url':response['url'],'blob':original})
    page=result['inventory']
    browser=page['coverage']['browser']
    hashes={original,result['inventoryBlob'],*[r['blob'] for k in ('states','datasets') for r in browser.get(k,[])]}
    if page.get('assembledHtmlSha256'):
        hashes.add(page['assembledHtmlSha256'])
    return {'document':{'url':page['url'],'language':page['language'],'inventory':result['inventoryBlob'],
                        'coverage':page['coverage']},'hashes':sorted(hashes),'links':result['links'],'pdfs':result['pdfs'],
            'assets':sorted(set(page['assets'])|{b['galleryItem']['assetUrl'] for b in page['blocks'] if b.get('galleryItem')}),
            'original':{'url':page['url'],'sha256':original,'original':original,'image':None}}


def picture(url):
    result=capture.inline_image(url) if url.startswith('data:') else capture.fetch(url,image_only=True)
    if not result or 'data' not in result:
        return {'skipped':'source_image_unavailable','url':url}
    with Image.open(BytesIO(result['data'])) as image:
        image.verify()
    sha=blobs.put(result['data'])
    return {'url':result['url'],'sha256':sha,'original':sha,'image':sha}


def seal_pdf(version, receipt):
    sha = receipt['sha256']
    with connect() as db:
        sealed = db.execute("""UPDATE versions SET sha256=%s,original_blob=%s,media_type='application/pdf',
                    web_recipe=NULL,capture_closed=true WHERE id=%s AND current AND original_blob IS NULL
                    RETURNING id""", (sha,sha,version['id'])).fetchone()
        if sealed:
            submit_current(db,version['source_id'])
        elif not db.execute("""SELECT id FROM versions WHERE id=%s AND current AND capture_closed
                                 AND original_blob=%s AND sha256=%s AND media_type='application/pdf'""",
                            (version['id'],sha,sha)).fetchone():
            return 'blocked',{'reason':'source_basis_changed','retryOn':'new_edition'}
    return 'completed',{'sealedOriginalSha256':sha,'pdfCapture':receipt}


def seal(version):
    url=version['url']
    if version['kind']!='web' or not url:
        return 'blocked',{'reason':'immutable_original_required','retryOn':'source_capture'}
    vid=str(version['id'])
    submitted = version['scope']=='page' or capture.pdf_url(url)
    original = captured(vid,'deterministic_document',url,lambda target:document(target,submitted=True)) if submitted else None
    if original and 'pdfCapture' in original:
        return seal_pdf(version,original['pdfCapture'])
    discovery=(captured(vid,'deterministic_discovery',url,web_documents.discover)
               if version['scope']=='website' else {'links':[url],'discoveryRecords':[]})
    pending=deque((target,url) for target in (url,*discovery['links']))
    seen=set()
    docs,originals={},{}
    assets=set()
    hashes={r['blob'] for r in discovery['discoveryRecords']}
    while pending:
        target,referrer=pending.popleft()
        if (target in seen or urlsplit(target).scheme not in ('http','https') or not urlsplit(target).hostname
                or capture.pdf_url(target) or not capture.in_scope(target,url,version['scope'])):
            continue
        if len(seen)>=capture.UPLOAD_ARCHIVE_LIMITS['entries']:
            return 'blocked',{'reason':'source_page_limit','nextUrl':target,'retryOn':'source_or_reader_change'}
        seen.add(target)
        item=original if submitted and target==url else captured(vid,'deterministic_document',target,document)
        pdfs = item.get('pdfs', [])
        if 'linkedPdf' in item:
            pdfs = [{'url':item['linkedPdf'],'label':target,'referrer':referrer}]
        if pdfs:
            with connect() as db:
                for pdf in pdfs:
                    pdf_link(db,version['source_id'],vid,pdf['url'],pdf['label'],pdf['referrer'])
        if 'document' not in item:
            continue
        page=item['document']
        if not page['coverage']['complete']:
            return 'blocked',{'reason':'incomplete_source_capture','url':target,'retryOn':'source_capture'}
        docs[page['url']]=page
        originals[page['url']]=item['original']
        hashes.update(item['hashes'])
        assets.update(item['assets'])
        pending.extend((link,page['url']) for link in item['links'])
    if not docs:
        return 'blocked',{'reason':'no_captured_documents','url':url,'retryOn':'source_capture'}
    if len(assets)+len(hashes)>capture.UPLOAD_ARCHIVE_LIMITS['entries']:
        return 'blocked',{'reason':'source_asset_limit','retryOn':'source_or_reader_change'}
    total=sum(blobs.path(sha).stat().st_size for sha in hashes)
    for target in sorted(assets):
        image=captured(vid,'deterministic_image',target,picture)
        if image.get('skipped'):
            return 'blocked',{'reason':image['skipped'],'url':target,'retryOn':'source_capture'}
        originals[target]=image
        if image['original'] not in hashes:
            total+=blobs.path(image['original']).stat().st_size
        if total>capture.UPLOAD_ARCHIVE_LIMITS['bytes']:
            return 'blocked',{'reason':'source_capture_byte_limit','retryOn':'source_or_reader_change'}
        hashes.add(image['original'])
    manifest={'recipe':RECIPE,'documents':sorted(docs.values(),key=lambda d:(d['language'],d['url'])),
              'originals':sorted(originals.values(),key=lambda o:(o['url'],o['sha256'])),'discovery':discovery['discoveryRecords']}
    linked, waiting = website_map_capture.freeze(manifest['documents'],vid,captured)
    if waiting:
        return 'waiting',waiting
    if linked:
        manifest['linkedMaps'] = linked
        maps = ({entry['sha256'] for entry in linked if 'sha256' in entry} |
                {image['sha256'] for entry in linked for image in entry.get('topoImages',[])}) - hashes
        if total+sum(blobs.path(sha).stat().st_size for sha in maps)>capture.UPLOAD_ARCHIVE_LIMITS['bytes']:
            return 'blocked',{'reason':'source_capture_byte_limit','retryOn':'source_or_reader_change'}
        hashes.update(maps)
        if len(hashes)>capture.UPLOAD_ARCHIVE_LIMITS['entries']:
            return 'blocked',{'reason':'source_asset_limit','retryOn':'source_or_reader_change'}
    sha=blobs.bundle(canonical(manifest),hashes)
    with connect() as db:
        db.execute("""UPDATE versions SET sha256=%s,original_blob=%s,media_type='application/zip',capture_closed=true
            WHERE id=%s AND current AND original_blob IS NULL""",(sha,sha,vid))
        submit_current(db,version['source_id'])
    return 'completed',{'sealedOriginalSha256':sha}
