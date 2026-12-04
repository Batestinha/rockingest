"""Freeze and verify authored sector overview images without interpreting their contents."""
from collections import defaultdict
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
import re
import socket
from urllib.parse import urljoin, urlsplit
from zipfile import BadZipFile

from bs4 import BeautifulSoup
import httpx
from PIL import Image, UnidentifiedImageError
from soupsieve import SelectorSyntaxError

from . import blobs, capture
from .web_gallery import media_slug
from .web_sector_reading import normalized, sector_identity

SCHEMA = 'rockingest.website-sector-overview-supplement.v1'
MAX_BYTES = 8 * 1024**2
MAX_PIXELS = 24_000_000
MAX_PAGES = 12
MAX_SOURCE_IMAGES = 12
MAX_HTML_TOTAL = 96 * 1024**2
IMAGE_TYPES = {'JPEG': 'image/jpeg', 'PNG': 'image/png', 'WEBP': 'image/webp'}
SHA = re.compile(r'[a-f0-9]{64}')


def digest(value):
    return isinstance(value, str) and SHA.fullmatch(value) is not None


def https_url(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 2000:
        return None
    try:
        parts = urlsplit(value)
        if (parts.scheme == 'https' and parts.hostname and not parts.username and not parts.password
                and parts.port in (None, 443) and not parts.fragment):
            return parts
    except ValueError:
        pass
    return None


def same_asset(url, target):
    """Only exact addresses, or observed renditions of the same Wix media key."""
    if not https_url(url) or not https_url(target):
        return False
    return url == target or bool((slug := media_slug(url)) and slug == media_slug(target))


def photo_url(url):
    return bool(https_url(url) and capture.picture_url(url))


def image_metadata(raw):
    if not 0 < len(raw) <= MAX_BYTES:
        raise ValueError('sector_overview_image_size_invalid')
    try:
        with Image.open(BytesIO(raw)) as image:
            w, h = image.size
            media = IMAGE_TYPES.get(image.format)
            if not media or not 0 < w * h <= MAX_PIXELS or getattr(image, 'n_frames', 1) != 1:
                raise ValueError('sector_overview_image_format_unusable')
            image.load()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, SyntaxError) as error:
        raise ValueError('sector_overview_image_format_unusable') from error
    return {'sha256': sha256(raw).hexdigest(), 'bytes': len(raw), 'mediaType': media, 'width': w, 'height': h}


def retained_member(archive, sha, limit):
    if not digest(sha):
        raise ValueError('sector_overview_evidence_digest_invalid')
    try:
        entry = archive.getinfo('sha256/' + sha)
        if not 0 < entry.file_size <= limit:
            raise ValueError('sector_overview_evidence_size_invalid')
        raw = archive.read(entry)
    except (KeyError, BadZipFile, RuntimeError) as error:
        raise ValueError('sector_overview_evidence_member_missing') from error
    if sha256(raw).hexdigest() != sha:
        raise ValueError('sector_overview_evidence_digest_mismatch')
    return raw


def named_blocks(inventory):
    return [block for block in inventory['blocks'] if block.get('kind') == 'image' and not block.get('galleryItem')
            and len(block.get('headings', ())) == 1
            and normalized(block.get('text') or '') == normalized(block['headings'][0])
            and normalized(block['headings'][0])
            and isinstance(block.get('domPath'), str) and len(block['domPath']) < 4000
            and len(block.get('assets', ())) == 1 and photo_url(block['assets'][0])]


