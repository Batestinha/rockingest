"""Offline visual preparation using the same component inputs as evaluation."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import time

from .component_contract import INPUT_SCHEMA, OUTPUT_SCHEMA, canonical, digest, validate_input
from .component_execution import run, open_crop
from .component_registry import COMPONENTS


def prepare(value, *, evidence_root='/source-evidence', snapshots=None):
    evidence = value['evidence']
    snapshots, skipped = snapshots if snapshots is not None else [], {}
    def stage(component, data, *, cached=None):
        request = {'schemaVersion': INPUT_SCHEMA, 'component': component, 'evidence': evidence, 'input': data}
        validate_input(request)
        output = run(request, evidence_root=evidence_root) if cached is None else {
            **cached, 'component': component, 'inputSha256': digest(request), 'seconds': 0.0}
        snapshots.append({'request': request, 'output': output})
        return output
    if value.get('onlyComponents'):
        for component, data in value['componentInputs'].items():
            stage(component, data)
        return {'schemaVersion': 'parser-visual-pipeline.v1', 'snapshots': snapshots, 'skipped': skipped}
    # Native glyphs and captured layout are immutable inputs, not corrected roles.
    artifact = value.get('artifact') or {}
    if not artifact.get('regions'):
        try:
            from .parsers import DoclingParser
            with tempfile.TemporaryDirectory(prefix='visual-layout-') as scratch:
                parser = DoclingParser()
                path = Path(evidence_root) / (evidence['cropSha256'] + '.png')
                layouts = parser._layout_pages('image/png', path, Path(scratch), evidence['sourceDocumentId'],
                    evidence['versionId'], converter=parser._converter(page_images=False))
                if len(layouts) != 1:
                    raise ValueError('parser_component_layout_identity')
                artifact = layouts[0].artifact
        except Exception as error:
            # Keep other component evidence and a visible layout failure.
            skipped['layout'] = 'parser_component_' + type(error).__name__
            artifact = {'regions': [{'role': 'unknown', 'boundingBox': {'x': 0, 'y': 0, 'width': 1, 'height': 1}}]}
    data = {k: v for k, v in artifact.items() if k in ('regions', 'textBlocks', 'tables', 'imageRegions')}
    data['nativeBlocks'] = value.get('nativeBlocks', [])
    classified = stage('ocr_region_classification', data)
    segmented = stage('ocr_segmentation', data)
    ocr_input = {**data, 'regions': segmented['records']} if not segmented['error'] else data
    ocr = stage('ocr_text', ocr_input)
    for component in ('ocr_recipe', 'native_text_admission', 'topo_label_extraction'):
        stage(component, ocr_input, cached=ocr)
    cells = [{'regionId': r['regionId'], 'rowIndex': row['rowIndex'], **cell}
             for r in ocr['records'] for row in r.get('rows') or [] for cell in row['cells']]
    stage('table_reconstruction', ocr_input, cached={**ocr, 'records': cells})
    box = evidence['sourcePixelBox']
    stage('pdf_text_layer_assembly', {'regions': ocr['records'], 'width': box[2]-box[0], 'height': box[3]-box[1]})
    from .topo_extraction import labels_from_regions
    labels = labels_from_regions({'regions': ocr['records']})
    native = None
    pdf = Path(evidence_root)/(evidence['sourceSha256']+'.pdf')
    if pdf.is_file():
        try:
            import pypdfium2
            from .pdf_objects import native_pdf_vectors, visible_native_paths
            from .evidence import file_sha256
            if pdf.is_symlink() or file_sha256(pdf) != evidence['sourceSha256']:
                raise ValueError('parser_component_source_changed')
            with pypdfium2.PdfDocument(str(pdf)) as document:
                page_number = 1 if len(document) == 1 else evidence['sourcePageNumber']
            vectors = native_pdf_vectors(pdf, page_number, evidence['sourceWidth'], evidence['sourceHeight'])
            with open_crop(evidence, evidence_root) as image:
                native = visible_native_paths(image, vectors, source_to_crop=[1, 0, -box[0], 0, 1, -box[1]], excluded_boxes=[])
        except Exception as error:
            skipped['native_pdf_objects'] = 'parser_component_' + type(error).__name__
    stage('topo_detection', {'labels': labels, 'sourceRole': 'topo', 'nativePaths': native})
    stage('map_extraction', {'labels': labels, 'nativePaths': native})
    admitted = '\n'.join(r.get('admittedText', '') for r in ocr['records'])[:24000]
    stage('coordinate_extraction', {'text': admitted, 'format': 'printed'})
    # These existing components require source-bound upstream observations.
    # Never fabricate a legend, rating scale, chart measurement or hierarchy.
    for component in ('topo_matching', 'guidebook_attributes', 'legend_extraction', 'rating_extraction', 'chart_extraction'):
        data = value.get('componentInputs', {}).get(component)
        if data is None:
            skipped[component] = 'source_context_required'
            stage(component, {}, cached={'schemaVersion': OUTPUT_SCHEMA, 'evidence': evidence,
                'records': [], 'error': 'parser_component_source_context_required'})
        else:
            stage(component, data)
    return {'schemaVersion': 'parser-visual-pipeline.v1', 'snapshots': snapshots, 'skipped': skipped}


if __name__ == '__main__':
    value = json.load(sys.stdin)
    started = time.monotonic()
    snapshots = []
    try:
        result = prepare(value, snapshots=snapshots)
    except Exception as error:
        result = {'schemaVersion': 'parser-visual-pipeline.v1', 'snapshots': snapshots, 'skipped': {},
                  'error': 'parser_component_' + type(error).__name__}
    result['seconds'] = round(time.monotonic()-started, 6)
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
