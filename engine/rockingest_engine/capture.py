"""Bounded capture. A discovered PDF is metadata until an explicit choice exists."""
from __future__ import annotations

import io
import ipaddress
import re
import socket
import subprocess
import tempfile
import time
import zipfile
import mimetypes
from xml.etree import ElementTree
from contextlib import closing
from urllib.parse import urljoin, urlsplit, urlunsplit, unquote

import httpx
from bs4 import BeautifulSoup
from PIL import Image, ImageStat
import pypdfium2 as pdfium

from . import blobs, locations

MAX_HTML = 12 * 1024 * 1024
MAX_IMAGE = 32 * 1024 * 1024
MAX_DOWNLOAD = 128 * 1024 * 1024


class CaptureError(Exception):
    def __init__(self, code, retry_after=60):
        super().__init__(code)
        self.code, self.retry_after = code, retry_after


def normalized_url(url):
    parsed = urlsplit(url)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password:
        raise CaptureError('invalid_source_url', 3600)
    if parsed.port and parsed.port not in (80, 443):
        raise CaptureError('source_port_not_allowed', 3600)
    return urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path or '/', parsed.query, ''))


def public_url(url):
    url = normalized_url(url)
    host = urlsplit(url).hostname
    addresses = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(item[4][0]).is_global for item in addresses):
        raise CaptureError('source_address_not_public', 3600)
    return url


def pdf_url(url):
    parsed = urlsplit(url)
    value = unquote(parsed.path + '?' + parsed.query).lower()
    return bool(re.search(r'\.pdf(?:$|[?&#;/])|(?:format|type|ext)=pdf(?:$|[&#])', value))


def in_scope(candidate, start, scope):
    a, b = urlsplit(candidate), urlsplit(start)
    if a.hostname.removeprefix('www.') != b.hostname.removeprefix('www.'):
        return False
    if scope == 'page':
        return candidate == start
    return scope == 'website' or a.path.startswith(b.path.rsplit('/', 1)[0] + '/')


class _entered:
    """Close an already-entered streamed response the way its own context manager would."""
    def __init__(self, stream, response):
        self.stream, self.response = stream, response

    def __enter__(self):
        return self.response

    def __exit__(self, *exc):
        return self.stream.__exit__(*exc)


def fetch(url, *, pdf_consent=False, image_only=False, client=None, validate=public_url):
    """Inspect each response's headers before reading its body, including redirects.

    No PDF response body is consumed without consent. An unlabelled response must
    be sniffed; at most 1 KiB is inspected and discarded, never persisted.
    """
    own_client = client is None
    client = client or httpx.Client(timeout=httpx.Timeout(30, connect=10), follow_redirects=False,
                                    headers={'User-Agent': 'Rockingest/2 source-capture'})
    try:
        deadline = time.monotonic() + 60
        for _ in range(8):
            url = validate(url)
            if pdf_url(url) and not pdf_consent:
                return {'pdf': url}
            try:
                stream = client.stream('GET', url)
                response = stream.__enter__()
            except httpx.ConnectError as error:
                # A site serving an incomplete or untrusted certificate chain (Jamor, IPDJ, 2026-11-12) is not fixed
                # by retrying hourly, and verification is never turned off: the capture waits a day and says why.
                if 'CERTIFICATE_VERIFY_FAILED' in str(error):
                    raise CaptureError('website_tls_untrusted', 86400) from error
                raise
            with _entered(stream, response):
                if response.status_code in (301, 302, 303, 307, 308):
                    location = response.headers.get('location')
                    if not location:
                        raise CaptureError('redirect_without_location')
                    url = urljoin(url, location)
                    continue
                if response.status_code == 429:
                    retry = response.headers.get('retry-after', '60')
                    raise CaptureError('website_rate_limited', min(86400, max(1, int(retry) if retry.isdigit() else 60)))
                if not response.is_success:
                    raise CaptureError(f'website_http_{response.status_code}', 300)
                media = response.headers.get('content-type', '').split(';')[0].strip().lower()
                disposition = response.headers.get('content-disposition', '').lower()
                is_pdf = media == 'application/pdf' or '.pdf' in disposition
                if is_pdf and not pdf_consent:
                    return {'pdf': url}
                if not pdf_consent and (media == 'application/octet-stream' or 'attachment' in disposition):
                    return {'pdf': url}
                allowed = media.startswith('image/') if image_only else media in ('text/html', 'application/xhtml+xml', '')
                if not pdf_consent and not allowed:
                    return {'skipped': 'non_html_download', 'url': url}
                limit = MAX_DOWNLOAD if pdf_consent else MAX_IMAGE if image_only else MAX_HTML
                length = response.headers.get('content-length', '')
                if length.isdigit() and int(length) > limit:
                    raise CaptureError('source_response_too_large', 3600)
                parts, size = [], 0
                for part in response.iter_bytes(chunk_size=1024):
                    if time.monotonic() > deadline:
                        raise CaptureError('capture_response_deadline', 300)
                    if size == 0 and part.lstrip().startswith(b'%PDF-'):
                        if not pdf_consent:
                            return {'pdf': url}
                        is_pdf = True
                    size += len(part)
                    if size > limit:
                        raise CaptureError('source_response_too_large', 3600)
                    parts.append(part)
                data = b''.join(parts)
                if pdf_consent and not is_pdf:
                    raise CaptureError('selected_pdf_changed_type', 3600)
                return {'url': url, 'data': data, 'media': media, 'pdf_download': is_pdf}
        raise CaptureError('redirect_limit', 3600)
    finally:
        if own_client:
            client.close()


