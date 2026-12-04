"""Reopen separately submitted gallery captures through the ordinary import association."""
from collections import Counter
from functools import lru_cache
from hashlib import file_digest
import re
from urllib.parse import urlsplit
from zipfile import BadZipFile, ZipFile

from fastapi import HTTPException

from . import blobs
from .guide_observer_evidence import MAX_SOURCE_IMAGE, sha
from .web_gallery import IMAGE_SLUG, MEDIA_ORIGIN

SCHEMA = 'rockingest.cabo-gallery-supplement.v1'
MAX_COMPANIONS = 12
MAX_COMPANION_BYTES = 512 * 1024**2
MAX_IMAGES = 128
VARIANT_PREVIEW = 'source-variant-preview'
RENDITION_PREVIEW = 'source-rendition-preview'
WIX_RENDITION_PATH = re.compile(r'/media/([^/]+)/v1/(fit|fill)/([^/]+)/([^/]+)')
WIX_DIMENSION = re.compile(r'([wh])_([1-9][0-9]{0,4})')
WIX_SETTING = re.compile(r'(q)_(?:[1-9][0-9]?|100)|(enc)_(?:avif|webp|jpe?g|png|gif)|(quality)_auto|'
                         r'(al)_(?:c|t|b|l|r|tl|tr|bl|br)|(usm)(?:_[0-9]{1,2}(?:\.[0-9]{1,4})?){3}')


def marker(path):
    stat = path.stat()
    return stat.st_dev,stat.st_ino,stat.st_size,stat.st_mtime_ns,stat.st_ctime_ns


def registrations(db,edition,section):
    """Keep the original edition ID and its active website job as the scope."""
    if db is None:
        return (),False
    rows = db.execute("""WITH registered AS (SELECT u.input_key AS sha256, ARRAY(
            SELECT DISTINCT j.input->>'section' FROM source_import_runs j
            WHERE j.version_id=u.version_id AND j.state<>'superseded'
                AND j.input->>'sha256'=%s AND j.input->>'gallery'=u.input_key
                AND j.input->>'step'='website:' || (j.input->>'section')
            ORDER BY j.input->>'section'
        ) AS sections FROM units u WHERE u.version_id=%s AND u.kind='source_capture_companion'
            AND u.input->>'role'='gallery' AND u.input->>'sourceSha256'=%s AND u.input->>'sha256'=u.input_key)
        SELECT sha256,sections FROM registered WHERE cardinality(sections)=0 OR %s=ANY(sections)
        ORDER BY sha256 LIMIT %s""",(edition['sha256'],edition['id'],edition['sha256'],section,MAX_COMPANIONS+1)).fetchall()
    if len(rows)>MAX_COMPANIONS:
        return (),True
    scoped = []
    for row in rows:
        ref = row['sha256']
        if not sha(ref) or row['sections'] and section not in row['sections']:
            continue
        path = blobs.path(ref)
        try:
            stamp = marker(path)
        except OSError:
            stamp = None
        scoped.append((ref,tuple(row['sections']),stamp))
    return tuple(scoped),False


def image_bytes(archive,ref,expected_bytes=None):
    from .guide_capture_coverage import member_bytes

    raw = member_bytes(archive,'sha256/'+ref,MAX_SOURCE_IMAGE)
    if expected_bytes is not None and len(raw)!=expected_bytes:
        raise HTTPException(409,'coverage_companion_image_size_mismatch')
    from .guide_observer_evidence import gallery_media
    mime = gallery_media(raw)
    if mime not in ('image/jpeg','image/webp','image/png','image/gif'):
        raise HTTPException(409,'evidence_media_type_mismatch')
    return raw


@lru_cache(maxsize=32)
def companion_contents(path,stamp,ref,parent):
    """Check archive identity once per retained inode and verify every declared member independently."""
    from .guide_capture_coverage import MAX_MANIFEST, json_member
    from .web_gallery import media_slug

    issue = 'capture_companion_unverified'
    if stamp is None:
        return (), 'capture_companion_not_retained'
    if not 0<stamp[2]<=MAX_COMPANION_BYTES:
        return (), 'capture_companion_byte_limit'
    try:
        with path.open('rb') as stream:
            if file_digest(stream,'sha256').hexdigest()!=ref:
                return (),issue
            stream.seek(0)
            with ZipFile(stream) as archive:
                manifest = json_member(archive,'manifest.json',MAX_MANIFEST)
                if manifest.get('schema')!=SCHEMA or manifest.get('sourceArchiveSha256')!=parent:
                    return (), 'capture_companion_source_mismatch'
                receipts = manifest.get('images')
                if not isinstance(receipts,list) or not 1<=len(receipts)<=MAX_IMAGES or len(archive.infolist())>MAX_IMAGES+1:
                    return (),issue
                slots = Counter(r.get('slot') for r in receipts if isinstance(r,dict) and type(r.get('slot')) is int)
                result,byte_budget = [],MAX_COMPANION_BYTES
                for r in receipts:
                    if not isinstance(r,dict) or type(r.get('slot')) is not int or not isinstance(r.get('slug'),str):
                        continue
                    slot,slug = r['slot'],r['slug']
                    url = r.get('url')
                    valid_source = isinstance(url,str) and len(url)<=2048 and media_slug(url)==slug
                    image = r.get('sha256')
                    size = r.get('bytes')
                    status = ('capture_companion_placement_ambiguous' if slots[slot]!=1 else
                              'capture_companion_receipt_unverified')
                    if (slots[slot]==1 and valid_source and sha(image) and isinstance(r.get('title'),str)
                            and type(size) is int and 0<size<=min(MAX_SOURCE_IMAGE,byte_budget)):
                        byte_budget -= size
                        try:
                            image_bytes(archive,image,size)
                        except (HTTPException,OSError,RuntimeError,BadZipFile):
                            status = 'capture_companion_image_unverified'
                        else:
                            status = 'verified'
                    result.append({'slot':slot,'slug':slug,'url':url if valid_source else None,
                                   'title':r.get('title') if isinstance(r.get('title'),str) else None,
                                   'imageSha256':image if sha(image) else None,'bytes':size if type(size) is int else None,
                                   'fetchedAtUtc':r.get('fetchedAtUtc') if isinstance(r.get('fetchedAtUtc'),str)
                                   and len(r['fetchedAtUtc'])<=64 else None,'status':status})
                return tuple(result), None if len(result)==len(receipts) else issue
    except (OSError,BadZipFile,RuntimeError,ValueError,TypeError,HTTPException):
        return (),issue


