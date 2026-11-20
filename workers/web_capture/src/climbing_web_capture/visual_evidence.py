"""Bounded print rendering of captured HTML. No live URLs or local file fetches."""
from __future__ import annotations

import hashlib
import io
import json
import logging
import os
from pathlib import Path
import resource
import signal
import subprocess
import sys
import tempfile

from PIL import Image

RENDERER = 'captured-html-print-v1'
LOCATION_RECIPE = 'captured-html-print-locations-v1'
MAX_BYTES = 32 * 1024 * 1024
MAX_LOCATION_BYTES = 2 * 1024 * 1024


def render(page, store) -> None:
    data, locations = render_bytes(page)
    with Image.open(io.BytesIO(data)) as image:
        page.visual_width, page.visual_height = image.size
    stored = store.put_blob(data)
    page.screenshot_sha256 = stored.sha256
    page.screenshot_storage_path = stored.storage_path
    page.visual_size_bytes = stored.size_bytes
    page.visual_locations = locations


RENDER_ATTEMPTS = 2


class RenderFailed(Exception):
    """The isolated renderer exited without an image."""


def _render(root):
    process=subprocess.Popen([sys.executable,'-m',__name__,str(root)],stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,start_new_session=True)
    try:
        data,_=process.communicate(timeout=45)
        if process.returncode or not data or len(data)>MAX_BYTES:
            raise RenderFailed()
        return data
    except subprocess.TimeoutExpired:
        raise ValueError('Captured HTML visual rendering timed out') from None
    finally:
        if process.poll() is None:
            os.killpg(process.pid,signal.SIGKILL)
        process.wait(timeout=10)


def render_bytes(page) -> tuple[bytes, dict]:
    # The renderer receives only normalized captured HTML and explicitly
    # captured image blobs in private scratch. Its fetcher has no network/file
    # fallback and it does not execute JavaScript.
    with tempfile.TemporaryDirectory(prefix='captured-html-') as temporary:
        root = Path(temporary)
        html = page.normalized_storage_path.read_bytes()
        if len(html)>8*1024*1024 or hashlib.sha256(html).hexdigest()!=page.normalized_sha256:
            raise ValueError('Captured HTML failed visual evidence binding')
        (root/'source.html').write_bytes(html)
        assets={}
        for index,asset in enumerate(page.relevant_assets):
            # Camera JPEGs can carry auxiliary frames and be identified as MPO.
            # WeasyPrint/Pillow renders their primary image from the retained bytes.
            if asset.media_type not in {'image/png','image/jpeg','image/mpo','image/webp','image/gif','image/avif','image/bmp','image/tiff'}:
                continue
            if asset.size_bytes>MAX_BYTES:
                continue
            data=asset.storage_path.read_bytes()
            if len(data)!=asset.size_bytes or hashlib.sha256(data).hexdigest()!=asset.sha256:
                raise ValueError('Captured image failed visual evidence binding')
            name=f'image-{index}'
            (root/name).write_bytes(data)
            for url in {asset.url,asset.final_url}:
                assets[url]={'path':name,'mime':asset.media_type}
        (root/'assets.json').write_text(json.dumps(assets))
        # The same bytes render the same image: a failed render is tried once more before the page fails, so a renderer
        # hiccup does not fail the capture (ingestion speed, 2026-11-20: intermittent in the QA container). A timeout is
        # not tried again.
        for attempt in range(RENDER_ATTEMPTS):
            try:
                data=_render(root)
                break
            except RenderFailed:
                if attempt+1==RENDER_ATTEMPTS:
                    raise ValueError('Captured HTML visual rendering failed') from None
        with Image.open(io.BytesIO(data)) as image:
            if image.format!='PNG' or image.width*image.height>20_000_000:
                raise ValueError('Captured HTML visual rendering exceeded image bounds')
            width, height = image.size
        locations_path = root/'locations.json'
        if not locations_path.is_file() or locations_path.stat().st_size > MAX_LOCATION_BYTES:
            raise ValueError('Captured HTML location output exceeded bounds')
        locations = json.loads(locations_path.read_text())
        if locations['width'] != width or locations['height'] != height:
            raise ValueError('Captured HTML locations have different image dimensions')
        return data, {**locations, 'version': LOCATION_RECIPE,
                      'normalizedHtmlSha256': page.normalized_sha256,
                      'imageSha256': hashlib.sha256(data).hexdigest()}


def render_pages(page):
    """Emit real print pages; the legacy concatenated representation stays readable."""
    data, layout = render_bytes(page)
    result = []
    with Image.open(io.BytesIO(data)) as source:
        for top in range(0, source.height, 1700):
            height = min(1700, source.height-top)
            output = io.BytesIO()
            source.crop((0,top,source.width,top+height)).save(output,format='PNG')
            def fragments(values):
                selected=[]
                for item in values:
                    box=item['boundingBox']; y=box['y']*layout['height']; bottom=y+box['height']*layout['height']
                    if bottom<=top or y>=top+height: continue
                    selected.append({**item,'boundingBox':{**box,'y':(max(y,top)-top)/height,
                        'height':(min(bottom,top+height)-max(y,top))/height}})
                return selected
            result.append((output.getvalue(),{'width':source.width,'height':height,
                'segments':fragments(layout['segments']),'images':fragments(layout['images']),
                'blocks':fragments(layout.get('blocks',[]))}))
    return result


