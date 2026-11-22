"""Render exact candidate geometry for the native agent to inspect.

No interpretation, corrections or acceptance occur here. Source images and
candidate files remain immutable; only disposable diagnostic images are written.
"""
import hashlib
import json
import math
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from rockingest_engine.native_runtime import configure_paths
    configure_paths()

from rockingest_engine import knowledge as k
from rockingest_engine.db import canonical


def candidate(payload, result):
    kind = payload['responseKind']
    if kind in ('review_interpretation', 'inspect_interpretation', 'diagnose_interpretation'):
        return payload['candidate']
    if kind == 'repair_interpretation':
        return k.apply_patch(payload['candidate'], result, payload['baseRevision'], payload.get('findings', []))
    if kind == 'understand':
        return result
    raise ValueError('unsupported_native_response_kind')


def line_comparisons(task, features, source, output_directory, prefix):
    """Label each requested line beside an unchanged crop of the same pixels.

    Crops are diagnostic windows only. Their exact source bounds are retained;
    coordinates in candidates and original attachments never change.
    """
    from .geometry_review import POLICY, KINDS
    payload = task['input']
    if (payload.get('source', {}).get('geometryReviewPolicy') != POLICY
            or payload.get('responseKind') not in ('review_interpretation', 'inspect_interpretation')):
        return []
    required = set(payload.get('requiredChecks', []))
    lines = [f for f in features if f['kind'] in KINDS and 'feature:' + f['id'] in required]
    result = []
    with Image.open(source) as original:
        original = original.convert('RGB')
    width, height = original.size
    font = ImageFont.load_default(size=16)
    for offset in range(0, len(lines), 4):
        batch = lines[offset:offset + 4]
        sheet = Image.new('RGB', (880, 360 * len(batch)), 'white')
        draw = ImageDraw.Draw(sheet)
        windows = []
        for row, feature in enumerate(batch):
            bounds = k.geometry_bounds(feature['geometry'])
            x, y, w, h = (bounds[key] for key in ('x', 'y', 'width', 'height'))
            pad_x, pad_y = max(.08, w * .2), max(.04, h * .15)
            box = (max(0, math.floor((x - pad_x) * (width - 1))),
                   max(0, math.floor((y - pad_y) * (height - 1))),
                   min(width, math.ceil((x + w + pad_x) * (width - 1)) + 1),
                   min(height, math.ceil((y + h + pad_y) * (height - 1)) + 1))
            crop = original.crop(box)
            overlay = crop.copy()
            points = [(p['x'] * (width - 1) - box[0], p['y'] * (height - 1) - box[1])
                      for p in feature['geometry']['points']]
            ImageDraw.Draw(overlay).line(points, fill='#f51967', width=max(2, round(max(width, height) / 700)))
            title = f"{feature['id']} | candidate label: {feature.get('label', '')}"
            draw.text((8, row * 360 + 4), title[:100].encode('ascii', 'backslashreplace').decode(), fill='black', font=font)
            for col, (label, picture) in enumerate((('ORIGINAL', crop), ('EXACT CANDIDATE (pink)', overlay))):
                draw.text((col * 440 + 8, row * 360 + 24), label, fill='black', font=font)
                fitted = ImageOps.contain(picture, (432, 310), Image.Resampling.LANCZOS)
                sheet.paste(fitted, (col * 440 + (440 - fitted.width) // 2,
                                     row * 360 + 46 + (310 - fitted.height) // 2))
            windows.append({'featureId': feature['id'], 'sourcePixelBounds': list(box)})
        destination = output_directory / f'{prefix}-lines-{offset // 4 + 1}.png'
        sheet.save(destination)
        result.append({'anchorId': batch[0]['anchorId'], 'source': str(source), 'overlay': str(destination),
                       'kind': 'line_comparison', 'features': [f['id'] for f in batch], 'windows': windows,
                       'sourceSize': [width, height], 'coordinateFrame': 'unchanged original image'})
    return result


def render(task, graph, input_directory, output_directory):
    input_directory = Path(input_directory).resolve()
    output_directory = Path(output_directory).resolve()
    if output_directory == input_directory or input_directory in output_directory.parents:
        raise ValueError('overlay_output_must_use_separate_scratch')
    output_directory.mkdir(parents=True, exist_ok=True)
    images = {entry['attachment']: entry['file'] for entry in task['images']}
    attachments = task['input']['source'].get('imageAttachments', [])
    digest = hashlib.sha256(canonical(graph)).hexdigest()
    result = []
    for index, attachment in enumerate(attachments, 1):
        source = (input_directory / images[attachment['attachment']]).resolve()
        if source.parent != input_directory:
            raise ValueError('overlay_image_outside_task')
        features = [f for f in graph['features'] if f['anchorId'] == attachment['anchorId']]
        if not features:
            continue
        with Image.open(source) as original:
            image = original.convert('RGB')
        width, height = image.size
        draw = ImageDraw.Draw(image)
        stroke = max(1, round(max(width, height) / 700))
        for feature in features:
            geometry = feature['geometry']
            k.geometry_bounds(geometry)
            points = [(p['x'] * (width - 1), p['y'] * (height - 1)) for p in geometry['points']]
            colour = '#f51967' if feature['kind'] in ('route_line', 'access_path') else '#00a7ce'
            if geometry['type'] == 'point':
                x, y = points[0]; radius = max(3, stroke * 2)
                draw.ellipse((x-radius, y-radius, x+radius, y+radius), outline=colour, width=stroke)
            elif geometry['type'] == 'box':
                xs, ys = zip(*points)
                draw.rectangle((min(xs), min(ys), max(xs), max(ys)), outline=colour, width=stroke)
            else:
                draw.line(points + ([points[0]] if geometry['type'] == 'polygon' else []), fill=colour, width=stroke)
        destination = output_directory / f"overlay-{index}-{digest[:12]}.png"
        image.save(destination)
        result.append({'anchorId': attachment['anchorId'], 'source': str(source),
                       'overlay': str(destination), 'features': [f['id'] for f in features]})
        result.extend(line_comparisons(task, features, source, output_directory,
                                       f'overlay-{index}-{digest[:12]}'))
    return {'candidateSha256': digest, 'diagnosticOnly': True, 'images': result}


def main():
    if len(sys.argv) != 4:
        raise SystemExit('Usage: native_overlay.py INPUT_JSON RESULT_JSON SCRATCH_DIRECTORY')
    task_path, result_path, output = map(Path, sys.argv[1:])
    task = json.loads(task_path.read_text())
    read_result = task['input']['responseKind'] in ('understand', 'repair_interpretation')
    result = json.loads(result_path.read_text()) if read_result else None
    graph = candidate(task['input'], result)
    print(json.dumps(render(task, graph, task_path.parent, output), ensure_ascii=False))


if __name__ == '__main__':
    main()
