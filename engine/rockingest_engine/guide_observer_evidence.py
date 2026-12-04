"""Resolve only evidence named by an authenticated current guide-ledger item."""
from hashlib import sha256
from io import BytesIO
from collections import OrderedDict
import re
from threading import Lock
from uuid import UUID
from zipfile import BadZipFile, ZipFile

from bs4 import BeautifulSoup
from fastapi import HTTPException
from PIL import Image

from . import blobs, capture
from .db import canonical

MAX_EVIDENCE_BYTES = 1024**2
MAX_SOURCE_HTML = 8 * 1024**2
MAX_SOURCE_IMAGE = 24 * 1024**2
PREVIEW_EDGE = 1280
MAX_PREVIEW_SOURCE_PIXELS = 40_000_000
MAX_PREVIEW_SOURCE_EDGE = 20_000
MAX_TEXT = 64 * 1024
MAX_SPECS = 128
STEP = r'[a-z][a-z0-9-]*:nth-of-type\([1-9][0-9]{0,5}\)'
DOM = re.compile(rf'{STEP}(?: > {STEP}){{0,64}}')
_PREVIEWS = OrderedDict()
_PREVIEW_LOCK = Lock()


def sha(value):
    return isinstance(value,str) and re.fullmatch(r'[a-f0-9]{64}',value) is not None


def page_id(value):
    try:
        return str(UUID(value))
    except (ValueError,TypeError,AttributeError):
        return None


def as_dict(value):
    return value if isinstance(value,dict) else {}


def text_spec(holder, loc, appearance):
    table = as_dict(loc.get('table'))
    nested = as_dict(holder.get('locator'))
    fields = {**loc,**table,**nested}
    quote = holder.get('quote') or holder.get('sourceText') or fields.get('row')
    quote = quote if isinstance(quote,str) and 0<len(quote)<=4000 else None
    if number := next((v for v in (fields.get('page'),fields.get('pageNumber')) if type(v) is int and v>0),None):
        return {'kind':'page-text','appearanceKey':appearance,'page':number,'pageId':page_id(fields.get('pageId')),
                'expectedTextSha256':fields.get('textSha256') or fields.get('sourceSha256'),
                'quote':quote,'region':fields.get('rowRegion') or fields.get('region')}
    if sha(fields.get('sourceSha256')) and fields.get('sourceUrl') and fields.get('domPath'):
        return {'kind':'captured-dom','appearanceKey':appearance,**{key:fields.get(key) for key in
                ('sourceUrl','sourceSha256','domPath','stateSha256','stateRow','block')}}
    return None


def image_spec(holder, appearance, expected):
    original = holder.get('originalSha256') or expected
    crop = as_dict(holder.get('crop'))
    if (sha(original) and sha(crop.get('sha256')) and crop.get('sourceOriginalSha256')==original and
            (not expected or expected==original)):
        box,pixels = crop.get('sourcePixelBox'),crop.get('pixels')
        if (isinstance(box,list) and len(box)==4 and all(type(v) is int and 0<=v<=100_000 for v in box) and
                box[0]<box[2] and box[1]<box[3] and isinstance(pixels,list) and len(pixels)==2 and
                all(type(v) is int and 0<v<=384 for v in pixels)):
            return {'kind':'source-crop','appearanceKey':appearance,'originalSha256':original,
                    'sha256':crop['sha256'],'sourcePixelBox':box,'pixels':pixels}
    return None


def evidence_specs(holder, *, appearance=None):
    """No client input supplies the source locator, crop or digest."""
    loc = as_dict(holder.get('source')) or as_dict(holder.get('citation')) or holder
    text = text_spec(holder,loc,appearance)
    if text:
        yield text
        if appearance and text['kind']=='page-text':
            yield {**text,'kind':'page-image'}
    original = holder.get('originalSha256')
    panel = as_dict(holder.get('panel'))
    if sha(original) and (appearance or holder.get('slot') is not None or holder.get('panelId')):
        photo = {'kind':'source-image','appearanceKey':appearance,'originalSha256':original,'slot':holder.get('slot'),
               'page':holder.get('page'),'panelId':panel.get('panelId') or holder.get('panelId'),
               'region':panel.get('panelBox') or holder.get('panelBox')}
        yield photo
        yield {**photo,'kind':'source-preview','representation':{'frame':'full-original','maximumEdge':PREVIEW_EDGE}}
    for issue in [holder,*holder.get('issues',[]),*holder.get('appearanceHolds',[]),*holder.get('sourceHolds',[])]:
        if isinstance(issue,dict):
            if spec := image_spec(issue,appearance,original):
                yield spec
    if not (sha(original) or text):
        yield {'kind':'unavailable','appearanceKey':appearance,'reason':'source_locator_not_retained'}


