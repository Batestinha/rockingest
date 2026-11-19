"""Captured hyperlink evidence, recovered without fetching a destination.

These are original HTML attributes, never agent-authored facts. Old immutable
packets remain retained; only a new native handoff can use the added evidence.
"""
import json
import re
import threading
from collections import OrderedDict
from urllib.parse import urljoin, urlsplit
from uuid import UUID

from bs4 import BeautifulSoup, Tag

from . import blobs
from .db import audit, canonical, digest

POLICY = 'captured-source-links-v2'
PATH_PART = re.compile(r'([\w:-]+):nth-of-type\(([1-9]\d*)\)')
CACHE_ENTRIES = 8192
CACHE_BYTES = 16 * 1024 * 1024
_cache = OrderedDict()
_cache_bytes = 0
_cache_lock = threading.Lock()


def cached_links(key):
    with _cache_lock:
        value = _cache.get(key)
        if value is not None:
            _cache.move_to_end(key)
    return json.loads(value) if value is not None else None


def remember_links(key, links):
    global _cache_bytes
    value = canonical(links)
    if len(value) > CACHE_BYTES:
        return
    with _cache_lock:
        previous = _cache.pop(key, None)
        _cache_bytes -= len(previous) if previous is not None else 0
        _cache[key] = value; _cache_bytes += len(value)
        while len(_cache) > CACHE_ENTRIES or _cache_bytes > CACHE_BYTES:
            _, removed = _cache.popitem(last=False); _cache_bytes -= len(removed)


class CapturedLocator:
    """Resolve our exact structural paths without repeated whole-DOM CSS scans."""
    def __init__(self, soup):
        self.roots = [soup, *soup.find_all('html', recursive=False)]
        self.children = {}
        self.paths = {}

    def __call__(self, path):
        if path in self.paths:
            return self.paths[path]
        parts = [PATH_PART.fullmatch(part.strip()) for part in path.split('>')]
        if not parts or any(part is None for part in parts):
            raise ValueError('captured_link_locator_invalid')
        matches = {}
        for root in self.roots:
            node = root
            for part in parts:
                name, number = part[1], int(part[2])
                key = (id(node), name)
                if key not in self.children:
                    self.children[key] = node.find_all(name, recursive=False)
                children = self.children[key]
                if number > len(children):
                    node = None; break
                node = children[number-1]
            if node is not None:
                matches[id(node)] = node
        if len(matches) != 1:
            raise ValueError('captured_link_locator_unresolved')
        self.paths[path] = next(iter(matches.values()))
        return self.paths[path]


def links_for_node(node, base_url):
    from climbing_web_capture.html_extract import dom_path
    if not isinstance(node, Tag):
        return []
    nodes = ([node] if node.name == 'a' and node.has_attr('href') else [])
    nodes += list(node.select('a[href]'))
    parent = node.find_parent('a', href=True)
    if parent is not None:
        nodes.insert(0, parent)
    result, seen = [], set()
    for link in nodes:
        href = str(link.get('href') or '').strip()
        malformed = False
        try:
            target = urljoin(base_url, href); scheme = urlsplit(target).scheme.lower()
        except ValueError:
            target = href; scheme = href.partition(':')[0].lower(); malformed = True
        if not href or scheme not in ('http', 'https', 'geo', 'mailto', 'tel'):
            continue
        label = ' '.join(link.get_text(' ', strip=True).split())
        if not label:
            label = str(link.get('aria-label') or link.get('title') or
                        ' '.join(str(n.get('alt') or '') for n in link.select('img')))
        item = {'text': label, 'sourceHref': href, 'url': target, 'domPath': dom_path(link)}
        if node.name == 'table':
            row = link.find_parent('tr')
            if row is not None:
                item['sourceRow'] = next(i for i, candidate in enumerate(node.select('tr')) if candidate is row)
        if malformed:
            item['resolutionError'] = 'malformed_source_url'
        key = (item['domPath'], target, label)
        if key not in seen:
            result.append(item); seen.add(key)
    return result


def links_for_block(block):
    if 'sourceLinks' in block:
        return block['sourceLinks']
    soup = BeautifulSoup(block.get('html', ''), 'html.parser')
    return links_for_node(soup, block.get('sourceUrl') or '')