def dom_placement(doc, inv, block, soup):
    """Reopen the original img and its full-image link. A template src or gallery is insufficient."""
    try:
        matches = soup.select(block['domPath'], limit=2)
    except SelectorSyntaxError:
        return None
    if len(matches) != 1:
        return None
    img, = matches
    if (img.name != 'img' or not img.find_parent('main') or not img.find_parent('section')
            or img.find_parent(['nav', 'aside', 'header', 'footer', 'button'])
            or img.find_parent(class_='pro-gallery') or normalized(img.get('alt') or '') != normalized(block['text'])):
        return None
    displayed = urljoin(doc['url'], img.get('src') or '')
    asset = block['assets'][0]
    if not same_asset(displayed, asset):
        return None
    anchor = img.find_parent('a', href=True)
    full = urljoin(doc['url'], anchor['href']) if anchor else None
    if not full or not same_asset(full, asset) or not photo_url(full):
        return None
    declared = None
    if slug := media_slug(asset):
        component = img.find_parent('wow-image')
        try:
            meta = json.loads(component['data-image-info'])['imageData']
            w, h = meta['width'], meta['height']
            if (meta['uri'] == slug and type(w) is int and type(h) is int and 0 < w * h <= MAX_PIXELS):
                declared = [w, h]
        except (KeyError, TypeError, ValueError):
            pass
    # An untransformed canonical src or that explicit full-image href may be retained.
    return {'url': asset, 'source': {'url': doc['url'], 'sourceSha256': inv['originalSha256'],
            'inventorySha256': doc['inventory'], 'domPath': block['domPath']},
            'displayUrl': displayed, 'linkUrl': full, 'declaredPixels': declared}


def placements(documents, load):
    """One named, non-gallery lead image per sector; ambiguous placement stays explicit."""
    groups = defaultdict(list)
    used = 0
    for doc in documents:
        if doc.get('alias'):
            continue
        def read(sha):
            nonlocal used
            raw = load(sha, min(capture.MAX_HTML, MAX_HTML_TOTAL - used))
            used += len(raw)
            return raw
        inv = json.loads(read(doc['inventory']))
        if (inv['url'], inv['language']) != (doc['url'], doc['language']):
            raise ValueError('capture_inventory_identity_mismatch')
        section = sector_identity(inv)
        if not section:
            continue
        blocks = named_blocks(inv)
        if blocks:
            soup = BeautifulSoup(read(inv['originalSha256']), 'html.parser')
            found = [p for block in blocks[:MAX_PAGES] if (p := dom_placement(doc, inv, block, soup))]
        else:
            found = []
        anchors = [{'url':doc['url'],'sourceSha256':inv['originalSha256'],
                    'inventorySha256':doc['inventory'],'domPath':block['domPath']}
                   for block in blocks[:MAX_PAGES]]
        groups[section].append((doc['url'], found, anchors))
    for section, docs in sorted(groups.items()):
        found = [p for _, matches, _ in docs for p in matches]
        anchors = [anchor for _, _, page in docs for anchor in page]
        if not anchors:
            continue
        sizes = {tuple(p['declaredPixels']) for p in found if p['declaredPixels']}
        if (len(docs) > MAX_PAGES or len({p['url'] for p in found}) != 1 or len(sizes) > 1
                or any(len(matches) != 1 for _, matches, _ in docs)):
            yield {'section': section,
                   'code': 'sector_overview_placements_ambiguous' if found else 'sector_overview_native_placement_unresolved',
                   'pageUrls': [url for url, _, _ in docs[:MAX_PAGES]], 'sourcePlacements': len(anchors),
                   'pages': anchors[:MAX_PAGES]}
            continue
        yield {'section': section, 'url': found[0]['url'],
               'pages': sorted((p['source'] for p in found), key=lambda p: p['url']),
               'linkUrls': sorted({p['linkUrl'] for p in found}),
               'displayUrls': sorted({p['displayUrl'] for p in found}),
               **({'declaredPixels': list(next(iter(sizes)))} if sizes else {})}


