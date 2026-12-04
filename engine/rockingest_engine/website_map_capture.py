"""Freeze publisher-linked sector maps during cold website capture."""
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import socket
from xml.etree import ElementTree
from zipfile import ZipFile

import httpx

from . import blobs, capture, linked_maps, source_map_links, website_map_topo
from .db import canonical
from .source_imports import failure
from .web_inventory import inventory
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


def placement_documents(pages, read):
    """Use the retained render when an earlier inventory did not recognize galleries."""
    docs = []
    for page in pages:
        prior = json.loads(read(page['inventorySha256']))
        doc = prior
        if (not any('galleryItem' in block for block in prior['blocks']) and
                prior.get('coverage', {}).get('complete') and prior['coverage']['browser']['complete']):
            doc = inventory(read(page['htmlSha256']),page['url'],original_sha=prior['originalSha256'],
                            browser=prior['coverage']['browser'])
        if doc['url']!=page['url'] or doc['language']!=prior['language']:
            raise ValueError('linked_map_topo_document_mismatch')
        docs.append(doc)
    return docs


def freeze_topos(evidence, version_id, cached, remaining):
    root = kml_root(blobs.read(evidence['sha256']))
    if not any('<img' in (item.text or '').lower() for item in root.iter(linked_maps.KML+'description')):
        return remaining,None
    docs = placement_documents(evidence['pages'],blobs.read)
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


def add_topo_supplement(archive, supplement, evidence, data, source_sha):
    """Join a late receipt to the exact original map, placemark and gallery placement."""
    from .source_readers import json_member

    seal = json_member(supplement,'manifest.json',limit=64*1024)
    if (seal.get('schema'),seal.get('sourceArchiveSha256'),seal.get('sectorPage'),seal.get('mapSha256')) != (
            website_map_topo.SUPPLEMENT,source_sha,evidence['sectorPage'],evidence['sha256']):
        raise ValueError('linked_map_topo_supplement_scope_mismatch')
    receipts = seal.get('images')
    if not isinstance(receipts,list) or not 1<=len(receipts)<=website_map_topo.MAX_SECTOR_IMAGES:
        raise ValueError('linked_map_topo_capture_limit')
    members = supplement.infolist()
    if len(members)!=1+len(receipts) or len({member.filename for member in members})!=len(members):
        raise ValueError('linked_map_topo_invalid_members')

    def read(sha):
        member = archive.getinfo('sha256/'+sha)
        if not 0<member.file_size<=linked_maps.MOST_CAPTURED_PAGE_BYTES:
            raise ValueError('linked_map_topo_document_limit')
        raw = archive.read(member)
        if hashlib.sha256(raw).hexdigest()!=sha:
            raise ValueError('linked_map_topo_document_digest_mismatch')
        return raw

    candidates,holds = website_map_topo.candidates(kml_root(data),placement_documents(evidence['pages'],read))
    images = {image['slot']:image for image in evidence.get('topoImages',[])}
    received, received_digests = set(), set()
    for receipt in receipts:
        if not isinstance(receipt,dict):
            raise ValueError('linked_map_topo_invalid_receipt')
        matches = [item for item in candidates if (item['marker'],item['requestedUrl'])==
                   (receipt.get('marker'),receipt.get('requestedUrl'))]
        if len(matches)!=1 or matches[0]['slot'] in received:
            raise ValueError('linked_map_topo_supplement_placement_mismatch')
        candidate, = matches
        final_url, captured_at = receipt.get('finalUrl'), receipt.get('capturedAt')
        try:
            if (not isinstance(final_url,str) or not final_url.startswith('https://') or len(final_url)>4096 or
                    not isinstance(captured_at,str) or len(captured_at)>64 or
                    datetime.fromisoformat(captured_at).utcoffset() is None):
                raise ValueError
            capture.normalized_url(final_url)
        except (ValueError,capture.CaptureError) as error:
            raise ValueError('linked_map_topo_invalid_receipt') from error
        raw = website_map_topo.checked_image(supplement,receipt)
        if receipt['sha256'] in received_digests:
            raise ValueError('linked_map_topo_invalid_members')
        merged = {**candidate,**{field:receipt[field] for field in ('finalUrl','capturedAt','sha256','bytes','pixels','media')}}
        slot = candidate['slot']
        if slot in images and images[slot]!=merged:
            raise ValueError('linked_map_topo_supplement_conflicting_capture')
        received.add(slot)
        received_digests.add(receipt['sha256'])
        blobs.put(raw)
        images[slot] = merged
    missing = [item for item in candidates if item['slot'] not in images]
    holds.extend({'code':'linked_map_topo_attachment_not_captured','marker':item['marker'],'slot':item['slot']}
                 for item in missing)
    return {**evidence,'topoImages':[images[slot] for slot in sorted(images)],'topoImageHolds':holds}


def frozen_companions(archive, manifest, source_sha, sectors, *, topo_supplements=None):
    """Build the existing reader's companion with the sealed archive's SHA, without fetching."""
    result = {}
    topo_supplements = dict(topo_supplements or {})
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
            blobs.put(website_map_topo.checked_image(archive,image))
        if supplement_sha:=topo_supplements.pop(section,None):
            with ZipFile(blobs.path(supplement_sha)) as supplement:
                evidence = add_topo_supplement(archive,supplement,evidence,data,source_sha)
        companion = {**evidence,'schema':SCHEMA,'sourceArchiveSha256':source_sha}
        hashes = {raw_sha,*(image['sha256'] for image in evidence.get('topoImages',[]))}
        result[section] = {'linkedMap':blobs.bundle(canonical(companion),hashes), 'linkedMapCapture':evidence}
    if topo_supplements:
        raise ValueError('linked_map_topo_frozen_map_missing')
    return result