def links_for_anchor(anchor, links):
    part = anchor.get('sourcePart', '')
    if part.startswith('row:'):
        row = int(part.partition(':')[2])
        return [link for link in links if link.get('sourceRow') == row]
    if part == 'surrounding':
        return [link for link in links if 'sourceRow' not in link]
    return links


def retained_dom(data, url):
    """Reproduce the DOM preparation that produced the stored locator."""
    from .web_inventory import NOISE
    from .web_images import select_images
    from climbing_web_capture.html_extract import _content_root
    soup = BeautifulSoup(data, 'html.parser'); root = _content_root(soup)
    for node in list(root.select(NOISE)):
        if node.parent is not None:
            node.decompose()
    base = urljoin(url, soup.base.get('href', '')) if soup.base else url
    select_images(root, base)
    return soup, base


def block_links(db, version_id, identifiers):
    valid = []
    for identifier in identifiers:
        try:
            valid.append(str(UUID(str(identifier))))
        except ValueError:
            continue  # Non-capture feedback/PDF locators are not web block IDs.
    if not valid:
        return {}
    rows = db.execute('''SELECT b.id,b.block,c.inventory_blob,p.blob FROM web_blocks b
        JOIN captured_documents c ON c.id=b.document_id JOIN pages p ON p.id=c.id
        WHERE c.version_id=%s AND b.id=ANY(%s::uuid[])''', (version_id, valid)).fetchall()
    groups = {}
    for row in rows:
        groups.setdefault(row['inventory_blob'], []).append(row)
    result = {}
    for inventory_blob, members in groups.items():
        remaining = []
        for row in members:
            if 'sourceLinks' in row['block']:
                result[str(row['id'])] = row['block']['sourceLinks']
            else:
                # Only immutable captured attributes are cached, never agent
                # output, decisions or source interpretation. The content
                # hashes bind both the original HTML and exact block locator.
                key = (POLICY, inventory_blob, row['blob'], str(row['id']), digest(row['block']))
                cached = cached_links(key)
                if cached is not None:
                    result[str(row['id'])] = cached
                else:
                    remaining.append({**row, 'cache_key': key})
        if not remaining:
            continue
        inventory = json.loads(blobs.read(inventory_blob))
        sha = inventory.get('assembledHtmlSha256') or remaining[0]['blob']
        url = inventory['url']; soup, base = retained_dom(blobs.read(sha), url)
        locate = CapturedLocator(soup)
        for row in remaining:
            block = row['block']; node = locate(block['domPath'])
            # An ancestor anchor belongs to the fragment that was flattened.
            # The locator must still bind the retained source text, not a
            # neighbouring button whose label happens to be convenient.
            expected = ' '.join(block.get('text', '').split())
            actual = ' '.join(node.get_text(' ', strip=True).split())
            if expected and block.get('kind') not in ('image', 'row') and expected not in actual:
                raise ValueError('captured_link_locator_text_mismatch')
            found = links_for_node(node, base)
            if block.get('kind') == 'text' and expected and actual != expected:
                # Flattened naked text shares its parent's locator. Links in
                # sibling elements are not links belonging to that fragment.
                parents = {id(n) for n in [node, *node.parents] if isinstance(n, Tag)}
                found = [link for link in found if id(locate(link['domPath'])) in parents]
            result[str(row['id'])] = found
            remember_links(row['cache_key'], found)
    return result


def enrich(db, version_id, packet):
    index = dict(packet.get('sourceLinkEvidence', {})) if packet.get('sourceLinkPolicy') == POLICY else {}
    blocks = {str(block) for anchor in packet['anchors']
              for block in anchor.get('sourceBlocks', [anchor.get('sourceBlock')]) if block}
    missing = blocks - index.keys()
    if missing:
        index.update(block_links(db, version_id, missing))
    from .original_signals import with_page_links
    if not index:
        return with_page_links(db, version_id, packet)
    anchors = []
    for anchor in packet['anchors']:
        links = []; seen = set()
        represented = set(anchor.get('sourceUrls', [])) | {anchor.get('sourceUrl')}
        for block in anchor.get('sourceBlocks', [anchor.get('sourceBlock')]):
            for link in links_for_anchor(anchor, index.get(str(block), [])):
                # An image's own captured URL already identifies that resource;
                # enlarging it introduces no additional geographic assertion.
                if anchor['kind'] == 'image' and link['url'] in represented:
                    continue
                key = (link['url'], link['domPath'], str(block))
                if key not in seen:
                    links.append({**link, 'sourceBlock': str(block)}); seen.add(key)
        clean = {key: value for key, value in anchor.items() if key != 'sourceLinks'}
        anchors.append({**clean, 'sourceLinks': links} if links else clean)
    return with_page_links(db, version_id,
                           {**packet, 'anchors': anchors, 'sourceLinkPolicy': POLICY, 'sourceLinkEvidence': index})


