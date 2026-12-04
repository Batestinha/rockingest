"""Bounded capture. A discovered PDF is metadata until an explicit choice exists."""
from __future__ import annotations

import base64
import binascii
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
from itertools import chain
from urllib.parse import urljoin, urlsplit, urlunsplit, unquote, unquote_to_bytes

import hashlib
import logging
import ssl
from pathlib import Path

import httpx
from bs4 import BeautifulSoup
from PIL import Image, ImageStat
import pypdfium2 as pdfium

from . import blobs, locations

MAX_HTML = 12 * 1024 * 1024
# A site that refuses the page or no longer has it answers the same way every time (lisboa.pt behind a Cloudflare
# bot challenge, 85 attempts five minutes apart, 2026-11-12). It is an external blocker, asked again once a day.
# A challenge is never solved or worked around.
REFUSED_STATUSES = frozenset((401, 403, 404, 410, 451))
EXTERNAL_RETRY_SECONDS = 86400
WEBSITE_ANSWERS = frozenset(('website_bot_challenge', 'website_tls_untrusted', 'website_rate_limited'))


# Intermediate certificates a site leaves out of the chain it serves, pinned by the SHA-256 of their PEM file. A browser
# fetches such an intermediate from the leaf's AIA address; this client does not, so the capture failed every day.
# Each is trusted only as a link: the chain must still end at a root of the ordinary bundle, and verification is never
# turned off. Jamor (IPDJ), 2026-11-21: jamorparatodos.ipdj.gov.pt serves only its leaf, issued by HARICA "GEANT TLS
# ECC 1", itself issued by HARICA TLS ECC Root CA 2021 (in the bundle); fetched once from http://crt.harica.gr/
# HARICA-GEANT-TLS-E1.cer, valid 2025-01-03 to 2039-12-31.
TRUSTED_INTERMEDIATES = {'harica-geant-tls-ecc-1.pem': 'e32edbbcc3b20ea59e834b6c17d2cae2657aa4e460c8cd0c2aa142eb559e7c04'}
_tls = {'context': None}


def tls_context():
    """The ordinary CA bundle plus TRUSTED_INTERMEDIATES whose file still matches its pin (a changed file is left out)."""
    if _tls['context'] is None:
        import certifi
        context = ssl.create_default_context(cafile=certifi.where())
        # Never a partial chain: a pinned intermediate is a link, not an anchor; the chain must reach a bundle root.
        context.verify_flags &= ~ssl.VERIFY_X509_PARTIAL_CHAIN
        for name, pinned in TRUSTED_INTERMEDIATES.items():
            data = (Path(__file__).with_name('trust') / name).read_bytes()
            if hashlib.sha256(data).hexdigest() != pinned:
                logging.getLogger(__name__).error('pinned intermediate %s changed; not trusted', name)
                continue
            context.load_verify_locations(cadata=data.decode('ascii'))
        _tls['context'] = context
    return _tls['context']


def website_answer(code):
    """A failure the website itself gave (refusal, challenge, certificate, HTTP status), not a Rockingest defect."""
    return code in WEBSITE_ANSWERS or code.startswith('website_http_')


# A website that keeps answering the same way is blocked, not slow: five municipal pages behind a bot challenge were asked
# daily for weeks (attempt 97 on 2026-11-21, five minutes apart before that), and the user's rule is that nothing fails
# repeatedly. After BLOCKED_AFTER_ATTEMPTS identical answers the capture settles visibly (sources.capture_blocked, with the
# answer as its reason) and is only probed once a week. A changed address makes a new version, whose capture runs at once.
# A challenge is never solved or worked around.
BLOCKED_AFTER_ATTEMPTS = 3
BLOCKED_PROBE_SECONDS = 7 * 86400
CAPTURE_BLOCKED = 'sources.capture_blocked'


# A file that cannot be read the way it is gives the same answer every time: settled at once, tried again when it changes.
FILE_ANSWERS = frozenset(('archive_too_large', 'archive_unreadable', 'archive_has_no_supported_files', 'unsupported_file_format',
                          'invalid_docx_document'))


def blocked_retry(code, previous, attempt):
    """BLOCKED_PROBE_SECONDS for a file answer, or a website answer repeating the last one long enough; else None."""
    if code in FILE_ANSWERS:
        return BLOCKED_PROBE_SECONDS
    if website_answer(code) and previous == code and attempt >= BLOCKED_AFTER_ATTEMPTS:
        return BLOCKED_PROBE_SECONDS
    return None
