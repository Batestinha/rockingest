"""Synthetic topo recovery: no provider calls and no source acceptance fixtures."""
import copy
import io
import unittest
from unittest.mock import patch

import jsonschema
from PIL import Image
from psycopg.types.json import Jsonb

from rockingest_engine import blobs, climb_assets, climb_topos, climb_topo_review as steps
from rockingest_engine import topo_cleanup_recovery as recovery
from rockingest_engine.db import add_unit, connect, uid
from test_engine import PersistenceTests as DatabaseFixture
from test_reviewed_delivery import RevisionTests as SourceFixture

FABLE = {'provider': 'anthropic', 'accessType': 'subscription', 'endpoint': None, 'model': 'claude-fable-5-2',
         'reasoningSettings': {}, 'accountPreferences': []}


class TopoReviewStepsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): DatabaseFixture.setUpClass.__func__(cls)
    @classmethod
    def tearDownClass(cls): DatabaseFixture.tearDownClass.__func__(cls)

    def fixture(self, staged=False):
        f = SourceFixture.fixture(self)
        image = io.BytesIO(); Image.new('RGB', (200, 200), 'gray').save(image, 'PNG')
        blob = blobs.put(image.getvalue())
        cleaned = {'imageBlob': blob, 'imageSha256': blob, 'width': 200, 'height': 200,
                   'lines': [], 'attempted': True, 'maskOutcome': 'INK_REMOVED'}
        with connect() as db:
            asset = climb_assets.remember(db, f['version'],
                {'imageSha256': blob, 'width': 200, 'height': 200}, blob)
            root = climb_topos.key(asset, [])
            data = {'assetId': asset, 'originalSha256': blob, 'imageBlob': blob,
                    'subjectIds': [f['subject']], 'sourcePages': [1], 'lines': []}
            cleanup = add_unit(db, f['version'], 'climb_topo_cleanup', root, data)
            db.execute('UPDATE units SET receipt=%s WHERE id=%s', (Jsonb(cleaned), cleanup))
            data.update(cleanupId=str(cleanup), result=cleaned, images=[blob, blob])
            if staged: data = steps.input_for(data, root)
            identifier = add_unit(db, f['version'], 'climb_topo_verify', root, data)
            unit = db.execute('SELECT * FROM units WHERE id=%s', (identifier,)).fetchone()
        values = [{'assetId': asset, 'kind': 'PHOTO', 'subjectId': f['subject'],
                   'sourcePages': [1], 'photographEstablished': True, 'drawings': []}]
        return f, unit, values

    def incomplete(self, unit, state='partial'):
        attempt = uid(); raw = blobs.put(b'Unverified partial observation: a white label remains.')
        with connect() as db:
            db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,
                settings_revision,reasoning_settings,prompt_sha256,state,selection,raw_output_blob)
                VALUES(%s,%s,0,'topo_verification',%s,'openai','fixture',1,'{}',%s,%s,'{}',%s)''',
                (attempt, unit['id'], uid(), 'a'*64, state, raw))
            db.execute("UPDATE units SET attempt=42,error_code='provider_output_incomplete',workflow_id=%s,retry_at=now()+interval '1 hour' WHERE id=%s",
                       ('retry:'+str(unit['id'])+':42', unit['id']))
        return attempt

    def test_preserving_an_annotated_original_never_completes_display_preparation(self):
        f, unit, values = self.fixture(staged=True)
        with connect() as db:
            climb_topos.commit(db, unit, self.verdict('ORIGINAL_PRESERVED'))
            saved = db.execute('SELECT receipt,error_code FROM units WHERE id=%s', (unit['id'],)).fetchone()
            self.assertNotIn('preparation', saved['receipt'])
            self.assertEqual(saved['error_code'], 'topo_verification_unresolved')
            self.assertIsNone(climb_topos.reusable(db, f['version'], values[0]['assetId']))
            self.assertEqual(climb_topos.prepared(db, f['version'], values), {})

    def test_historical_preparation_without_an_outcome_is_not_reused_or_displayed(self):
        f, unit, values = self.fixture(staged=True)
        invalid = {'assetId': values[0]['assetId'], 'lines': [],
                   'preparation': {'originalSha256': unit['input']['originalSha256']}}
        with connect() as db:
            db.execute('UPDATE units SET receipt=%s WHERE id=%s', (Jsonb(invalid), unit['id']))
            self.assertIsNone(climb_topos.reusable(db, f['version'], values[0]['assetId']))
            self.assertEqual(climb_topos.prepared(db, f['version'], values), {})

    def test_a_recent_seal_cannot_publish_an_old_preserved_original(self):
        from unittest.mock import MagicMock
        from rockingest_engine import climb_assembly
        from rockingest_engine.fact_revisions import wire_digest
        payload = {'operation': 'UPSERT', 'records': [{'fields': {'media': [
            {'preparation': {'outcome': 'ORIGINAL_PRESERVED'}}]}}]}
        sha = wire_digest(payload)
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = {'state': 'pending', 'payload': payload, 'payload_sha256': sha}
        with patch.object(climb_assembly, 'snapshot', side_effect=AssertionError('Reject before seal reuse or owner lookup')):
            with self.assertRaisesRegex(ValueError, 'climb_evidence_changed'):
                climb_assembly.proof(db, {'schemaVersion': 1, 'contract': 'rocksuite.climb-seal.request.v1',
                    'idempotencyKey': uid(), 'payloadSha256': sha})

    def test_a_genuinely_clean_original_remains_a_valid_display_photo(self):
        f, unit, values = self.fixture(staged=True)
        with connect() as db:
            climb_topos.commit(db, unit, self.verdict('ALREADY_CLEAN'))
            ready = climb_topos.prepared(db, f['version'], values)[values[0]['assetId']]
            self.assertEqual(ready['preparation']['outputSha256'], unit['input']['originalSha256'])

    def test_old_preservation_is_replanned_once_without_reusing_it_or_resetting_rounds(self):
        from rockingest_engine import topo_pixel_cleanup as pixels
        f, unit, values = self.fixture()
        data = {**unit['input'], 'repairRound': recovery.MAX_ROUNDS}
        original = {**self.verdict('ORIGINAL_PRESERVED'), 'assetId': values[0]['assetId'], 'lines': [],
                    'preparation': {'outcome': 'ORIGINAL_PRESERVED', 'originalSha256': data['originalSha256']}}
        with connect() as db:
            db.execute('UPDATE units SET input=%s,receipt=%s WHERE id=%s', (Jsonb(data), Jsonb(original), unit['id']))
            self.assertEqual(climb_topos.prepared(db, f['version'], values), {})
            climb_topos.plan(db, f['version'], values)
            climb_topos.plan(db, f['version'], values)
            repairs = db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_topo_cleanup' AND input_key=%s",
                (f['version'], pixels.key(unit['input_key'], recovery.MAX_ROUNDS))).fetchall()
            self.assertEqual(len(repairs), 1)
            retry = repairs[0]['input']
            self.assertEqual(retry['imageBlob'], data['imageBlob'])
            self.assertEqual(retry['lines'], data['lines'])
            self.assertEqual(retry['repairRound'], recovery.MAX_ROUNDS)
            self.assertEqual(retry['previousVerificationId'], str(unit['id']))
            self.assertNotIn('reusePreparationId', retry)
            self.assertNotIn('result', retry)
            self.assertEqual(db.execute('SELECT receipt FROM units WHERE id=%s', (unit['id'],)).fetchone()['receipt'], original)
            self.assertEqual(climb_topos.prepared(db, f['version'], values), {})
            self.assertIn(repairs[0]['input_key'], steps.keys(unit['input_key']))

    def test_a_current_renderer_failure_is_not_retried_or_accepted_as_preservation(self):
        from rockingest_engine import topo_pixel_cleanup as pixels
        f, unit, values = self.fixture(staged=True)
        data = copy.deepcopy(unit['input']); data['result']['pixelCleanupRecipe'] = pixels.PAINT_RECIPE
        with connect() as db:
            db.execute('UPDATE units SET receipt=%s WHERE id=%s', (Jsonb(data['result']), data['cleanupId']))
            db.execute('UPDATE units SET input=%s WHERE id=%s', (Jsonb(data), unit['id']))
            climb_topos.commit(db, {**unit, 'input': data}, self.verdict('ORIGINAL_PRESERVED'))
            self.assertIsNone(pixels.recover(db, f['version'], unit['input_key']))
            self.assertEqual(climb_topos.prepared(db, f['version'], values), {})

    def verdict(self, outcome='UNRESOLVED'):
        return {'outcome': outcome, 'reason': 'Synthetic visible white label remains' if outcome == 'UNRESOLVED' else 'Synthetic clean result',
                'linesRegistered': True, 'rockPhotograph': True, 'provider': {'attemptId': uid()}}

    def escalation_route(self, primary):
        """Choose (or clear) the topo escalation model for this test only."""
        with connect() as db:
            row = db.execute('SELECT configuration FROM settings WHERE id=1').fetchone()
            saved = row['configuration'] if row else None
            config = copy.deepcopy(saved) if saved else {}
            config.setdefault('routing', {'version': 3, 'preferredAccountId': None, 'tasks': {}})
            config['routing'].setdefault('tasks', {})['topo_escalation'] = {'primary': primary, 'fallbacks': []}
            db.execute('''INSERT INTO settings(id,configuration) VALUES(1,%s)
                ON CONFLICT(id) DO UPDATE SET configuration=excluded.configuration''', (Jsonb(config),))
        def restore():
            with connect() as db:
                if saved is None: db.execute('DELETE FROM settings WHERE id=1')
                else: db.execute('UPDATE settings SET configuration=%s WHERE id=1', (Jsonb(saved),))
        self.addCleanup(restore)

    def spent(self, unit):
        data = {**unit['input'], 'repairRound': recovery.MAX_ROUNDS}
        with connect() as db:
            db.execute('UPDATE units SET input=%s WHERE id=%s', (Jsonb(data), unit['id']))
        return {**unit, 'input': data}

    def test_a_spent_photo_keeps_waiting_until_an_escalation_model_is_chosen(self):
        _, unit, _ = self.fixture(staged=True)
        self.escalation_route(None)
        unit = self.spent(unit)
        key = recovery.escalation_key(unit['input_key'], recovery.MAX_ROUNDS)
        with connect() as db:
            climb_topos.commit(db, unit, self.verdict())
            receipt = db.execute('SELECT receipt FROM units WHERE id=%s', (unit['id'],)).fetchone()['receipt']
            self.assertEqual(receipt['repairStatus'], 'budget_exhausted')
            recovery._swept[0] = float('-inf')
            self.assertEqual(recovery.sweep(db), 0)
            self.assertIsNone(db.execute('SELECT 1 FROM units WHERE version_id=%s AND input_key=%s',
                                         (unit['version_id'], key)).fetchone())
        # Choosing a model later escalates the retained spent verdict once.
        # (Other tests' spent photos share this database, so count only this one.)
        self.escalation_route(FABLE)
        escalations = lambda db: db.execute("SELECT count(*) n FROM units WHERE version_id=%s AND kind='climb_topo_verify' AND input_key=%s",
                                            (unit['version_id'], key)).fetchone()['n']
        with connect() as db:
            recovery._swept[0] = float('-inf')
            self.assertGreaterEqual(recovery.sweep(db, clock=lambda: 0.0), 1)
            self.assertEqual(escalations(db), 1)
            self.assertEqual(recovery.sweep(db, clock=lambda: 1.0), 0, 'Sweeps are rate limited')
            recovery._swept[0] = float('-inf')
            self.assertEqual(recovery.sweep(db), 0, 'Escalated reviews supersede the spent verdicts')
            self.assertEqual(escalations(db), 1)
            escalated = db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_topo_verify' AND input_key=%s",
                                   (unit['version_id'], key)).fetchone()
            self.assertEqual(escalated['input']['escalation']['fromVerificationId'], str(unit['id']))
            self.assertEqual(db.execute('SELECT receipt FROM units WHERE id=%s', (unit['id'],)).fetchone()['receipt'], receipt,
                             'The spent verdict stays immutable')

    def connections(self, items):
        """Replace the configured accounts; escalation_route() restores the whole configuration."""
        with connect() as db:
            db.execute("UPDATE settings SET configuration=jsonb_set(configuration,'{connections}',%s) WHERE id=1", (Jsonb(items),))

    def test_an_escalated_review_no_account_can_take_waits_without_polling_until_one_returns(self):
        _, unit, _ = self.fixture(staged=True)
        self.escalation_route(FABLE)
        unit = self.spent(unit)
        key = recovery.escalation_key(unit['input_key'], recovery.MAX_ROUNDS)
        self.connections([])
        state = lambda db, i: db.execute("""SELECT error_code,workflow_id,retry_at>now()+interval '29 days' parked
            FROM units WHERE id=%s""", (i,)).fetchone()
        with connect() as db:
            climb_topos.commit(db, unit, self.verdict())
            review = db.execute('SELECT * FROM units WHERE version_id=%s AND input_key=%s', (unit['version_id'], key)).fetchone()
            self.assertFalse(recovery.escalation_available(db))
            self.assertFalse(recovery.park_escalation(db, unit, 'provider_account_unavailable'), 'only escalated reviews park')
            self.assertFalse(recovery.park_escalation(db, review, 'provider_rate_limited'), 'a rate limit is ordinary waiting')
            self.assertTrue(recovery.park_escalation(db, review, 'provider_account_unavailable'))
            self.assertEqual(dict(state(db, review['id'])), {'error_code': recovery.PARKED, 'workflow_id': None, 'parked': True})
            recovery._swept[0] = float('-inf'); recovery.sweep(db)
            self.assertTrue(state(db, review['id'])['parked'], 'no account yet: it stays parked')
        self.connections([{'id': str(uid()), 'enabled': True, 'credential_file': '/run/test-credential', 'provider': 'anthropic',
                           'access_type': 'subscription', 'endpoint': None}])
        with connect() as db:
            self.assertTrue(recovery.escalation_available(db))
            self.assertFalse(recovery.park_escalation(db, review, 'provider_account_unavailable'),
                             'with an enabled account the route is only busy')
            recovery._swept[0] = float('-inf')
            with patch('rockingest_engine.climb_execution.hand_off') as handed:
                recovery.sweep(db)
            woken = state(db, review['id'])
            self.assertEqual((woken['error_code'], woken['parked']), (recovery.PARKED, None))
            handed.assert_any_call(str(unit['version_id']))

    def test_the_chosen_model_reviews_the_same_cleanup_and_gets_bounded_rounds_of_its_own(self):
        f, unit, values = self.fixture(staged=True)
        self.escalation_route(FABLE)
        unit = self.spent(unit)
        key = recovery.escalation_key(unit['input_key'], recovery.MAX_ROUNDS)
        with connect() as db:
            climb_topos.commit(db, unit, self.verdict())
            receipt = db.execute('SELECT receipt FROM units WHERE id=%s', (unit['id'],)).fetchone()['receipt']
            self.assertEqual(receipt['repairStatus'], 'escalation_queued')
            review = db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_topo_verify' AND input_key=%s",
                                (f['version'], key)).fetchone()
            for name in ('cleanupId', 'result', 'images', 'originalSha256', 'lines', 'assetId', 'repairRound'):
                self.assertEqual(review['input'][name], unit['input'][name], name)
            self.assertEqual(review['input']['topoVerification']['stage'], 'review')
            self.assertEqual(recovery.escalate(db, unit), 'escalation_queued')
            self.assertEqual(db.execute('SELECT count(*) n FROM units WHERE version_id=%s AND input_key=%s',
                                        (f['version'], key)).fetchone()['n'], 1)
            self.assertEqual(db.execute("SELECT count(*) n FROM audit WHERE action='topo.verification_escalated' AND resource_id=%s",
                                        (unit['id'],)).fetchone()['n'], 1)
            self.assertEqual(climb_topos.prepared(db, f['version'], values), {}, 'Escalating accepts nothing')
        def respond(*args, **kwargs):
            return {'output': {k: v for k, v in self.verdict().items() if k != 'provider'}, 'provider': {'attemptId': uid()}}
        with patch('rockingest_engine.provider.invoke', side_effect=respond) as native:
            climb_topos.perform(review)
        self.assertEqual(native.call_args.args[0], 'topo_escalation')
        self.assertIs(native.call_args.kwargs['quality_first'], True)
        self.assertEqual(native.call_args.kwargs['image_blobs'], unit['input']['images'])
        with connect() as db:
            # Its own unresolved verdict plans escalated localization past the ordinary budget.
            located = steps.localize(db, review, self.verdict())
            self.assertIsNotNone(located)
            self.assertTrue(recovery.escalated(db.execute('SELECT input FROM units WHERE id=%s', (located,)).fetchone()['input']))
            db.rollback()
        with connect() as db:
            # An accepted escalated review is the photo's preparation.
            climb_topos.commit(db, review, self.verdict('CLEANED'))
            accepted = climb_topos.prepared(db, f['version'], values)[unit['input']['assetId']]
            self.assertEqual(accepted['preparation']['verificationId'], str(review['id']))
            db.rollback()

    def test_exhausted_corrective_passes_do_not_buy_another_unused_localization(self):
        _, unit, _ = self.fixture(staged=True)
        unit['input']['repairRound'] = recovery.MAX_ROUNDS
        with patch.object(steps, 'add_unit') as add:
            self.assertIsNone(steps.localize(None, unit, self.verdict()))
            add.assert_not_called()

    def test_old_margin_is_recomputed_once_without_resetting_repairs_or_accepting_it(self):
        self.assertTrue(callable(getattr(recovery, 'recover_mask', None)),
                        'An old technical renderer failure needs bounded recipe recovery')
        f, original, values = self.fixture(staged=True)
        from test_topo_cleanup_recovery import region
        with connect() as db:
            root = original['input_key']; base = recovery.repair_key(root, recovery.MAX_ROUNDS)
            data = {k: copy.deepcopy(v) for k, v in original['input'].items()
                    if k not in ('result', 'cleanupId', 'images', 'topoVerification')}
            data.update(cleanupRootKey=root, repairRound=recovery.MAX_ROUNDS,
                        repairRecipe=recovery.RECIPE, repairRegions=[region()])
            cleanup = add_unit(db, f['version'], 'climb_topo_cleanup', base, data)
            result = original['input']['result']
            db.execute('UPDATE units SET receipt=%s WHERE id=%s', (Jsonb(result), cleanup))
            data = steps.input_for({**data, 'cleanupId': str(cleanup), 'result': result,
                                    'images': original['input']['images']}, root, base)
            old_id = add_unit(db, f['version'], 'climb_topo_verify', steps.step_key(base, 'review'), data)
            db.execute('UPDATE units SET receipt=%s WHERE id=%s', (Jsonb(self.verdict()), old_id))
            old = db.execute('SELECT * FROM units WHERE id=%s', (old_id,)).fetchone()
            recovery.recover_mask(db, f['version'], root)
            recovery.recover_mask(db, f['version'], root)
            fresh = db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_topo_cleanup' AND input_key=%s",
                               (f['version'], recovery.mask_key(root, recovery.MAX_ROUNDS))).fetchone()
            self.assertIsNotNone(fresh)
            self.assertIsNone(fresh['receipt'])
            for key in ('repairRound', 'repairRegions', 'imageBlob', 'originalSha256', 'assetId', 'lines'):
                self.assertEqual(fresh['input'][key], data[key])
            self.assertEqual(fresh['input']['previousVerificationId'], str(old_id))
            self.assertEqual(fresh['input']['repairMaskRecipe'], recovery.MASK_RECIPE)
            self.assertNotIn('result', fresh['input']); self.assertNotIn('topoVerification', fresh['input'])
            self.assertEqual(db.execute('SELECT * FROM units WHERE id=%s', (old_id,)).fetchone(), old)
            self.assertEqual(climb_topos.prepared(db, f['version'], values), {})
            self.assertEqual(db.execute("SELECT count(*) n FROM units WHERE version_id=%s AND kind='climb_topo_cleanup'", (f['version'],)).fetchone()['n'], 3)
            # No third corrective pass and no replay of the new renderer.
            current = steps.input_for({**fresh['input'], 'cleanupId': str(fresh['id']),
                'result': {**result, 'repairMaskRecipe': recovery.MASK_RECIPE},
                'images': data['images']}, root, fresh['input_key'])
            identifier = add_unit(db, f['version'], 'climb_topo_verify',
                                  steps.step_key(fresh['input_key'], 'review'), current)
            db.execute('UPDATE units SET receipt=%s WHERE id=%s', (Jsonb(self.verdict()), identifier))
            with patch.object(recovery, 'add_unit') as add:
                recovery.recover_mask(db, f['version'], root)
                add.assert_not_called()
                row = db.execute('SELECT * FROM units WHERE id=%s', (identifier,)).fetchone()
                self.assertEqual(recovery.queue(db, row, {**self.verdict(), 'remainingInk': [region()]}), 'budget_exhausted')
                add.assert_not_called()
            self.assertEqual(climb_topos.prepared(db, f['version'], values), {})

    def legacy_localization(self, db, unit):
        """Retain the deployed v1 ink shape while new work uses small regions."""
        data=unit['input'];result=self.verdict()
        identifier=add_unit(db,unit['version_id'],'climb_topo_verify',
            steps.step_key(data[steps.KEY]['baseKey'],'ink'),{**data,steps.KEY:{
                'policy':steps.POLICY,'stage':'ink','rootKey':data[steps.KEY]['rootKey'],
                'baseKey':data[steps.KEY]['baseKey'],'reviewId':str(unit['id']),'finding':result['reason']}})
        with patch.object(steps,'localize',return_value=str(identifier)):
            climb_topos.commit(db,unit,result)
        return db.execute('SELECT * FROM units WHERE id=%s',(identifier,)).fetchone()

    def test_partial_legacy_verification_becomes_one_real_native_step_not_endless_replay(self):
        f, unit, values = self.fixture(); attempt = self.incomplete(unit)
        with connect() as db:
            previous = db.execute('SELECT * FROM units WHERE id=%s', (unit['id'],)).fetchone()
            paid = db.execute('SELECT * FROM agent_attempts WHERE id=%s', (attempt,)).fetchone()
            climb_topos.plan(db, f['version'], values)
            old = db.execute('SELECT * FROM units WHERE id=%s', (unit['id'],)).fetchone()
            self.assertIsNotNone(old['receipt'], 'A retained partial must lead to smaller native work')
            self.assertEqual(old['input'], previous['input']); self.assertEqual(old['attempt'], 42)
            self.assertFalse(old['receipt']['acceptedCoverage'])
            self.assertEqual(db.execute('SELECT * FROM agent_attempts WHERE id=%s', (attempt,)).fetchone(), paid)
            fresh = db.execute('SELECT * FROM units WHERE id=%s', (old['receipt']['replannedTopoVerification'],)).fetchone()
            self.assertEqual(fresh['input']['topoVerification']['incompleteAttemptId'], attempt)
            for key, value in unit['input'].items(): self.assertEqual(fresh['input'][key], value)
            climb_topos.plan(db, f['version'], values)
            self.assertEqual(db.execute("SELECT count(*) n FROM units WHERE version_id=%s AND kind='climb_topo_verify'", (f['version'],)).fetchone()['n'], 2)
            self.assertEqual(climb_topos.prepared(db, f['version'], values), {})

    def test_verdict_request_does_not_also_require_ink_localization(self):
        _, unit, _ = self.fixture(staged=True)
        def respond(*args, **kwargs):
            output = {key: value for key, value in self.verdict().items() if key != 'provider'}
            if 'remainingInk' in args[2]['required']: output['remainingInk'] = []
            return {'output': output, 'provider': {'attemptId': uid()}}
        with patch('rockingest_engine.provider.invoke', side_effect=respond) as native:
            climb_topos.perform(unit)
            self.assertNotIn('remainingInk', native.call_args.args[2]['properties'])
            self.assertEqual(native.call_args.kwargs['image_blobs'], unit['input']['images'])
            self.assertNotIn('quality_first', native.call_args.kwargs, 'The existing call cap is unchanged')
            self.assertIn('ALL printed route ink and labels across the whole', native.call_args.args[1])
            self.assertIn('the line subset does not limit the ink to remove', native.call_args.args[1])

    def test_localization_then_cleanup_still_requires_a_new_independent_verdict(self):
        f, unit, values = self.fixture(staged=True)
        with connect() as db:
            local = self.legacy_localization(db,unit)
            self.assertEqual(climb_topos.prepared(db, f['version'], values), {})
            self.assertEqual(db.execute("SELECT count(*) n FROM units WHERE version_id=%s AND kind='climb_topo_cleanup'", (f['version'],)).fetchone()['n'], 1)
            region = {'reason': 'Synthetic white number', 'points': [
                {'x': .4, 'y': .4}, {'x': .43, 'y': .4}, {'x': .43, 'y': .43}, {'x': .4, 'y': .43}]}
            climb_topos.commit(db, local, {'reason': 'Synthetic label localized', 'remainingInk': [region], 'provider': {'attemptId': uid()}})
            retry = db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_topo_cleanup' AND input_key=%s",
                               (f['version'], recovery.repair_key(unit['input_key'], 1))).fetchone()
            self.assertEqual(retry['input']['imageBlob'], unit['input']['imageBlob'])
            self.assertEqual(retry['input']['repairRegions'], [region])
            self.assertNotIn('topoVerification', retry['input'])
            self.assertEqual(climb_topos.prepared(db, f['version'], values), {})
            cleaned = unit['input']['result']
            db.execute('UPDATE units SET receipt=%s WHERE id=%s', (Jsonb(cleaned), retry['id']))
            data = steps.input_for({**retry['input'], 'cleanupId': str(retry['id']),
                'result': cleaned, 'images': unit['input']['images']}, unit['input_key'], retry['input_key'])
            verified = add_unit(db, f['version'], 'climb_topo_verify', retry['input_key'], data)
            self.assertEqual(climb_topos.prepared(db, f['version'], values), {})
            current = db.execute('SELECT * FROM units WHERE id=%s', (verified,)).fetchone()
            climb_topos.commit(db, current, self.verdict('CLEANED'))
            accepted = climb_topos.prepared(db, f['version'], values)[unit['input']['assetId']]
            self.assertEqual(accepted['preparation']['verificationId'], str(verified))
            self.assertEqual(accepted['preparation']['cleanupId'], str(retry['id']))

    def test_running_legacy_call_and_completed_verdict_are_not_replaced(self):
        for state in ('running', 'completed'):
            f, unit, values = self.fixture()
            with connect() as db:
                if state == 'completed':
                    db.execute('UPDATE units SET receipt=%s WHERE id=%s',
                        (Jsonb({**self.verdict('CLEANED'), 'preparation': {'synthetic': True}}), unit['id']))
            if state == 'running': self.incomplete(unit, 'running')
            with connect() as db:
                before = db.execute('SELECT * FROM units WHERE id=%s', (unit['id'],)).fetchone()
                climb_topos.plan(db, f['version'], values)
                self.assertEqual(db.execute('SELECT * FROM units WHERE id=%s', (unit['id'],)).fetchone(), before)
                self.assertEqual(db.execute("SELECT count(*) n FROM units WHERE version_id=%s AND kind='climb_topo_verify'", (f['version'],)).fetchone()['n'], 1)

    def test_localization_cannot_accept_a_photo_or_borrow_another_cleanup(self):
        _, unit, _ = self.fixture(staged=True)
        with connect() as db:
            local = self.legacy_localization(db,unit)
            with self.assertRaises(jsonschema.ValidationError):
                steps.resolve(db, local, self.verdict('CLEANED'))
            forged = copy.deepcopy(local); forged['input']['cleanupId'] = uid()
            with self.assertRaisesRegex(ValueError, 'topo_localization_binding'):
                steps.resolve(db, forged, {'remainingInk': [], 'reason': 'No safe mask', 'provider': {}})

    def test_an_empty_localization_does_not_accept_or_start_another_cleanup(self):
        f, unit, values = self.fixture(staged=True)
        with connect() as db:
            local = self.legacy_localization(db,unit)
            climb_topos.commit(db, local, {'remainingInk': [], 'reason': 'No safe mask found', 'provider': {'attemptId': uid()}})
            self.assertEqual(climb_topos.prepared(db, f['version'], values), {})
            self.assertEqual(db.execute("SELECT count(*) n FROM units WHERE version_id=%s AND kind='climb_topo_cleanup'", (f['version'],)).fetchone()['n'], 1)
