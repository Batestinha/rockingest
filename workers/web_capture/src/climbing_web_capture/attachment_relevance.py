"""Explainable admission of linked PDFs, separate from immutable capture.

A climbing website is a discovery context, not proof that every download is a
climbing source. Specific document/link evidence outranks general page context.
"""
from __future__ import annotations

import re
import resource
import subprocess
import tempfile
import unicodedata
from pathlib import Path
from urllib.parse import unquote, urlsplit

VERSION = 'climbing-attachment-signals-v1'
CLIMBING = re.compile(r'\b(climb(?:ing)?|escalad[ae]s?|arrampicata|klettern?|boulder(?:ing)?|crags?|topos?|croquis)\b')
GUIDE = re.compile(r'\b(guide(?:book)?s?|guias?|itinerarios?|routes?|vias?|croquis|topos?)\b')
SECTOR = re.compile(r'\b(sectores?|sectors?|crags?|falesias?|cliffs?|boulders?|topos?)\b')
ADMINISTRATIVE = re.compile(r'\b(privacy|cookies?|privacidade|newsletter|newsletters|menu|menus|terms and conditions|termos e condicoes|price list|lista de precos)\b')
GENERAL_REFERENCE = re.compile(r'\b(flora vascular|vascular flora|lista vermelha|red list|botanical|botanica|taxonomia|taxonomic)\b')
ACCESS = re.compile(r'\b(access|acesso|restrictions?|restricoes|ban|closure|interdicao)\b')


def normalized(value):
    value = re.sub(r'([a-z])([A-Z])', r'\1 \2', unquote(str(value or '')))
    value = ''.join(char for char in unicodedata.normalize('NFKD', value) if not unicodedata.combining(char))
    return re.sub(r'[^a-z0-9]+', ' ', value.casefold()).strip()


def classify_attachment(*, url, page_url, page_title='', link_text='', context='',
                        placement='content', pdf_title='', pdf_excerpt=''):
    document = normalized(' '.join([Path(urlsplit(url).path).name, pdf_title]))
    label, nearby = normalized(link_text), normalized(context)
    excerpt = normalized(pdf_excerpt)
    # Site branding is deliberately excluded from this weak sector signal.
    page = normalized(urlsplit(page_url).path + ' ' + page_title.split('|')[0])
    signals = []
    def signal(code, found):
        if found:
            signals.append(code)
        return bool(found)
    admin = signal('administrative_document', ADMINISTRATIVE.search(document + ' ' + label))
    reference = signal('general_reference_document', GENERAL_REFERENCE.search(document + ' ' + label))
    direct = signal('climbing_document_or_link', CLIMBING.search(document + ' ' + label))
    content = signal('climbing_pdf_content', CLIMBING.search(excerpt))
    local = signal('climbing_link_context', CLIMBING.search(nearby))
    sector = signal('climbing_sector_page', SECTOR.search(page))
    guide = signal('guide_or_topo_link', GUIDE.search(label + ' ' + nearby))
    specific_access = ACCESS.search(label) and CLIMBING.search(label)
    if placement != 'content':
        decision, reason = 'reference_only', 'navigation_download'
    elif admin:
        decision, reason = 'reference_only', 'administrative_document'
    elif reference and not specific_access:
        decision, reason = 'reference_only', 'general_reference_not_a_climbing_source'
    elif direct or content:
        decision, reason = 'ingest', 'document_identifies_climbing_content'
    elif (local and guide) or (sector and (guide or local)):
        decision, reason = 'ingest', 'specific_climbing_download_context'
    else:
        decision, reason = 'reference_only', 'insufficient_climbing_signals'
    return {'version': VERSION, 'decision': decision, 'reason': reason, 'signals': signals,
        'evidence': {'linkText': link_text[:600], 'context': context[:1200], 'pageTitle': page_title[:300],
                     'pdfTitle': pdf_title[:500], 'pdfExcerpt': pdf_excerpt[:4000], 'placement': placement}}


def _inspection_limits():
    resource.setrlimit(resource.RLIMIT_CPU, (5, 5))
    resource.setrlimit(resource.RLIMIT_AS, (384 * 1024**2, 384 * 1024**2))
    resource.setrlimit(resource.RLIMIT_FSIZE, (256 * 1024, 256 * 1024))


def excluded_pdf_link(page, link):
    """Strong negative link evidence can avoid even downloading a reference.

    Ambiguous links still receive the bounded PDF inspection: an opaque filename
    must not hide a useful topo whose content identifies its purpose.
    """
    if link.get('kind') != 'document' or not urlsplit(link['url']).path.lower().endswith('.pdf'):
        return None
    assessment = classify_attachment(url=link['url'], page_url=page.normalized_url,
        page_title=page.title or '', link_text=link.get('text', ''), context=link.get('context', ''),
        placement=link.get('placement', 'content'))
    if assessment['reason'] not in {'administrative_document', 'general_reference_not_a_climbing_source', 'navigation_download'}:
        return None
    return {**assessment, 'url': link['url'], 'sha256': None, 'pageUrl': page.normalized_url,
            'inspection': 'excluded_before_download'}


def inspect_pdf(path):
    """Two pages only; no OCR/model startup or unbounded metadata output."""
    outputs = []
    for command in (['pdfinfo', str(path)], ['pdftotext', '-f', '1', '-l', '2', '-layout', str(path), '-']):
        with tempfile.TemporaryFile() as output:
            try:
                subprocess.run(command, stdout=output, stderr=subprocess.DEVNULL, timeout=8,
                    check=False, preexec_fn=_inspection_limits)
            except (OSError, subprocess.TimeoutExpired):
                pass  # Strong link evidence can admit a scanned or damaged PDF.
            output.seek(0)
            outputs.append(output.read(32768).decode('utf-8', errors='replace'))
    title = re.search(r'^Title:\s*(.*)$', outputs[0], re.MULTILINE)
    return {'title': title.group(1) if title else '', 'excerpt': outputs[1][:4000]}


def assess_pdf_attachments(pages):
    inspected = {}
    for page in pages:
        assets = [asset for asset in page.relevant_assets if asset.media_type == 'application/pdf']
        if not assets:
            continue
        existing = {(item.get('url'), item.get('sha256')): item for item in page.attachment_assessments
                    if item.get('version') == VERSION}
        if all((asset.url, asset.sha256) in existing for asset in assets):
            continue
        links = page.asset_links
        # Old checkpoints retain the raw evidence but predate link context.
        if not any(link.get('contextVersion') == 'link-context-v1' for link in links if link.get('kind') == 'document'):
            from .html_extract import extract_html
            if page.raw_storage_path.is_file():
                links = extract_html(page.raw_storage_path.read_bytes(), page.final_url).asset_links
        by_url = {link['url']: link for link in links}
        page.attachment_assessments = [item for item in page.attachment_assessments
                                      if item.get('inspection') == 'excluded_before_download']
        for asset in assets:
            link = by_url.get(asset.url, {})
            if asset.sha256 not in inspected:
                inspected[asset.sha256] = inspect_pdf(asset.storage_path)
            pdf = inspected[asset.sha256]
            assessment = classify_attachment(url=asset.url, page_url=page.normalized_url,
                page_title=page.title or '', link_text=link.get('text', ''), context=link.get('context', ''),
                placement=link.get('placement', 'content'), pdf_title=pdf['title'], pdf_excerpt=pdf['excerpt'])
            page.attachment_assessments.append({**assessment, 'url': asset.url, 'sha256': asset.sha256,
                'pageUrl': page.normalized_url})