def captured_image(record, permitted, archive):
    if not isinstance(record, dict):
        raise ValueError('sector_overview_capture_receipt_invalid')
    requested = record.get('requestedUrl')
    final = record.get('finalUrl')
    hops = record.get('redirectUrls', [requested] if requested == final else [])
    if (not isinstance(requested, str) or requested not in permitted or not isinstance(hops, list)
            or not 1 <= len(hops) <= 8 or hops[0] != requested or hops[-1] != final
            or any(not same_asset(requested, hop) for hop in hops)):
        raise ValueError('sector_overview_capture_url_unbound')
    try:
        captured = datetime.fromisoformat(record['capturedAt'])
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError('sector_overview_capture_time_invalid') from error
    if captured.utcoffset() is None:
        raise ValueError('sector_overview_capture_time_invalid')
    raw = retained_member(archive, record.get('sha256'), MAX_BYTES)
    actual = image_metadata(raw)
    if any(actual[k] != record.get(k) for k in actual):
        raise ValueError('sector_overview_capture_receipt_mismatch')
    return {**actual, 'requestedUrl': requested, 'finalUrl': final, 'capturedAt': captured.isoformat(), 'redirectUrls': hops}, raw


def verify(records, placement, images_archive, source_sha, *, supplement_sha=None):
    if not isinstance(records, list) or len(records) != 1 or not isinstance(records[0], dict):
        raise ValueError('sector_overview_capture_count_invalid')
    record, = records
    if (not placement or placement.get('code') or record.get('url') != placement['url']
            or record.get('pages') != placement['pages']):
        raise ValueError('sector_overview_capture_placement_mismatch')
    original, raw = captured_image(record, {placement['url'], *placement['linkUrls']}, images_archive)
    if placement.get('declaredPixels') and [original['width'],original['height']] != placement['declaredPixels']:
        raise ValueError('sector_overview_captured_size_disagrees_with_publisher')
    renditions = record.get('renditions', [])
    if not isinstance(renditions, list) or len(renditions) > 2:
        raise ValueError('sector_overview_rendition_count_invalid')
    body = {original['sha256']: raw}
    checked = []
    urls = {original['requestedUrl']}
    aliases = urls.intersection(placement['linkUrls'])
    for rendition in renditions:
        result, raw = captured_image(rendition, set(placement['linkUrls']), images_archive)
        url = result['requestedUrl']
        if url in urls or (result['width'], result['height']) != (original['width'], original['height']):
            raise ValueError('sector_overview_rendition_conflict')
        urls.add(url)
        body[result['sha256']] = raw
        checked.append({'url':url,**result})
        if result['sha256'] == original['sha256']:
            aliases.add(url)
    if supplement_sha:
        supplement = {'supplementSha256': supplement_sha}
    else:
        supplement = {}
    receipt = {**original, **supplement, 'url': placement['url'], 'section': placement['section'],
               'linkUrls': sorted(aliases), 'authoredLinkUrls': placement['linkUrls'], 'displayUrls': placement['displayUrls'],
               'sourceArchiveSha256': source_sha, 'pages': placement['pages'],
               'pageUrls': [p['url'] for p in placement['pages']], 'renditions': checked,
               'acquisition': 'publisher_original' if original['requestedUrl'] == original['finalUrl'] == placement['url']
                              else 'publisher_linked_rendition',
               **({'declaredPixels':placement['declaredPixels']} if placement.get('declaredPixels') else {})}
    for sha, raw in body.items():
        if blobs.put(raw) != sha:
            raise ValueError('sector_overview_storage_digest_mismatch')
    return [receipt]


def read_supplement(archive, manifest, original_archive, documents, source_sha, supplement_sha):
    if (manifest.get('schema') != SCHEMA or manifest.get('sourceArchiveSha256') != source_sha
            or not https_url(manifest.get('section')) or len(archive.infolist()) > 4
            or len({i.filename for i in archive.infolist()}) != len(archive.infolist())):
        raise ValueError('sector_overview_supplement_identity_invalid')
    images = manifest.get('images')
    if not isinstance(images,list) or len(images)!=1 or not isinstance(images[0],dict):
        raise ValueError('sector_overview_capture_count_invalid')
    renditions = images[0].get('renditions',[])
    if not isinstance(renditions,list) or len(renditions)>2:
        raise ValueError('sector_overview_rendition_count_invalid')
    captures = [*images,*renditions]
    if any(not isinstance(item,dict) or not digest(item.get('sha256')) for item in captures):
        raise ValueError('sector_overview_evidence_digest_invalid')
    if set(archive.namelist()) != {'manifest.json',*('sha256/'+item['sha256'] for item in captures)}:
        raise ValueError('sector_overview_supplement_member_scope_invalid')
    placement = next((p for p in placements(documents,
        lambda sha, limit: retained_member(original_archive, sha, limit)) if p['section'] == manifest['section']), None)
    return verify(images, placement, archive, source_sha, supplement_sha=supplement_sha)


