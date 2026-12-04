"""Seal the normal web intake in the same archive format the deterministic reader consumes."""
from collections import deque
from hashlib import file_digest
from io import BytesIO
import socket
from urllib.parse import urlsplit
from zipfile import BadZipFile, ZipFile

import httpx
from PIL import Image
from psycopg.types.json import Jsonb

from . import blobs, capture, web_documents, website_map_capture, website_pitch_capture
from .db import canonical, connect, foreground_unit, stable_id
from .intake import WEBSITE_ALIAS
from .source_imports import failure, submit_current
from .web_inventory import RECIPE, submitted_path, website_root
from .workflows import pdf_link


SUBMISSION = 'deterministic_website_submission'


def retain_capture(db, version, kind, url, receipt):
    key=stable_id(version,'deterministic-capture-v1',kind,url)
    identifier=foreground_unit(db,version,kind,key,{'url':url})
    db.execute("""UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s AND
                  (receipt IS NULL OR receipt ? 'skipped' OR receipt#>>'{document,coverage,complete}'='false')""",
               (Jsonb(receipt),identifier))
    return db.execute('SELECT receipt FROM units WHERE id=%s',(identifier,)).fetchone()['receipt']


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
        return retain_capture(db,version,kind,url,receipt)


def submitted_document(url):
    response=capture.fetch(url,submitted_page=True)
    if 'pdfBlob' in response:
        return {'requestedUrl':url,'finalUrl':response['url'],'mediaType':'application/pdf','sha256':response['pdfBlob'],
                'sizeBytes':response['sizeBytes'],'pages':response['pages']}
    return {'requestedUrl':url,'finalUrl':response['url'],'mediaType':'text/html','sha256':blobs.put(response['data'])}


def pdf_receipt(submission):
    return {'pdfCapture':{k:v for k,v in submission.items() if k!='mediaType'}}


def document(url, *, submitted=False, frozen=None):
    if submitted and frozen is None:
        frozen=submitted_document(url)
    if frozen:
        if frozen['mediaType']=='application/pdf':
            return pdf_receipt(frozen)
        final,original=frozen['finalUrl'],frozen['sha256']
    else:
        response=capture.fetch(url)
        if 'pdf' in response:
            return {'url':url,'skipped':'linked_pdf','linkedPdf':response['pdf']}
        if 'data' not in response:
            return {'url':url,'skipped':response['skipped']}
        final,original=response['url'],blobs.put(response['data'])
    result=web_documents.capture_page({'url':final,'blob':original})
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


def seal_pdf(db, version, receipt):
    sha=receipt['sha256']
    sealed=db.execute("""UPDATE versions SET sha256=%s,original_blob=%s,media_type='application/pdf',
                    web_recipe=NULL,capture_closed=true WHERE id=%s AND current AND original_blob IS NULL
                    RETURNING id""", (sha,sha,version['id'])).fetchone()
    if sealed:
        submit_current(db,version['source_id'])
    elif not db.execute("""SELECT id FROM versions WHERE id=%s AND current AND capture_closed
                             AND original_blob=%s AND sha256=%s AND media_type='application/pdf'""",
                        (version['id'],sha,sha)).fetchone():
        return 'blocked',{'reason':'source_basis_changed','retryOn':'new_edition'}
    return 'completed',{'sealedOriginalSha256':sha,'pdfCapture':receipt}


def submission_conflict(submission, canonical_id, existing_sha):
    return 'blocked',{'reason':'submitted_source_edition_conflict','retryOn':'new_edition',
                      'phase':'classify_submitted_url','canonicalSourceId':str(canonical_id),
                      'existingSha256':existing_sha,'submittedCapture':submission}


def archive_contains_submission(archive_sha, submission):
    from .source_readers import json_member

    url,sha=submission['finalUrl'],submission['sha256']
    try:
        with ZipFile(blobs.path(archive_sha)) as archive:
            manifest=json_member(archive,'manifest.json')
            if (manifest.get('recipe')!=RECIPE or
                    not any(doc['url']==url for doc in manifest['documents']) or
                    not any(original['url']==url and original['original']==sha for original in manifest['originals'])):
                return False
            member=archive.getinfo('sha256/'+sha)
            if member.file_size>capture.MAX_HTML:
                return False
            with archive.open(member) as original:
                return file_digest(original,'sha256').hexdigest()==sha
    except (OSError,ValueError,KeyError,AttributeError,TypeError,BadZipFile):
        return False


