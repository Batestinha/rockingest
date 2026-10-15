"""Select source-declared image renditions without mistaking placeholders for evidence."""
import json
import re
from urllib.parse import quote, unquote, urljoin, urlsplit

from climbing_web_capture.html_extract import dom_path


def public_reference(base, value):
    target = urljoin(base, value.strip())
    parts = urlsplit(target)
    return target if parts.scheme in ('https', 'http') and parts.hostname and not parts.username else None


def source_candidates(value, base):
    """Read URL tokens before descriptor separators, preserving commas in URLs.

    HTML's srcset parser collects each URL up to ASCII whitespace, then reads
    descriptors up to a comma outside parentheses. Splitting the attribute on
    commas corrupts CDN transformation paths and data URLs.
    https://html.spec.whatwg.org/multipage/images.html#parse-a-srcset-attribute
    """
    position, result = 0, []
    whitespace = ' \t\n\r\f'
    while position < len(value):
        while position < len(value) and value[position] in whitespace + ',':
            position += 1
        start = position
        while position < len(value) and value[position] not in whitespace:
            position += 1
        url = value[start:position]
        if not url:
            break
        descriptor = ''
        if url.endswith(','):
            url = url.rstrip(',')
        else:
            start, depth = position, 0
            while position < len(value):
                char = value[position]
                if char == ',' and not depth:
                    break
                if char == '(': depth += 1
                if char == ')' and depth: depth -= 1
                position += 1
            descriptor = value[start:position].strip()
            if position < len(value): position += 1
        match = re.fullmatch(r'(\d+)w|((?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?)x', descriptor or '1x')
        if not match:
            continue  # Unknown/conflicting descriptors never manufacture a URL.
        size, family = (float(match[1]), 'w') if match[1] else (float(match[2]), 'x')
        target = public_reference(base, url)
        if target and size > 0:
            result.append((family, size, target, descriptor or '1x'))
    return result


def detail_reference(page, region):
    """Project a review-page crop into its immutable original image.

    Review pagination may shrink a map substantially. Coordinates remain in
    the review-page frame, while the detail attachment uses source pixels.
    A crop crossing image boundaries keeps the ordinary page detail instead.
    """
    web = page.get('web_evidence') or {}
    assets = {a['url']: a['blob'] for a in web.get('assets', [])}
    for image in web.get('imageRegions', []):
        bounds = image['boundingBox']
        if image['url'] not in assets or min(bounds['width'], bounds['height']) <= 0:
            continue
        if all(bounds[axis] - 1e-7 <= region[axis] and
               region[axis] + region[size] <= bounds[axis] + bounds[size] + 1e-7
               for axis, size in (('x', 'width'), ('y', 'height'))):
            source_region = {}
            for axis, size in (('x', 'width'), ('y', 'height')):
                start = max(0, (region[axis] - bounds[axis]) / bounds[size])
                end = min(1, (region[axis] + region[size] - bounds[axis]) / bounds[size])
                if end <= start:
                    raise ValueError('invalid_source_image_region')
                source_region.update({axis: start, size: end - start})
            return {'recipe': 'original-image-detail-v1', 'blob': assets[image['url']],
                    'url': image['url'], 'sourceRegion': source_region, 'pageRegion': region}
    return None


def detail_context_region(page, region):
    """Keep a legible margin around the work boundary without changing ownership.

    A printed label can be owned by this region while its edges cross into the
    next one. Keep its surrounding pixels in the detail attachment. Stay within
    the same original asset when available, so padding does not force a return
    to the smaller rendered-page pixels or mix in a neighbouring illustration.
    """
    canvas = dict(x=0, y=0, width=1, height=1)
    reference = detail_reference(page, region)
    if reference:
        canvas = next(image['boundingBox'] for image in page['web_evidence']['imageRegions']
                      if image['url'] == reference['url'] and all(
                          image['boundingBox'][axis] - 1e-7 <= region[axis]
                          and region[axis] + region[size] <= image['boundingBox'][axis] + image['boundingBox'][size] + 1e-7
                          for axis, size in (('x', 'width'), ('y', 'height'))))
    result = {}
    for axis, size in (('x', 'width'), ('y', 'height')):
        margin = max(.01, region[size] * .2)
        start = max(canvas[axis], region[axis] - margin)
        end = min(canvas[axis] + canvas[size], region[axis] + region[size] + margin)
        result.update({axis: start, size: end - start})
    return result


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
            ranked = source_candidates(candidates, url)
            if ranked:
                # A valid source set uses a single descriptor family. Prefer
                # explicit pixel widths if malformed markup mixes the two.
                family = 'w' if any(c[0] == 'w' for c in ranked) else 'x'
                _, _, chosen, descriptor = max(c for c in ranked if c[0] == family)
                evidence = {'kind': 'srcset', 'descriptor': descriptor}
        if chosen:
            selections.append({'domPath': dom_path(node), 'original': original,
                               'url': chosen, **(evidence or {'kind': 'source'})})
            node['src'] = chosen
            node.attrs.pop('data-src', None)
    return selections
