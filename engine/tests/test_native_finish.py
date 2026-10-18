import copy
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from rockingest_engine import knowledge as k, native_finish, native_overlay, native_validate
from rockingest_engine.subscription_client import candidate_diagnostics
from test_interpretation_v2 import sample


class NativeFinishTests(unittest.TestCase):
    def task(self):
        packet, graph = sample()
        packet.update(definitionPolicy=k.DEFINITION_POLICY, imageAttachments=[])
        for item in graph['entities']:
            item.update(definitionEvidence=list(item['evidence']), existingSourceSubjectId=None)
        for item in graph['claims']:
            item.update(spatial=None, existingObservationId=None)
        return {'input': {'validationContract': native_validate.CONTRACT,
                         'responseKind': 'understand', 'source': packet,
                         'candidate': graph, 'baseRevision': 'revision'}, 'images': []}, graph

    def test_finalization_retains_exact_bytes_without_accepting_semantics(self):
        task, graph = self.task()
        raw = json.dumps(graph, indent=2).encode() + b'\n'
        before = copy.deepcopy((task, graph))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result = native_finish.finish(task, raw, k.GRAPH_OUTPUT_SCHEMA,
                                          root/'input', root/'diagnostics')
        self.assertTrue(result['structurallyValid'])
        self.assertTrue(result['semanticReviewRequired'])
        self.assertEqual(result['sha256'], hashlib.sha256(raw).hexdigest())
        self.assertTrue(result['diagnostics']['diagnosticOnly'])
        self.assertEqual(result['diagnostics']['images'], [])
        self.assertEqual((task, graph), before)

    def test_stale_patch_cannot_receive_a_valid_checksum(self):
        task, _ = self.task()
        task['input']['responseKind'] = 'repair_interpretation'
        delta = {'baseRevision': 'wrong',
                 **{'upsert'+key.title(): [] for key in k.COLLECTIONS},
                 **{'remove'+key.title(): [] for key in k.COLLECTIONS}}
        with tempfile.TemporaryDirectory() as directory:
            result = native_finish.finish(task, json.dumps(delta).encode(), k.PATCH_OUTPUT_SCHEMA,
                                          Path(directory)/'input', Path(directory)/'diagnostics')
        self.assertFalse(result['structurallyValid'])
        self.assertNotIn('sha256', result)
        self.assertEqual(result['issues'][0]['code'], 'invalid_patch')

    def test_incomplete_review_cannot_receive_a_valid_checksum(self):
        task, _ = self.task()
        task['input'].update(responseKind='review_interpretation', requiredChecks=['entity:c'])
        with tempfile.TemporaryDirectory() as directory:
            result = native_finish.finish(task, b'{"checks":[],"findings":[],"dispositions":[]}',
                                          k.REVIEW_SCHEMA, Path(directory)/'input',
                                          Path(directory)/'diagnostics')
        self.assertFalse(result['structurallyValid'])
        self.assertNotIn('sha256', result)
        self.assertEqual(result['issues'][0]['code'], 'missing_check')

    def test_bounded_inspection_runs_the_real_validation_overlay_and_finish_contract(self):
        task,graph=self.task()
        task['input'].update(responseKind='inspect_interpretation',requiredChecks=['entity:3'])
        output={'checks':[{'target':'entity:3','status':'accepted','reason':'Current originals inspected.'}],
                'findings':[],'dispositions':[]}
        raw=json.dumps(output).encode();before=copy.deepcopy(task)
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            result=native_finish.finish(task,raw,k.REVIEW_SCHEMA,root/'input',root/'scratch')
        self.assertTrue(result['structurallyValid'])
        self.assertTrue(result['semanticReviewRequired'])
        self.assertEqual(result['sha256'],hashlib.sha256(raw).hexdigest())
        self.assertEqual(native_overlay.candidate(task['input'],output),graph)
        self.assertEqual(task,before)
        output['checks']=[]
        self.assertEqual(native_validate.validate(task['input'],output,k.REVIEW_SCHEMA)[0]['code'],'missing_check')

    def test_all_helpers_run_without_pythonpath_or_controller_environment(self):
        task, graph = self.task()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); source = root/'source'; source.mkdir()
            # Task data is never a module search root for these absolute scripts.
            (source/'climbing_ingest_worker.py').write_text('raise RuntimeError("untrusted cwd imported")')
            paths = [source/name for name in ('task.json', 'result.json', 'schema.json')]
            raw = json.dumps(graph, indent=2).encode()+b'\n'
            for path, value in zip(paths, (json.dumps(task).encode(), raw,
                                          json.dumps(k.GRAPH_OUTPUT_SCHEMA).encode())):
                path.write_bytes(value)
            before = [path.read_bytes() for path in paths]
            env = {'PATH': os.environ.get('PATH', '/usr/local/bin:/usr/bin:/bin'), 'LANG': 'C.UTF-8'}
            commands = (
                [native_validate.__file__, *map(str, paths)],
                [native_overlay.__file__, *map(str, paths[:2]), str(root/'overlay')],
                [native_finish.__file__, *map(str, paths), str(root/'finish')])
            for command in commands:
                result = subprocess.run([sys.executable, *command], cwd=source,
                                        env=env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr+result.stdout)
                output = json.loads(result.stdout)
                if command[0] == native_finish.__file__:
                    self.assertEqual(output['sha256'], hashlib.sha256(raw).hexdigest())
                    self.assertTrue(output['semanticReviewRequired'])
            self.assertEqual([path.read_bytes() for path in paths], before)


