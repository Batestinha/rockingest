import copy
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from rockingest_engine import blobs, geometry_review as policy, interpretation as engine, knowledge as k, provider
from rockingest_engine.db import connect
from rockingest_engine.subscription_client import candidate_diagnostics
from test_identity_comparisons import IdentityComparisonTests as Helpers
from test_native_finish import CandidateDiagnosticsTests


class GeometryReviewTests(unittest.TestCase):
    task = CandidateDiagnosticsTests.task

    def test_policy_changes_only_line_dependencies_and_is_visible_to_native_review(self):
        from test_interpretation_v2 import sample
        packet, graph = sample()
        graph['features'] = self.task()['input']['candidate']['features']
        before = k.dependencies(graph, packet)
        after = k.dependencies(graph, policy.pin(packet))
        self.assertNotEqual(before['feature:line'], after['feature:line'])
        self.assertEqual({t: d for t, d in before.items() if t != 'feature:line'},
                         {t: d for t, d in after.items() if t != 'feature:line'})
        self.assertEqual(engine.prompt_packet(policy.pin(packet), False)['geometryReviewPolicy'], policy.POLICY)
        self.assertEqual(policy.pin(policy.pin(packet)), policy.pin(packet))

    def test_labelled_comparisons_keep_source_and_candidate_coordinates_unchanged(self):
        task = self.task()
        task['input']['source'] = policy.pin(task['input']['source'])
        task['input']['requiredChecks'] = ['feature:line']
        before = copy.deepcopy(task)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); source = root / 'input'; source.mkdir()
            Image.new('RGB', (1000, 700), 'white').save(source / 'original.png')
            original = (source / 'original.png').read_bytes()
            images, receipt = candidate_diagnostics(task, source, root / 'scratch')
            self.assertEqual(len(images), 2)
            detail = receipt['images'][1]
            self.assertEqual(detail['features'], ['line'])
            self.assertEqual(detail['sourceSize'], [1000, 700])
            self.assertEqual(detail['windows'][0]['featureId'], 'line')
            with Image.open(images[1]) as sheet:
                left = sheet.crop((0, 46, 440, 356)); right = sheet.crop((440, 46, 880, 356))
                self.assertEqual(set(left.getdata()), {(255, 255, 255)})
                self.assertNotEqual(set(right.getdata()), {(255, 255, 255)})
            self.assertEqual((source / 'original.png').read_bytes(), original)
        self.assertEqual(task, before)

    def test_only_requested_lines_get_details_and_failed_delivery_cannot_pass_the_policy(self):
        task = self.task(); task['input']['source'] = policy.pin(task['input']['source'])
        task['input']['requiredChecks'] = ['feature:line']
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); source = root / 'input'; source.mkdir()
            Image.new('RGB', (100, 100)).save(source / 'original.png')
            task['input']['requiredChecks'] = []
            self.assertEqual(len(candidate_diagnostics(task, source, root / 'scratch')[0]), 1)
            task['input']['requiredChecks'] = ['feature:line']
            task['input']['candidate']['features'][0]['geometry']['points'][0]['x'] = -1
            with self.assertRaisesRegex(RuntimeError, 'geometry_comparison_unavailable'):
                candidate_diagnostics(task, source, root / 'bad')

    def test_api_and_subscription_transports_preserve_original_attachment_numbers(self):
        task = self.task(); task['input']['source'] = policy.pin(task['input']['source'])
        task['input']['requiredChecks'] = ['feature:line']
        image = io.BytesIO(); Image.new('RGB', (100, 100), 'white').save(image, format='PNG')
        for provider_name, access in (('xai', 'api'), ('xai', 'subscription'), ('anthropic', 'subscription'), ('openai', 'api')):
            with self.subTest(provider=provider_name, access=access), tempfile.TemporaryDirectory() as directory, \
                    patch.object(blobs, 'read', return_value=image.getvalue()), \
                    patch.object(provider, 'prepare_codex_workspace'):
                paths, prompt = provider.prepare_call_directory(Path(directory), {'provider': provider_name, 'access_type': access},
                    'Review', image_blobs=['original'], structured_input=task['input'])
                self.assertEqual(len(paths), 3)
                self.assertEqual(paths[0].read_bytes(), image.getvalue())
                saved = json.loads((Path(directory) / 'task-input.json').read_text())
                self.assertEqual(saved['images'], [{'attachment': 1, 'file': 'context-1.png'}])
                self.assertIn('line_comparison', prompt)

    def test_large_ordinary_reviews_bound_diagnostics_without_losing_pending_checks(self):
        graph = self.task()['input']['candidate']
        graph['features'] = [{**graph['features'][0], 'id': str(i)} for i in range(11)]
        targets = ['feature:' + str(i) for i in range(11)] + ['claim:grade', 'coverage:image']
        extra = {'targets': targets, 'findings': []}
        result = policy.batch(graph, policy.pin({}), extra)
        self.assertEqual(result['targets'], targets[:8] + ['claim:grade'])
        self.assertEqual(extra['targets'], targets)
        self.assertEqual(policy.batch(graph, {}, extra), extra)