MAX_IMAGE = 32 * 1024 * 1024
MAX_DOWNLOAD = 128 * 1024 * 1024


class CaptureError(Exception):
    def __init__(self, code, retry_after=60, details=None):
        super().__init__(code)
        self.code, self.retry_after, self.details = code, retry_after, details


def normalized_url(url):
    parsed = urlsplit(url)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password:
        raise CaptureError('invalid_source_url', 3600)
    if parsed.port and parsed.port not in (80, 443):
        raise CaptureError('source_port_not_allowed', 3600)
    return urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path or '/', parsed.query, ''))


def inline_image(url):
    """The image a data: URL carries in the page itself (a spacer GIF on a gym site was retried hourly as an invalid
    address, 2026-11-12). None when it holds no decodable image."""
    header, separator, payload = url.partition(',')
    if not separator or not header.lower().startswith('data:'):
        return None
    parameters = [part.strip().lower() for part in header[5:].split(';')]
    media = parameters[0] or 'text/plain'
    if not media.startswith('image/'):
        return None
    try:
        data = base64.b64decode(unquote(payload), validate=False) if 'base64' in parameters[1:] else unquote_to_bytes(payload)
    except (binascii.Error, ValueError):
        return None
    return {'data': data, 'media': media, 'url': url} if data and len(data) <= MAX_IMAGE else None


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


PICTURE = re.compile(r'\.(jpe?g|png|webp)$', re.I)


def picture_url(url):
    """A chosen document that is a picture by its address: it downloads as that picture."""
    return bool(PICTURE.search(urlsplit(url).path))


UNSUPPORTED_DOWNLOAD = 'download_unsupported_type'
# What a body's first bytes say it is. A file's bytes outrank its label: a real JPEG is a JPEG, whether
# it is served as application/octet-stream, image/jpg or image/pjpeg.
MAGIC = ((b'\xff\xd8\xff', 'image/jpeg'), (b'\x89PNG\r\n\x1a\n', 'image/png'),
         (b'II*\x00', 'image/tiff'), (b'MM\x00*', 'image/tiff'))
# Labels some servers use for a supported type.
MEDIA_ALIASES = {'image/jpg': 'image/jpeg', 'image/pjpeg': 'image/jpeg', 'image/x-png': 'image/png'}
SNIFF_BYTES = 1024


def sniffed_media(head):
    """The supported type a body's first bytes are, or None when they say nothing known."""
    if head.lstrip()[:5] == b'%PDF-':
        return 'application/pdf'
    if head[:4] == b'RIFF' and head[8:12] == b'WEBP':
        return 'image/webp'
    return next((media for magic, media in MAGIC if head.startswith(magic)), None)


def _head(result):
    if result.get('data') is not None:
        return result['data'][:SNIFF_BYTES]
    if result.get('blob'):
        with blobs.path(result['blob']).open('rb') as stream:
            return stream.read(SNIFF_BYTES)
    return b''


def downloaded_media(result):
    """A chosen download's own type: a PDF, or the supported picture it is; None for a type no reader opens.

    Its bytes decide; the Content-Type only when they say nothing known. A CDN can serve a chosen .jpg
    as AVIF or SVG: that answer does not change by asking again, so it is settled by the caller, never
    retried every hour."""
    sniffed = sniffed_media(_head(result))
    if sniffed:
        return sniffed
    if result.get('pdf_download'):
        return 'application/pdf'
    media = MEDIA_ALIASES.get(result.get('media'), result.get('media'))
    if media in SUPPORTED and media.startswith('image/'):
        return media
    return None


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


def response_limit(length, limit):
    length = length.lstrip('0')
    if length.isascii() and length.isdecimal() and (len(length) > len(str(limit)) or int(length) > limit):
        raise CaptureError('source_response_too_large', 3600, {'limitBytes':limit})


def bounded_parts(parts, deadline, limit):
    size = 0
    for part in parts:
        if time.monotonic() > deadline:
            raise CaptureError('capture_response_deadline', 300)
        size += len(part)
        if size > limit:
            raise CaptureError('source_response_too_large', 3600, {'limitBytes':limit})
        yield part