def pending(db, version_id):
    return bool(db.execute('''SELECT 1 FROM interpretation_units i JOIN versions v ON v.id=i.version_id
        WHERE i.version_id=%s AND v.current AND v.web_recipe IS NOT NULL AND i.state='complete'
        AND i.revision_id IS NOT NULL AND NOT EXISTS(SELECT 1 FROM audit a WHERE a.resource_id=i.id
          AND a.action='interpretation.source_links_checked' AND a.details->>'policy'=%s)
        LIMIT 1''', (version_id, POLICY)).fetchone())


def refresh(db, version_id):
    """Recheck new target-link evidence once, through the native pipeline."""
    from . import interpretation as engine, knowledge as k
    rows = db.execute('''SELECT i.* FROM interpretation_units i JOIN versions v ON v.id=i.version_id
        WHERE i.version_id=%s AND v.current AND v.web_recipe IS NOT NULL AND i.state='complete'
        AND i.revision_id IS NOT NULL AND NOT EXISTS(SELECT 1 FROM audit a WHERE a.resource_id=i.id
          AND a.action='interpretation.source_links_checked' AND a.details->>'policy'=%s)
        AND NOT EXISTS(SELECT 1 FROM units u WHERE u.input->>'interpretationId'=i.id::text AND u.receipt IS NULL)
        ORDER BY i.ordinal LIMIT 8 FOR UPDATE OF i SKIP LOCKED''', (version_id, POLICY)).fetchall()
    for row in rows:
        packet = json.loads(blobs.read(row['evidence_blob']))
        graph = engine.graph_for(db, row)
        from .source_retrieval import referenced
        targets = set(packet['targets'])
        relevant = targets | referenced(graph)
        local = {**packet, 'anchors': [a for a in packet['anchors'] if a['id'] in relevant]}
        updated = enrich(db, version_id, local)
        original = {a['id']: a for a in local['anchors']}
        changed = [a['id'] for a in updated['anchors'] if
                   a.get('sourceLinks', []) != original[a['id']].get('sourceLinks', [])]
        if changed:
            updated = enrich(db, version_id, {**updated, 'anchors': packet['anchors']})
            before_deps = k.dependencies(graph, packet); after_deps = k.dependencies(graph, updated)
            review_targets = {'coverage:'+a for a in changed if a in targets}
            review_targets.update(t for t in after_deps if t.startswith('coverage:') and
                                  after_deps[t] != before_deps.get(t))
            if not review_targets:
                review_targets = {'coverage:'+packet['targets'][0]}
            blob = blobs.put(canonical(updated))
            db.execute('UPDATE interpretation_units SET evidence_blob=%s WHERE id=%s', (blob, row['id']))
            row = {**row, 'evidence_blob': blob}
            issues = [k.finding(target, 'record', 'coverage',
                'The retained HTML contains link destinations that were absent from the earlier input. '
                'Review their meaning with the source headings. Retain meaningful map/resource URLs and '
                'supported subjects/roles, without inventing coordinates, accuracy or extent. '
                'Navigation may remain non-factual; linked PDFs remain choices, not downloaded content.', changed)
                for target in sorted(review_targets)]
            engine.save_findings(db, row, row['revision_id'], issues, 'source_links_upgrade')
            engine.next_review(db, row, updated, graph, cycle=POLICY)
            db.execute('UPDATE interpretation_units SET completed_at=NULL WHERE id=%s', (row['id'],))
            db.execute("UPDATE interpretation_runs SET state='active',completed_at=NULL WHERE version_id=%s", (version_id,))
            db.execute('UPDATE versions SET complete_at=NULL WHERE id=%s', (version_id,))
        audit(db, None, 'interpretation.source_links_checked', row['id'],
              {'policy': POLICY, 'targets': changed, 'candidateChanged': False,
               'nativeChecksChanged': False, 'originalsChanged': False, 'humanApprovalCreated': False})
