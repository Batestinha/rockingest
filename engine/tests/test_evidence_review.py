"""Real persistence proof that bounded reads never enter source mutation work."""
import copy
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image
from psycopg.types.json import Jsonb

from rockingest_engine import blobs, connection_health, evidence_review as review, provider, provider_scope
from rockingest_engine.db import connect, uid, digest, add_unit
from climbing_ingest_worker.agent_runtime import AgentRequest, client_usage_metadata, observe_client_metadata
import test_engine as fixtures


class EvidenceReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures.PersistenceTests.setUpClass.__func__(cls)

    tearDownClass = classmethod(lambda cls: fixtures.PersistenceTests.tearDownClass.__func__(cls))

    def setUp(self):
        self.temp = TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        env = patch.dict(os.environ, {'ENGINE_EVIDENCE_DIR': str(self.directory / 'evidence')})
        env.start(); self.addCleanup(env.stop)
        self.account = {'id': uid(), 'provider': 'xai', 'access_type': 'subscription', 'enabled': True,
            'credential_file': str(self.directory / 'credential.json'),
            'capabilities': {'testedModels': ['fixture']}}
        self.choice = {'provider': 'xai', 'accessType': 'subscription', 'model': 'fixture', 'reasoningSettings': {}}
        self.settings = {'revision': 1, 'configuration': {'connections': [self.account],
            'routing': {'tasks': {'topo_extraction': {'primary': self.choice, 'fallbacks': []}}}}}
        fixtures.save_settings(self, self.settings)
        with connect() as db:
            db.execute('TRUNCATE provider_admissions')
            self.source, self.version, self.page = uid(), uid(), uid()
            db.execute("INSERT INTO sources(id,identity,kind,display_name) VALUES(%s,%s,'file','Evidence fixture')",
                       (self.source, uid()))
            db.execute('INSERT INTO versions(id,source_id,number,capture_closed) VALUES(%s,%s,1,true)',
                       (self.version, self.source))
            unit = add_unit(db, self.version, 'render', uid(), {})
            data = io.BytesIO(); Image.new('RGB', (40, 30), 'white').save(data, 'PNG')
            self.image = blobs.put(data.getvalue())
            db.execute('''INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256,image_blob,width,height)
                VALUES(%s,%s,%s,1,'Fixture','',%s,%s,%s,40,30)''',
                       (self.page, self.version, unit, self.image, self.image, self.image))
        barrier = patch('rockingest_engine.inference_admission.admission', return_value=__import__('contextlib').nullcontext())
        barrier.start(); self.addCleanup(barrier.stop)

    def manifest(self, count=1):
        jobs = []
        for _ in range(count):
            identifier, target = uid(), uid()
            scope = {'protocol': provider_scope.PROTOCOL, 'scopeId': identifier, 'settingsRevision': 1,
                'connectionId': self.account['id'], 'choice': self.choice,
                'credentialGenerationSha256': digest(connection_health.generation(self.account)),
                'task': 'topo_extraction', 'inputSha256': '0' * 64,
                'source': {'id': self.source, 'versionId': self.version, 'kind': 'file',
                           'autoPublish': None, 'effectiveAutoPublish': True},
                'pages': [{'id': self.page, 'number': 1, 'sha256': self.image, 'imageBlob': self.image, 'width': 40, 'height': 30}],
                'facts': [], 'expiresAt': (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
                'maximumAttempts': 1, 'callSeconds': 240, 'outputTokens': 8192}
            jobs.append({'id': identifier, 'kind': 'grade_reading', 'scope': scope,
                         'input': {'targets': [{'id': target, 'name': 'Fixture climb', 'label': '1'}]}})
        return review.bind({'protocol': review.PROTOCOL, 'batchId': uid(), 'ownerPreflightSha256': 'a' * 64,
                            'maximumProviderAttempts': count, 'jobs': jobs})

    def answer(self, job):
        return {'targets': [{'targetId': job['input']['targets'][0]['id'], 'ambiguous': True,
            'readings': [{'printedGrade': None, 'start': '', 'pageNumber': 1,
                          'evidence': 'The synthetic image is blank.', 'confidence': 0}], 'notes': 'Unreadable.'}]}

    def domains(self):
        tables = ('sources', 'versions', 'pages', 'units', 'facts', 'decisions', 'feedback', 'decision_requests',
                  'deliveries', 'source_maps', 'source_map_calibrations', 'settings', 'dbos.workflow_status')
        with connect() as db:
            return {table: db.execute('SELECT count(*) n,md5(coalesce(string_agg(row_to_json(t)::text,'
                "'' ORDER BY row_to_json(t)::text),'')) sha FROM " + table + ' t').fetchone() for table in tables}

    def test_seven_reads_and_replay_write_only_evidence_bookkeeping(self):
        manifest = self.manifest(7); before = self.domains()
        answers = [(json.dumps(self.answer(job)), {'input_tokens': 10}) for job in manifest['jobs']]
        with patch.object(provider, 'subscription', side_effect=answers) as native, \
                patch.object(provider, 'prepare_call_directory', return_value=((), 'fixture')):
            result = review.run(manifest)
            self.assertEqual(native.call_count, 7)
            replay = review.run(manifest)
            self.assertEqual(native.call_count, 7)
        self.assertEqual(result, replay)
        self.assertEqual(self.domains(), before)
        self.assertTrue(all(not r['applied'] for r in result['results']))
        with connect() as db:
            attempts = db.execute('SELECT attempt,provider,model FROM agent_attempts WHERE unit_id=ANY(%s::uuid[])',
                                  ([j['id'] for j in manifest['jobs']],)).fetchall()
            self.assertEqual(len(attempts), 7)
            self.assertTrue(all(a == {'attempt': 0, 'provider': 'xai', 'model': 'fixture'} for a in attempts))

    def test_semantic_output_failure_stops_without_followups_or_retries(self):
        manifest = self.manifest(2); before = self.domains()
        with patch.object(provider, 'subscription', return_value=('{"targets":[]}', {})) as native, \
                patch.object(provider, 'prepare_call_directory', return_value=((), 'fixture')):
            with self.assertRaises(__import__('jsonschema').ValidationError): review.run(manifest)
            with self.assertRaises(__import__('jsonschema').ValidationError): review.run(manifest)
            self.assertEqual(native.call_count, 1)
        self.assertEqual(self.domains(), before)

    def test_plan_is_read_only_and_checks_real_image_integrity(self):
        manifest = self.manifest(); before = self.domains()
        with connect() as db:
            db.execute('SET TRANSACTION READ ONLY')
            plan = review.prepare(db, manifest, self.settings)
        self.assertTrue(plan['readOnly']); self.assertEqual(self.domains(), before)
        blobs.path(self.image).write_bytes(b'corrupt')
        with patch.object(provider, 'invoke') as native:
            with self.assertRaisesRegex(RuntimeError, 'evidence_integrity_failure'):
                review.run(manifest)
            native.assert_not_called()

    def test_no_arbitrary_prompt_or_extra_job_or_unlisted_target(self):
        manifest = self.manifest()
        bad = copy.deepcopy(manifest); bad['jobs'][0]['input']['prompt'] = 'Invent a grade'
        with self.assertRaisesRegex(RuntimeError, 'evidence_manifest_invalid'): review.bind(bad)
        bad = copy.deepcopy(manifest); bad['maximumProviderAttempts'] = 8
        with self.assertRaisesRegex(RuntimeError, 'evidence_manifest_invalid'): review.validate_manifest(bad)
        output = self.answer(manifest['jobs'][0]); output['targets'][0]['targetId'] = uid()
        with self.assertRaises(__import__('jsonschema').ValidationError): review.validate_result(manifest['jobs'][0], output)

    def test_client_metadata_excludes_text_and_private_fields(self):
        value = client_usage_metadata({'usage': {'input_tokens': 12, 'secret': 'do not retain'},
            'modelUsage': {'grok-4.7-build': {'outputTokens': 14, 'credential': 'do not retain'}},
            'numTurns': 3, 'stderr': 'do not retain', 'response': 'do not retain'})
        self.assertEqual(value, {'usage': {'input_tokens': 12},
            'modelUsage': {'grok-4.7-build': {'outputTokens': 14}}, 'numTurns': 3})
        self.assertIsNone(client_usage_metadata({'numTurns': -1})['numTurns'])
        self.assertEqual(client_usage_metadata({'usage': {'nan': float('nan'), 'inf': float('inf')}})['usage'], {})

    def test_grade_reading_requires_literal_and_explained_visual_evidence(self):
        job = self.manifest()['jobs'][0]
        valid = self.answer(job)
        review.validate_result(job, valid)
        for grade, evidence, notes in [('', 'Clear print', ''), ('   ', 'Clear print', ''),
                                        ('6A', '', ''), (None, '', '')]:
            answer = copy.deepcopy(valid)
            target = answer['targets'][0]
            target['notes'] = notes
            target['readings'][0].update(printedGrade=grade, evidence=evidence)
            with self.subTest(grade=grade), self.assertRaises((RuntimeError, __import__('jsonschema').ValidationError)):
                review.validate_result(job, answer)

    def test_optional_metadata_failure_does_not_replace_completion(self):
        callback = __import__('unittest.mock', fromlist=['Mock']).Mock(side_effect=RuntimeError('private detail'))
        call = AgentRequest(task='topo_extraction', prompt='fixture', job_id=uid(), cwd=self.directory,
                            client_metadata_observer=callback)
        error = io.StringIO()
        with patch('sys.stderr', error): observe_client_metadata(call, {'numTurns': 2})
        self.assertEqual(error.getvalue().strip(), 'client_usage_metadata_capture_unavailable')
        self.assertEqual(callback.call_count, 1)
        plain = AgentRequest(task='topo_extraction', prompt='fixture', job_id=uid(), cwd=self.directory)
        with patch('climbing_ingest_worker.agent_runtime.client_usage_metadata') as capture:
            observe_client_metadata(plain, {'numTurns': 2}); capture.assert_not_called()