def download(url):
    """Use the ordinary public fetch and bind every attempted redirect to this asset."""
    hops = []
    def validate(target):
        if not same_asset(url, target):
            raise capture.CaptureError('sector_overview_redirect_unbound', 3600)
        checked = capture.public_url(target)
        hops.append(checked)
        return checked

    with httpx.Client(timeout=httpx.Timeout(12, connect=5), follow_redirects=False, verify=capture.tls_context(),
                      headers={'User-Agent':'Rockingest/2 source-capture','Accept':'image/jpeg, image/png, image/webp'}) as client:
        response = capture.fetch(url, image_limit=MAX_BYTES, validate=validate, client=client)
    if not response.get('data') or not same_asset(url, response.get('url')):
        raise ValueError('sector_overview_image_unavailable')
    data = response['data']
    receipt = image_metadata(data)
    if blobs.put(data) != receipt['sha256']:
        raise ValueError('sector_overview_storage_digest_mismatch')
    return {**receipt, 'requestedUrl': url, 'finalUrl': response['url'], 'capturedAt': datetime.now(timezone.utc).isoformat(),
            'redirectUrls': [url, *hops[1:]]}


def freeze(documents, version, cached):
    def load(sha, limit):
        if not digest(sha):
            raise ValueError('sector_overview_source_digest_invalid')
        path = blobs.path(sha)
        if not 0 < path.stat().st_size <= limit:
            raise ValueError('sector_overview_source_bound')
        raw = blobs.read(sha)
        if sha256(raw).hexdigest() != sha:
            raise ValueError('sector_overview_source_digest_mismatch')
        return raw

    result = []
    admitted = 0
    try:
        candidates = list(placements(documents, load))
    except ValueError as error:
        if str(error) != 'sector_overview_source_bound':
            raise
        return [{'code':'sector_overview_source_scan_limit'}]
    for placement in candidates:
        section = placement['section']
        if placement.get('code'):
            result.append(placement)
            continue
        if admitted >= MAX_SOURCE_IMAGES:
            result.append({'section':section,'url':placement['url'],'code':'sector_overview_capture_limit',
                           'pages':placement['pages']})
            continue
        admitted += 1
        errors, acquired = [], []
        for url in dict.fromkeys((placement['url'], *placement['linkUrls'][:1])):
            try:
                current = cached(version, 'deterministic_sector_overview', url, download)
                if placement.get('declaredPixels') and [current['width'],current['height']] != placement['declaredPixels']:
                    raise ValueError('sector_overview_captured_size_disagrees_with_publisher')
                if acquired and any(current[dim]!=acquired[0][dim] for dim in ('width','height')):
                    raise ValueError('sector_overview_rendition_conflict')
            except (capture.CaptureError, httpx.TransportError, socket.gaierror, ValueError) as error:
                reason = error.code if isinstance(error, capture.CaptureError) else (
                         str(error) if isinstance(error, ValueError) and str(error).startswith('sector_overview_')
                         else type(error).__name__)
                errors.append({'requestedUrl':url,'reason':reason})
                continue
            acquired.append(current)
        if acquired:
            original, *renditions = acquired
            result.append({'section':section,'images':[{'url':placement['url'],**original,'pages':placement['pages'],
                                                        'renditions':renditions}],
                           **({'captureAttempts':errors} if errors else {})})
        else:
            result.append({'section':section,'url':placement['url'],'code':'sector_overview_acquisition_failed',
                           'pages':placement['pages'],'captureAttempts':errors})
    return result