def rendered_locations(html, document, width: int, height: int) -> dict:
    """Read actual layout rectangles from the pinned WeasyPrint 70 renderer.

    The private box tree is version-pinned and qualified against the unchanged
    rendered PNG. DOM paths bind repeated text to its exact retained element.
    """
    paths = {}
    def visit(element, path):
        paths[element] = path
        counts = {}
        for child in element:
            if not isinstance(child.tag, str):
                continue
            tag = child.tag.rsplit('}', 1)[-1].lower()
            counts[tag] = counts.get(tag, 0) + 1
            part = f'{tag}:nth-of-type({counts[tag]})'
            visit(child, f'{path} > {part}' if path else part)
    visit(html.etree_element, '')
    segments, images, blocks = [], [], []
    parents = {child: parent for parent in html.etree_element.iter() for child in parent}
    def provenance(element):
        block = None
        while element is not None:
            if element.get('data-generated') == 'true': return None, True
            block = block or element.get('data-source-block')
            element = parents.get(element)
        return block, False
    top = 0
    for page in document.pages:
        for box in page._page_box.descendants():
            element = getattr(box, 'element', None)
            block_id, generated = provenance(element) if element is not None else (None,False)
            if element is not None and element.get('data-source-block') and type(box).__name__=='BlockBox':
                blocks.append({'blockId':element.get('data-source-block'),'boundingBox':{
                    'x':max(0,box.position_x)/width,'y':(top+max(0,box.position_y))/height,
                    'width':min(box.width,width)/width,'height':min(box.height,page.height-max(0,box.position_y))/height}})
            if generated: continue
            if getattr(element, 'tag', None) == 'img' and type(box).__name__.endswith('ReplacedBox'):
                images.append({'url': element.get('src'), 'blockId': block_id, 'boundingBox': {
                    'x': box.position_x/width, 'y': (top+box.position_y)/height,
                    'width': box.width/width, 'height': box.height/height}})
            text = getattr(box, 'text', None)
            path = paths.get(getattr(box, 'element', None))
            if not isinstance(text, str) or not text.strip() or not path:
                continue
            left, y = max(0, box.position_x), max(0, box.position_y)
            right = min(width, box.position_x + box.width)
            bottom = min(page.height, box.position_y + box.height)
            if right <= left or bottom <= y:
                continue
            segments.append({'domPath': path, 'text': text, 'blockId': block_id, 'boundingBox': {
                'x': left/width, 'y': (top+y)/height,
                'width': (right-left)/width, 'height': (bottom-y)/height}})
            if len(segments) > 8192:
                raise ValueError('Captured HTML location count exceeded bounds')
        top += page.height
    return {'width': width, 'height': height, 'segments': segments, 'images': images, 'blocks':blocks}


def main() -> None:
    from weasyprint import HTML,CSS
    from weasyprint.urls import URLFetcher,URLFetcherResponse
    logging.disable(logging.CRITICAL)
    resource.setrlimit(resource.RLIMIT_CPU,(35,35))
    resource.setrlimit(resource.RLIMIT_AS,(1024*1024*1024,1024*1024*1024))
    resource.setrlimit(resource.RLIMIT_FSIZE,(64*1024*1024,64*1024*1024))
    root=Path(sys.argv[1]);assets=json.loads((root/'assets.json').read_text())
    class CapturedURLFetcher(URLFetcher):
        def fetch(self,url,headers=None):
            asset=assets.get(url)
            if not asset:raise ValueError('Resource was not captured')
            return URLFetcherResponse(url,(root/asset['path']).read_bytes(),{'Content-Type':asset['mime']})
    html=HTML(string=(root/'source.html').read_text(),url_fetcher=CapturedURLFetcher())
    document=html.render(stylesheets=[CSS(string='''
      @page {size:1200px 1700px;margin:32px;} body {font-family:DejaVu Sans;font-size:16px;}
      table {border-collapse:collapse;} th,td {border:1px solid #bbb;padding:5px;}
      img {max-width:100%;height:auto;} pre {white-space:pre-wrap;}
      article {margin:0 0 18px;} article img {max-height:1500px;object-fit:contain;}
      h1,h2,h3,h4,h5,h6 {break-after:avoid;} tr,figure {break-inside:avoid;}
      dl {display:grid;grid-template-columns:minmax(100px,24%) 1fr;gap:4px 12px;break-inside:avoid;}
      dt {font-weight:bold;} dd {margin:0;overflow-wrap:anywhere;} thead {display:table-header-group;}
      header {font-size:14px;color:#555;margin-bottom:16px;} a {overflow-wrap:anywhere;}
    ''')])
    if not 1<=len(document.pages)<=10:raise ValueError('Rendered HTML exceeds page bound')
    document.write_pdf(root/'source.pdf')
    subprocess.run(['pdftoppm','-png','-r','96',str(root/'source.pdf'),str(root/'page')],
        stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True,timeout=20)
    paths=sorted(root.glob('page-*.png'),key=lambda path:int(path.stem.split('-')[-1]))
    images=[Image.open(path).convert('RGB') for path in paths]
    width=max(image.width for image in images);height=sum(image.height for image in images)
    if width*height>20_000_000:raise ValueError('Rendered HTML exceeds pixel bound')
    canvas=Image.new('RGB',(width,height),'white');top=0
    for image in images:
        canvas.paste(image,(0,top));top+=image.height;image.close()
    output=io.BytesIO();canvas.save(output,format='PNG');data=output.getvalue()
    if len(data)>MAX_BYTES:raise ValueError('Rendered HTML exceeds byte bound')
    locations = json.dumps(rendered_locations(html, document, width, height))
    if len(locations.encode()) > MAX_LOCATION_BYTES:
        raise ValueError('Captured HTML location output exceeded bounds')
    (root/'locations.json').write_text(locations)
    sys.stdout.buffer.write(data)


if __name__=='__main__':main()