class GeometryReviewPersistenceTests(unittest.TestCase):
    setUpClass = classmethod(lambda cls: Helpers.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: Helpers.tearDownClass.__func__(cls))
    setUp, tearDown = Helpers.setUp, Helpers.tearDown
    fixture, execute, next_work, accepted = Helpers.fixture, Helpers.execute, Helpers.next_work, Helpers.accepted
    finish_reviews = Helpers.finish_reviews

    def test_legacy_completion_reopens_geometry_without_authored_facts_checks_or_budget_reset(self):
        with patch.object(policy, 'pin', side_effect=lambda packet: packet):
            root, work, _, graph = self.fixture(with_topo=True)
            graph['claims'][0].update(featureId=None, evidence=['t1'])
            self.execute(work, graph)
            review = self.next_work(root); self.execute(str(review['id']), self.accepted(review))
        with connect() as db:
            before = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (root,)).fetchone()
            checks = db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target', (root,)).fetchall()
            revisions = db.execute('SELECT * FROM interpretation_revisions WHERE interpretation_id=%s ORDER BY id', (root,)).fetchall()
            self.assertEqual(before['state'], 'complete')
            self.assertEqual(policy.refresh(db, before['version_id']), 1)
            after = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (root,)).fetchone()
            self.assertEqual(after['state'], 'verifying')
            self.assertEqual(after['budget_from'], before['budget_from'])
            self.assertEqual(after['revision_id'], before['revision_id'])
            self.assertEqual(checks, db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target', (root,)).fetchall())
            self.assertEqual(revisions, db.execute('SELECT * FROM interpretation_revisions WHERE interpretation_id=%s ORDER BY id', (root,)).fetchall())
            self.assertFalse(db.execute("SELECT 1 FROM facts WHERE version_id=%s AND field='topo_line' AND ready AND NOT superseded", (before['version_id'],)).fetchone())
            self.assertTrue(db.execute("SELECT 1 FROM facts WHERE version_id=%s AND field='grade' AND ready AND NOT superseded", (before['version_id'],)).fetchone())
            self.assertEqual(policy.refresh(db, before['version_id']), 0)
        review = self.next_work(root)
        self.assertEqual(review['input']['targets'], ['feature:a', 'feature:b'])
        with patch.object(provider, 'invoke', return_value={'output': self.accepted(review), 'provider': {}}) as native:
            engine.perform(review, {'configuration': {}})
        self.assertTrue(native.call_args.args[1].startswith(engine.POLICY + '\n'))
        self.assertIn(policy.GUIDANCE, native.call_args.args[1])
        self.execute(str(review['id']), self.accepted(review)); self.finish_reviews(root)
        with connect() as db:
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s', (root,)).fetchone()['state'], 'complete')
            self.assertTrue(db.execute("SELECT 1 FROM facts WHERE version_id=%s AND field='topo_line' AND ready AND NOT superseded", (before['version_id'],)).fetchone())
            self.assertEqual(policy.refresh(db, before['version_id']), 0)

    def test_native_continuations_review_every_line_before_completion(self):
        root, work, _, graph = self.fixture(with_topo=True)
        line = graph['features'][0]
        graph['features'] = [{**line, 'id': 'line' + str(i), 'relatedFeatures': []} for i in range(11)]
        graph['claims'][0]['featureId'] = 'line0'
        self.execute(work, graph)
        reviewed = set()
        for _ in range(4):
            review = self.next_work(root)
            if not review:
                break
            targets = {t for t in review['input']['targets'] if t.startswith('feature:')}
            self.assertLessEqual(len(targets), policy.MAX_LINES)
            reviewed |= targets
            self.execute(str(review['id']), self.accepted(review))
        self.assertEqual(reviewed, {'feature:line' + str(i) for i in range(11)})
        with connect() as db:
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s', (root,)).fetchone()['state'], 'complete')