def read_blob(ref, limit=MAX_EVIDENCE_BYTES):
    if not sha(ref):
        raise HTTPException(409,'evidence_digest_unverified')
    try:
        with blobs.path(ref).open('rb') as stream:
            raw = stream.read(limit+1)
    except FileNotFoundError as error:
        raise HTTPException(404,'evidence_bytes_not_retained') from error
    if len(raw)>limit:
        raise HTTPException(413,'evidence_byte_limit')
    if sha256(raw).hexdigest()!=ref:
        raise HTTPException(409,'evidence_digest_mismatch')
    return raw


def source_image(edition, ref, limit=MAX_EVIDENCE_BYTES):
    try:
        return read_blob(ref,limit)
    except HTTPException as error:
        if error.status_code!=404 or edition['media_type']!='application/zip':
            raise
    try:
        with ZipFile(blobs.path(edition['original_blob'])) as archive:
            name = 'sha256/'+ref
            matches = [item for item in archive.infolist() if item.filename==name]
            if len(matches)!=1:
                raise HTTPException(404 if not matches else 409,
                                    'evidence_bytes_not_retained' if not matches else 'evidence_locator_ambiguous')
            member = matches[0]
            if member.file_size>limit:
                raise HTTPException(413,'evidence_byte_limit')
            with archive.open(member) as stream:
                data = stream.read(limit+1)
            if len(data)!=member.file_size or sha256(data).hexdigest()!=ref:
                raise HTTPException(409,'evidence_digest_mismatch')
            return data
    except FileNotFoundError as error:
        raise HTTPException(404,'evidence_bytes_not_retained') from error
    except (BadZipFile,RuntimeError,OSError) as error:
        raise HTTPException(409,'evidence_archive_unverified') from error


def unique(db, statement, params):
    rows = db.execute(statement,params).fetchall()
    if not rows:
        raise HTTPException(404,'evidence_locator_not_retained')
    if len(rows)!=1:
        raise HTTPException(409,'evidence_locator_ambiguous')
    return rows[0]


def pdf_page(db, edition, spec):
    if edition['media_type']!='application/pdf':
        raise HTTPException(409,'evidence_locator_wrong_format')
    return unique(db,"""SELECT p.id,p.number,p.sha256,p.blob,p.image_blob,u.receipt->>'imageSha256' AS image_sha,
        u.receipt->>'textSha256' AS captured_sha
        FROM pages p JOIN units u ON u.id=p.unit_id AND u.version_id=p.version_id
        WHERE p.version_id=%s AND p.number=%s AND (%s::uuid IS NULL OR p.id=%s) LIMIT 2""",
        (edition['id'],spec['page'],spec['pageId'],spec['pageId']))


def pdf_name_page(db, edition, spec):
    if edition['media_type']!='application/pdf':
        raise HTTPException(409,'evidence_locator_wrong_format')
    return unique(db,"""SELECT p.id,p.number,p.sha256,p.blob,p.image_blob,p.width,p.height,p.geometry,
        u.receipt->>'imageSha256' AS image_sha,u.receipt->>'textSha256' AS captured_sha,u.kind AS capture_kind,
        CASE WHEN jsonb_typeof(p.geometry->'layers')='array'
             THEN jsonb_array_length(p.geometry->'layers')=1 AND p.geometry->>'imageSha256'=p.image_blob
             ELSE false END AS native_geometry
        FROM pages p JOIN units u ON u.id=p.unit_id AND u.version_id=p.version_id
        WHERE p.version_id=%s AND p.number=%s AND p.id=%s LIMIT 2""",
        (edition['id'],spec['page'],spec['pageId']))


