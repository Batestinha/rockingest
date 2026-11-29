"""Installed component capabilities; proposed patches cannot edit this registry."""
from __future__ import annotations

PREFIX = 'workers/ingestion/src/climbing_ingest_worker/'
VERSION_PATH = PREFIX + 'parser_version.py'
REGISTRY_VERSION = 'image-components-v1'

# A family includes its coupled algorithms, not its drivers, oracle or tests.
FAMILIES = {
    'ocr': ('ocr_regions.py', 'rendered_tables.py'),
    'topo': ('topo_extraction.py', 'numbered_topo.py', 'map_extraction.py', 'pdf_objects.py'),
    'guidebook': ('guidebook_observations.py',),
    'text_layer': ('text_layer.py',),
}
COMPONENTS = {
    **{name: 'ocr' for name in ('ocr_region_classification', 'ocr_segmentation',
       'native_text_admission', 'ocr_recipe', 'ocr_text', 'topo_label_extraction', 'table_reconstruction')},
    **{name: 'topo' for name in ('topo_detection', 'topo_matching', 'map_extraction', 'coordinate_extraction')},
    **{name: 'guidebook' for name in ('guidebook_attributes', 'legend_extraction', 'rating_extraction', 'chart_extraction')},
    'pdf_text_layer_assembly': 'text_layer',
}
PIXEL_COMPONENTS = frozenset(name for name in COMPONENTS if name not in {
    'pdf_text_layer_assembly', 'topo_matching', 'coordinate_extraction',
    'guidebook_attributes', 'legend_extraction', 'rating_extraction', 'chart_extraction'})
INPUT_KEYS = {
    **{name: frozenset(('regions', 'nativeBlocks', 'textBlocks', 'tables', 'imageRegions'))
       for name in COMPONENTS if COMPONENTS[name] == 'ocr'},
    'topo_detection': frozenset(('labels', 'excludedBoxes', 'sourceRole', 'nativePaths')),
    'map_extraction': frozenset(('labels', 'excludedBoxes', 'nativePaths')),
    'topo_matching': frozenset(('features', 'candidates', 'hierarchy')),
    'coordinate_extraction': frozenset(('text', 'format', 'datum')),
    'pdf_text_layer_assembly': frozenset(('regions', 'width', 'height')),
    'guidebook_attributes': frozenset(('text', 'subjectName', 'startingPoint')),
    'legend_extraction': frozenset(('mode', 'symbolId', 'legends', 'sourceWorkId', 'editionAssertionId', 'section', 'symbols', 'labels')),
    'rating_extraction': frozenset(('criterion', 'filled', 'direction', 'declaredScale', 'sourceWording', 'subjectName')),
    'chart_extraction': frozenset(('title', 'scope', 'horizontalAxis', 'verticalAxis', 'unit', 'categories', 'axisPixels',
                                  'axisMax', 'subjectName', 'sourceWording', 'statedTotal', 'gradeSystem')),
}
TESTS = {
    'ocr': ('test_ocr_regions.py', 'test_ocr_quality.py', 'test_ocr_retry_crop.py', 'test_rendered_tables.py'),
    'topo': ('test_topo_extraction.py', 'test_topo_matching.py', 'test_numbered_topo.py', 'test_map_extraction.py', 'test_pdf_objects.py'),
    'guidebook': ('test_guidebook_observations.py',),
    'text_layer': ('test_component_contract.py',),
}

# These functions perform host-facing I/O and are frozen across learned patches.
FROZEN = {
    'ocr_regions.py': ('engine_manifest', 'run_recipe'),
    'rendered_tables.py': ('bounded_table_structure', '_structure_command', '_extract_orientation',
                         'extract_rendered_tables', '_recover_empty_grade_cell_text'),
    'pdf_objects.py': ('native_pdf_vectors',),
}


def family(component):
    if component not in COMPONENTS:
        raise ValueError('parser_component_unknown')
    return COMPONENTS[component]


def allowed_paths(component):
    if component == 'text_candidates':
        return frozenset((PREFIX + 'candidates.py', VERSION_PATH))
    return frozenset(PREFIX + name for name in (*FAMILIES[family(component)], 'parser_version.py'))


def affected_components(component):
    names = {name for name in COMPONENTS if COMPONENTS[name] == family(component)}
    if family(component) == 'ocr':
        names.add('pdf_text_layer_assembly')  # Shares OCR normalization.
    return sorted(names)
