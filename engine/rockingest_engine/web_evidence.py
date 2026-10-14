"""Construct website evidence from retained HTML and its captured images only."""
from __future__ import annotations

import io
from types import SimpleNamespace

from bs4 import BeautifulSoup
from PIL import Image
from psycopg.types.json import Jsonb

from climbing_web_capture.html_extract import extract_html
from climbing_web_capture.visual_evidence import render_bytes

from . import blobs, locations
from .db import add_unit, canonical

RECIPE = 'constructed-web-evidence-v1'


def normalized(data, url):
    extracted = extract_html(data, url)
    document = BeautifulSoup(extracted.normalized_html, 'html.parser')
    from .capture import pdf_url
    # A PDF in an image/embed slot is still a choice, never a renderer fetch.
    for node in document.select('img[src]'):
        if pdf_url(node['src']):
            node.replace_with(node.get('alt') or '')
    return extracted, str(document).encode(), sorted({node['src'] for node in document.select('img[src]')})


def schedule(db, page):
    """Bind the presentation job to exact captured component units."""
    _, html, urls = normalized(blobs.read(page['blob']), page['url'])
    assets = []
    for url in urls:
        unit_id = add_unit(db, page['version_id'], 'asset', url,
                           {'url': url, 'referrer': page['url'], 'title': 'Captured image', 'componentOnly': True})
        assets.append({'url': url, 'unitId': unit_id})
        db.execute('UPDATE pages SET container_page_id=%s WHERE unit_id=%s AND container_page_id IS NULL',
                   (page['id'], unit_id))
    # Retain all captured renditions, but their containing HTML is the review
    # page. Only the displayed rendition is interpreted in its actual context.
    db.execute('''UPDATE pages p SET container_page_id=%s FROM units u
        WHERE p.unit_id=u.id AND p.version_id=%s AND u.kind='asset'
        AND u.input->>'referrer'=%s AND p.container_page_id IS NULL''',
        (page['id'],page['version_id'],page['url']))
    return add_unit(db, page['version_id'], 'render_web', str(page['id']),
                    {'pageId': str(page['id']), 'normalizedBlob': blobs.put(html), 'assets': assets, 'recipe': RECIPE})


def construct(page, normalized_blob, assets, omissions=()):
    """No network reads: the shared renderer rejects uncaptured resources."""
    bound = []
    for asset in assets:
        data = blobs.read(asset['blob'])
        with Image.open(io.BytesIO(data)) as image:
            media = Image.MIME[image.format]
        bound.append(SimpleNamespace(url=asset['url'], final_url=asset['url'], media_type=media,
                     size_bytes=len(data), sha256=asset['blob'], storage_path=blobs.path(asset['blob'])))
    png, layout = render_bytes(SimpleNamespace(normalized_storage_path=blobs.path(normalized_blob),
                                              normalized_sha256=normalized_blob, relevant_assets=bound))
    if {asset['url'] for asset in assets} - {image['url'] for image in layout.get('images', [])}:
        raise RuntimeError('web_image_not_rendered')
    image_blob = blobs.put(png)
    text, spans, offset = [], [], 0
    for segment in layout['segments']:
        value = segment['text']
        if text:
            text.append(' '); offset += 1
        text.append(value)
        spans.append({'start': offset, 'end': offset+len(value), 'box': segment['boundingBox'],
                      'rotation': 0, 'textHeight': segment['boundingBox']['height']*layout['height'],
                      'domPath': segment['domPath']})
        offset += len(value)
    geometry = locations.geometry([{'text': ''.join(text), 'spans': spans}], image_blob)
    manifest = {'recipe': RECIPE, 'originalHtmlSha256': page['blob'], 'normalizedHtmlSha256': normalized_blob,
                'imageSha256': image_blob, 'assets': assets, 'omissions': list(omissions),
                'imageRegions': layout.get('images', [])}
    return {'image_blob': image_blob, 'width': layout['width'], 'height': layout['height'],
            'geometry': geometry, 'webEvidence': {**manifest, 'manifestSha256': blobs.put(canonical(manifest))}}


def perform(db, unit, page):
    assets, omissions = [], []
    for reference in unit['input']['assets']:
        captured = db.execute('SELECT p.id,p.blob FROM pages p WHERE unit_id=%s', (reference['unitId'],)).fetchone()
        if not captured:
            component=db.execute('SELECT receipt FROM units WHERE id=%s',(reference['unitId'],)).fetchone()
            receipt=(component or {}).get('receipt') or {}
            if receipt.get('pdf') or receipt.get('skipped'):
                omissions.append({**reference,'reason':'pdf_choice' if receipt.get('pdf') else receipt['skipped']})
                continue
            raise RuntimeError('web_image_evidence_missing')
        assets.append({'url': reference['url'], 'blob': captured['blob'], 'pageId': str(captured['id'])})
    normalized_blob=unit['input']['normalizedBlob']
    if omissions:
        document=BeautifulSoup(blobs.read(normalized_blob),'html.parser')
        excluded={item['url'] for item in omissions}
        for node in document.select('img[src]'):
            if node['src'] in excluded:
                node.replace_with(node.get('alt') or '')
        normalized_blob=blobs.put(str(document).encode())
    return construct(page, normalized_blob, assets, omissions)


def commit(db, unit, result):
    page_id = unit['input']['pageId']
    db.execute('''UPDATE pages SET image_blob=%s,width=%s,height=%s,geometry=%s,web_evidence=%s
        WHERE id=%s AND web_evidence IS NULL AND image_blob IS NULL''',
        (result['image_blob'], result['width'], result['height'], Jsonb(result['geometry']),
         Jsonb(result['webEvidence']), page_id))
    component_ids = [a['pageId'] for a in result['webEvidence']['assets']]
    db.execute('UPDATE pages SET container_page_id=%s WHERE id=ANY(%s::uuid[]) AND container_page_id IS NULL',
               (page_id, component_ids))
    component_ids = [str(p['id']) for p in db.execute('SELECT id FROM pages WHERE container_page_id=%s',(page_id,)).fetchall()]
    # Unfinished disconnected interpretations are replaced by the constructed
    # page. Already checked facts and actual human decisions are preserved.
    db.execute('''UPDATE units SET receipt=%s,completed_at=now(),error_code=NULL,retry_at=NULL
        WHERE version_id=%s AND kind IN ('extract','correct','verify','transcribe')
        AND input->>'pageId'=ANY(%s) AND receipt IS NULL AND NOT (input ? 'targetIds')''',
        (Jsonb({'replacedByConstructedPage': page_id}), unit['version_id'], [page_id, *component_ids]))
    from .workflows import interpret_page
    interpret_page(db, db.execute('SELECT * FROM pages WHERE id=%s', (page_id,)).fetchone())
