"""Fixed offline component driver. No expectations, database or provider access.

Both routine extraction and patch evaluation enter through this module in an
unprivileged, networkless container. Only exact staged evidence is readable.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import time

from .component_contract import OUTPUT_SCHEMA, digest, validate_input, canonical
from .component_registry import PIXEL_COMPONENTS
from .evidence import file_sha256, MAX_ARTIFACT_BYTES, MAX_REGION_PIXELS


def open_crop(evidence, root):
    from PIL import Image
    path = Path(root) / (evidence['cropSha256'] + '.png')
    if path.is_symlink() or path.stat().st_size > 64 * 1024 * 1024 or file_sha256(path) != evidence['cropSha256']:
        raise ValueError('parser_component_crop_changed')
    image = Image.open(path)
    box = evidence['sourcePixelBox']
    if image.size != (box[2]-box[0], box[3]-box[1]) or image.width * image.height > MAX_REGION_PIXELS:
        image.close()
        raise ValueError('parser_component_crop_changed')
    image.load()
    return image


def geometry_record(feature):
    """Add one comparable geometry without discarding raw detector evidence."""
    geometry = feature.get('geometry') or feature.get('imageGeometry')
    result = dict(feature)
    if isinstance(geometry, dict) and 'coordinates' in geometry:
        kind = geometry['type']
        points = geometry['coordinates']
        if kind == 'Point':
            points = [points]
        elif kind == 'Polygon':
            points = points[0]
        elif kind not in ('LineString',):
            return result
        result['geometry'] = {'type': {'Point': 'point', 'LineString': 'polyline', 'Polygon': 'polygon'}[kind],
                              'points': [{'x': p[0], 'y': p[1]} for p in points]}
    elif feature.get('polylines') or feature.get('paths'):
        paths = feature.get('polylines') or feature['paths']
        result['geometry'] = {'type': 'polyline', 'points': [{'x': p[0], 'y': p[1]} for p in paths[0]]}
        result['geometryPaths'] = [{'type': 'polyline', 'points': [{'x': p[0], 'y': p[1]} for p in path]} for path in paths]
        result['kind'] = 'route_line'
        result['label'] = feature.get('displayLabel', '')
    return result


def execute(value, *, evidence_root='/source-evidence', metadata=None):
    validate_input(value)
    component, data, evidence = value['component'], value['input'], value['evidence']
    image = open_crop(evidence, evidence_root) if component in PIXEL_COMPONENTS else None
    try:
        if component in ('ocr_region_classification', 'ocr_segmentation'):
            from .ocr_regions import classify_regions, uncovered_text_regions
            regions = classify_regions(data, image=image)
            if component == 'ocr_segmentation':
                regions += uncovered_text_regions(image, regions, [r['boundingBox'] for r in regions if r['role'] == 'picture'])
            return regions
        if component in ('native_text_admission', 'ocr_recipe', 'ocr_text', 'topo_label_extraction', 'table_reconstruction'):
            from .ocr_regions import extract_region_set
            result = extract_region_set(image, data, manifest={'driver': 'component-execution-v2'}, native_blocks=data.get('nativeBlocks', []))
            if metadata is not None:
                from .component_downstream import replay
                metadata['downstream'] = replay(value, result['regions'])
            if component == 'table_reconstruction':
                return [{'regionId': r['regionId'], 'rowIndex': row['rowIndex'], **cell}
                        for r in result['regions'] for row in r.get('rows') or [] for cell in row['cells']]
            return result['regions']
        if component == 'pdf_text_layer_assembly':
            from .text_layer import positioned_words
            words, excluded = positioned_words(data['regions'], data['width'], data['height'])
            return [{'words': words, 'excluded': excluded, 'freshOcr': False}]
        if component == 'topo_detection':
            from .topo_extraction import detect_topo
            result = detect_topo(image, asset_sha256=evidence['cropSha256'], labels=data.get('labels', []),
                excluded_boxes=data.get('excludedBoxes', []), source_role=data.get('sourceRole', 'topo'), native_paths=data.get('nativePaths'))
            return [geometry_record(f) for f in result['features']]
        if component == 'map_extraction':
            from .map_extraction import detect_map_features
            result = detect_map_features(image, asset_sha256=evidence['cropSha256'], labels=data.get('labels', []),
                excluded_boxes=data.get('excludedBoxes', []), native_paths=data.get('nativePaths'))
            return [geometry_record(f) for f in result['features']] + [{'kind': 'qr_code', **q} for q in result.get('qrCodes', [])]
        if component == 'topo_matching':
            from .topo_extraction import match_topo_labels
            return match_topo_labels(data['features'], data['candidates'], source_document_id=evidence['sourceDocumentId'], hierarchy=data['hierarchy'])
        if component == 'coordinate_extraction':
            from .map_extraction import parse_map_payload, parse_printed_coordinates
            result = parse_map_payload(data['text']) if data.get('format') == 'url' else parse_printed_coordinates(data['text'], datum=data.get('datum'))
            return result if isinstance(result, list) else [result]
        from . import guidebook_observations as guide
        if component == 'guidebook_attributes':
            return guide.extract_text_attributes(data['text'], subject_name=data['subjectName'],
                provenance={'sourceDocumentId': evidence['sourceDocumentId']}, starting_point=data.get('startingPoint'))
        if component == 'legend_extraction':
            if data.get('mode') == 'resolve':
                return [guide.legend_for_symbol(data['symbolId'], data['legends'], source_work_id=data['sourceWorkId'],
                    edition_assertion_id=data['editionAssertionId'], section=data.get('section'))]
            return guide.propose_legend_associations(data['symbols'], data['labels'])
        if component == 'rating_extraction':
            names = {'declaredScale': 'declared_scale', 'sourceWording': 'source_wording', 'subjectName': 'subject_name'}
            return [guide.rating_observation(**{names.get(k, k): v for k, v in data.items()},
                provenance={'sourceDocumentId': evidence['sourceDocumentId']})]
        if component == 'chart_extraction':
            categories = []
            for item in data['categories']:
                if 'barPixels' in item:
                    number, uncertainty = guide.estimate_bar_value(bar_pixels=item['barPixels'], axis_pixels=data['axisPixels'],
                        axis_max=data['axisMax'], pixel_uncertainty=item.get('pixelUncertainty', 2))
                    categories.append({'category': item['category'], 'value': number, 'uncertainty': uncertainty, 'basis': 'estimated'})
                else:
                    categories.append(item)
            args = {k: v for k, v in data.items() if k not in ('axisPixels', 'axisMax', 'categories')}
            names = {'horizontalAxis': 'horizontal_axis', 'verticalAxis': 'vertical_axis', 'subjectName': 'subject_name',
                     'sourceWording': 'source_wording', 'statedTotal': 'stated_total', 'gradeSystem': 'grade_system'}
            return [guide.chart_observation(**{names.get(k, k): v for k, v in args.items()}, categories=categories,
                provenance={'sourceDocumentId': evidence['sourceDocumentId']})]
        raise ValueError('parser_component_unknown')
    finally:
        if image is not None:
            image.close()


def run(value, *, evidence_root='/source-evidence'):
    started = time.monotonic()
    validate_input(value)
    result = {'schemaVersion': OUTPUT_SCHEMA, 'component': value['component'], 'inputSha256': digest(value),
              'evidence': value['evidence'], 'records': [], 'error': None}
    try:
        result['records'] = execute(value, evidence_root=evidence_root, metadata=result)
        if not isinstance(result['records'], list) or len(result['records']) > 4096 or any(not isinstance(r, dict) for r in result['records']):
            raise ValueError('parser_component_output_invalid')
        if len(canonical(result)) > MAX_ARTIFACT_BYTES:
            raise ValueError('parser_component_output_bound')
    except Exception as error:
        result.update(records=[], error='parser_component_' + type(error).__name__)
    result['seconds'] = round(time.monotonic()-started, 6)
    return result


if __name__ == '__main__':
    # Single case per process prevents stateful candidate code inspecting other cases.
    print(json.dumps(run(json.load(sys.stdin)), ensure_ascii=False, allow_nan=False))