def page_text(db, edition, spec):
    page = pdf_page(db,edition,spec)
    expected = spec['expectedTextSha256']
    if (not sha(page['sha256']) or page['sha256']!=page['blob'] or page['captured_sha']!=page['sha256']
            or (expected is not None and expected!=page['sha256'])):
        raise HTTPException(409,'evidence_page_digest_mismatch')
    raw = read_blob(page['sha256'],MAX_TEXT)
    if quote := spec['quote']:
        try:
            visible = ' '.join(raw.decode('utf-8').split())
        except UnicodeDecodeError as error:
            raise HTTPException(409,'evidence_text_encoding_mismatch') from error
        if ' '.join(quote.split()) not in visible:
            raise HTTPException(409,'evidence_quote_not_in_page')
    return raw,'text/plain',page['sha256']


def pdf_page_image(db,edition,spec):
    page = pdf_page(db,edition,spec)
    if not sha(page['image_blob']):
        raise HTTPException(404,'evidence_page_image_not_retained')
    if (page['image_blob']!=page['image_sha'] or spec['expectedTextSha256'] is not None and
            page['sha256']!=spec['expectedTextSha256']):
        raise HTTPException(409,'evidence_page_digest_mismatch')
    raw = read_blob(page['image_blob'],MAX_SOURCE_IMAGE)
    return preview(raw,page['image_blob']),'image/jpeg',page['image_blob']


def captured_dom(db, edition, spec):
    dom = spec['domPath']
    if not isinstance(dom,str) or not DOM.fullmatch(dom):
        raise HTTPException(409,'evidence_dom_locator_unsupported')
    page = unique(db,"""SELECT p.blob,p.sha256,u.receipt->>'rawHtml' AS raw_sha,
        u.receipt->>'assembledHtml' AS assembled_sha
        FROM pages p JOIN units u ON u.id=p.unit_id AND u.version_id=p.version_id
        WHERE p.version_id=%s AND p.url=%s AND p.sha256=%s AND u.kind='foreground_capture' LIMIT 2""",
        (edition['id'],spec['sourceUrl'],spec['sourceSha256']))
    if page['blob']!=page['sha256'] or page['raw_sha']!=page['sha256']:
        raise HTTPException(409,'evidence_capture_digest_mismatch')
    state = spec['stateSha256']
    if state is not None and (not sha(state) or type(spec['stateRow']) is not int or spec['stateRow']<0):
        raise HTTPException(409,'evidence_capture_state_unverified')
    if state is None and spec['stateRow'] is not None:
        raise HTTPException(409,'evidence_capture_state_unverified')
    if state is not None and not page['assembled_sha']:
        raise HTTPException(404,'evidence_capture_state_not_retained')
    raw = read_blob(page['sha256'],MAX_SOURCE_HTML)
    ref = page['assembled_sha'] or page['sha256']
    rendition = read_blob(ref,MAX_SOURCE_HTML) if ref!=page['sha256'] else raw
    found = BeautifulSoup(rendition,'html.parser').select(dom,limit=2)
    if len(found)!=1:
        raise HTTPException(409,'evidence_dom_locator_not_unique')
    node = found[0]
    if state is not None and (node.get('data-capture-state-sha'),node.get('data-capture-row'))!=(state,str(spec['stateRow'])):
        raise HTTPException(409,'evidence_capture_state_mismatch')
    cells = node.find_all(['td','th'],recursive=False) if node.name=='tr' else []
    content = {'representationSha256':ref,'locator':spec,'text':node.get_text(' ',strip=True),
               'cells':[value.get_text(' ',strip=True) for value in cells]}
    data = canonical(content)
    if len(data)>MAX_TEXT:
        raise HTTPException(413,'evidence_byte_limit')
    return data,'application/json',page['sha256']


