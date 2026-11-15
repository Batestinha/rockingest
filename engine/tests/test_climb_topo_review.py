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

    def verdict(self, outcome='UNRESOLVED'):
        return {'outcome': outcome, 'reason': 'Synthetic visible white label remains' if outcome == 'UNRESOLVED' else 'Synthetic clean result',
                'linesRegistered': True, 'rockPhotograph': True, 'provider': {'attemptId': uid()}}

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
