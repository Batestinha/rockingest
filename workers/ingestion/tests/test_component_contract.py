"""Independent source binding and visual assertions, without native provider calls."""
import copy
import hashlib
import io
import tempfile
import unittest
from pathlib import Path

from PIL import Image
from climbing_ingest_worker.component_contract import (
    INPUT_SCHEMA, OUTPUT_SCHEMA, FIXTURE_SCHEMA, digest, validate_input, validate_fixture, judge, require_protected)
from climbing_ingest_worker.component_execution import run
from climbing_ingest_worker.component_registry import COMPONENTS, PIXEL_COMPONENTS, allowed_paths
from climbing_ingest_worker.parser_patch_contract import component_parser


def request(component='ocr_text'):
    return {'schemaVersion': INPUT_SCHEMA, 'component': component, 'input': {}, 'evidence': {
        'sourceDocumentId': 'source', 'versionId': 'version', 'sourcePageId': 'page', 'sourcePageNumber': 7, 'anchorId': 'image',
        'sourceSha256': 'a'*64, 'imageSha256': 'b'*64, 'cropSha256': 'b'*64,
        'sourceWidth': 100, 'sourceHeight': 100, 'sourcePixelBox': [0, 0, 100, 100], 'transform': [1, 0, 0, 0, 1, 0]}}


def fixture(component='ocr_text', expected=None):
    expected = expected or [{'admittedText': 'Árvore 6a'}]
    if component in PIXEL_COMPONENTS:
        expected = [dict(r, **({'boundingBox': dict(x=0, y=0, width=1, height=1)} if not any(k in r for k in ('boundingBox', 'geometry', 'polylines')) else {})) for r in expected]
    return {'schemaVersion': FIXTURE_SCHEMA, 'component': component, 'partition': 'trigger', 'polarity': 'positive',
        'sourceWorkId': 'work-a', 'editionAssertionId': 'edition-a', 'request': request(component),
        'expected': {'mustInclude': expected, 'mustNotInclude': [], 'complete': False},
        'verification': {'state': 'machine_verified', 'observationBlob': 'c'*64, 'reviewBlob': 'd'*64, 'evidenceBlob': 'b'*64}}


def output(value, records, error=None):
    if value['component'] in PIXEL_COMPONENTS:
        records = [dict(r, **({'boundingBox': dict(x=0, y=0, width=1, height=1)} if not any(k in r for k in ('boundingBox', 'geometry', 'polylines')) else {})) for r in records]
    return {'schemaVersion': OUTPUT_SCHEMA, 'component': value['component'], 'inputSha256': digest(value),
            'evidence': value['evidence'], 'records': records, 'error': error}