def bind_submission(version, submission, url, scope):
    """Return a terminal result or the scope the submitted edition should capture."""
    requested=submission['requestedUrl']
    identity=f'web:{url}:{scope}'
    source_id=version['source_id']
    with connect() as db:
        for key in (f'web:{requested}:website',identity):
            db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',(key,))
        active=db.execute("""SELECT 1 FROM sources s JOIN versions v ON v.source_id=s.id
            WHERE s.id=%s AND s.retired_at IS NULL AND v.id=%s AND v.current AND v.original_blob IS NULL
            FOR UPDATE OF s,v""",(source_id,version['id'])).fetchone()
        if not active:
            return ('blocked',{'reason':'source_basis_changed','retryOn':'new_edition'}),None
        target=db.execute("""SELECT s.id,s.retired_at FROM sources s
            WHERE s.identity=%s OR (s.kind='web' AND s.scope=%s AND s.url=%s AND s.retired_at IS NULL)
            ORDER BY (s.identity=%s) DESC,s.created_at LIMIT 1 FOR UPDATE OF s""",
            (identity,scope,url,identity)).fetchone()
        if target:
            edition=db.execute("""SELECT id AS version_id,original_blob,media_type,sha256 FROM versions
                WHERE source_id=%s AND current FOR UPDATE""",(target['id'],)).fetchone()
            if target['retired_at'] or not edition:
                return ('blocked',{'reason':'submitted_source_identity_conflict','retryOn':'new_edition',
                                   'submittedCapture':submission}),None
            target.update(edition)

        canonical_id=target['id'] if target else source_id
        if scope=='website':
            if target and target['original_blob'] and not archive_contains_submission(target['original_blob'],submission):
                # The root already has an immutable edition. Keep this explicit submission as its own page and source.
                db.execute("UPDATE sources SET scope='page',parent_id=%s WHERE id=%s",(canonical_id,source_id))
                return None,'page'
            db.execute("""UPDATE sources SET url_aliases=url_aliases || jsonb_build_array(%s::text)
                WHERE id=%s AND NOT url_aliases ? %s""",(requested,canonical_id,requested))
        if scope=='page':
            if target and target['original_blob']:
                if target['media_type']!='application/pdf' or (
                        target['sha256']!=submission['sha256'] or target['original_blob']!=submission['sha256']):
                    return submission_conflict(submission,canonical_id,target['original_blob']),None
            else:
                edition_id=target['version_id'] if target else version['id']
                receipt=retain_capture(db,edition_id,'deterministic_document',requested,pdf_receipt(submission))
                recorded_pdf=receipt.get('pdfCapture',{})
                if recorded_pdf.get('sha256')!=submission['sha256']:
                    return submission_conflict(submission,canonical_id,
                                               recorded_pdf.get('sha256') or receipt.get('original',{}).get('sha256')),None
                sealed=seal_pdf(db,{'id':edition_id,'source_id':canonical_id},recorded_pdf)
                if sealed[0]!='completed':
                    return sealed,None
        if not target:
            db.execute('UPDATE sources SET identity=%s,url=%s,scope=%s WHERE id=%s',(identity,url,scope,source_id))
            return (sealed,None) if scope=='page' else (None,scope)

        if not target['original_blob']:
            retain_capture(db,target['version_id'],SUBMISSION,requested,submission)

        outcome={'canonicalSourceId':str(canonical_id),'submittedCapture':submission}
        foreground_unit(db,version['id'],WEBSITE_ALIAS,str(canonical_id),outcome)
        db.execute('''UPDATE sources SET identity=%s,retired_at=now(),monitor_minutes=NULL,next_check_at=NULL
                      WHERE id=%s''',(f'website-submission:{source_id}',source_id))
        # A retired intake cannot be claimed again after a crash. Close its job within this transaction.
        db.execute("""UPDATE source_import_runs SET state='completed',outcome=%s,due_at=NULL,updated_at=now()
            WHERE version_id=%s AND input->>'step'='discover' AND state='running'""",(Jsonb(outcome),version['id']))
        return ('completed',outcome),None


