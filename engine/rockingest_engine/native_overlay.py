"""Render exact candidate geometry for the native agent to inspect.

No interpretation, corrections or acceptance occur here. Source images and
candidate files remain immutable; only disposable diagnostic images are written.
"""
import hashlib
import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw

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
        return k.apply_patch(payload['candidate'], result, payload['baseRevision'])
    if kind == 'understand':
        return result
    raise ValueError('unsupported_native_response_kind')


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