class CandidateDiagnosticsTests(unittest.TestCase):
    def task(self):
        graph = k.empty_graph()
        graph['features'] = [{'id': 'line', 'anchorId': 'image', 'kind': 'route_line',
                              'label': '1', 'subjectIds': [], 'relatedFeatures': [],
                              'meaning': 'Candidate marking', 'geometry': {'type': 'polyline',
                              'points': [{'x': .2, 'y': .8}, {'x': .6, 'y': .2}]}}]
        return {'input': {'validationContract': native_validate.CONTRACT,
                          'responseKind': 'review_interpretation', 'candidate': graph,
                          'source': {'imageAttachments': [{'anchorId': 'image', 'attachment': 1}]}},
                'images': [{'attachment': 1, 'file': 'original.png'}]}

    def test_review_receives_exact_candidate_overlay_with_source_unchanged(self):
        task = self.task(); before = copy.deepcopy(task)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); source = root/'input'; source.mkdir()
            Image.new('RGB', (100, 100), 'white').save(source/'original.png')
            original = (source/'original.png').read_bytes()
            images, receipt = candidate_diagnostics(task, source, root/'scratch')
            self.assertEqual(len(images), 1)
            self.assertEqual(receipt['images'][0]['source'], str(source/'original.png'))
            self.assertEqual(receipt['images'][0]['features'], ['line'])
            self.assertTrue(receipt['diagnosticOnly'])
            with Image.open(images[0]) as overlay:
                self.assertNotEqual(overlay.getpixel((20, 78)), (255, 255, 255))
            self.assertEqual((source/'original.png').read_bytes(), original)
        self.assertEqual(task, before)

    def test_bounded_inspection_has_the_same_original_geometry_diagnostic(self):
        task=self.task();task['input']['responseKind']='inspect_interpretation'
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/'input';source.mkdir()
            Image.new('RGB',(100,100),'white').save(source/'original.png')
            images,receipt=candidate_diagnostics(task,source,root/'scratch')
            self.assertEqual(len(images),1)
            self.assertTrue(receipt['diagnosticOnly'])

    def test_bad_geometry_is_visible_without_blocking_native_review(self):
        task = self.task()
        task['input']['candidate']['features'][0]['geometry']['points'][0]['x'] = -1
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); source = root/'input'; source.mkdir()
            Image.new('RGB', (100, 100), 'white').save(source/'original.png')
            images, receipt = candidate_diagnostics(task, source, root/'scratch')
        self.assertEqual(images, ())
        self.assertTrue(receipt['semanticReviewRequired'])
        self.assertEqual(receipt['renderError'], 'ValueError')

    def test_drafts_corrections_and_unmarked_images_do_not_get_redundant_overlays(self):
        for kind in ('understand', 'repair_interpretation'):
            task = self.task(); task['input']['responseKind'] = kind
            self.assertEqual(candidate_diagnostics(task, '/absent', '/absent'), ((), None))
        task = self.task(); task['input']['candidate']['features'] = []
        self.assertEqual(candidate_diagnostics(task, '/absent', '/absent'), ((), None))
