"""Printed entries located from the source text layer, not drawn by a model.

A reviewer needs each printed climb attribute bound to a box around its own
entry. Models draw those boxes imprecisely, and pixel-level disputes about them
dominated review rounds. The captured text layer already records every word's
box in the page image's coordinate frame, so the controller

- snaps an annotation the model placed over printed text to the complete lines
  of the entries it touches, and
- creates the entry annotation for a printed climb attribute that has none,
  when the climb's printed label identifies exactly one entry on the page.

Annotations over photographs, lines and every other feature stay as drawn. The
model still decides which entry a claim comes from; this only fixes geometry.
"""
from __future__ import annotations

import copy
import re

from .locations import union

POLICY = 'text-layer-entry-boxes-v1'
ENUMERATOR = re.compile(r"^\s*\(?\d+(?:\.\d+)?['’]?(?:[.)]|\s+-)\s")
UNLOCATED_FIELDS = {'location', 'discipline', 'climb_reference', 'topo_line'}


def text_lines(layer, width, height):
    """Upright words joined into lines: cluster baselines, then split columns at wide gaps."""
    words = sorted((s for s in layer.get('spans', []) if s.get('rotation', 0) == 0),
                   key=lambda s: s['box']['y'] + s['box']['height'] / 2)
    rows = []
    for span in words:
        box = span['box']
        middle, em = box['y'] + box['height'] / 2, max(box['height'], 1 / height)
        row = next((r for r in reversed(rows[-6:]) if abs(middle - r['middle']) <= .5 * max(em, r['em'])), None)
        if row is None:
            rows.append({'middle': middle, 'em': em, 'words': [span]})
        else:
            row['words'].append(span)
            if em >= row['em']:
                # Small glyphs such as "-" or "**" sit off the baseline; the
                # tallest words define where the line is.
                row.update(middle=middle, em=em)
    lines = []
    for row in rows:
        current = None
        for span in sorted(row['words'], key=lambda s: s['box']['x']):
            box = span['box']
            gap = (box['x'] - (current['box']['x'] + current['box']['width'])) * width if current else None
            if current is None or gap > 2.2 * row['em'] * height:
                current = {'box': box, 'em': row['em'], 'spans': [], 'size': 0}
                lines.append(current)
            else:
                current['box'] = union([current['box'], box])
            current['spans'].append(span)
            current['size'] = max(current['size'], span.get('textHeight') or 0)
    for line in lines:
        line['text'] = ' '.join(layer['text'][s['start']:s['end']] for s in line.pop('spans'))
    return lines


def same_column(a, b):
    return min(a['x'] + a['width'], b['x'] + b['width']) - max(a['x'], b['x']) > 0


def entries(lines):
    """An entry is a numbered line and its smaller-or-equal continuation lines."""
    result = []
    for line in lines:
        if not ENUMERATOR.match(line['text']):
            continue
        members, previous = [line], line
        while True:
            # The next line below in the same column, however columns interleave.
            below = [l for l in lines if same_column(l['box'], line['box'])
                     and l['box']['y'] + l['box']['height'] / 2 > previous['box']['y'] + previous['box']['height']]
            following = min(below, key=lambda l: l['box']['y'], default=None)
            if following is None:
                break
            gap = following['box']['y'] - (previous['box']['y'] + previous['box']['height'])
            if (gap > 1.1 * previous['box']['height'] or ENUMERATOR.match(following['text'])
                    or following['size'] > previous['size'] * 1.08 + .01):
                break
            members.append(following)
            previous = following
        result.append(members)
    return result


def padded(box, width, height, em):
    px, py = max(1.5, .16 * em * height) / width, max(1.5, .24 * em * height) / height
    left, top = max(0, box['x'] - px), max(0, box['y'] - py)
    right, bottom = min(1, box['x'] + box['width'] + px), min(1, box['y'] + box['height'] + py)
    return {'type': 'box', 'points': [{'x': left, 'y': top}, {'x': right, 'y': bottom}]}


def outline(members, width, height):
    return padded(union([line['box'] for line in members]), width, height, max(line['em'] for line in members))


def inside_photo(box, regions):
    area = box['width'] * box['height'] or 1e-9
    for region in regions:
        overlap = max(0, min(box['x'] + box['width'], region['x'] + region['width']) - max(box['x'], region['x'])) * \
                  max(0, min(box['y'] + box['height'], region['y'] + region['height']) - max(box['y'], region['y']))
        if overlap / area > .5:
            return True
    return False


def feature_box(feature):
    points = feature['geometry']['points']
    xs, ys = [p['x'] for p in points], [p['y'] for p in points]
    return {'x': min(xs), 'y': min(ys), 'width': max(xs) - min(xs), 'height': max(ys) - min(ys)}


