"""Lossless content inventory, made before presentation or AI interpretation."""
from __future__ import annotations

import html
import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, NavigableString, Tag, Comment
from climbing_web_capture.html_extract import extract_html, dom_path, _serialize_node, _content_root

from .db import digest

RECIPE = 'website-guidebook-v4'
NOISE = 'script,style,noscript,template,svg,nav,[role=navigation],[role=search],form,button'
ATOMIC = {'h1','h2','h3','h4','h5','h6','p','li','blockquote','pre','figcaption','img','table','a'}


def text(value):
    return ' '.join(value.split())


def inventory(data, url, *, original_sha, browser=None):
    soup = BeautifulSoup(data, 'html.parser')
    base = urljoin(url, soup.base.get('href', '')) if soup.base else url
    metadata = extract_html(data, url)
    root = _content_root(soup)
    exclusions = []
    for node in list(root.select(NOISE)):
        if node.parent is not None:
            exclusions.append({'path': dom_path(node), 'reason': 'interface_or_executable',
                               'sha256': digest(str(node))})
            node.decompose()
    from .web_images import select_images
    image_selections = select_images(root, base)
    blocks, headings = [], []
    images = [urljoin(base, n.get('data-src') or n.get('src')) for n in root.select('img[src],img[data-src]')]

    def append(node, markup, value, kind, **extra):
        from .source_links import links_for_node
        ordinal = len(blocks) + 1
        blocks.append({'key': str(ordinal), 'kind': kind, 'text': text(value), 'html': markup,
                       'sourceUrl': url, 'sourceSha256': original_sha,
                       'domPath': dom_path(node) if isinstance(node, Tag) else dom_path(node.parent),
                       **({'stateSha256':node['data-capture-state-sha'],'stateRow':int(node['data-capture-row'])}
                          if isinstance(node,Tag) and node.has_attr('data-capture-state-sha') else {}),
                       'headings': list(headings), 'ordinal': ordinal,
                       'sourceLinks': links_for_node(node if isinstance(node,Tag) else node.parent, base), **extra})

    def walk(node):
        if isinstance(node, Comment):
            return
        if isinstance(node, NavigableString):
            if text(str(node)):
                append(node, '<p>'+html.escape(text(str(node)))+'</p>', str(node), 'text')
            return
        if not isinstance(node, Tag):
            return
        if node.name in ATOMIC:
            if re.fullmatch(r'h[1-6]', node.name):
                level = int(node.name[1])
                del headings[level-1:]
                headings.append(text(node.get_text(' ', strip=True)))
            if node.name == 'table':
                headers = [text(n.get_text(' ', strip=True)) for n in node.select('thead th')]
                if not headers:
                    headers = [text(n.get_text(' ', strip=True)) for n in node.select('tr:first-child th')]
                for index, row in enumerate(node.select('tr')):
                    cells = row.find_all(['td','th'], recursive=False)
                    if not cells or all(c.name == 'th' for c in cells):
                        continue
                    # A labelled entry retains every column without shrinking a
                    # twelve-column table to unreadable text or clipping it.
                    pairs = [(headers[i] if i < len(headers) else str(i+1), c) for i,c in enumerate(cells)]
                    markup = '<dl>' + ''.join('<dt>'+html.escape(label)+'</dt><dd>'+''.join(_serialize_node(c,base) for c in cell.children)+'</dd>'
                                               for label,cell in pairs) + '</dl>'
                    append(row, markup, ' | '.join(label+': '+c.get_text(' ',strip=True) for label,c in pairs),
                           'row', tablePath=dom_path(node), rowIndex=index, headers=headers)
                return
            markup = _serialize_node(node, base)
            contained_images = [node] if node.name == 'img' else list(node.select('img'))
            assets = [urljoin(base, n.get('data-src') or n.get('src')) for n in contained_images if n.get('data-src') or n.get('src')]
            value = node.get_text(' ', strip=True)
            if text(value) or assets:
                append(node, markup, value or node.get('alt',''), 'image' if node.name=='img' else
                       'heading' if node.name.startswith('h') and len(node.name)==2 else 'text', assets=assets)
            return
        for child in node.children:
            walk(child)

    walk(root)
    represented = [a for b in blocks for a in b.get('assets', [])]
    # Table cells can themselves contain images.
    for block in blocks:
        if block['kind']=='row':
            block['assets']=[n['src'] for n in BeautifulSoup(block['html'],'html.parser').select('img[src]')]
            represented.extend(block['assets'])
    from collections import Counter
    if Counter(images) != Counter(represented):
        raise ValueError('website_inventory_image_coverage')
    language = (metadata.locale or ('en' if '/en/' in url or url.rstrip('/').endswith('/en') else 'und')).split('-')[0].lower()
    coverage = {'blocks':len(blocks), 'imagePlacements':len(images), 'tableRows':sum(b['kind']=='row' for b in blocks),
                'exclusions':exclusions, 'browser':browser or {'required':False,'complete':True}, 'complete':True}
    return {'recipe':RECIPE,'url':url,'language':language,'title':metadata.title or url,
            'canonicalUrl':metadata.canonical_url,'alternates':metadata.hreflang,
            'nextLinks':metadata.next_links,'blocks':blocks,'coverage':coverage,
            'assets':list(dict.fromkeys(images)), 'imageSelections':image_selections}


def website_root(url):
    parsed=urlsplit(url)
    return f'{parsed.scheme}://{parsed.netloc.removeprefix("www.")}/'


def needs_browser(data):
    soup=BeautifulSoup(data,'html.parser')
    return bool(soup.select_one('table') and (soup.select_one('link[rel~=next]') or
        any(re.search(r'next|próxim', (b.get('aria-label','')+' '+b.get_text()).lower()) for b in soup.select('button'))))
