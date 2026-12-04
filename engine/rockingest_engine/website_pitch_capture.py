"""Capture publisher-owned PDFs explicitly named in verified route records."""
from collections import Counter, defaultdict
from hashlib import sha256
import json
import socket

import httpx

from . import blobs, capture, source_attachments
from .source_imports import failure
from .web_sector_reading import published_pitch_links, published_rows, read_sector, sector_identity


MAX_BYTES = 8 * 1024 * 1024
MAX_PAGES = 24
MAX_FILES = 12
MAX_LINKS = 96
MAX_INVENTORY_BYTES = 32 * 1024 * 1024


def verified_route_records(entry, document_urls):
    table = entry['table']
    if (entry.get('identityHold') or not table or len(table) != len(document_urls) or
            {row['citation']['sourceUrl'] for row in table} != document_urls or
            any(not row.get('publisherRecord') for row in table)):
        return []
    records = [row['publisherRecord'] for row in table]
    keys = [(r.get('collection'), r.get('sourceSectorId'), r.get('sourceRowId')) for r in records]
    if len(set(keys)) != 1 or not all(keys[0]) or any(row['fields'] != table[0]['fields'] for row in table[1:]):
        return []
    return records


def owned_route_links(documents, entries):
    """Return exact href witnesses on an independently reconciled table row."""
    by_url = {doc['url']: doc for doc in documents}
    accounts = {source_attachments.account(url) for doc in documents for url in (
        *doc.get('assets', ()), *(b['galleryItem'].get('assetUrl') for b in doc['blocks'] if b.get('galleryItem'))
    ) if isinstance(url, str)} - {None}
    links = defaultdict(list)
    for entry in entries:
        table = entry['table']
        if not (records := verified_route_records(entry, by_url.keys())):
            continue
        authored = [by_url[row['citation']['sourceUrl']].get('datasetPitchLinks', {}).get(
            (record['datasetSha256'], record['sourceRowId']), {}) for row, record in zip(table, records, strict=True)]
        for url in sorted(set.intersection(*(set(a) for a in authored))):
            if not all(source_attachments.own(url, row['citation']['sourceUrl'], accounts) for row in table):
                continue
            links[url].append({'place': entry['place'], 'number': entry['label'], 'name': entry['name'],
                               'sourceRowId': records[0]['sourceRowId'], 'collection': records[0]['collection'],
                               'sourceSectorId': records[0]['sourceSectorId'], 'links': [
                                   {**row['citation'], 'datasetSha256': record['datasetSha256'],
                                    'linkField': 'maisInfoVias', 'href': url, 'text': names[url]}
                                   for names, row, record in zip(authored, table, records, strict=True)]})
    return links


def candidates(records):
    remaining = MAX_INVENTORY_BYTES

    def load(sha):
        nonlocal remaining
        size = blobs.path(sha).stat().st_size
        if size > remaining:
            raise capture.CaptureError('linked_pitch_source_inventory_limit', 3600)
        remaining -= size
        body = blobs.read(sha)
        if sha256(body).hexdigest() != sha:
            raise ValueError('linked_pitch_source_inventory_digest_mismatch')
        return json.loads(body)

    sectors = defaultdict(list)
    for record in records:
        datasets = record.get('coverage', {}).get('browser', {}).get('datasets', ())
        if not datasets or record.get('alias'):
            continue
        doc = load(record['inventory'])
        if (doc['url'], doc['language']) != (record['url'], record['language']):
            raise ValueError('linked_pitch_source_inventory_identity_mismatch')
        if section := sector_identity(doc):
            data = [(d['blob'], load(d['blob'])) for d in datasets]
            doc['datasetRows'] = published_rows(data)
            doc['datasetPitchLinks'] = published_pitch_links(data, doc['url'])
            sectors[section].append(doc)
    urls = Counter()
    for docs in sectors.values():
        urls.update({url: len(witnesses) for url, witnesses in owned_route_links(docs, read_sector(docs)['tableClimbs']).items()})
        if len(urls) > MAX_LINKS:
            raise capture.CaptureError('linked_pitch_source_link_limit', 3600)
    return sorted(urls, key=lambda url: (-urls[url], url))


def download(url):
    response = capture.fetch(url, submitted_page=True, pdf_limit=MAX_BYTES)
    if not response.get('pdfBlob'):
        raise capture.CaptureError('selected_pdf_changed_type', 3600)
    if response['pages'] > MAX_PAGES:
        raise capture.CaptureError('linked_pitch_document_page_limit', 3600)
    return {'requestedUrl': url, 'finalUrl': response['url'], 'sha256': response['pdfBlob'],
            'sizeBytes': response['sizeBytes'], 'pages': response['pages']}


def freeze(records, version, cached):
    results = []
    for index, url in enumerate(candidates(records)):
        if index >= MAX_FILES:
            results.append({'requestedUrl': url, 'code': 'linked_pitch_document_capture_limit'})
            continue
        try:
            results.append(cached(version, 'deterministic_linked_pitch_pdf', url, download))
        except (capture.CaptureError, httpx.TransportError, socket.gaierror) as error:
            state, outcome = failure(error)
            if isinstance(error, socket.gaierror) and error.errno == socket.EAI_AGAIN:
                state, outcome = failure(capture.CaptureError('website_unavailable', 300))
            reason = error.code if isinstance(error, capture.CaptureError) else type(error).__name__
            hold = {'requestedUrl': url, 'code': 'linked_pitch_document_capture_failed', 'reason': reason}
            if state == 'waiting':
                return results, {**outcome, 'reason': reason, 'linkedPitchHold': hold}
            results.append(hold)
    return results, None