def submitted_page_body(response, url, expected_pdf, deadline, *, pdf_limit=None):
    """Read an explicitly submitted page or PDF, using one public response."""
    media = response.headers.get('content-type', '').split(';')[0].strip().lower()
    disposition = response.headers.get('content-disposition', '').lower()
    expected_pdf = expected_pdf or pdf_url(url) or media == 'application/pdf' or '.pdf' in disposition
    pdf_limit = MAX_DOWNLOAD if pdf_limit is None else min(pdf_limit, MAX_DOWNLOAD)
    if response.status_code == 206 or 'content-range' in response.headers:
        raise CaptureError('incomplete_source_response', 3600)
    length = response.headers.get('content-length', '')
    response_limit(length, pdf_limit)
    parts = response.iter_bytes(chunk_size=64 * 1024)
    head = next(parts, b'')
    sniffed = sniffed_media(head[:SNIFF_BYTES])
    if sniffed != 'application/pdf':
        if expected_pdf:
            raise CaptureError('selected_pdf_changed_type', 3600)
        if media not in ('text/html', 'application/xhtml+xml', '') or 'attachment' in disposition or sniffed:
            raise CaptureError(UNSUPPORTED_DOWNLOAD, 3600)
        response_limit(length, MAX_HTML)
        return {'url':url, 'data':b''.join(bounded_parts(chain((head,), parts), deadline, MAX_HTML)), 'media':media}

    directory = blobs.root() / 'staging'
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryFile(dir=directory) as original:
        for part in bounded_parts(chain((head,), parts), deadline, pdf_limit):
            original.write(part)
        size = original.tell()
        original.seek(0)
        try:
            with pdfium.PdfDocument(original) as pdf:
                pages = len(pdf)
        except pdfium.PdfiumError as error:
            raise CaptureError('invalid_pdf_document', 3600) from error
        if not pages:
            raise CaptureError('invalid_pdf_document', 3600)
        original.seek(0)
        blob = blobs.put_stream(original, pdf_limit)
    return {'url':url, 'pdfBlob':blob, 'sizeBytes':size, 'pages':pages, 'media':'application/pdf'}


def fetch(url, *, pdf_consent=False, image_only=False, submitted_page=False, kml_limit=None, image_limit=None, pdf_limit=None,
          client=None, validate=public_url):
    """Inspect each response's headers before reading its body, including redirects.

    A crawl never consumes a labelled PDF body. It inspects at most 1 KiB to
    identify an unlabelled PDF. Only the submitted page may opt into direct PDF capture.
    """
    own_client = client is None
    client = client or httpx.Client(timeout=httpx.Timeout(30, connect=10), follow_redirects=False, verify=tls_context(),
                                    headers={'User-Agent': 'Rockingest/2 source-capture'})
    try:
        deadline = time.monotonic() + 60
        expected_pdf = submitted_page and pdf_url(url)
        for _ in range(8):
            if time.monotonic() > deadline:
                raise CaptureError('capture_response_deadline', 300)
            url = validate(url)
            if pdf_url(url) and not pdf_consent and not submitted_page:
                return {'pdf': url}
            try:
                stream = client.stream('GET', url)
                response = stream.__enter__()
            except httpx.ConnectError as error:
                # A site serving an incomplete or untrusted certificate chain (Jamor, IPDJ, 2026-11-12) is not fixed
                # by retrying hourly, and verification is never turned off: the capture waits a day and says why.
                if 'CERTIFICATE_VERIFY_FAILED' in str(error):
                    raise CaptureError('website_tls_untrusted', EXTERNAL_RETRY_SECONDS) from error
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
                    if response.headers.get('cf-mitigated', '').strip().lower() == 'challenge':
                        raise CaptureError('website_bot_challenge', EXTERNAL_RETRY_SECONDS)
                    raise CaptureError(f'website_http_{response.status_code}',
                                       EXTERNAL_RETRY_SECONDS if response.status_code in REFUSED_STATUSES else 300)
                if submitted_page:
                    return submitted_page_body(response, url, expected_pdf, deadline, pdf_limit=pdf_limit)
                binary_limit = kml_limit if kml_limit is not None else image_limit
                if binary_limit is not None:
                    if response.status_code == 206 or 'content-range' in response.headers:
                        raise CaptureError('incomplete_source_response', 3600)
                    response_limit(response.headers.get('content-length', ''), binary_limit)
                    return {'url':url, 'data':b''.join(bounded_parts(
                        response.iter_bytes(chunk_size=64 * 1024), deadline, binary_limit))}
                media = response.headers.get('content-type', '').split(';')[0].strip().lower()
                disposition = response.headers.get('content-disposition', '').lower()
                is_pdf = media == 'application/pdf' or '.pdf' in disposition
                if is_pdf and not pdf_consent:
                    return {'pdf': url}
                # Next.js serves its optimized images as attachments by default: an image asked for and labelled
                # as one is still that image (16 Bloco Bouldering photos were offered as PDF choices, 2026-11-12).
                # A body that starts with %PDF- is still caught below.
                attached_image = image_only and media.startswith('image/')
                if not pdf_consent and (media == 'application/octet-stream' or ('attachment' in disposition and not attached_image)):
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
                # A chosen picture (an attachment's topo .jpg) is that picture, not a PDF that changed type.
                # Whatever a picture's address serves is returned: downloaded_media judges it, and a type no
                # reader opens (AVIF, SVG, an HTML error page) settles once instead of retrying every hour.
                if pdf_consent and not is_pdf and not image_only:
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