def evidence_bytes(db, edition, spec):
    kind = spec['kind']
    if kind=='unavailable':
        raise HTTPException(404,spec['reason'])
    if kind=='page-text':
        return page_text(db,edition,spec)
    if kind=='page-image':
        return pdf_page_image(db,edition,spec)
    if kind=='captured-dom':
        return captured_dom(db,edition,spec)
    if kind=='capture-block':
        from .guide_capture_coverage import block_evidence
        return block_evidence(edition,spec)
    if kind=='numbered-visual-scope':
        # The observer signed this answer-free scope with the same item and
        # snapshot as the whole original selector.
        scope={key:spec[key] for key in ('field','slot','number','accountingKey','originalSha256','basis','numbering','candidateAreas')}
        return canonical({'kind':kind,**scope}),'application/json',scope['originalSha256']
    if provenance:=spec.get('galleryProvenance'):
        from .guide_capture_companions import RENDITION_PREVIEW, VARIANT_PREVIEW, archived_sha, reopen
        ref = archived_sha(spec)
        if kind not in ('source-preview',VARIANT_PREVIEW,RENDITION_PREVIEW) or archived_sha(provenance)!=ref:
            raise HTTPException(409,'evidence_capture_digest_mismatch')
        return preview(reopen(provenance),ref,retained_gallery=True),'image/jpeg',ref
    if kind=='source-preview':
        ref = spec['originalSha256']
        raw = source_image(edition,ref,MAX_SOURCE_IMAGE)
        return preview(raw,ref),'image/jpeg',ref
    if kind in ('source-crop','source-image'):
        ref = spec.get('sha256') or spec['originalSha256']
        raw = read_blob(ref) if kind=='source-crop' else source_image(edition,ref)
        mime = capture.sniffed_media(raw[:capture.SNIFF_BYTES])
        if mime not in ('image/png','image/jpeg','image/webp') or kind=='source-crop' and mime!='image/png':
            raise HTTPException(409,'evidence_media_type_mismatch')
        if kind=='source-crop' and (len(raw)<24 or raw[12:16]!=b'IHDR' or
                [int.from_bytes(raw[i:i+4],'big') for i in (16,20)]!=spec['pixels']):
            raise HTTPException(409,'evidence_frame_mismatch')
        return raw,mime,spec['originalSha256']
    raise HTTPException(404,'guide_observer_evidence_unknown')


def gallery_media(raw):
    head = raw[:capture.SNIFF_BYTES]
    return 'image/gif' if head.startswith((b'GIF87a',b'GIF89a')) else capture.sniffed_media(head)


def preview(raw, verified_sha=None, *, retained_gallery=False):
    mime = gallery_media(raw) if retained_gallery else capture.sniffed_media(raw[:capture.SNIFF_BYTES])
    if mime not in ('image/jpeg','image/png','image/webp') and not (retained_gallery and mime=='image/gif'):
        raise HTTPException(409,'evidence_media_type_mismatch')
    fingerprint = verified_sha or sha256(raw).hexdigest()
    with _PREVIEW_LOCK:
        if encoded := _PREVIEWS.get(fingerprint):
            _PREVIEWS.move_to_end(fingerprint)
            return encoded
    try:
        with Image.open(BytesIO(raw)) as image:
            if (max(image.size)>MAX_PREVIEW_SOURCE_EDGE or image.width*image.height>MAX_PREVIEW_SOURCE_PIXELS or
                    getattr(image,'n_frames',1)!=1):
                raise HTTPException(413,'evidence_frame_limit')
            # Keep the whole raw frame and its original orientation. The
            # representation does not replace native-pixel evidence.
            image.thumbnail((PREVIEW_EDGE,PREVIEW_EDGE),Image.Resampling.LANCZOS)
            with BytesIO() as data:
                image.convert('RGB').save(data,format='JPEG',quality=82)
                encoded = data.getvalue()
    except (OSError,ValueError,Image.DecompressionBombError) as error:
        raise HTTPException(409,'evidence_image_unverified') from error
    if len(encoded)>MAX_EVIDENCE_BYTES:
        raise HTTPException(413,'evidence_byte_limit')
    with _PREVIEW_LOCK:
        _PREVIEWS[fingerprint] = encoded
        _PREVIEWS.move_to_end(fingerprint)
        if len(_PREVIEWS)>12:
            _PREVIEWS.popitem(last=False)
    return encoded