def classify_submission(vid, url):
    def read(address):
        # An explicit page registration may already have sealed this exact PDF.
        with connect() as db:
            known=db.execute("""SELECT u.receipt->'pdfCapture' AS capture FROM sources s
                JOIN versions v ON v.source_id=s.id AND v.current
                JOIN units u ON u.version_id=v.id AND u.kind='deterministic_document'
                WHERE s.identity=%s AND s.retired_at IS NULL AND v.media_type='application/pdf'
                AND u.receipt->'pdfCapture'->>'requestedUrl'=%s AND u.receipt->'pdfCapture'->>'sha256'=v.sha256
                LIMIT 1""",(f'web:{address}:page',address)).fetchone()
        return {**known['capture'],'mediaType':'application/pdf'} if known else submitted_document(address)

    try:
        return captured(vid,SUBMISSION,url,read),None
    except capture.CaptureError as error:
        state,outcome=failure(error)
    except socket.gaierror as error:
        state,outcome=failure(capture.CaptureError('website_unavailable',300) if error.errno==socket.EAI_AGAIN
                              else capture.CaptureError('website_name_unresolved',300))
    except (httpx.TransportError,TimeoutError):
        state,outcome=failure(capture.CaptureError('website_unavailable',300))
    except (ValueError,httpx.InvalidURL):
        state,outcome=failure(capture.CaptureError('invalid_source_url'))
    outcome.update(phase='classify_submitted_url',submittedCapture={'requestedUrl':url})
    return None,(state,outcome)