DOCX_TEXT_LIMIT = 64 * 1024 * 1024  # word/document.xml, the only part read whole (it is parsed in memory)


def docx_pages(blob, upload=False, images=True):
    """A Word document's text pages and, when asked, its embedded images, streamed into the blob store.

    It read every part of the package into memory under the web archive limits (1,000 parts, 512 MiB), so an uploaded
    guide with large photos was refused or could exhaust the capture job's 768 MiB. Its parts are now checked as any
    archive is (upload-scale limits for an upload, the compression-ratio guard always); only the text part is read whole,
    within DOCX_TEXT_LIMIT, and images are streamed with their fsyncs batched (train 18)."""
    path = blobs.path(blob)
    with zipfile.ZipFile(path) as archive:
        items = [item for item in archive.infolist() if not item.is_dir()]
        check_archive([(item.filename, item.file_size, item.compress_size) for item in items], path.stat().st_size, upload)
        text_part = next((item for item in items if item.filename == 'word/document.xml'), None)
        if text_part is not None and text_part.file_size > DOCX_TEXT_LIMIT:
            raise CaptureError('archive_too_large', BLOCKED_PROBE_SECONDS, {'entry': text_part.filename, 'entryBytes': text_part.file_size,
                                                                            'reason': 'document text part over its limit'})
        xml = archive.read(text_part) if text_part is not None else b''
        if not xml or b'<!ENTITY' in xml or b'<!DOCTYPE' in xml:
            raise CaptureError('invalid_docx_document', 3600)
        stored = []
        for item in items if images else ():
            if not (item.filename.startswith('word/media/') and (media_type(item.filename) or '').startswith('image/')):
                continue
            with archive.open(item) as entry:
                try:
                    sha = blobs.put_stream(entry, item.file_size, sync=False)
                except ValueError:
                    raise CaptureError('archive_too_large', BLOCKED_PROBE_SECONDS, {'entry': item.filename[:300], 'entryBytes': item.file_size,
                                                                                    'reason': 'expanded past its listed size'})
            stored.append({'name': item.filename, 'blob': sha, 'media': media_type(item.filename)})
        if stored:
            blobs.sync_blobs([image['blob'] for image in stored])
    root = ElementTree.fromstring(xml)
    namespace = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
    paragraphs = [''.join(node.itertext()) for node in root.iter(namespace + 't')]
    from .extract import segments
    return [text for _, text in segments('\n'.join(paragraphs), 6000)], stored


