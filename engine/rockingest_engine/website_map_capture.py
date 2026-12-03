"""Freeze publisher-linked sector maps during cold website capture."""
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import socket
from xml.etree import ElementTree

import httpx

from . import blobs, capture, linked_maps, source_map_links, website_map_topo
from .db import canonical
from .source_imports import failure
from .web_sector_reading import normalized, sector_identity

SCHEMA = 'rockingest.linked-map-capture.v1'


class KmlTree(ElementTree.TreeBuilder):
    def doctype(self, name, pubid, system):
        raise ElementTree.ParseError('KML declarations are unsupported')


def kml_root(data):
    root = ElementTree.fromstring(data, parser=ElementTree.XMLParser(target=KmlTree()))
    if root.tag != linked_maps.KML + 'kml':
        raise ElementTree.ParseError('not a KML document')
    return root


def sector_marker(name, sector_name):
    return linked_maps.marker_kind(name) == 'sector' or normalized(name) == normalized(sector_name)


def download_url(map_id):
    if not map_id.isascii() or not source_map_links.MY_MAP_ID.fullmatch(map_id):
        raise ValueError('invalid_linked_map_id')
    return 'https://www.google.com/maps/d/kml?mid=' + map_id + '&forcekml=1'


def my_maps(html, url):
    """Only direct My Maps links are authority to request a KML export."""
    return [link for link in source_map_links.links_in(html, url) if link['kind']=='my_map' and link['mapId'].isascii()]


def candidates(documents, version_id):
    remaining = linked_maps.MOST_CAPTURED_BYTES
    sectors = defaultdict(dict)

    def read(sha):
        nonlocal remaining
        size = blobs.path(sha).stat().st_size
        if size > linked_maps.MOST_CAPTURED_PAGE_BYTES or size > remaining:
            raise capture.CaptureError('linked_map_source_byte_limit', 3600)
        remaining -= size
        return blobs.read(sha)

    if len(documents) > linked_maps.MOST_CAPTURED_PAGES:
        raise capture.CaptureError('linked_map_source_page_limit', 3600)
    for doc in sorted(documents, key=lambda item:item['url']):
        inventory_sha = doc['inventory']
        inventory = json.loads(read(inventory_sha))
        if inventory['url'] != doc['url'] or inventory['language'] != doc['language']:
            raise ValueError('capture_inventory_identity_mismatch')
        section = sector_identity(inventory)
        if not section:
            continue
        html_sha = inventory.get('assembledHtmlSha256') or inventory['originalSha256']
        links = my_maps(read(html_sha).decode('utf-8','replace'), doc['url'])
        # Retain one exact href per map and at most two conflicting examples per page.
        samples = {}
        for link in links:
            samples.setdefault(link['mapId'], link)
        sectors[section][doc['url']] = (
            {'url':doc['url'],'inventorySha256':inventory_sha,'htmlSha256':html_sha,'links':list(samples.values())[:2]},
            set(samples),
        )
    for section, pages in sorted(sectors.items()):
        ids = set().union(*(ids for _,ids in pages.values()))
        if not ids:
            continue
        evidence = {'sectorPage':section,'capturedSourceVersionId':str(version_id),
                    'pages':[proof for proof,_ in pages.values()]}
        if len(ids) != 1:
            yield {**evidence,'code':'linked_map_conflicting_links','mapIds':sorted(ids)[:2],
                   'reason':'The captured pages link different My Maps for this sector'}
        elif section not in pages or any(not ids for _,ids in pages.values()):
            yield {**evidence,'code':'linked_map_language_disagreement','mapId':next(iter(ids)),
                   'reason':'The default page and each captured translation must link the same My Maps sector'}
        else:
            yield {**evidence,'mapId':next(iter(ids))}


def download(url):
    try:
        result = capture.fetch(url, kml_limit=linked_maps.MOST_BYTES-1)
    except socket.gaierror as error:
        if error.errno == socket.EAI_AGAIN:
            raise capture.CaptureError('website_unavailable', 300, {'detail':'linked_map_dns_temporary'}) from error
        raise capture.CaptureError('linked_map_dns_unresolved', 3600) from error
    except (httpx.InvalidURL, ValueError) as error:
        raise capture.CaptureError('linked_map_invalid_redirect', 3600) from error
    data = result.get('data', b'')
    try:
        kml_root(data)
    except (ElementTree.ParseError, LookupError) as error:
        raise capture.CaptureError('linked_map_invalid_kml', 3600, {'finalUrl':result.get('url') or result.get('pdf')}) from error
    return {'downloadUrl':url,'finalUrl':result['url'],'capturedAt':datetime.now(timezone.utc).isoformat(),
            'sha256':blobs.put(data),'bytes':len(data)}


