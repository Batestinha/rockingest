import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from rockingest_engine import knowledge as k, native_validate
from test_interpretation_v2 import sample


class NativeValidationTests(unittest.TestCase):
    def task(self):
        packet, graph = sample()
        packet['definitionPolicy'] = k.DEFINITION_POLICY
        for item in graph['entities']:
            item['definitionEvidence'] = list(item['evidence'])
            item['existingSourceSubjectId'] = None
        for item in graph['claims']:
            item.update(spatial=None, existingObservationId=None)
        return {'validationContract': native_validate.CONTRACT,
                'responseKind': 'understand', 'source': packet,
                'candidate': graph, 'baseRevision': 'original'}, graph

    def test_same_definition_and_evidence_rules_apply_before_submission(self):
        task, graph = self.task()
        self.assertEqual(native_validate.validate(task, graph, k.GRAPH_OUTPUT_SCHEMA), [])
        graph['entities'][1]['definitionEvidence'] = []
        issues = native_validate.validate(task, graph, k.GRAPH_OUTPUT_SCHEMA)
        self.assertEqual(issues, k.validate(k.bind_coverage(graph, task['source']), task['source']))
        self.assertIn('attribute_from_reference', {issue['code'] for issue in issues})
        graph['entities'][0]['name'] = 'xxxx'
        self.assertIn('invalid_identity', {issue['code'] for issue in
                      native_validate.validate(task, graph, k.GRAPH_OUTPUT_SCHEMA)})

    def test_context_coverage_is_rejected_even_with_a_concrete_reason(self):
        task,graph=self.task()
        task['source']['anchors'].append({**task['source']['anchors'][0],'id':'context'})
        graph['coverage'].append({'anchorId':'context','classification':'non_factual',
            'claimIds':[],'featureIds':[],'reason':'A genuine editorial heading used only as context.'})
        issues=native_validate.validate(task,graph,k.GRAPH_OUTPUT_SCHEMA)
        self.assertEqual([(i['target'],i['code']) for i in issues],[('coverage:context','invalid_coverage')])
        self.assertIn('Remove this coverage entry',issues[0]['resolution'])
        graph['coverage'].pop()
        self.assertEqual(native_validate.validate(task,graph,k.GRAPH_OUTPUT_SCHEMA),[])

    def test_patch_check_uses_exact_revision_and_preserves_candidate(self):
        task, graph = self.task()
        task['responseKind'] = 'repair_interpretation'
        original = copy.deepcopy(task)
        delta = {'baseRevision': 'wrong',
                 **{'upsert'+key.title(): [] for key in k.COLLECTIONS},
                 **{'remove'+key.title(): [] for key in k.COLLECTIONS}}
        self.assertEqual(native_validate.validate(task, delta, k.PATCH_OUTPUT_SCHEMA)[0]['code'], 'invalid_patch')
        delta['baseRevision'] = 'original'
        delta['upsertClaims'] = [{**graph['claims'][0], 'value': '8a'}]
        self.assertIn('value_not_in_evidence', {issue['code'] for issue in
                      native_validate.validate(task, delta, k.PATCH_OUTPUT_SCHEMA)})
        self.assertEqual(task, original)

    def test_review_checker_catches_missing_duplicate_and_unrequested_checks(self):
        task, _ = self.task()
        task.update(responseKind='review_interpretation', requiredChecks=['entity:c', 'entity:3'])
        check = {'target': 'entity:c', 'status': 'accepted', 'reason': 'Source inspected.'}
        output = {'checks': [check, check, {**check, 'target': 'entity:unknown'}],
                  'findings': [], 'dispositions': []}
        codes = {issue['code'] for issue in native_validate.validate(task, output, k.REVIEW_SCHEMA)}
        self.assertEqual(codes, {'missing_check', 'duplicate_check', 'unexpected_check'})

    def test_restricted_child_can_check_exact_text_input_without_controller_environment(self):
        from climbing_ingest_worker.codex_environment import (
            codex_child_process_config, codex_popen_kwargs,
            prepare_codex_workspace, reclaim_codex_tree)
        task, graph = self.task()
        child = codex_child_process_config()
        self.assertNotIn('ENGINE_DATABASE_URL', child.environment)
        self.assertNotIn('PYTHONPATH', child.environment)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); root.chmod(0o711)
            workspace = root/'input'; workspace.mkdir()
            paths = [workspace/name for name in ('task-input.json', 'result.json', 'schema.json')]
            for path, data in zip(paths, ({'input': task, 'images': []}, graph, k.GRAPH_OUTPUT_SCHEMA)):
                path.write_text(json.dumps(data))
            before = [path.read_bytes() for path in paths]
            prepare_codex_workspace(workspace, child, writable=False)
            try:
                result = subprocess.run([sys.executable, native_validate.__file__, *map(str, paths)],
                    cwd=workspace, capture_output=True, text=True, **codex_popen_kwargs(child))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), {
                    'structurallyValid': True, 'issues': [], 'semanticReviewRequired': True})
                self.assertEqual([path.read_bytes() for path in paths], before)
            finally:
                reclaim_codex_tree(workspace)