# Archives a person uploads carry whole guidebooks (Albarracín, 2026-11-21: 1.19 GB zipped), so they get upload-scale
# limits; an archive a website links to keeps the small ones. Each entry keeps the compression-ratio guard (zip bombs),
# and is streamed into the blob store, never read into memory. Over the limits, the capture settles visibly with the
# numbers (archive_too_large), never an hourly retry. 7z (application/x-7z-compressed) is read with the 7-Zip binary
# (7zz), as an argv subprocess with resource limits and a timeout, one entry at a time to its stdout. Entry names
# never become filesystem paths, and only supported documents are kept, so a nested archive is never opened.
SEVEN_ZIP = 'application/x-7z-compressed'
ARCHIVES = ('application/zip', SEVEN_ZIP)
WEB_ARCHIVE_LIMITS = {'entries': 1000, 'bytes': 512 * 1024 * 1024, 'entry': MAX_DOWNLOAD}
UPLOAD_ARCHIVE_LIMITS = {'entries': 10_000, 'bytes': 10_000_000_000, 'entry': 4 * 1024 * 1024 * 1024}
ENTRY_RATIO = 200
SEVEN_ZIP_TIMEOUT = 1800
# Captures run in the light job container (topomare-light-job: 768 MiB, ~160 MiB used by the worker itself), never in
# the engine. 7zz gets an address-space cap that keeps worker + 7zz within ~70% of that, and extracts single-threaded;
# an archive whose dictionary needs more settles as archive_unreadable with the reason, instead of killing the job.
SEVEN_ZIP_MEMORY = 384 * 1024 * 1024
SEVEN_ZIP_OUT_OF_MEMORY = 8  # 7-Zip's exit code for "not enough memory"
TOO_MUCH_MEMORY = 'needs more memory than allowed; re-pack as zip'


def archive_listing(blob, media):
    """[(name, size, packed)] of the archive's files (packed None where 7z keeps entries in one solid block)."""
    if media == 'application/zip':
        with zipfile.ZipFile(blobs.path(blob)) as archive:
            return [(i.filename, i.file_size, i.compress_size) for i in archive.infolist() if not i.is_dir()]
    listed = subprocess.run(['7zz', 'l', '-slt', '-ba', '-sccUTF-8', str(blobs.path(blob))], capture_output=True,
                            timeout=300, check=False, preexec_fn=_seven_zip_limits)
    if listed.returncode != 0:
        raise CaptureError('archive_unreadable', BLOCKED_PROBE_SECONDS)
    return seven_zip_entries(listed.stdout.decode('utf-8', 'replace'))


def seven_zip_entries(listing):
    """Parse `7zz l -slt -ba`: one block of `Key = value` lines per entry; folders (attribute D) are left out."""
    entries, block = [], {}
    for line in listing.splitlines() + ['']:
        if not line.strip():
            if block.get('Path') and 'D' not in (block.get('Attributes') or '').split(' ')[0]:
                size = int(block.get('Size') or 0)
                packed = block.get('Packed Size')
                entries.append((block['Path'], size, int(packed) if packed and packed.isdigit() else None))
            block = {}
            continue
        key, separator, value = line.partition(' = ')
        if separator:
            block[key.strip()] = value.strip()
    return entries


def check_archive(entries, archive_bytes, upload):
    limits = UPLOAD_ARCHIVE_LIMITS if upload else WEB_ARCHIVE_LIMITS
    total = sum(size for _name, size, _packed in entries)
    numbers = {'entries': len(entries), 'bytes': total, 'archiveBytes': archive_bytes, 'limits': limits, 'upload': upload}
    if len(entries) > limits['entries'] or total > limits['bytes']:
        raise CaptureError('archive_too_large', BLOCKED_PROBE_SECONDS, numbers)
    for name, size, packed in entries:
        bomb = size > 1024 * 1024 and packed is not None and size > ENTRY_RATIO * max(1, packed)
        if size > limits['entry'] or bomb:
            raise CaptureError('archive_too_large', BLOCKED_PROBE_SECONDS, {**numbers, 'entry': name[:300], 'entryBytes': size,
                                                                            'entryPacked': packed})
    if total > 1024 * 1024 and total > ENTRY_RATIO * max(1, archive_bytes):
        raise CaptureError('archive_too_large', BLOCKED_PROBE_SECONDS, {**numbers, 'ratio': round(total / max(1, archive_bytes))})


def _seven_zip_limits():
    import resource
    resource.setrlimit(resource.RLIMIT_AS, (SEVEN_ZIP_MEMORY, SEVEN_ZIP_MEMORY))
    resource.setrlimit(resource.RLIMIT_CPU, (SEVEN_ZIP_TIMEOUT, SEVEN_ZIP_TIMEOUT))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))  # it writes nothing; every byte goes to its stdout