def html_page(data, url):
    soup = BeautifulSoup(data, 'html.parser')
    title = soup.title.get_text(' ', strip=True) if soup.title else url
    base = urljoin(url, soup.base.get('href', '')) if soup.base else url
    links, pdfs, assets = [], [], []
    for element in soup.select('a[href],iframe[src],embed[src],object[data]'):
        raw = element.get('href') or element.get('src') or element.get('data')
        try:
            target = normalized_url(urljoin(base, raw))
        except (ValueError, CaptureError):
            continue
        label = element.get_text(' ', strip=True)[:500] or element.get('title') or target
        if pdf_url(target) or element.get('type') == 'application/pdf':
            pdfs.append({'url': target, 'label': label, 'referrer': url})
        elif element.name == 'a' and not element.has_attr('download'):
            links.append(target)
        elif element.name in ('iframe', 'embed', 'object') or element.has_attr('download'):
            # Unknown embeds/downloads are surfaced for a choice as well. Never
            # fetch their payload while crawling the surrounding website.
            pdfs.append({'url': target, 'label': label, 'referrer': url})
    for element in soup.select('img[src],img[data-src]'):
        raw = element.get('data-src') or element.get('src')
        try:
            target = normalized_url(urljoin(base, raw))
        except (ValueError, CaptureError):
            continue
        if pdf_url(target):
            pdfs.append({'url': target, 'label': element.get('alt') or target, 'referrer': url})
        elif not any(int(element.get(side, '0')) in range(1, 100) for side in ('width', 'height') if str(element.get(side, '0')).isdigit()):
            assets.append({'url': target, 'title': element.get('alt') or 'Captured image', 'referrer': url})
    for element in soup.select('script,style,noscript,template,svg'):
        element.decompose()
    from .web_evidence import normalized
    extracted, _, displayed = normalized(data, url)
    # These are components of the constructed page, not independent documents.
    assets = [{'url': target, 'title': 'Captured image', 'referrer': url, 'componentOnly': True}
              for target in displayed]
    return {'title': title[:500], 'text': extracted.normalized_text, 'links': list(dict.fromkeys(links)), 'pdfs': pdfs, 'assets': assets}


DOCX = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
SUPPORTED = {'application/pdf', DOCX, 'image/png', 'image/jpeg', 'image/webp', 'image/tiff', 'image/bmp'}


def media_type(name):
    extension = name.rsplit('.', 1)[-1].lower()
    return {'pdf': 'application/pdf', 'docx': DOCX, 'png': 'image/png', 'jpg': 'image/jpeg',
            'jpeg': 'image/jpeg', 'webp': 'image/webp', 'tif': 'image/tiff', 'tiff': 'image/tiff',
            'bmp': 'image/bmp'}.get(extension) or mimetypes.guess_type(name)[0]


