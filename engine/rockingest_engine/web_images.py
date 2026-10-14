"""Select source-declared image renditions without mistaking placeholders for evidence."""
import json
import re
from urllib.parse import quote, unquote, urljoin, urlsplit

from climbing_web_capture.html_extract import dom_path


def public_reference(base, value):
    target = urljoin(base, value.strip())
    parts = urlsplit(target)
    return target if parts.scheme in ('https', 'http') and parts.hostname and not parts.username else None


def select_images(root, url):
    """Normalize a derived DOM, retaining each original reference and its selector.

    Network safety and PDF consent still run in the ordinary asset capture job.
    Wix originals must match the media ID already referenced by this image; an
    unrelated ancestor's metadata cannot substitute a different picture.
    """
    selections = []
    for node in root.select('img[src],img[data-src],img[srcset]'):
        original = node.get('data-src') or node.get('src') or ''
        chosen = public_reference(url, original) if original else None
        evidence = None
        ancestor = node.find_parent(attrs={'data-image-info': True})
        if ancestor and chosen:
            try:
                info = json.loads(ancestor['data-image-info'])['imageData']
                uri = info['uri']
                current = urlsplit(chosen)
                if (current.hostname == 'static.wixstatic.com' and isinstance(uri, str)
                        and re.fullmatch(r'[\w.~%+ -]+\.(?:jpe?g|png|webp|gif|avif)', uri, re.I)
                        and unquote(current.path).startswith('/media/' + unquote(uri) + '/')):
                    chosen = 'https://static.wixstatic.com/media/' + quote(unquote(uri), safe='~._-')
                    evidence = {'kind': 'declared_original', 'attribute': 'data-image-info',
                                'metadataPath': dom_path(ancestor), 'width': info.get('width'), 'height': info.get('height')}
            except (ValueError, KeyError, TypeError):
                pass
        if not evidence:
            # Prefer the largest source-declared width/density. Sources inside
            # picture may be art-directed; keep the img's own family when set.
            candidates = node.get('data-srcset') or node.get('srcset') or ''
            if not candidates and node.parent and node.parent.name == 'picture':
                source = node.parent.find('source', srcset=True)
                candidates = source.get('srcset', '') if source else ''
            ranked = []
            for item in candidates.split(','):
                match = re.fullmatch(r'\s*(\S+)\s+(\d+(?:\.\d+)?)(w|x)\s*', item)
                if match:
                    target = public_reference(url, match[1])
                    if target:
                        ranked.append((float(match[2]), target, match[2] + match[3]))
            if ranked:
                _, chosen, descriptor = max(ranked)
                evidence = {'kind': 'srcset', 'descriptor': descriptor}
        if chosen:
            selections.append({'domPath': dom_path(node), 'original': original,
                               'url': chosen, **(evidence or {'kind': 'source'})})
            node['src'] = chosen
            node.attrs.pop('data-src', None)
    return selections