# Up to 10 GB / 10,000 entries cannot always be stored within one capture run (the light job's runs are 600 s), and a
# multi-GB write burst on the hot tier competes with everything. So extraction is resumable and gated (sidecar-e7):
# entries already stored (same name and size, their blob present) are skipped from the archive's progress file; fsyncs
# are batched every SYNC_BYTES and the progress is written only after them; between entries it pauses while I/O
# pressure holds (the host's pressure state when mounted, else this container's own io.pressure); and at
# ARCHIVE_RUN_SECONDS it stops with archive_in_progress, retried in seconds, to continue where it left off.
SYNC_BYTES = 64 * 1024 * 1024
ARCHIVE_RUN_SECONDS = 420
IO_PAUSE_AT = 5.0
IO_WAIT_SECONDS = 5
PRESSURE_STATE = Path('/run/topomare/pressure-state.json')
# The engine mounts the host's workload summary, not the pressure guard's state (2026-11-22: io_pressure fell back to the
# container's own io.pressure, which has no streak and is not what the host guard judges; a host-side guard switched the
# deploy re-judge wave instead). The background throttle publishes the protected I/O pressure the guard judges.
THROTTLE_STATE = Path('/run/topomare/workload-summary/background-throttle.json')
THROTTLE_FRESH_SECONDS = 120
OWN_IO_PRESSURE = Path('/sys/fs/cgroup/io.pressure')
FALLBACK_WARN_SECONDS = 600
_fallback_warned = [float('-inf')]


def throttle_pressure(state, now):
    """(protected I/O full avg10, streak) from a fresh background-throttle summary, else None. It carries no streak: a
    reading at or over its own protected-I/O threshold counts as one sample of the guard's."""
    import datetime
    if not isinstance(state, dict) or state.get('schemaVersion') != 'topomare.background-throttle.v1':
        return None
    observed = datetime.datetime.fromisoformat(str(state['observedAt']).replace('Z', '+00:00'))
    if (now - observed).total_seconds() > THROTTLE_FRESH_SECONDS:
        return None
    level = float(state['signals']['protectedIo'])
    threshold = float((state.get('thresholds') or {}).get('protectedIoFullAvg10') or 10)
    return level, 1 if level >= threshold else 0


def io_pressure(*, clock=time.monotonic):
    """(full avg10, streak), from the first that answers: the host guard's state when mounted; the background throttle's
    fresh summary (mounted in the engine); else this container's own io.pressure (no streak), with a warning at most
    every FALLBACK_WARN_SECONDS, since it sees only this container's waits."""
    import datetime
    import json
    import logging
    try:
        state = json.loads(PRESSURE_STATE.read_text())
        return float(state['ioFullAvg10']), int(state.get('consecutiveIoSamples') or 0)
    except (OSError, ValueError, KeyError, TypeError):
        pass
    try:
        found = throttle_pressure(json.loads(THROTTLE_STATE.read_text()), datetime.datetime.now(datetime.timezone.utc))
        if found is not None:
            return found
    except (OSError, ValueError, KeyError, TypeError):
        pass
    now = clock()
    if now - _fallback_warned[0] >= FALLBACK_WARN_SECONDS:
        _fallback_warned[0] = now
        logging.getLogger(__name__).warning('host I/O pressure unavailable (no pressure state, no fresh background '
                                            'throttle); using this container\'s own io.pressure')
    try:
        for line in OWN_IO_PRESSURE.read_text().splitlines():
            if line.startswith('full '):
                fields = dict(field.split('=', 1) for field in line.split()[1:])
                return float(fields.get('avg10', 0)), 0
    except (OSError, ValueError):
        pass
    return 0.0, 0


def io_clear(deadline, clock=time.monotonic, sleep=time.sleep):
    """Wait while I/O pressure holds; False once the run's deadline comes first."""
    while True:
        level, streak = io_pressure()
        if level < IO_PAUSE_AT and streak == 0:
            return True
        if clock() >= deadline:
            return False
        sleep(IO_WAIT_SECONDS)


def _progress_path(blob):
    return blobs.root() / 'archive-progress' / (blob + '.json')


def _load_progress(blob):
    import json
    try:
        return json.loads(_progress_path(blob).read_text())
    except (OSError, ValueError):
        return {}


def _save_progress(blob, progress):
    import json
    import os
    target = _progress_path(blob)
    target.parent.mkdir(parents=True, exist_ok=True)
    scratch = target.with_name('.' + target.name + '.tmp')
    with scratch.open('w') as output:
        json.dump(progress, output)
        output.flush()
        os.fsync(output.fileno())
    os.replace(scratch, target)