class ComponentContractTests(unittest.TestCase):
    def test_corrected_text_requires_the_same_source_location(self):
        case = fixture()
        result = output(case['request'], [{'admittedText': 'wrong'}])
        self.assertEqual(judge(case, result)['counts']['corrected'], 1)
        result['records'][0]['boundingBox']['x'] = .5
        self.assertEqual(judge(case, result)['counts']['corrected'], 0)
        case['expected']['mustInclude'][0].pop('boundingBox')
        with self.assertRaisesRegex(ValueError, 'location_required'): validate_fixture(case)

    def test_guidebook_inputs_execute_the_actual_algorithms(self):
        cases = {
            'rating_extraction': dict(criterion='quality', filled=[1, .5, 0], direction='higher_is_more',
                declaredScale='three stars', sourceWording='stars', subjectName='Test climb'),
            'chart_extraction': dict(title='Inventory', scope='sector', horizontalAxis='grade', verticalAxis='count',
                unit='routes', subjectName='Test sector', sourceWording='inventory',
                categories=[dict(category='6a', value=2, basis='explicit', uncertainty=0)]),
            'guidebook_attributes': dict(text='Approach: 20 minutes', subjectName='Test sector'),
            'legend_extraction': dict(symbols=[dict(id='s', boundingBox=dict(x=.1,y=.2,width=.05,height=.05))],
                labels=[dict(text='Parking', boundingBox=dict(x=.2,y=.2,width=.1,height=.05))]),
            'topo_matching': dict(features=[dict(id='f', displayLabel='1')], candidates=[], hierarchy=[]),
        }
        for name, data in cases.items():
            value = request(name); value['input'] = data
            result = run(value)
            self.assertIsNone(result['error'], name)
            self.assertTrue(result['records'], name)
        self.assertEqual(run({**request('rating_extraction'), 'input': cases['rating_extraction']})['records'][0]['numerator'], 1.5)

    def test_context_pipeline_runs_without_fresh_ocr_and_keeps_missing_context_explicit(self):
        from climbing_ingest_worker.component_pipeline import prepare
        result = prepare({'evidence': request()['evidence'], 'onlyComponents': True,
            'componentInputs': {'guidebook_attributes': {'text': 'Elevation: 200 m', 'subjectName': 'Test area'}}})
        self.assertEqual(len(result['snapshots']), 1)
        self.assertEqual(result['snapshots'][0]['output']['records'][0]['value'], 200)

    def test_admitted_visual_text_reaches_the_candidate_parser_with_exact_citation(self):
        from climbing_ingest_worker.component_downstream import replay
        value = request()
        regions = [{'role': 'prose', 'ordinaryProse': True, 'admittedText': '1. Midnight Arete 6b+ 25m 10 bolts'}]
        candidates = replay(value, regions)
        self.assertTrue(candidates)
        citation = candidates[0]['source_citations'][0]
        self.assertEqual((citation['sourcePageId'], citation['pageNumber']), ('page', 7))
        self.assertFalse(replay(value, [{**regions[0], 'ordinaryProse': False}]))

    def test_registry_covers_every_legacy_component_and_only_algorithms(self):
        from climbing_ingest_worker.component_evaluation import COMPONENTS as legacy
        self.assertEqual(set(COMPONENTS), set(legacy))
        for component in COMPONENTS:
            self.assertTrue(all('/src/' in p and '/tests/' not in p for p in allowed_paths(component)))
            self.assertFalse(any('evaluation' in p or 'component_contract' in p for p in allowed_paths(component)))

    def test_failed_input_cannot_receive_expectations_or_unbound_crop(self):
        value = request()
        validate_input(value)
        value['expected'] = {'text': 'invented'}
        with self.assertRaisesRegex(ValueError, 'input_invalid'): validate_input(value)
        value.pop('expected'); value['evidence']['transform'][0] = .5
        with self.assertRaisesRegex(ValueError, 'transform'): validate_input(value)
        value['evidence']['transform'][0] = 1; value['evidence']['sourcePixelBox'][2] = 101
        with self.assertRaisesRegex(ValueError, 'bounds'): validate_input(value)

    def test_literal_ocr_preserves_accents_case_and_unknowns(self):
        case = fixture(); good = output(case['request'], [{'admittedText': 'Árvore\n 6a'}])
        self.assertTrue(judge(case, good)['ok'])
        for text in ('Arvore 6a', 'árvore 6a', 'Árvore 6b', ''):
            self.assertFalse(judge(case, output(case['request'], [{'admittedText': text}]))['ok'])
        self.assertFalse(judge(case, output(case['request'], [], error='parser_component_TimeoutError'))['ok'])

    def test_independent_oracle_rejects_wrong_input_or_source_even_with_correct_text(self):
        case = fixture(); result = output(case['request'], [{'admittedText': 'Árvore 6a'}])
        bad = copy.deepcopy(result); bad['inputSha256'] = 'f'*64
        self.assertTrue(judge(case, bad)['citationFailure'])
        bad = copy.deepcopy(result); bad['evidence']['sourcePageId'] = 'elsewhere'
        self.assertTrue(judge(case, bad)['citationFailure'])

    def test_duplicate_numeric_labels_need_distinct_source_cells(self):
        case = fixture('table_reconstruction', [
            {'rowIndex': 1, 'columnIndex': 0, 'text': '1'}, {'rowIndex': 8, 'columnIndex': 0, 'text': '1'}])
        one = output(case['request'], [{'rowIndex': 1, 'columnIndex': 0, 'text': '1'}])
        self.assertEqual(judge(case, one)['missed'], 1)
        one['records'].append({'rowIndex': 8, 'columnIndex': 0, 'text': '1', 'boundingBox': dict(x=0,y=0,width=1,height=1)})
        self.assertTrue(judge(case, one)['ok'])
        duplicate = fixture(expected=[{'admittedText': 'same'}, {'admittedText': 'same'}])
        self.assertEqual(judge(duplicate, output(duplicate['request'], [{'admittedText': 'same'}]))['missed'], 1)

    def test_negative_evidence_is_explicit_and_absence_alone_does_not_reject(self):
        case = fixture(); case['expected']['mustInclude'] = []; case['expected']['mustNotInclude'] = [{'admittedText': 'gibberish'}]
        case['polarity'] = 'negative'
        self.assertTrue(judge(case, output(case['request'], [{'admittedText': 'other visible text'}]))['ok'])
        self.assertFalse(judge(case, output(case['request'], [{'admittedText': 'gibberish'}]))['ok'])
        case['expected']['mustNotInclude'] = [{'confidence': .9}]
        with self.assertRaisesRegex(ValueError, 'vacuous'): validate_fixture(case)

    def test_geometry_compares_source_pixels_and_rejects_shortcuts(self):
        geometry = {'type': 'polyline', 'points': [{'x': .1, 'y': .1}, {'x': .5, 'y': .9}, {'x': .9, 'y': .1}]}
        case = fixture('topo_detection', [{'kind': 'route_line', 'geometry': geometry, 'geometryPaths': [geometry], 'label': '1'}])
        record = {'kind': 'route_line', 'geometry': geometry, 'geometryPaths': [geometry], 'label': '1'}
        self.assertTrue(judge(case, output(case['request'], [record]))['ok'])
        wrong = copy.deepcopy(record); wrong['geometry']['points'].pop(1)
        self.assertFalse(judge(case, output(case['request'], [wrong]))['ok'])
        wrong = copy.deepcopy(record); wrong['label'] = '2'
        self.assertFalse(judge(case, output(case['request'], [wrong]))['ok'])
        branch = {'type': 'polyline', 'points': [{'x': .5, 'y': .9}, {'x': .8, 'y': .7}]}
        case['expected']['mustInclude'][0]['geometryPaths'].append(branch)
        record['geometryPaths'] = [branch, geometry]
        self.assertTrue(judge(case, output(case['request'], [record]))['ok'])
        record['geometryPaths'] = [geometry, geometry]
        self.assertFalse(judge(case, output(case['request'], [record]))['ok'])

    def test_protected_cases_require_other_work_both_polarities_and_verified_expectations(self):
        trigger = fixture(); positive = copy.deepcopy(trigger)
        positive.update(partition='held_out', sourceWorkId='work-b', editionAssertionId='edition-b')
        positive['request']['evidence'].update(sourceDocumentId='other-work', imageSha256='e'*64, cropSha256='e'*64)
        positive['verification']['evidenceBlob'] = 'e'*64
        negative = copy.deepcopy(positive); negative['polarity'] = 'negative'
        negative['expected']['mustNotInclude'] = [{'admittedText': 'gibberish'}]
        require_protected([trigger, positive, negative], 'ocr_text')
        with self.assertRaisesRegex(ValueError, 'polarities'): require_protected([trigger, positive], 'ocr_text')
        with self.assertRaisesRegex(ValueError, 'polarities'):
            require_protected([trigger, positive, negative], 'ocr_text', affected=['ocr_text', 'table_reconstruction'])
        negative['sourceWorkId'] = 'work-a'
        with self.assertRaises(ValueError): require_protected([trigger, positive, negative], 'ocr_text')
        trigger['verification']['state'] = 'human_review_required'
        with self.assertRaisesRegex(ValueError, 'unverified'): validate_fixture(trigger)

    def test_real_crop_is_verified_and_nontext_classification_does_not_need_ocr(self):
        value = request('ocr_region_classification')
        image = Image.new('RGB', (100, 100), 'white'); buf = io.BytesIO(); image.save(buf, format='PNG')
        sha = hashlib.sha256(buf.getvalue()).hexdigest()
        value['evidence'].update(imageSha256=sha, cropSha256=sha)
        value['input'] = {'regions': [{'role': 'picture', 'boundingBox': {'x': 0, 'y': 0, 'width': 1, 'height': 1}}]}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/(sha+'.png'); path.write_bytes(buf.getvalue())
            result = run(value, evidence_root=directory)
            self.assertIsNone(result['error']); self.assertEqual(result['records'][0]['role'], 'picture')
            path.write_bytes(b'changed')
            self.assertIsNotNone(run(value, evidence_root=directory)['error'])

    def test_algorithm_patch_cannot_change_drivers_imports_or_resource_limits(self):
        before = 'import math\nMAX_ITEMS = 10\ndef run_recipe(image, recipe):\n    return 1\ndef classify(x):\n    return x\n'
        component_parser(before, before.replace('return x', 'return x + 1'), 'ocr_regions.py')
        for changed in (before.replace('return 1', 'return 2'), before.replace('MAX_ITEMS = 10', 'MAX_ITEMS = 20'),
                        before+'\nimport os\n', before.replace('return x', 'return open(x).read()')):
            with self.assertRaises(ValueError): component_parser(before, changed, 'ocr_regions.py')


if __name__ == '__main__': unittest.main()