def seal(version):
    url=version['url']
    if version['kind']!='web' or not url:
        return 'blocked',{'reason':'immutable_original_required','retryOn':'source_capture'}
    vid=str(version['id'])
    if version['scope']=='website' and submitted_path(url) and not capture.pdf_url(url):
        submission,issue=classify_submission(vid,url)
        if issue:
            return issue
        if submission['mediaType']=='application/pdf':
            scope='page'
        else:
            scope,url='website',website_root(url)
            if not capture.in_scope(submission['finalUrl'],url,scope):
                return 'blocked',{'reason':'submitted_website_redirect_out_of_scope','retryOn':'source_capture',
                                  'phase':'classify_submitted_url','submittedCapture':submission}
        resolved,scope=bind_submission(version,submission,url,scope)
        if resolved:
            return resolved
        if scope=='page':
            url=submission['requestedUrl']
        version={**version,'url':url,'scope':scope}

    with connect() as db:
        submissions=[row['receipt'] for row in db.execute("""SELECT receipt FROM units
            WHERE version_id=%s AND kind=%s AND receipt IS NOT NULL ORDER BY input_key LIMIT %s""",
            (vid,SUBMISSION,capture.UPLOAD_ARCHIVE_LIMITS['entries']+1))]
    if len(submissions)>capture.UPLOAD_ARCHIVE_LIMITS['entries']:
        return 'blocked',{'reason':'source_page_limit','retryOn':'source_or_reader_change'}
    frozen={item['finalUrl']:item for item in submissions}
    frozen.update((item['requestedUrl'],item) for item in submissions)
    submitted = version['scope']=='page' or capture.pdf_url(url)
    original = captured(vid,'deterministic_document',url,
                        lambda target:document(target,submitted=True,frozen=frozen.get(target))) if submitted else None
    if original and 'pdfCapture' in original:
        with connect() as db:
            return seal_pdf(db,version,original['pdfCapture'])
    discovery=(captured(vid,'deterministic_discovery',url,web_documents.discover)
               if version['scope']=='website' else {'links':[url],'discoveryRecords':[]})
    pending=deque((target,url) for target in (url,*discovery['links'],*(item['requestedUrl'] for item in submissions)))
    seen=set()
    docs,originals={},{}
    assets=set()
    hashes={r['blob'] for r in discovery['discoveryRecords']} | {item['sha256'] for item in submissions}
    while pending:
        target,referrer=pending.popleft()
        if (target in seen or urlsplit(target).scheme not in ('http','https') or not urlsplit(target).hostname
                or capture.pdf_url(target) or not capture.in_scope(target,url,version['scope'])):
            continue
        if len(seen)>=capture.UPLOAD_ARCHIVE_LIMITS['entries']:
            return 'blocked',{'reason':'source_page_limit','nextUrl':target,'retryOn':'source_or_reader_change'}
        seen.add(target)
        held=frozen.get(target)
        if held and held['finalUrl'] in docs:
            continue
        item=original if submitted and target==url else captured(
            vid,'deterministic_document',target,lambda address:document(address,frozen=held))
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
    if total>capture.UPLOAD_ARCHIVE_LIMITS['bytes']:
        return 'blocked',{'reason':'source_capture_byte_limit','retryOn':'source_or_reader_change'}
    from . import website_sector_overview
    doc_records = sorted(docs.values(),key=lambda d:(d['language'],d['url']))
    selected_overviews = website_sector_overview.freeze(doc_records,vid,captured)
    for record in selected_overviews:
        if record.get('url'):
            assets.discard(record['url'])
        for image in record.get('images', []):
            original = image['sha256']
            assets.discard(image['url'])
            originals[image['url']] = {'url':image['url'],'sha256':original,'original':original,'image':original}
            for capture_record in (image,*image.get('renditions',[])):
                sha = capture_record['sha256']
                if sha not in hashes:
                    total += capture_record['bytes']
                    hashes.add(sha)
    if total > capture.UPLOAD_ARCHIVE_LIMITS['bytes']:
        return 'blocked',{'reason':'source_capture_byte_limit','retryOn':'source_or_reader_change'}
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
    if len(hashes)>capture.UPLOAD_ARCHIVE_LIMITS['entries']:
        return 'blocked',{'reason':'source_asset_limit','retryOn':'source_or_reader_change'}
    if selected_overviews:
        manifest['sectorOverviews'] = selected_overviews
    if submissions:
        manifest['submittedPages']=submissions
    linked, waiting = website_map_capture.freeze(manifest['documents'],vid,captured)
    if waiting:
        return 'waiting',waiting
    if linked:
        manifest['linkedMaps'] = linked
        maps = ({entry['sha256'] for entry in linked if 'sha256' in entry} |
                {image['sha256'] for entry in linked for image in entry.get('topoImages',[])}) - hashes
        total+=sum(blobs.path(sha).stat().st_size for sha in maps)
        if total>capture.UPLOAD_ARCHIVE_LIMITS['bytes']:
            return 'blocked',{'reason':'source_capture_byte_limit','retryOn':'source_or_reader_change'}
        hashes.update(maps)
        if len(hashes)>capture.UPLOAD_ARCHIVE_LIMITS['entries']:
            return 'blocked',{'reason':'source_asset_limit','retryOn':'source_or_reader_change'}
    pitch_documents, waiting = website_pitch_capture.freeze(manifest['documents'],vid,captured)
    if waiting:
        return 'waiting',waiting
    if pitch_documents:
        manifest['linkedPitchDocuments'] = pitch_documents
        pdfs = {entry['sha256'] for entry in pitch_documents if 'sha256' in entry} - hashes
        if total+sum(blobs.path(sha).stat().st_size for sha in pdfs)>capture.UPLOAD_ARCHIVE_LIMITS['bytes']:
            return 'blocked',{'reason':'source_capture_byte_limit','retryOn':'source_or_reader_change'}
        hashes.update(pdfs)
        if len(hashes)>capture.UPLOAD_ARCHIVE_LIMITS['entries']:
            return 'blocked',{'reason':'source_asset_limit','retryOn':'source_or_reader_change'}
    sha=blobs.bundle(canonical(manifest),hashes)
    with connect() as db:
        complete = not any(item.get('code') or item.get('captureAttempts') for item in selected_overviews)
        db.execute("""UPDATE versions SET sha256=%s,original_blob=%s,media_type='application/zip',capture_closed=%s
            WHERE id=%s AND current AND original_blob IS NULL""",(sha,sha,complete,vid))
        submit_current(db,version['source_id'])
    return 'completed',{'sealedOriginalSha256':sha}
