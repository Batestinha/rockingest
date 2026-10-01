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
MAX_BYTES = 32 * 1024 * 1024


def render(page, store) -> None:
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
            if asset.media_type not in {'image/png','image/jpeg','image/webp','image/gif'}:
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
        process=subprocess.Popen([sys.executable,'-m',__name__,str(root)],stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,start_new_session=True)
        try:
            data,_=process.communicate(timeout=45)
            if process.returncode or not data or len(data)>MAX_BYTES:
                raise ValueError('Captured HTML visual rendering failed')
        except subprocess.TimeoutExpired:
            raise ValueError('Captured HTML visual rendering timed out') from None
        finally:
            if process.poll() is None:
                os.killpg(process.pid,signal.SIGKILL)
            process.wait(timeout=10)
        with Image.open(io.BytesIO(data)) as image:
            if image.format!='PNG' or image.width*image.height>20_000_000:
                raise ValueError('Captured HTML visual rendering exceeded image bounds')
            page.visual_width,page.visual_height=image.size
        stored=store.put_blob(data)
        page.screenshot_sha256=stored.sha256
        page.screenshot_storage_path=stored.storage_path
        page.visual_size_bytes=stored.size_bytes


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
    document=HTML(string=(root/'source.html').read_text(),url_fetcher=CapturedURLFetcher()).render(stylesheets=[CSS(string='''
      @page {size:1200px 1700px;margin:32px;} body {font-family:DejaVu Sans;font-size:16px;}
      table {border-collapse:collapse;} th,td {border:1px solid #bbb;padding:5px;}
      img {max-width:100%;height:auto;} pre {white-space:pre-wrap;}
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
    sys.stdout.buffer.write(data)


if __name__=='__main__':main()
