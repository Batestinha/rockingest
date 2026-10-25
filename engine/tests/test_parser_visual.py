"""Durable visual extraction, independent observations and upgrade recovery."""
import copy
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image
from psycopg.types.json import Jsonb
from rockingest_engine import blobs, parser_visual as visual, parser_controller as controller
from rockingest_engine import parser_component_feedback as feedback, parser_progress
from rockingest_engine.db import canonical, connect, digest, uid, add_unit
from test_interpretation_v2 import InterpretationPersistenceTests as Fixtures
from test_component_contract import output


class VisualPersistenceTests(unittest.TestCase):
    setUpClass = classmethod(lambda cls: Fixtures.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: Fixtures.tearDownClass.__func__(cls))
    fixture = Fixtures.fixture

    def setUp(self):
        Fixtures.setUp(self)
        self.runtime = patch.object(visual, 'available', return_value={'schemaVersion': 'parser-visual-runtime.v1'})
        self.runtime.start(); self.addCleanup(self.runtime.stop)
        # Units here run via attempt_unit, so their DBOS rows stay ENQUEUED and
        # would look like occupied slots. Slot sharing is tested in test_throughput.
        self.lanes = patch('rockingest_engine.inference_lanes.parser_may_start', return_value=True)
        self.lanes.start(); self.addCleanup(self.lanes.stop)
        with connect() as db:
            db.execute('UPDATE parser_releases SET retired_at=now() WHERE retired_at IS NULL')
            controller.commission(db, {'commit': hashlib.sha1(uid().encode()).hexdigest(), 'image': 'sha256:'+'b'*64, 'visual': True})

    def tearDown(self):
        with connect() as db:
            db.execute('UPDATE settings SET paused=true,parser_visual_enabled=false,parser_improvement_enabled=false WHERE id=1')
            db.execute("UPDATE parser_visual_runs SET state='failed',lease_until=NULL WHERE state IN ('queued','running')")
            db.execute("UPDATE parser_component_observations SET state='failed' WHERE state IN ('pending','observing','reviewing')")
            db.execute("UPDATE parser_improvement_jobs SET state='superseded',lease_until=NULL WHERE state<>'promoted'")

    def test_capture_ocr_cannot_be_reclassified_as_native_pdf_glyphs(self):
        box = dict(x=.1,y=.1,width=.2,height=.1)
        page = {'geometry': {'layers': [{'text': 'native', 'spans': [{'start':0,'end':6,'box':box}]},
                                       {'text': 'ocr', 'spans': [{'start':0,'end':3,'box':box}]}]}}
        self.assertEqual(visual.native_blocks(page, 'application/pdf', 'page'), [{'text':'native','boundingBox':box}])
        for media, kind in [('image/png','asset'), ('application/zip','asset'), ('text/html','render_web'), ('application/pdf','asset')]:
            self.assertEqual(visual.native_blocks(page, media, kind), [])

    def test_disabling_improvement_does_not_dispatch_visual_observations(self):
        row, packet, graph, extraction, job, result = self.extracted()
        with connect() as db:
            identifier = feedback.queue(db, extraction, row)
            db.execute('UPDATE settings SET paused=false,parser_improvement_enabled=false WHERE id=1')
            feedback.maintain(db)
            item = db.execute('SELECT * FROM parser_component_observations WHERE id=%s', (identifier,)).fetchone()
            self.assertEqual(item['state'], 'pending'); self.assertIsNone(item['work_id'])

    def test_controller_dispatch_checks_both_lanes_while_paused(self):
        with connect() as db:
            db.execute('UPDATE settings SET paused=true WHERE id=1')
        for operation in ('visual_claim', 'claim'):
            with self.subTest(operation=operation):
                self.assertIsNone(controller.dispatch({'operation': operation, 'owner': 'test', 'whilePaused': False}))

    def test_visual_replay_dispatch_queues_retrospective_work(self):
        row, packet, graph = self.page()
        result = controller.dispatch({'operation': 'visual_replay', 'interpretationId': str(row['id'])})
        self.assertTrue(result['pending'])
        job = controller.dispatch({'operation': 'visual_claim', 'owner': 'test', 'whilePaused': True})
        with connect() as db:
            run = db.execute('SELECT * FROM parser_visual_runs WHERE id=%s', (job['runId'],)).fetchone()
            self.assertEqual(run['interpretation_id'], row['id'])
            self.assertEqual(run['measurement_mode'], 'retrospective')
            self.assertEqual(run['state'], 'running')

    def test_forward_only_claim_skips_retrospective_runs(self):
        row, packet, graph = self.page()
        controller.dispatch({'operation': 'visual_replay', 'interpretationId': str(row['id'])})
        self.assertIsNone(controller.dispatch({'operation': 'visual_claim', 'owner': 'test', 'whilePaused': True, 'forwardOnly': True}))
        self.assertIsNotNone(controller.dispatch({'operation': 'visual_claim', 'owner': 'test', 'whilePaused': True}))

    def page(self):
        root, work, packet, graph = self.fixture(with_topo=True)
        image = io.BytesIO(); Image.new('RGB', (100, 100), 'white').save(image, format='PNG')
        sha = blobs.put(image.getvalue()); packet['anchors'][-1]['imageSha256'] = sha
        with connect() as db:
            db.execute('UPDATE pages SET image_blob=%s,width=100,height=100 WHERE id=%s', (sha, packet['anchors'][-1]['pageId']))
            db.execute('UPDATE interpretation_units SET evidence_blob=%s WHERE id=%s', (blobs.put(canonical(packet)), root))
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (root,)).fetchone()
            revision = uid()
            db.execute("INSERT INTO interpretation_revisions(id,interpretation_id,work_id,graph_blob,validation) VALUES(%s,%s,%s,%s,'{}')",
                       (revision, root, work, blobs.put(canonical(graph))))
            db.execute('UPDATE interpretation_units SET revision_id=%s WHERE id=%s', (revision, root))
            row['revision_id'] = revision
        return row, packet, graph

    def extracted(self, component='ocr_text', records=None, error=None):
        row, packet, graph = self.page()
        with connect() as db:
            visual.prepare(db, row, packet)
            job = visual.claim(db, {'owner': 'test', 'whilePaused': True})
            request = {'schemaVersion': 'extraction-component-input.v2', 'component': component,
                       'evidence': job['input']['evidence'], 'input': {}}
            result = {'schemaVersion': 'parser-visual-pipeline.v1', 'snapshots': [
                {'request': request, 'output': output(request, records or [], error=error)}], 'skipped': {}}
            visual.complete(db, {**job, 'output': result})
            extraction = db.execute('SELECT * FROM parser_extractions WHERE interpretation_id=%s', (row['id'],)).fetchone()
        return row, packet, graph, extraction, job, result

    def test_idempotent_request_receipt_hints_and_retrospective_measurement(self):
        row, packet, graph = self.page()
        with connect() as db:
            first = visual.prepare(db, row, packet, retrospective=True)
            self.assertTrue(first['pending']); self.assertEqual(first, visual.prepare(db, row, packet))
            job = visual.claim(db, {'owner': 'test', 'whilePaused': True})
            self.assertIsNone(visual.claim(db, {'owner': 'other', 'whilePaused': True}))
            request = {'schemaVersion': 'extraction-component-input.v2', 'component': 'ocr_text',
                       'evidence': job['input']['evidence'], 'input': {}}
            result = {'schemaVersion': 'parser-visual-pipeline.v1', 'snapshots': [{'request': request,
                'output': output(request, [{'admittedText': 'Visible source'}])}]}
            visual.complete(db, {**job, 'output': result})
            later = visual.prepare(db, row, packet)
            self.assertFalse(later['pending']); self.assertTrue(later['records'])
            self.assertEqual(db.execute('SELECT count(*) n FROM parser_visual_runs WHERE interpretation_id=%s', (row['id'],)).fetchone()['n'], 1)
            metrics = parser_progress.snapshot(db, row['version_id'])
            self.assertEqual(metrics['components'][0]['measurement_mode'], 'retrospective')

    def test_stale_lease_and_wrong_evidence_cannot_commit(self):
        row, packet, graph, extraction, job, result = self.extracted()
        with connect() as db:
            with self.assertRaisesRegex(ValueError, 'stale_lease'): visual.complete(db, {**job, 'output': result})
            db.execute("UPDATE parser_visual_runs SET state='running',lease_owner='new',lease_until=now()+interval '1 minute' WHERE id=%s", (job['runId'],))
            result['snapshots'][0]['output']['evidence'] = {**job['input']['evidence'], 'sourcePageId': uid()}
            with self.assertRaisesRegex(ValueError, 'binding'): visual.complete(db, {**job, 'owner': 'new', 'output': result})

    def test_missing_executor_falls_back_without_accepted_coverage(self):
        row, packet, graph = self.page()
        with connect() as db:
            visual.prepare(db, row, packet)
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            db.execute("""UPDATE parser_visual_runs SET created_at=now()-interval '21 minutes',
                executor_wait_started_at=now()-interval '21 minutes' WHERE interpretation_id=%s""", (row['id'],))
            visual.expire(db)
            self.assertFalse(visual.prepare(db, row, packet)['pending'])
            receipt = db.execute('SELECT u.receipt FROM units u JOIN parser_visual_runs r ON r.unit_id=u.id WHERE r.interpretation_id=%s', (row['id'],)).fetchone()['receipt']
            self.assertFalse(receipt['acceptedCoverage'])

    def test_administrative_pause_preserves_visual_work_and_resume_gets_a_wait_window(self):
        row, packet, graph = self.page()
        with connect() as db:
            visual.prepare(db, row, packet)
            db.execute('UPDATE settings SET paused=true WHERE id=1')
            db.execute("""UPDATE parser_visual_runs SET created_at=now()-interval '1 day',
                executor_wait_started_at=now()-interval '21 minutes' WHERE interpretation_id=%s""", (row['id'],))
            visual.expire(db)
            run = db.execute('SELECT * FROM parser_visual_runs WHERE interpretation_id=%s', (row['id'],)).fetchone()
            self.assertEqual(run['state'], 'queued'); self.assertIsNone(run['executor_wait_started_at'])
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            visual.expire(db)
            run = db.execute('SELECT * FROM parser_visual_runs WHERE id=%s', (run['id'],)).fetchone()
            self.assertEqual(run['state'], 'queued'); self.assertIsNotNone(run['executor_wait_started_at'])
            self.assertIsNone(db.execute('SELECT receipt FROM units WHERE id=%s', (run['unit_id'],)).fetchone()['receipt'])
            self.assertEqual(visual.claim(db, {'owner': 'test'})['runId'], str(run['id']))

    def test_executor_fallback_preserves_a_live_lease(self):
        row, packet, graph = self.page()
        with connect() as db:
            visual.prepare(db, row, packet)
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            job = visual.claim(db, {'owner': 'test'})
            db.execute("UPDATE parser_visual_runs SET executor_wait_started_at=now()-interval '21 minutes' WHERE id=%s", (job['runId'],))
            visual.expire(db)
            self.assertEqual(db.execute('SELECT state FROM parser_visual_runs WHERE id=%s', (job['runId'],)).fetchone()['state'], 'running')
            db.execute("UPDATE parser_visual_runs SET lease_until=now()-interval '1 second' WHERE id=%s", (job['runId'],))
            visual.expire(db)
            self.assertEqual(db.execute('SELECT state FROM parser_visual_runs WHERE id=%s', (job['runId'],)).fetchone()['state'], 'failed')

    def test_visual_upgrade_requires_checkpoint_and_is_restart_safe(self):
        with connect() as db:
            current = controller.active(db)
            args = {'commit': 'c'*40, 'image': 'sha256:'+'d'*64, 'checkpointBlob': blobs.put(canonical({}))}
            with self.assertRaisesRegex(ValueError, 'checkpoint'): controller.visual_upgrade(db, args)
            args['checkpointBlob'] = blobs.put(canonical({'backupVerified': True, 'restoreVerified': True,
                'baseImage': current['image_id'], 'commit': args['commit']}))
            first = controller.visual_upgrade(db, args)
            self.assertEqual(first, controller.visual_upgrade(db, args))

    def test_independent_observation_required_and_verified_miss_creates_job(self):
        row, packet, graph, extraction, job, result = self.extracted()
        with connect() as db:
            identifier = feedback.queue(db, extraction, row)
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            feedback.maintain(db)
            observation = db.execute('SELECT * FROM parser_component_observations WHERE id=%s', (identifier,)).fetchone()
            unit = db.execute('SELECT * FROM units WHERE id=%s', (observation['work_id'],)).fetchone()
            data = {'uncertain': False, 'polarity': 'positive', 'expectationsJson': json.dumps({'mustInclude': [
                {'admittedText': 'Literal source', 'boundingBox': {'x': 0, 'y': 0, 'width': 1, 'height': 1}}],
                'mustNotInclude': [], 'complete': False}), 'reason': 'Synthetic source for state machine test'}
            with self.assertRaisesRegex(ValueError, 'native_receipt'):
                feedback.commit(db, unit, {'observationResult': data, 'responseBlob': blobs.put(canonical(data)), 'provider': {'attemptId': uid()}})
            self.finish(db, unit, data)
            self.assertIsNone(db.execute('SELECT 1 FROM parser_improvement_jobs WHERE extraction_id=%s', (extraction['id'],)).fetchone())
            feedback.maintain(db)
            observation = db.execute('SELECT * FROM parser_component_observations WHERE id=%s', (identifier,)).fetchone()
            unit = db.execute('SELECT * FROM units WHERE id=%s', (observation['work_id'],)).fetchone()
            self.finish(db, unit, {'accepted': True, 'uncertain': False, 'reason': 'Independently checked test source'})
            self.assertEqual(db.execute('SELECT component FROM parser_improvement_jobs WHERE extraction_id=%s', (extraction['id'],)).fetchone()['component'], 'ocr_text')
            self.assertIsNone(controller.claim(db, {'owner': 'test'}))  # No cross-work protected corpus.

    def finish(self, db, unit, data):
        attempt = uid(); blob = blobs.put(canonical(data))
        db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,settings_revision,
            reasoning_settings,prompt_sha256,state,output_blob) VALUES(%s,%s,0,'parser_repair',%s,'test','test',1,'{}',%s,'succeeded',%s)''',
            (attempt, unit['id'], uid(), 'a'*64, blob))
        return feedback.commit(db, unit, {'observationResult': data, 'responseBlob': blob, 'provider': {'attemptId': attempt}})

    def test_provider_waits_preserve_observation_budget_and_three_failures_settle(self):
        row, packet, graph, extraction, job, result = self.extracted()
        with connect() as db:
            identifier = feedback.queue(db, extraction, row)
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            for index in range(3):
                feedback.maintain(db)
                item = db.execute('SELECT * FROM parser_component_observations WHERE id=%s', (identifier,)).fetchone()
                unit = db.execute('SELECT * FROM units WHERE id=%s', (item['work_id'],)).fetchone()
                self.assertFalse(feedback.failed(db, unit, 'agent_auth_revoked'))
                self.assertEqual(item['attempts'], index)
                self.assertTrue(feedback.failed(db, unit, 'agent_invalid_output'))
            self.assertEqual(db.execute('SELECT state FROM parser_component_observations WHERE id=%s', (identifier,)).fetchone()['state'], 'failed')

    def test_uncertain_observation_never_creates_a_learning_fixture(self):
        row, packet, graph, extraction, job, result = self.extracted()
        with connect() as db:
            identifier = feedback.queue(db, extraction, row)
            db.execute('UPDATE settings SET paused=false WHERE id=1'); feedback.maintain(db)
            item = db.execute('SELECT * FROM parser_component_observations WHERE id=%s', (identifier,)).fetchone()
            unit = db.execute('SELECT * FROM units WHERE id=%s', (item['work_id'],)).fetchone()
            self.finish(db, unit, {'uncertain': True, 'polarity': 'positive', 'expectationsJson': '{}', 'reason': 'Illegible'})
            self.assertEqual(db.execute('SELECT state FROM parser_component_observations WHERE id=%s', (identifier,)).fetchone()['state'], 'uncertain')
            self.assertIsNone(db.execute('SELECT 1 FROM parser_assessments WHERE extraction_id=%s', (extraction['id'],)).fetchone())

    def test_image_executor_occupies_the_existing_two_root_admission_limit(self):
        from rockingest_engine import interpretation
        row, packet, graph = self.page()
        with connect() as db:
            db.execute("UPDATE units SET receipt='{}' WHERE input->>'rootId'=%s", (str(row['id']),))
            visual.prepare(db, row, packet)
            another = uid()
            add_unit(db, row['version_id'], 'parser_components', another, {'rootId': another, 'lane': 'advance'})
            with patch.object(interpretation, 'activate') as activate:
                interpretation.admit_fresh(db, row['version_id'])
                activate.assert_not_called()

    def test_qualification_holdout_never_queues_component_training(self):
        row, packet, graph, extraction, job, result = self.extracted()
        with connect() as db:
            source = db.execute('SELECT source_id FROM versions WHERE id=%s', (row['version_id'],)).fetchone()['source_id']
            db.execute("INSERT INTO parser_holdouts(source_id,reason) VALUES(%s,'test')", (source,))
            verified = {'coverage:'+a for a in packet['targets']} | {'claim:grade3','feature:a','feature:b'}
            feedback.observe(db, row, graph, packet, verified)
            self.assertIsNone(db.execute('SELECT 1 FROM parser_component_observations WHERE extraction_id=%s', (extraction['id'],)).fetchone())

    def test_later_parser_output_is_assessed_without_repeating_old_observation_calls(self):
        row, packet, graph, extraction, job, result = self.extracted()
        verified = {'coverage:'+a for a in packet['targets']} | {'claim:grade3','feature:a','feature:b'}
        with connect() as db:
            feedback.observe(db, row, graph, packet, verified)
            feedback.observe(db, row, graph, packet, verified)
            db.execute('''INSERT INTO parser_extractions(id,interpretation_id,version_id,parser_version,parser_code_sha256,
                input_blob,output_blob,candidate_count,component) VALUES(%s,%s,%s,%s,%s,%s,%s,0,'ocr_text')''',
                (uid(), row['id'], row['version_id'], 'worker-heuristic-v29', 'e'*64, extraction['input_blob'], extraction['output_blob']))
            feedback.observe(db, row, graph, packet, verified)
            self.assertEqual(db.execute('''SELECT count(*) n FROM parser_component_observations o JOIN parser_extractions e
                ON e.id=o.extraction_id WHERE e.interpretation_id=%s''', (row['id'],)).fetchone()['n'], 2)

    def test_exact_pixels_are_staged_separately_and_tampering_is_rejected(self):
        from rockingest_engine.parser_evidence_stage import stage
        from climbing_ingest_worker.component_execution import open_crop
        row, packet, graph, extraction, job, result = self.extracted()
        evidence = job['input']['evidence']
        original = blobs.read(evidence['imageSha256'])
        with tempfile.TemporaryDirectory() as directory:
            stage(evidence, directory)
            path = Path(directory)/(evidence['cropSha256']+'.png')
            self.assertEqual(path.read_bytes(), original)
            with open_crop(evidence, directory) as image:self.assertEqual(image.size, (100, 100))
            path.chmod(0o600); path.write_bytes(b'tampered')
            with self.assertRaisesRegex(ValueError, 'changed'):open_crop(evidence, directory)
        self.assertEqual(blobs.read(evidence['imageSha256']), original)

    def test_source_work_binding_requires_an_exact_immutable_receipt(self):
        row, packet, graph = self.page()
        with connect() as db:version = db.execute('SELECT * FROM versions WHERE id=%s', (row['version_id'],)).fetchone()
        evidence = blobs.put(b'Synthetic edition evidence')
        receipt = dict(versionId=str(version['id']), sourceSha256=version['sha256'], sourceWorkId='test-work',
                       editionAssertionId='test-edition', evidenceBlob=evidence, state='verified', basis='test independent checks')
        args = dict(operation='bind_source_context', versionId=str(version['id']), sourceWorkId='test-work',
                    editionAssertionId='test-edition', evidenceBlob=evidence, receiptBlob=blobs.put(canonical(receipt)))
        self.assertTrue(controller.dispatch(args)['bound']); self.assertTrue(controller.dispatch(args)['bound'])
        changed = {**args, 'sourceWorkId': 'another-work'}
        with self.assertRaisesRegex(ValueError, 'invalid'):controller.dispatch(changed)
        changed['receiptBlob'] = blobs.put(canonical({**receipt, 'sourceWorkId': 'another-work'}))
        with self.assertRaisesRegex(ValueError, 'immutable'):controller.dispatch(changed)

    def test_verified_context_executes_separately_from_expectations(self):
        row, packet, graph, extraction, job, result = self.extracted('rating_extraction', error='parser_component_source_context_required')
        with connect() as db:
            identifier = feedback.queue(db, extraction, row, context=True)
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            data = {'uncertain': False, 'inputsJson': json.dumps({'criterion': 'quality', 'filled': [1, 0],
                'direction': 'higher_is_more', 'declaredScale': 'two stars', 'sourceWording': 'stars', 'subjectName': 'Test'}), 'reason': 'Test measurements'}
            for answer in (data, {'accepted': True, 'uncertain': False, 'reason': 'Test independent measurement review'}):
                feedback.maintain(db)
                item = db.execute('SELECT * FROM parser_component_observations WHERE id=%s', (identifier,)).fetchone()
                unit = db.execute('SELECT * FROM units WHERE id=%s', (item['work_id'],)).fetchone()
                self.finish(db, unit, answer)
            next_job = visual.claim(db, {'owner': 'test'})
            self.assertTrue(next_job['input']['onlyComponents'])
            self.assertNotIn('expected', next_job['input'])
            self.assertEqual(next_job['input']['contextReceipt'], identifier)
            self.assertIsNone(db.execute('SELECT 1 FROM parser_assessments WHERE extraction_id=%s', (extraction['id'],)).fetchone())