def archives(parent,section,registrations):
    for ref,sections,stamp in registrations:
        if sections and section not in sections:
            continue
        images,issue = companion_contents(blobs.path(ref),stamp,ref,parent)
        yield ref,sections,images,issue


def media_urls(gallery):
    return {gallery[key] for key in ('assetUrl','declaredUrl')
            if isinstance(gallery.get(key),str) and 0<len(gallery[key])<=2048}


def publisher_object(gallery):
    slug = gallery.get('slug')
    if isinstance(slug,str) and IMAGE_SLUG.fullmatch(slug) and gallery.get('declaredUrl')==MEDIA_ORIGIN+slug:
        return MEDIA_ORIGIN+slug
    return None


def rendition_url(url):
    """Prove the exact publisher object and a bounded Wix transformation."""
    if len(url)>1024:
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if (parts.scheme,parts.netloc,parts.query,parts.fragment)!=('https','static.wixstatic.com','',''):
        return None
    match = WIX_RENDITION_PATH.fullmatch(parts.path)
    if not match:
        return None
    slug,operation,parameters,name = match.groups()
    if not IMAGE_SLUG.fullmatch(slug) or name!=slug or len(parameters)>320:
        return None
    settings,tags,dimensions = [],set(),{}
    for token in parameters.split(','):
        if size:=WIX_DIMENSION.fullmatch(token):
            tag = size.group(1)
            dimensions[tag] = int(size.group(2))
        elif setting:=WIX_SETTING.fullmatch(token):
            tag = next(g for g in setting.groups() if g)
        else:
            return None
        if tag in tags:
            return None
        tags.add(tag)
        settings.append(token)
    if dimensions.keys()!={'w','h'} or max(dimensions.values())>20_000:
        return None
    return {'publisherObjectUrl':MEDIA_ORIGIN+slug,'operation':operation,
            'width':dimensions['w'],'height':dimensions['h'],'settings':sorted(settings)}


def archived_sha(provenance):
    return provenance.get('renditionSha256') or provenance.get('originalSha256')


def candidates(gallery,primary,placement_unique,section,registered):
    """Slot, publisher media URL and the primary gallery title must agree exactly."""
    slot = gallery['index']+1
    available = media_urls(gallery)
    original_urls = media_urls(primary) if primary else set()
    for ref,sections,images,issue in registered:
        for image in images:
            if (image['slot'],image['slug'])!=(slot,gallery.get('slug')):
                continue
            matched = bool(placement_unique and primary and image['url'] in available & original_urls and
                           image['title']==primary.get('title'))
            status = image['status']
            if not matched:
                status = 'capture_companion_exact_placement_unverified'
            elif issue or sections!=(section,):
                status = issue or ('capture_companion_section_ambiguous' if sections else
                                   'capture_companion_association_pending')
            elif status=='verified':
                status = 'bound'
            yield {'kind':'galleryCompanion','archiveSha256':ref,'sourceUrl':image['url'],
                   'originalSha256':image['imageSha256'],'imageBytes':image['bytes'],
                   'fetchedAtUtc':image['fetchedAtUtc'],'status':status}


def reopen(provenance,limit=MAX_SOURCE_IMAGE):
    # No loose blob or other archive may stand in for the selected original.
    ref = archived_sha(provenance)
    if not sha(ref):
        raise HTTPException(409,'evidence_digest_unverified')
    from .guide_capture_coverage import member_bytes

    try:
        with ZipFile(blobs.path(provenance['archiveSha256'])) as archive:
            if provenance['kind']=='galleryCompanion':
                return image_bytes(archive,ref,provenance['imageBytes'])
            return member_bytes(archive,'sha256/'+ref,limit)
    except FileNotFoundError as error:
        raise HTTPException(404,'evidence_bytes_not_retained') from error
    except (OSError,BadZipFile,RuntimeError) as error:
        raise HTTPException(409,'evidence_archive_unverified') from error