def archive_entries(blob):
    with zipfile.ZipFile(blobs.path(blob)) as archive:
        entries = [item for item in archive.infolist() if not item.is_dir()]
        if len(entries) > 1000 or sum(item.file_size for item in entries) > 512 * 1024 * 1024:
            raise CaptureError('archive_expansion_limit', 3600)
        for item in entries:
            if item.file_size > MAX_DOWNLOAD or (item.file_size > 1024 * 1024 and item.file_size > 200 * max(1, item.compress_size)):
                raise CaptureError('archive_expansion_limit', 3600)
            yield item.filename, archive.read(item)


def docx_pages(blob):
    entries = dict(archive_entries(blob))
    xml = entries.get('word/document.xml', b'')
    if not xml or b'<!ENTITY' in xml or b'<!DOCTYPE' in xml:
        raise CaptureError('invalid_docx_document', 3600)
    root = ElementTree.fromstring(xml)
    namespace = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
    paragraphs = [''.join(node.itertext()) for node in root.iter(namespace + 't')]
    from .extract import segments
    return [text for _, text in segments('\n'.join(paragraphs), 6000)], [
        {'name': name, 'blob': blobs.put(data), 'media': media_type(name)}
        for name, data in entries.items() if name.startswith('word/media/') and (media_type(name) or '').startswith('image/')]


def file_info(blob, media):
    if media == 'application/zip':
        members = [{'name': name, 'blob': blobs.put(data), 'media': media_type(name)}
                   for name, data in archive_entries(blob) if media_type(name) in SUPPORTED]
        if not members:
            raise CaptureError('archive_has_no_supported_files', 3600)
        return {'pages': 0, 'members': members}
    if media == DOCX:
        pages, images = docx_pages(blob)
        return {'pages': len(pages), 'images': images}
    if media == 'application/pdf':
        with pdfium.PdfDocument(str(blobs.path(blob))) as document:
            return {'pages': len(document)}
    if media.startswith('image/'):
        with Image.open(blobs.path(blob)) as image:
            return {'pages': getattr(image, 'n_frames', 1)}
    raise CaptureError('unsupported_file_format', 3600)


def render_page(blob, media, number, *, recognize_text=True):
    layers = []
    regions = None
    ocr_performed = False
    if media == DOCX:
        return {'text': docx_pages(blob)[0][number - 1], 'textPreparation': {'ocrPerformed': False}}
    if media == 'application/pdf':
        with pdfium.PdfDocument(str(blobs.path(blob))) as document:
            with closing(document[number - 1]) as page:
                scale = min(2, 2400 / max(page.get_size()))
                bitmap = page.render(scale=scale)
                try:
                    image = bitmap.to_pil().copy()
                finally:
                    bitmap.close()
                with closing(page.get_textpage()) as textpage:
                    text = textpage.get_text_range()
                    layers.append(locations.native(page, textpage, image.width, image.height))
                regions = locations.image_regions(page)
    else:
        with Image.open(blobs.path(blob)) as source:
            source.seek(number - 1)
            image = source.convert('RGB')
            image.thumbnail((2400, 2400))
        text = ''
    output = io.BytesIO()
    image.save(output, format='PNG')
    image_blob = blobs.put(output.getvalue())
    if recognize_text and len(text.strip()) < 40:
        # A blank page is valid evidence. Nonblank images without readable OCR
        # receive a durable vision transcription before extraction.
        from .timing import phase
        with phase('ocr'):
            layer = locations.ocr(image_blob, image.width, image.height)
        ocr_performed = True
        layers.append(layer)
        text = layer['text'] if len(layer['text'].strip()) > len(text.strip()) else text
    blank = max(ImageStat.Stat(image.convert('L').resize((256, 256))).stddev) < 1.0
    return {'text': text, 'image_blob': image_blob,
            'geometry': {**locations.geometry(layers, image_blob), **({'imageRegions': regions} if regions is not None else {})},
            'width': image.width, 'height': image.height, 'blank': blank,
            'textPreparation': {'ocrPerformed': ocr_performed},
            'needs_transcription': recognize_text and not blank and len(text.strip()) < 12}