def archive_members(blob, media, upload=False, *, clock=time.monotonic, sleep=time.sleep):
    """The archive's supported documents, each streamed into the blob store; resumable across runs (see above)."""
    entries = archive_listing(blob, media)
    check_archive(entries, blobs.path(blob).stat().st_size, upload)
    wanted = [(name, size) for name, size, _packed in entries if media_type(name) in SUPPORTED]
    progress = _load_progress(blob)
    deadline = clock() + ARCHIVE_RUN_SECONDS
    pending, pending_bytes = {}, 0

    def flush():
        nonlocal pending, pending_bytes
        if pending:
            blobs.sync_blobs([item['sha'] for item in pending.values()])
            progress.update(pending)
            _save_progress(blob, progress)
        pending, pending_bytes = {}, 0

    def stored(name, size):
        done = progress.get(name)
        return done if done and done.get('size') == size and blobs.path(done['sha']).exists() else None

    archive = zipfile.ZipFile(blobs.path(blob)) if media == 'application/zip' else None
    try:
        for name, size in wanted:
            if stored(name, size):
                continue
            if clock() >= deadline or not io_clear(deadline, clock, sleep):
                flush()
                raise CaptureError('archive_in_progress', 30, {'stored': len(progress), 'of': len(wanted)})
            sha = _extract(archive, blob, name, size)
            pending[name] = {'size': size, 'sha': sha}
            pending_bytes += size
            if pending_bytes >= SYNC_BYTES:
                flush()
        flush()
    finally:
        if archive is not None:
            archive.close()
    return [{'name': name, 'blob': progress[name]['sha'], 'media': media_type(name)} for name, _size in wanted]


def _extract(archive, blob, name, size):
    """One entry streamed into the blob store (fsync left to the caller's batch)."""
    if archive is not None:
        with archive.open(name) as entry:
            try:
                return blobs.put_stream(entry, size, sync=False)
            except ValueError:
                raise CaptureError('archive_too_large', BLOCKED_PROBE_SECONDS, {'entry': name[:300], 'entryBytes': size,
                                                                                'reason': 'expanded past its listed size'})
    errors = tempfile.TemporaryFile()
    process = subprocess.Popen(['7zz', 'x', '-so', '-bd', '-y', '-mmt1', '-sccUTF-8', str(blobs.path(blob)), '--', name],
                               stdout=subprocess.PIPE, stderr=errors, preexec_fn=_seven_zip_limits)
    try:
        sha = blobs.put_stream(process.stdout, size, sync=False)
        code = process.wait(timeout=SEVEN_ZIP_TIMEOUT)
        if code != 0:
            errors.seek(0)
            said = errors.read(4096).decode('utf-8', 'replace').lower()
            memory = code == SEVEN_ZIP_OUT_OF_MEMORY or 'memory' in said
            raise CaptureError('archive_unreadable', BLOCKED_PROBE_SECONDS,
                               {'entry': name[:300], 'exitCode': code, **({'reason': TOO_MUCH_MEMORY,
                                'memoryLimitBytes': SEVEN_ZIP_MEMORY} if memory else {})})
        return sha
    except ValueError:
        raise CaptureError('archive_too_large', BLOCKED_PROBE_SECONDS, {'entry': name[:300], 'entryBytes': size,
                                                                        'reason': 'expanded past its listed size'})
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        process.stdout.close()
        errors.close()


def file_info(blob, media, upload=False):
    if media in ARCHIVES:
        members = archive_members(blob, media, upload)
        if not members:
            raise CaptureError('archive_has_no_supported_files', BLOCKED_PROBE_SECONDS)
        return {'pages': 0, 'members': members}
    if media == DOCX:
        pages, images = docx_pages(blob, upload)
        return {'pages': len(pages), 'images': images}
    if media == 'application/pdf':
        with pdfium.PdfDocument(str(blobs.path(blob))) as document:
            return {'pages': len(document)}
    if media.startswith('image/'):
        with Image.open(blobs.path(blob)) as image:
            return {'pages': getattr(image, 'n_frames', 1)}
    raise CaptureError('unsupported_file_format', BLOCKED_PROBE_SECONDS)


def render_page(blob, media, number, *, recognize_text=True):
    layers = []
    regions = None
    ocr_performed = False
    if media == DOCX:
        # The page's text only: its images were stored when the document was captured (file_info).
        return {'text': docx_pages(blob, upload=True, images=False)[0][number - 1], 'textPreparation': {'ocrPerformed': False}}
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
