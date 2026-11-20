"""Synthetic native recovery fixtures, never source approvals or provider calls."""
import io
import time
import unittest
from unittest.mock import patch

from PIL import Image
from psycopg.types.json import Jsonb

from rockingest_engine import blobs, climb_assets, climb_topos, climb_topo_review as steps
from rockingest_engine import topo_clean_reuse as reuse, topo_cleanup_recovery as recovery
from rockingest_engine.db import add_unit, connect, uid
from test_engine import PersistenceTests as DatabaseFixture, only_source
from test_reviewed_delivery import RevisionTests as SourceFixture


class CleanPhotoReuseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): DatabaseFixture.setUpClass.__func__(cls)
    @classmethod
    def tearDownClass(cls): DatabaseFixture.tearDownClass.__func__(cls)

    def fixture(self, reserved_round=2, escalated=False, discovery_blockers=0):
        f = SourceFixture.fixture(self)
        if discovery_blockers:
            with connect() as db:
                for _ in range(discovery_blockers):
                    add_unit(db, f['version'], 'climb_topo_verify', uid(), {'assetId': 'unrelated-photo'})
        images = []
        for colour in ('gray', 'silver'):
            output = io.BytesIO(); Image.new('RGB', (200, 200), colour).save(output, 'PNG')
            images.append(blobs.put(output.getvalue()))
        original, cleaned = images
        wanted = [{'subjectId': f['subject'], 'points': [{'x': .1, 'y': .2}, {'x': .3, 'y': .4}], 'label': '1'}]
        neighbour = [{**wanted[0], 'subjectId': uid(), 'label': '2'}]
        with connect() as db:
            db.execute("INSERT INTO settings(id,configuration,paused) VALUES(1,'{}',false) ON CONFLICT(id) DO UPDATE SET paused=false")
            asset = climb_assets.remember(db, f['version'], {'imageSha256': original, 'width': 200, 'height': 200}, original)
            root = climb_topos.key(asset, wanted)
            data = {'assetId': asset, 'originalSha256': original, 'imageBlob': original,
                    'subjectIds': [f['subject']], 'sourcePages': [1], 'lines': wanted}
            old_result = {'imageBlob': original, 'imageSha256': original, 'width': 200, 'height': 200,
                          'lines': wanted, 'attempted': True, 'maskOutcome': 'INK_REMOVED'}
            cleanup = add_unit(db, f['version'], 'climb_topo_cleanup', root, data)
            db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s', (Jsonb(old_result), cleanup))
            review_data = steps.input_for({**data, 'cleanupId': str(cleanup), 'result': old_result,
                                          'images': [original, original]}, root)
            review = add_unit(db, f['version'], 'climb_topo_verify', root, review_data)
            failed = {'outcome': 'UNRESOLVED', 'reason': 'Synthetic retained ink', 'linesRegistered': True,
                      'rockPhotograph': True, 'remainingInk': []}
            db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s', (Jsonb(failed), review))
            plan_data = {**review_data, 'repairRound': max(0, reserved_round - 1),
                         steps.KEY: {**review_data[steps.KEY], 'stage': 'ink_regions'}}
            plan = add_unit(db, f['version'], 'climb_topo_verify', uid(), plan_data)
            reserved = {**data, 'cleanupRootKey': root, 'repairRound': reserved_round}
            if escalated: reserved['escalation'] = {'policy': recovery.ESCALATION_POLICY, 'fixture': True}
            pending = add_unit(db, f['version'], 'climb_topo_cleanup', recovery.repair_key(root, reserved_round), reserved)
            # A separate native review accepts pixels for the neighbour's line.
            # The old wanted-line root above already exists when it arrives.
            prior_data = {**data, 'lines': neighbour}
            prior_root = climb_topos.key(asset, neighbour)
            prior_result = {**old_result, 'imageBlob': cleaned, 'imageSha256': cleaned, 'lines': neighbour}
            prior_cleanup = add_unit(db, f['version'], 'climb_topo_cleanup', prior_root, prior_data)
            db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s', (Jsonb(prior_result), prior_cleanup))
            prior = add_unit(db, f['version'], 'climb_topo_verify', prior_root,
                            steps.input_for({**prior_data, 'cleanupId': str(prior_cleanup), 'result': prior_result,
                                             'images': [original, cleaned]}, prior_root))
            prior = db.execute('SELECT * FROM units WHERE id=%s', (prior,)).fetchone()
            climb_topos.commit(db, prior, self.verdict())
            from rockingest_engine import climb_requirements
            proof = db.execute('SELECT receipt FROM units WHERE id=%s', (prior['id'],)).fetchone()['receipt']
            requirement = climb_requirements.require(db, f['version'], 'photo:' + asset, 'photo-preparation',
                {'assetId': asset, 'lines': neighbour, 'displayPolicy': climb_topos.DISPLAY_POLICY})
            climb_requirements.finish(db, requirement['id'], 'verified', receipt={'preparation': proof['preparation']})
        values = [{'assetId': asset, 'kind': 'PHOTO', 'subjectId': f['subject'], 'sourcePages': [1],
                   'photographEstablished': True, 'drawings': [{'points': wanted[0]['points'], 'label': '1'}]}]
        return {**f, 'asset': asset, 'root': root, 'data': data, 'cleanup': cleanup, 'oldResult': old_result,
                'review': review, 'oldReview': failed, 'plan': plan, 'pending': pending,
                'proof': str(prior['id']), 'cleaned': cleaned, 'values': values, 'reserved': reserved}

    def verdict(self):
        return {'outcome': 'CLEANED', 'reason': 'Synthetic independent whole-photo check',
                'linesRegistered': True, 'rockPhotograph': True, 'provider': {'fixture': True}}

    def recovered(self, db, f):
        return db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_topo_cleanup' AND input_key=%s",
                          (f['version'], reuse.key(f['root']))).fetchone()

    def test_already_completed_root_replans_pending_children_once_without_resetting_budget(self):
        f = self.fixture(reserved_round=3, escalated=True)
        with connect() as db:
            climb_topos.plan(db, f['version'], f['values'])
            climb_topos.plan(db, f['version'], f['values'])
            new = self.recovered(db, f)
            self.assertEqual(new['input']['reusePreparationId'], f['proof'])
            self.assertEqual(new['input']['repairRound'], 3)
            self.assertEqual(new['input']['escalation'], f['reserved']['escalation'])
            self.assertEqual(new['input']['lines'], f['data']['lines'])
            self.assertEqual(new['input']['imageBlob'], f['data']['imageBlob'])
            self.assertIsNone(new['receipt'])
            for identifier, receipt in ((f['cleanup'], f['oldResult']), (f['review'], f['oldReview'])):
                self.assertEqual(db.execute('SELECT receipt FROM units WHERE id=%s', (identifier,)).fetchone()['receipt'], receipt)
            self.assertEqual(db.execute('SELECT input FROM units WHERE id=%s', (f['cleanup'],)).fetchone()['input'], f['data'])
            for identifier in (f['plan'], f['pending']):
                retired = db.execute('SELECT receipt FROM units WHERE id=%s', (identifier,)).fetchone()['receipt']
                self.assertFalse(retired['acceptedCoverage'])
                self.assertEqual(retired['replannedCleanPhoto'], str(new['id']))
            self.assertEqual(db.execute("SELECT count(*) n FROM audit WHERE action='topo.clean_pixels_replanned' AND resource_id=%s", (f['cleanup'],)).fetchone()['n'], 1)
            self.assertEqual(climb_topos.prepared(db, f['version'], f['values']), {})

    def test_reuse_runs_without_painting_but_new_lines_wait_for_independent_verification(self):
        f = self.fixture()
        with connect() as db:
            self.assertTrue(reuse.recover(db, f['version'], f['root']))
            new = self.recovered(db, f)
        # Only the recovered unit is admitted; the lane passes any other version (it no longer stops at the first).
        admitted = iter([new])
        with patch('rockingest_engine.climb_work_order.preparation', side_effect=lambda *a: next(admitted, None)), \
             patch('rockingest_engine.climb_work_order.record_admission'), \
             patch.object(climb_topos, 'clean', side_effect=AssertionError('Known clean pixels must not be repainted')):
            climb_topos.work(None, time.monotonic() + 30)
        with connect() as db:
            completed = db.execute('SELECT receipt FROM units WHERE id=%s', (new['id'],)).fetchone()['receipt']
            self.assertEqual(completed['imageBlob'], f['cleaned'])
            self.assertEqual(completed['reusedVerificationId'], f['proof'])
            self.assertEqual(completed['lines'], f['data']['lines'])
            self.assertEqual(climb_topos.prepared(db, f['version'], f['values']), {})
            verification = db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_topo_verify' AND input_key=%s", (f['version'], new['input_key'])).fetchone()
            climb_topos.commit(db, verification, self.verdict())
            ready = climb_topos.prepared(db, f['version'], f['values'])[f['asset']]
            self.assertEqual(ready['preparation']['verificationId'], str(verification['id']))
            self.assertEqual(ready['preparation']['outputSha256'], f['cleaned'])

    def test_original_sha_asset_and_version_binding_cannot_retire_unrelated_work(self):
        for field, value in (('originalSha256', 'f' * 64), ('assetId', uid())):
            with self.subTest(field=field):
                f = self.fixture()
                with connect() as db:
                    db.execute('UPDATE units SET input=jsonb_set(input,%s,%s) WHERE id=%s', ([field], Jsonb(value), f['proof']))
                    self.assertFalse(reuse.recover(db, f['version'], f['root']))
                    self.assertIsNone(self.recovered(db, f))
                    self.assertIsNone(db.execute('SELECT receipt FROM units WHERE id=%s', (f['plan'],)).fetchone()['receipt'])
                    db.rollback()
        f, other = self.fixture(), self.fixture()
        with connect() as db:
            db.execute('UPDATE units SET version_id=%s WHERE id=%s', (other['version'], f['proof']))
            self.assertFalse(reuse.recover(db, f['version'], f['root']))
            self.assertIsNone(self.recovered(db, f))
            db.rollback()

    def test_active_or_retained_successful_calls_are_not_replanned(self):
        for state in ('running', 'succeeded'):
            with self.subTest(state=state):
                f = self.fixture()
                with connect() as db:
                    db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,
                        settings_revision,reasoning_settings,prompt_sha256,state,selection)
                        VALUES(%s,%s,0,'topo_verification',%s,'openai','synthetic',1,'{}',%s,%s,'{}')''',
                        (uid(), f['plan'], uid(), 'a' * 64, state))
                    self.assertIsNone(reuse.recover(db, f['version'], f['root']))
                    self.assertIsNone(self.recovered(db, f))
                    self.assertIsNone(db.execute('SELECT receipt FROM units WHERE id=%s', (f['plan'],)).fetchone()['receipt'])
                    db.rollback()
        f = self.fixture()
        with connect() as db:
            db.execute('UPDATE units SET workflow_id=%s WHERE id=%s', ('unit:' + str(f['plan']) + ':0', f['plan']))
            self.assertIsNone(reuse.recover(db, f['version'], f['root']))
            self.assertIsNone(self.recovered(db, f))
            db.rollback()

    def test_cleanup_session_lock_prevents_replanning_an_image_being_painted(self):
        f = self.fixture()
        with connect() as painter:
            painter.autocommit = True
            painter.execute("SELECT pg_advisory_lock(hashtextextended('climb-topo-cleanup',0))")
            try:
                with connect() as db:
                    self.assertIsNone(reuse.recover(db, f['version'], f['root']))
                    self.assertIsNone(self.recovered(db, f))
            finally:
                painter.execute("SELECT pg_advisory_unlock(hashtextextended('climb-topo-cleanup',0))")

    def test_a_rejected_reused_result_gets_an_actual_bounded_repair(self):
        f = self.fixture(reserved_round=1)
        with connect() as db:
            reuse.recover(db, f['version'], f['root'])
            new = self.recovered(db, f)
            synthetic = {**new, 'input': {**new['input'], 'result': {'lineTracingRecipe': 'synthetic'}}}
            verdict = {**self.verdict(), 'outcome': 'UNRESOLVED', 'remainingInk': [{'reason': 'Synthetic small ink mark',
                'points': [{'x': .1, 'y': .1}, {'x': .15, 'y': .1}, {'x': .15, 'y': .15}, {'x': .1, 'y': .15}]}]}
            self.assertEqual(recovery.queue(db, synthetic, verdict), 'queued')
            repair = db.execute("SELECT input FROM units WHERE version_id=%s AND kind='climb_topo_cleanup' AND input_key=%s",
                                (f['version'], recovery.repair_key(f['root'], 2))).fetchone()['input']
            self.assertNotIn('reusePreparationId', repair)
            self.assertEqual(repair['repairRound'], 2)
            self.assertEqual(repair['repairRegions'], verdict['remainingInk'])

    def test_automatic_sweep_finds_old_roots_after_a_late_clean_proof(self):
        f = self.fixture()
        with only_source(f['source']), patch.object(reuse, '_swept', [float('-inf')]), patch.object(reuse, '_after_ordinal', [0]):
            with connect() as db:
                self.assertEqual(reuse.sweep(db, clock=lambda: 1000), 1)
                self.assertEqual(reuse.sweep(db, clock=lambda: 1001), 0)
                self.assertEqual(reuse.sweep(db, clock=lambda: 1061), 0)
                self.assertIsNotNone(self.recovered(db, f))

    def test_failed_and_partial_paid_reply_evidence_survives_supersession(self):
        for state in ('failed', 'partial'):
            with self.subTest(state=state):
                f = self.fixture()
                raw = blobs.put(b'Synthetic retained paid reply; not an accepted result')
                attempt = uid()
                with connect() as db:
                    db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,
                        settings_revision,reasoning_settings,prompt_sha256,state,selection,raw_output_blob)
                        VALUES(%s,%s,0,'topo_verification',%s,'openai','synthetic',1,'{}',%s,%s,'{}',%s)''',
                        (attempt, f['plan'], uid(), 'a' * 64, state, raw))
                    db.execute('UPDATE units SET workflow_id=%s WHERE id=%s', ('retry:' + str(f['plan']) + ':1', f['plan']))
                    before = db.execute('SELECT * FROM agent_attempts WHERE id=%s', (attempt,)).fetchone()
                    original = db.execute('SELECT input FROM units WHERE id=%s', (f['plan'],)).fetchone()['input']
                    self.assertTrue(reuse.recover(db, f['version'], f['root']))
                    self.assertEqual(db.execute('SELECT * FROM agent_attempts WHERE id=%s', (attempt,)).fetchone(), before)
                    after = db.execute('SELECT input,receipt FROM units WHERE id=%s', (f['plan'],)).fetchone()
                    self.assertEqual(after['input'], original)
                    self.assertFalse(after['receipt']['acceptedCoverage'])
                    self.assertEqual(blobs.read(raw), b'Synthetic retained paid reply; not an accepted result')

    def test_sweep_advances_past_a_full_bounded_page_of_unrelated_photo_jobs(self):
        f = self.fixture(discovery_blockers=64)
        with only_source(f['source']), patch.object(reuse, '_swept', [float('-inf')]), patch.object(reuse, '_after_ordinal', [0]):
            with connect() as db:
                self.assertEqual(reuse.sweep(db, clock=lambda: 1000), 0)
                self.assertGreater(reuse._after_ordinal[0], 0)
                self.assertIsNone(self.recovered(db, f))
            with connect() as db:
                self.assertEqual(reuse.sweep(db, clock=lambda: 1061), 1)
                self.assertIsNotNone(self.recovered(db, f))

    def test_bound_registration_cannot_be_shadowed_by_an_inherited_reuse_directive(self):
        from rockingest_engine import topo_line_registration as registration
        f = self.fixture()
        with connect() as db:
            unit = db.execute('SELECT * FROM units WHERE id=%s', (f['review'],)).fetchone()
            cleaned = db.execute('SELECT * FROM units WHERE id=%s', (f['cleanup'],)).fetchone()
        unit['input'] = {**unit['input'], 'reusePreparationId': f['proof'], 'repairRound': 2}
        registered = registration.input_for(unit, cleaned, f['root'])
        self.assertNotIn('reusePreparationId', registered)
        self.assertEqual(registered['repairRound'], 2)
        self.assertEqual(registered['sourceLineRegistration']['verificationId'], str(unit['id']))

    def test_sweep_passes_four_busy_roots_and_wraps_to_revisit_them(self):
        fixtures = [self.fixture() for _ in range(5)]
        sources = [f['source'] for f in fixtures]
        with connect() as db:
            retired = [r['id'] for r in db.execute('UPDATE sources SET retired_at=now() WHERE retired_at IS NULL AND NOT(id=ANY(%s::uuid[])) RETURNING id', (sources,)).fetchall()]
            for f in fixtures[:4]:
                db.execute('UPDATE units SET workflow_id=%s WHERE id=%s', ('unit:' + str(f['plan']) + ':0', f['plan']))
        try:
            with patch.object(reuse, '_swept', [float('-inf')]), patch.object(reuse, '_after_ordinal', [0]):
                with connect() as db:
                    self.assertEqual(reuse.sweep(db, clock=lambda: 1000), 0)
                    self.assertIsNone(self.recovered(db, fixtures[4]))
                with connect() as db:
                    self.assertEqual(reuse.sweep(db, clock=lambda: 1061), 1)
                    self.assertIsNotNone(self.recovered(db, fixtures[4]))
                with connect() as db:
                    db.execute('UPDATE units SET workflow_id=NULL WHERE id=%s', (fixtures[0]['plan'],))
                    # The bounded cursor first visits the newly queued reuse
                    # job at the tail; its marker keeps it ineligible.
                    self.assertEqual(reuse.sweep(db, clock=lambda: 1122), 0)
                    self.assertEqual(reuse.sweep(db, clock=lambda: 1183), 1)
                    self.assertIsNotNone(self.recovered(db, fixtures[0]))
        finally:
            with connect() as db:
                db.execute('UPDATE sources SET retired_at=NULL WHERE id=ANY(%s::uuid[])', (retired,))