def freeze_topos(evidence, version_id, cached, remaining):
    root = kml_root(blobs.read(evidence['sha256']))
    if not any('<img' in (item.text or '').lower() for item in root.iter(linked_maps.KML+'description')):
        return remaining,None
    docs = [json.loads(blobs.read(page['inventorySha256'])) for page in evidence['pages']]
    candidates,holds = website_map_topo.candidates(root,docs)
    images = []
    limit = min(remaining,website_map_topo.MAX_SECTOR_IMAGES)
    if len(candidates)>limit:
        first = candidates[limit]
        holds.append({'code':'linked_map_topo_capture_limit','marker':first['marker'],'slot':first['slot'],
                      'sectorLimit':website_map_topo.MAX_SECTOR_IMAGES,'sourceLimit':website_map_topo.MAX_SOURCE_IMAGES,
                      'outstanding':len(candidates)-limit})
    for proof in candidates[:limit]:
        url = proof['requestedUrl']
        try:
            original = cached(version_id,'deterministic_linked_map_topo',url,website_map_topo.download)
        except (capture.CaptureError,httpx.TransportError,socket.gaierror,ValueError) as error:
            state,outcome = failure(error)
            if isinstance(error,socket.gaierror):
                state = 'waiting' if error.errno==socket.EAI_AGAIN else 'blocked'
            reason = error.code if isinstance(error,capture.CaptureError) else type(error).__name__
            hold = {'code':'linked_map_topo_acquisition_failed','reason':reason,'marker':proof['marker'],
                    'slot':proof['slot'],'requestedUrl':url}
            if state=='waiting':
                return remaining,{**outcome,'reason':reason,'retryOn':'service_recovery',
                                  'linkedMapHold':{'sectorPage':evidence['sectorPage'],'pages':evidence['pages'],
                                                   'mapId':evidence['mapId'],'sha256':evidence['sha256'],**hold}}
            holds.append(hold)
        else:
            images.append({**proof,**original})
    if images:
        evidence['topoImages'] = images
    if holds:
        evidence['topoImageHolds'] = holds
    return remaining-min(limit,len(candidates)),None


def freeze(documents, version_id, cached):
    records = []
    remaining = website_map_topo.MAX_SOURCE_IMAGES
    for evidence in candidates(documents,version_id):
        if 'code' not in evidence:
            url = download_url(evidence['mapId'])
            try:
                evidence.update(cached(str(version_id),'deterministic_linked_map',url,download))
            except (capture.CaptureError,httpx.TransportError) as error:
                state, outcome = failure(error)
                reason = error.code if isinstance(error,capture.CaptureError) else type(error).__name__
                evidence.update(code='linked_map_acquisition_failed',reason=reason,downloadUrl=url)
                details = (error.details or {}) if isinstance(error,capture.CaptureError) else {}
                evidence.update({key:details[key] for key in ('limitBytes','detail','finalUrl') if details.get(key)})
                if state=='waiting':
                    return records,{**outcome,'reason':reason,'linkedMapHold':evidence}
            else:
                remaining,waiting = freeze_topos(evidence,str(version_id),cached,remaining)
                if waiting:
                    return records,waiting
        records.append(evidence)
    return records,None


def frozen_companions(archive, manifest, source_sha, sectors):
    """Build the existing reader's companion with the sealed archive's SHA, without fetching."""
    result = {}
    for evidence in manifest.get('linkedMaps', []):
        section = evidence['sectorPage']
        if section not in sectors or section in result:
            raise ValueError('invalid_linked_map_sector')
        pages = [proof['url'] for proof in evidence['pages']]
        if sorted(pages) != sorted(sectors[section]):
            raise ValueError('invalid_linked_map_sector_pages')
        if 'code' in evidence:
            result[section] = {'linkedMapHold':evidence}
            continue
        raw_sha = evidence['sha256']
        member = archive.getinfo('sha256/'+raw_sha)
        if member.file_size != evidence['bytes'] or not 0 < member.file_size < linked_maps.MOST_BYTES:
            raise ValueError('invalid_linked_map_member_size')
        data = archive.read(member)
        if hashlib.sha256(data).hexdigest() != raw_sha:
            raise ValueError('linked_map_member_digest_mismatch')
        blobs.put(data)
        images = evidence.get('topoImages',[])
        if len(images)>website_map_topo.MAX_SECTOR_IMAGES:
            raise ValueError('linked_map_topo_capture_limit')
        for image in images:
            info = archive.getinfo('sha256/'+image['sha256'])
            if info.file_size != image['bytes'] or not 0 < info.file_size <= website_map_topo.MAX_BYTES:
                raise ValueError('linked_map_topo_invalid_member_size')
        companion = {**evidence,'schema':SCHEMA,'sourceArchiveSha256':source_sha}
        result[section] = {'linkedMap':blobs.bundle(canonical(companion),[raw_sha]), 'linkedMapCapture':evidence}
    return result