def snap(box, lines, groups):
    touched = [line for line in lines if same_column(line['box'], box) and
               min(line['box']['y'] + line['box']['height'], box['y'] + box['height']) - max(line['box']['y'], box['y'])
               >= .4 * line['box']['height']]
    if not touched:
        return None
    selected = {id(line): line for line in touched}
    for members in groups:
        if any(id(line) in selected for line in members):
            selected.update({id(line): line for line in members})
    return list(selected.values())


def normal_label(text):
    return text.replace('’', "'").strip()


def locate_entry(subject, parent, groups, lines):
    """The single printed entry of a numbered climb, or None when ambiguous."""
    label = normal_label(subject.get('label') or '')
    if not label:
        return None
    pattern = re.compile(r"^\s*\(?" + re.escape(label) + r"(?:[.)]|\s+-)\s")
    found = [members for members in groups if pattern.match(normal_label(members[0]['text']))]
    if len(found) > 1 and subject.get('name'):
        name = subject['name'].casefold()
        named = [members for members in found if name in ' '.join(l['text'] for l in members).casefold()]
        found = named or found
    if len(found) > 1 and parent:
        marks = [m for m in (parent.get('name'), parent.get('label')) if m and m.strip()]

        def heading(members):
            start = members[0]['box']
            above = [l for l in lines if same_column(l['box'], start) and l['box']['y'] < start['y']
                     and not ENUMERATOR.match(l['text']) and l['size'] >= members[0]['size'] - .01]
            return max(above, key=lambda l: l['box']['y'])['text'] if above else ''
        found = [members for members in found if any(
            re.search(r'(?<!\w)' + re.escape(mark.strip()) + r'(?!\w)', heading(members), re.IGNORECASE) for mark in marks)]
    return found[0] if len(found) == 1 else None


def apply(graph, packet, pages):
    """Return (graph, receipt). `pages` maps pageId to {geometry,width,height,image_blob}."""
    if not packet.get('sourceKey', '').startswith('pdf:'):
        # Web images carry OCR words at best; their annotations stay as drawn.
        return graph, {'policy': POLICY, 'snapped': 0, 'created': 0}
    anchors = {a['id']: a for a in packet['anchors']}
    targets = set(packet['targets'])
    frames = {}
    for anchor_id in targets:
        anchor = anchors.get(anchor_id, {})
        page = pages.get(anchor.get('pageId'))
        geometry = (page or {}).get('geometry') or {}
        if anchor.get('kind') != 'image' or not geometry.get('layers') or \
                geometry.get('imageSha256') != anchor.get('imageSha256'):
            continue
        width, height = page['width'] or 1000, page['height'] or 1000
        lines = [line for layer in geometry['layers'] for line in text_lines(layer, width, height)]
        frames[anchor_id] = {'lines': lines, 'groups': entries(lines), 'width': width, 'height': height,
                             'regions': geometry.get('imageRegions') or [], 'pageId': anchor['pageId']}
    if not frames:
        return graph, {'policy': POLICY, 'snapped': 0, 'created': 0}
    result = copy.deepcopy(graph)
    snapped = created = 0
    for feature in result['features']:
        frame = frames.get(feature['anchorId'])
        if not frame or feature['kind'] != 'annotation' or feature['geometry']['type'] not in ('box', 'polygon'):
            continue
        box = feature_box(feature)
        if inside_photo(box, frame['regions']):
            continue
        members = snap(box, frame['lines'], frame['groups'])
        if members:
            geometry = outline(members, frame['width'], frame['height'])
            if geometry != feature['geometry']:
                feature['geometry'] = geometry
                snapped += 1
    entities = {e['id']: e for e in result['entities']}
    features = {f['id']: f for f in result['features']}
    for claim in result['claims']:
        subject = entities.get(claim['subjectId'])
        if claim['featureId'] is not None or claim['field'] in UNLOCATED_FIELDS or not subject \
                or subject['kind'] not in ('problem', 'route', 'pitch'):
            continue
        text_pages = {anchors[r]['pageId'] for r in claim['evidence'] if anchors.get(r, {}).get('kind') == 'text'}
        frame_id = next((i for i, f in frames.items() if f['pageId'] in text_pages), None)
        if frame_id is None:
            continue
        frame = frames[frame_id]
        identifier = 'entry-' + subject['id']
        if identifier not in features:
            members = locate_entry(subject, entities.get(subject.get('parentId')), frame['groups'], frame['lines'])
            if not members:
                continue
            features[identifier] = {'id': identifier, 'anchorId': frame_id, 'kind': 'annotation',
                'label': subject.get('label') or '', 'geometry': outline(members, frame['width'], frame['height']),
                'subjectIds': [subject['id']], 'relatedFeatures': [],
                'meaning': 'Printed catalogue entry, located from the source text layer.'}
            result['features'].append(features[identifier])
            created += 1
        if features[identifier]['anchorId'] == frame_id:
            claim['featureId'] = identifier
    return result, {'policy': POLICY, 'snapped': snapped, 'created': created}
