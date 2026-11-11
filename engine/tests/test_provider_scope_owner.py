"""Independent regression checks for an immutable, one-shot provider scope.

Run in the existing schema-only engine test container. Native adapters are always
mocked; PostgreSQL admission, immutable attempt persistence and credential locks
are real. No external provider is contacted.
"""
import copy
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from psycopg.types.json import Jsonb

from climbing_ingest_worker.agent_runtime import AgentError, credential_lock
from rockingest_engine import connection_health, provider, provider_admission, provider_scope
from rockingest_engine.db import add_unit, connect, digest, stable_id, uid
from test_engine import PersistenceTests, save_settings


class ProviderScopeOwnerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.geteuid() != 0:
            raise AssertionError('provider scope persistence tests need --user 0:0 for the real credential lease')
        PersistenceTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        PersistenceTests.tearDownClass.__func__(cls)

    def setUp(self):
        temporary = TemporaryDirectory(prefix='provider-scope-owner-')
        self.addCleanup(temporary.cleanup)
        directory = Path(temporary.name)
        grok_dir, claude_dir = directory / 'grok', directory / 'claude'
        grok_dir.mkdir(); claude_dir.mkdir()
        self.account = {'id': uid(), 'provider': 'xai', 'access_type': 'subscription',
            'enabled': True, 'credential_file': str(grok_dir / 'fixture.json'),
            'capabilities': {'testedModels': ['scope-fixture'], 'credentialGeneration': uid()}}
        self.choice = {'provider': 'xai', 'accessType': 'subscription',
            'model': 'scope-fixture', 'reasoningSettings': {}}
        self.primary_account = {**copy.deepcopy(self.account), 'id': uid(), 'provider': 'anthropic',
            'credential_file': str(claude_dir / 'fixture.json')}
        primary_choice = {**self.choice, 'provider': 'anthropic'}
        self.settings = {'revision': 41, 'configuration': {
            'connections': [self.primary_account, self.account], 'routing': {'tasks': {
                name: {'primary': primary_choice, 'fallbacks': [self.choice]}
                for name in ('topo_extraction', 'topo_verification')}}}}
        save_settings(self, self.settings)
        # save_settings restores routing only; budget mutations must not leak
        # into the next test module sharing this isolated database.
        with connect() as db:
            previous_limits = db.execute('SELECT interpretation_limits FROM settings WHERE id=1').fetchone()['interpretation_limits']
            db.execute('UPDATE settings SET interpretation_limits=%s WHERE id=1',
                       (Jsonb({'callSeconds': 1200, 'outputTokens': 32768}),))
        def restore_limits():
            with connect() as db:
                db.execute('UPDATE settings SET interpretation_limits=%s WHERE id=1', (Jsonb(previous_limits),))
        self.addCleanup(restore_limits)
        self.settings['interpretation_limits'] = {'callSeconds': 1200, 'outputTokens': 32768}
        self.source, self.version, self.fact, self.decision = uid(), uid(), uid(), uid()
        self.pages = []
        with connect() as db:
            db.execute("INSERT INTO sources(id,identity,kind,display_name,auto_publish) VALUES(%s,%s,'file','Scope test',false)",
                       (self.source, uid()))
            db.execute('INSERT INTO versions(id,source_id,number) VALUES(%s,%s,1)', (self.version, self.source))
            for number, letter in ((1, 'a'), (2, 'b')):
                page_id = uid()
                unit = add_unit(db, self.version, 'scope_fixture', str(number), {})
                db.execute('''INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256,image_blob,width,height)
                    VALUES(%s,%s,%s,%s,'Scope page','Printed evidence',%s,%s,%s,100,200)''',
                    (page_id, self.version, unit, number, letter * 64, letter * 64, letter * 64))
                self.pages.append({'id': page_id, 'number': number, 'sha256': letter * 64,
                    'imageBlob': letter * 64, 'width': 100, 'height': 200})
            db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,
                field,value,citation,fact_sha256,evidence_sha256,ready)
                VALUES(%s,%s,%s,%s,%s,'PROBLEM','Protected fixture','grade','{"system":"FONT","value":"6A"}',
                '{}',%s,%s,true)''',
                (self.fact, self.version, self.pages[-1]['id'], unit, uid(), 'c' * 64, 'd' * 64))
            db.execute('''INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value,note)
                VALUES(%s,%s,%s,%s,'approved',%s,%s,'{"system":"FONT","value":"6A"}','Retain human decision')''',
                (self.decision, uid(), self.fact, uid(), 'c' * 64, 'd' * 64))
            decisions = db.execute('''SELECT id::text,actor_id::text,decision,fact_sha256,evidence_sha256,value,note
                FROM decisions WHERE fact_id=%s ORDER BY id''', (self.fact,)).fetchall()
        self.job = uid()
        self.prompt = 'Copy the literal printed grade; do not change protected source facts.'
        self.schema = {'type': 'object', 'additionalProperties': False,
            'properties': {'reading': {'type': 'string'}}, 'required': ['reading']}
        self.scope = {'protocol': provider_scope.PROTOCOL, 'scopeId': self.job,
            'settingsRevision': self.settings['revision'], 'connectionId': self.account['id'],
            'choice': copy.deepcopy(self.choice),
            'credentialGenerationSha256': digest(connection_health.generation(self.account)),
            'task': 'topo_extraction', 'inputSha256': provider_scope.invocation_digest(
                'topo_extraction', self.prompt, self.schema, image_blobs=[p['imageBlob'] for p in self.pages]),
            'source': {'id': self.source, 'versionId': self.version, 'kind': 'file',
                'autoPublish': False, 'effectiveAutoPublish': False},
            'pages': self.pages, 'facts': [{'id': self.fact, 'factSha256': 'c' * 64,
                'evidenceSha256': 'd' * 64, 'decisionsSha256': digest(decisions)}],
            'expiresAt': (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
            'maximumAttempts': 1, 'callSeconds': 120, 'outputTokens': 2048}
        self.adapters = ExitStack()
        self.addCleanup(self.adapters.close)
        self.native = self.adapters.enter_context(patch.object(provider, 'subscription',
            return_value=('{"reading":"6A"}', {'input_tokens': 40, 'output_tokens': 7})))
        self.api = self.adapters.enter_context(patch.object(provider, 'native_api',
            side_effect=AssertionError('API fallback must not run')))
        self.adapters.enter_context(patch.object(provider, 'prepare_call_directory', return_value=((), self.prompt)))

    def invoke(self, **changes):
        values = {'task': 'topo_extraction', 'prompt': self.prompt, 'schema': self.schema,
            'job_id': self.job, 'attempt': 0, 'settings': self.settings,
            'quality_first': True, 'image_blobs': [p['imageBlob'] for p in self.pages],
            'execution_scope': self.scope}
        values.update(changes)
        return provider.invoke(**values)

    def saved_attempt(self):
        with connect() as db:
            return db.execute('SELECT * FROM agent_attempts WHERE id=%s',
                              (stable_id(self.job, 0, 'provider'),)).fetchone()

    def assert_no_attempt(self):
        self.assertIsNone(self.saved_attempt())
        self.native.assert_not_called()
        self.api.assert_not_called()

    def test_exact_pin_overrides_healthy_primary_and_success_is_reused_once(self):
        first, second = self.invoke(), self.invoke()
        self.assertEqual(first, second)
        self.assertEqual(self.native.call_count, 1)
        self.assertEqual(self.native.call_args.args[0]['id'], self.account['id'])
        self.assertEqual(first['provider']['provider'], 'xai')
        self.assertEqual(self.saved_attempt()['selection']['executionScope'], self.scope)
        self.assertEqual(self.native.call_args.args[2].timeout_seconds, 120)
        self.api.assert_not_called()

    def test_uninspected_native_answer_retains_usage_but_cannot_replay_as_success(self):
        from rockingest_engine import blobs
        error = AgentError('agent_images_uninspected')
        error.raw_output = '{"reading":"Inspection has not started"}'
        error.usage = {'input_tokens': 40, 'output_tokens': 7}
        self.native.side_effect = error
        with self.assertRaisesRegex(AgentError, 'agent_images_uninspected'):
            self.invoke()
        row = self.saved_attempt()
        self.assertEqual(row['state'], 'partial')
        self.assertEqual(row['usage'], error.usage)
        self.assertEqual(blobs.read(row['raw_output_blob']).decode(), error.raw_output)
        with self.assertRaisesRegex(RuntimeError, 'provider_output_incomplete'):
            self.invoke()
        self.assertEqual(self.native.call_count, 1)

    def test_inventory_inspection_contract_passes_real_scope_binding_and_reaches_native_client(self):
        from rockingest_engine import source_map_figures as figures
        contract = figures.inspection_contract({'readerSha256': figures.READER})
        self.scope['inputSha256'] = provider_scope.invocation_digest(
            'topo_extraction', self.prompt, self.schema,
            image_blobs=[p['imageBlob'] for p in self.pages], structured_input=contract)
        first = self.invoke(structured_input=contract)
        self.assertTrue(self.native.call_args.args[2].require_image_inspection)
        self.assertEqual(self.invoke(structured_input=contract), first)
        self.assertEqual(self.native.call_count, 1)

    def test_scoped_reader_refuses_downgraded_or_arbitrary_structured_input(self):
        for contract in ({'stage': 'source_map_inventory', 'requireImageInspection': False},
                         {'stage': 'source_map_inventory', 'requireImageInspection': 1},
                         {'stage': 'another_stage', 'requireImageInspection': True},
                         {'stage': 'source_map_inventory', 'requireImageInspection': True, 'crop': []}):
            with self.subTest(contract=contract):
                self.scope['inputSha256'] = provider_scope.invocation_digest(
                    'topo_extraction', self.prompt, self.schema,
                    image_blobs=[p['imageBlob'] for p in self.pages], structured_input=contract)
                with self.assertRaisesRegex(RuntimeError, 'provider_scope_input_mismatch'):
                    self.invoke(structured_input=contract)
                self.assert_no_attempt()

    def test_workflow_capacity_retries_keep_one_fixed_scoped_provider_attempt(self):
        from rockingest_engine import workflows
        with connect() as db:
            db.execute("""INSERT INTO units(id,version_id,kind,input_key,input,attempt)
                VALUES(%s,%s,'map_calibration','inventory-fixture','{}',3)""", (self.job, self.version))
        def native_read(*args, **kwargs):
            with connect() as db:
                workflows.recover_jobs(db)
                self.assertEqual(db.execute('SELECT state FROM agent_attempts WHERE unit_id=%s',
                                            (self.job,)).fetchone()['state'], 'running')
            return ('{"reading":"6A"}', {'input_tokens': 40, 'output_tokens': 7})
        self.native.side_effect = native_read
        first = self.invoke()
        with connect() as db:
            row = db.execute('SELECT attempt,unit_attempt_at_request FROM provider_admissions WHERE work_id=%s',
                             (self.job,)).fetchone()
            self.assertEqual((row['attempt'], row['unit_attempt_at_request']), (0, 3))
            db.execute('UPDATE units SET attempt=4 WHERE id=%s', (self.job,))
        self.assertEqual(self.invoke(), first)
        self.assertEqual(self.native.call_count, 1)
        self.assertEqual(self.saved_attempt()['attempt'], 0)

    def test_scoped_call_is_interrupted_only_after_its_admitted_workflow_generation(self):
        from rockingest_engine import workflows
        with connect() as db:
            db.execute("""INSERT INTO units(id,version_id,kind,input_key,input,attempt)
                VALUES(%s,%s,'map_calibration','inventory-fixture','{}',3)""", (self.job, self.version))
        self.native.side_effect = SystemExit('simulated worker loss')
        with self.assertRaises(SystemExit): self.invoke()
        with connect() as db:
            workflows.recover_jobs(db)
            self.assertEqual(db.execute('SELECT state FROM agent_attempts WHERE unit_id=%s',
                                        (self.job,)).fetchone()['state'], 'running')
            db.execute('UPDATE units SET attempt=4 WHERE id=%s', (self.job,))
            workflows.recover_jobs(db)
            row = db.execute('SELECT state,error_code FROM agent_attempts WHERE unit_id=%s',
                             (self.job,)).fetchone()
            self.assertEqual((row['state'], row['error_code']), ('failed', 'worker_interrupted'))

    def test_renewed_scope_reuses_identical_paid_evidence_without_another_launch(self):
        original = self.invoke()
        renewed = copy.deepcopy(self.scope)
        renewed['scopeId'] = uid()
        renewed['expiresAt'] = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
        self.native.side_effect = AssertionError('renewed scope repeated identical paid evidence')
        result = self.invoke(job_id=renewed['scopeId'], execution_scope=renewed)
        self.assertEqual(result['output'], original['output'])
        self.assertEqual(result['provider']['reusedFromAttemptId'], original['provider']['attemptId'])
        self.assertEqual(result['provider']['connectionId'], self.account['id'])
        self.assertEqual(result['provider']['settingsRevision'], self.settings['revision'])
        self.assertEqual(self.native.call_count, 1)
        with connect() as db:
            row = db.execute('SELECT selection,request_fingerprint,prompt_sha256 FROM agent_attempts WHERE unit_id=%s',
                             (renewed['scopeId'],)).fetchone()
        self.assertEqual(row['selection']['executionScope'], renewed)
        self.assertEqual(row['request_fingerprint'], self.saved_attempt()['request_fingerprint'])
        self.assertNotEqual(row['prompt_sha256'], self.saved_attempt()['prompt_sha256'])

    def test_new_settings_revision_does_not_relabel_old_scoped_evidence(self):
        original = self.invoke()
        self.settings['revision'] += 1
        with connect() as db:
            db.execute('UPDATE settings SET revision=%s WHERE id=1', (self.settings['revision'],))
        renewed = copy.deepcopy(self.scope)
        renewed.update(scopeId=uid(), settingsRevision=self.settings['revision'])
        result = self.invoke(job_id=renewed['scopeId'], execution_scope=renewed)
        self.assertEqual(self.native.call_count, 2)
        self.assertNotIn('reusedFromAttemptId', result['provider'])
        self.assertNotEqual(result['provider']['settingsRevision'], original['provider']['settingsRevision'])

    def test_new_credential_generation_does_not_relabel_old_scoped_evidence(self):
        self.invoke()
        self.account['capabilities']['credentialGeneration'] = uid()
        with connect() as db:
            db.execute('UPDATE settings SET configuration=%s WHERE id=1', (Jsonb(self.settings['configuration']),))
        renewed = copy.deepcopy(self.scope)
        renewed.update(scopeId=uid(), credentialGenerationSha256=digest(connection_health.generation(self.account)))
        result = self.invoke(job_id=renewed['scopeId'], execution_scope=renewed)
        self.assertEqual(self.native.call_count, 2)
        self.assertNotIn('reusedFromAttemptId', result['provider'])

    def test_unpinned_ordinary_primary_behavior_is_unchanged(self):
        result = self.invoke(execution_scope=None)
        self.assertEqual(result['provider']['provider'], 'anthropic')
        self.assertEqual(self.native.call_args.args[0]['id'], self.primary_account['id'])
        self.assertNotIn('executionScope', self.saved_attempt()['selection'])

    def test_invalid_scope_types_ids_hashes_duplicates_and_expiry_are_rejected(self):
        invalid = []
        for key, value in [('maximumAttempts', True), ('maximumAttempts', 2),
                ('settingsRevision', True), ('scopeId', 'not-a-uuid'), ('inputSha256', 'bad'),
                ('callSeconds', 1801), ('outputTokens', 0), ('expiresAt', '2000-01-01T00:00:00Z')]:
            scope = copy.deepcopy(self.scope); scope[key] = value; invalid.append(scope)
        for key in ('pages', 'facts'):
            scope = copy.deepcopy(self.scope); scope[key].append(copy.deepcopy(scope[key][0])); invalid.append(scope)
        for scope in invalid:
            with self.subTest(scope=scope['scopeId'], maximumAttempts=scope['maximumAttempts']):
                with self.assertRaisesRegex(RuntimeError, 'provider_scope_(invalid|expired)'):
                    self.invoke(execution_scope=scope)
        self.assert_no_attempt()

    def test_configured_twelve_hundred_second_scope_reaches_native_unchanged(self):
        self.scope['callSeconds'] = 1200
        self.invoke()
        request = self.native.call_args.args[2]
        self.assertEqual(request.timeout_seconds, 1200)
        self.assertEqual(request.max_output_tokens, self.scope['outputTokens'])
        self.assertEqual(self.saved_attempt()['selection']['executionScope']['callSeconds'], 1200)
        self.assertEqual(self.native.call_count, 1)
        self.api.assert_not_called()

    def test_live_budget_reduction_blocks_new_and_cached_evidence(self):
        for completed in (False, True):
            if completed:
                self.invoke()
            for limits in ({'callSeconds': 119, 'outputTokens': 32768},
                           {'callSeconds': 1200, 'outputTokens': 1024}):
                with self.subTest(completed=completed, limits=limits):
                    with connect() as db:
                        db.execute('UPDATE settings SET interpretation_limits=%s WHERE id=1', (Jsonb(limits),))
                    try:
                        with self.assertRaisesRegex(RuntimeError, 'provider_scope_'):
                            self.invoke()
                    finally:
                        with connect() as db:
                            db.execute('UPDATE settings SET interpretation_limits=%s WHERE id=1',
                                       (Jsonb(self.settings['interpretation_limits']),))
                    self.assertEqual(self.native.call_count, int(completed))
                    if not completed:
                        self.assertIsNone(self.saved_attempt())

    def test_live_budget_reduction_blocks_raw_response_recovery(self):
        with patch.object(provider, 'parsed_response', side_effect=SystemExit('saved raw output only')):
            with self.assertRaises(SystemExit): self.invoke()
        self.assertIsNotNone(self.saved_attempt()['raw_output_blob'])
        with connect() as db:
            db.execute('UPDATE settings SET interpretation_limits=%s WHERE id=1',
                       (Jsonb({'callSeconds': 119, 'outputTokens': 32768}),))
        with patch.object(provider.inference_capture, 'recover_response',
                side_effect=AssertionError('raw recovery bypassed current budget')):
            with self.assertRaisesRegex(RuntimeError, 'provider_scope_'):
                self.invoke()
        self.assertEqual(self.native.call_count, 1)

    def test_larger_live_budget_never_expands_immutable_scope(self):
        self.scope['callSeconds'] = 1200
        with connect() as db:
            db.execute('UPDATE settings SET interpretation_limits=%s WHERE id=1',
                       (Jsonb({'callSeconds': 1800, 'outputTokens': 65536}),))
        result = self.invoke()
        self.assertEqual(self.native.call_args.args[2].timeout_seconds, 1200)
        self.assertEqual(self.native.call_args.args[2].max_output_tokens, 2048)
        self.assertEqual(self.invoke(), result)
        self.assertEqual(self.native.call_count, 1)

    def test_malformed_live_budgets_fail_before_attempt_or_native_launch(self):
        malformed = [None, [], {}, {'callSeconds': 1200},
            {'callSeconds': True, 'outputTokens': 32768},
            {'callSeconds': '1200', 'outputTokens': 32768},
            {'callSeconds': 1200.0, 'outputTokens': 32768},
            {'callSeconds': 29, 'outputTokens': 32768},
            {'callSeconds': 1801, 'outputTokens': 32768},
            {'callSeconds': 1200, 'outputTokens': False},
            {'callSeconds': 1200, 'outputTokens': '32768'},
            {'callSeconds': 1200, 'outputTokens': 65537}]
        for limits in malformed:
            with self.subTest(limits=limits):
                with connect() as db:
                    db.execute('UPDATE settings SET interpretation_limits=%s WHERE id=1', (Jsonb(limits),))
                with self.assertRaisesRegex(RuntimeError, 'provider_scope_'):
                    self.invoke()
                self.assert_no_attempt()

    def test_inflated_or_malformed_caller_limits_cannot_bypass_saved_budget(self):
        self.scope['callSeconds'] = 1201
        for limits in ({'callSeconds': 1800, 'outputTokens': 65536},
                       {'callSeconds': 'not-a-number', 'outputTokens': 32768},
                       {'callSeconds': True, 'outputTokens': 32768}, {}, None):
            with self.subTest(limits=limits):
                settings = copy.deepcopy(self.settings)
                settings['interpretation_limits'] = limits
                with self.assertRaises((RuntimeError, ValueError, TypeError, KeyError)):
                    self.invoke(settings=settings)
                self.assert_no_attempt()

    def test_direct_admission_rechecks_fresh_configured_budget(self):
        constrained = {'connection': self.account, 'choice': self.choice, 'executionScope': self.scope}
        with connect() as db:
            db.execute('UPDATE settings SET interpretation_limits=%s WHERE id=1',
                       (Jsonb({'callSeconds': 119, 'outputTokens': 32768}),))
        with connect() as session:
            session.autocommit = True
            with self.assertRaisesRegex(RuntimeError, 'provider_scope_'):
                with provider_admission.reserve(session, 'topo_extraction', self.job, 0, self.settings,
                        quality_first=True, needs_vision=True, pinned=constrained, execution_scope=self.scope):
                    self.fail('saved budget reduction was bypassed at admission')
        self.assert_no_attempt()

    def test_malformed_caller_budget_is_rejected_even_with_valid_scope(self):
        for limits in (None, {}, [], {'callSeconds': '1200', 'outputTokens': 32768},
                       {'callSeconds': True, 'outputTokens': 32768},
                       {'callSeconds': 1200, 'outputTokens': 32768, 'extra': 1}):
            with self.subTest(limits=limits):
                settings = copy.deepcopy(self.settings)
                settings['interpretation_limits'] = limits
                with self.assertRaisesRegex(RuntimeError, 'provider_scope_limits_invalid'):
                    self.invoke(settings=settings)
                self.assert_no_attempt()

    def test_every_semantic_argument_is_bound_before_an_attempt(self):
        for changes in [
                {'prompt': self.prompt + ' changed'}, {'schema': {'type': 'array'}},
                {'task': 'topo_verification'}, {'job_id': uid()}, {'attempt': 1},
                {'image_blobs': list(reversed([p['imageBlob'] for p in self.pages]))},
                {'image_blob': 'a' * 64}, {'image_region': {'x': 0, 'y': 0, 'width': 1, 'height': 1}},
                {'image_detail': {'blob': 'a' * 64}}, {'structured_input': {'unreviewed': True}},
                {'health_probe': {'connectionId': self.account['id']}}, {'route_offset': 1},
                {'quality_first': False}]:
            with self.subTest(changes=changes):
                with self.assertRaisesRegex(RuntimeError, 'provider_scope_(invalid|input_mismatch)'):
                    self.invoke(**changes)
        self.assert_no_attempt()

    def test_unavailable_pin_does_not_choose_healthy_primary(self):
        self.account['enabled'] = False
        with connect() as db:
            db.execute('UPDATE settings SET configuration=%s WHERE id=1', (Jsonb(self.settings['configuration']),))
        with self.assertRaisesRegex(RuntimeError, 'provider_scope_route_unavailable'):
            self.invoke()
        self.assert_no_attempt()

    def test_unconfigured_model_does_not_choose_another_route(self):
        scope = copy.deepcopy(self.scope); scope['choice']['model'] = 'unreviewed-model'
        with self.assertRaisesRegex(RuntimeError, 'provider_scope_route_unavailable'):
            self.invoke(execution_scope=scope)
        self.assert_no_attempt()

    def test_busy_grok_waits_without_healthy_primary_fallback_or_attempt(self):
        with credential_lock(self.account['credential_file'], 'subscription'):
            with self.assertRaises(provider_admission.Waiting): self.invoke()
        self.assert_no_attempt()

    def test_rejected_grok_route_stops_without_healthy_primary_fallback(self):
        with connect() as db:
            provider_admission.reject_route(db, self.account, self.choice, 'agent_model_unavailable')
        with self.assertRaises(provider_admission.Waiting): self.invoke()
        self.assert_no_attempt()

    def test_quarantined_grok_account_stops_without_fallback(self):
        with connect() as db:
            connection_health.failed(db, self.account, 'agent_auth_revoked')
        with self.assertRaisesRegex(RuntimeError, 'provider_scope_route_unavailable'):
            self.invoke()
        self.assert_no_attempt()

    def test_credential_generation_change_rejects_scope(self):
        self.account['capabilities']['credentialGeneration'] = uid()
        with connect() as db:
            db.execute('UPDATE settings SET configuration=%s WHERE id=1', (Jsonb(self.settings['configuration']),))
        with self.assertRaisesRegex(RuntimeError, 'provider_scope_route_unavailable'):
            self.invoke()
        self.assert_no_attempt()

    def test_same_revision_cannot_hide_configuration_replacement(self):
        changed = copy.deepcopy(self.settings['configuration'])
        changed['routing']['preferredAccountId'] = self.primary_account['id']
        with connect() as db:
            db.execute('UPDATE settings SET configuration=%s WHERE id=1', (Jsonb(changed),))
        with self.assertRaisesRegex(RuntimeError, 'provider_scope_settings_changed'):
            self.invoke()
        self.assert_no_attempt()

    def test_pause_rejects_a_previously_successful_cached_response(self):
        self.invoke()
        with connect() as db:
            db.execute('UPDATE settings SET paused=true WHERE id=1')
        with self.assertRaisesRegex(RuntimeError, 'administrative_pause'):
            self.invoke()
        self.assertEqual(self.native.call_count, 1)

    def test_settings_revision_change_rejects_a_cached_response(self):
        self.invoke()
        with connect() as db:
            db.execute('UPDATE settings SET revision=revision+1 WHERE id=1')
        with self.assertRaisesRegex(RuntimeError, 'provider_scope_settings_changed'):
            self.invoke()
        self.assertEqual(self.native.call_count, 1)

    def test_source_and_publication_drift_reject_even_cached_response(self):
        self.invoke()
        mutations = [
            ('UPDATE sources SET retired_at=now() WHERE id=%s', self.source,
             'UPDATE sources SET retired_at=NULL WHERE id=%s'),
            ('UPDATE versions SET current=false WHERE id=%s', self.version,
             'UPDATE versions SET current=true WHERE id=%s'),
            ('UPDATE sources SET auto_publish=true WHERE id=%s', self.source,
             'UPDATE sources SET auto_publish=false WHERE id=%s')]
        for sql, identifier, undo in mutations:
            with self.subTest(sql=sql):
                with connect() as db: db.execute(sql, (identifier,))
                try:
                    with self.assertRaisesRegex(RuntimeError, 'provider_scope_source_changed'):
                        self.invoke()
                finally:
                    with connect() as db: db.execute(undo, (identifier,))
        self.assertEqual(self.native.call_count, 1)

    def test_page_number_hash_image_dimensions_and_membership_are_bound(self):
        for field, changed, original in [('number', 3, 1), ('sha256', 'e' * 64, 'a' * 64),
                ('image_blob', 'f' * 64, 'a' * 64), ('width', 101, 100), ('height', 201, 200)]:
            with self.subTest(field=field):
                with connect() as db:
                    db.execute('UPDATE pages SET ' + field + '=%s WHERE id=%s', (changed, self.pages[0]['id']))
                try:
                    with self.assertRaisesRegex(RuntimeError, 'provider_scope_evidence_changed'):
                        self.invoke()
                finally:
                    with connect() as db:
                        db.execute('UPDATE pages SET ' + field + '=%s WHERE id=%s', (original, self.pages[0]['id']))
        scope = copy.deepcopy(self.scope); scope['pages'][0]['id'] = uid()
        with self.assertRaisesRegex(RuntimeError, 'provider_scope_evidence_changed'):
            self.invoke(execution_scope=scope)
        self.assert_no_attempt()

    def test_fact_and_human_decision_changes_reject_cached_response(self):
        self.invoke()
        for field, value, original in [('fact_sha256', 'e' * 64, 'c' * 64),
                ('evidence_sha256', 'f' * 64, 'd' * 64), ('superseded', True, False), ('removed', True, False)]:
            with self.subTest(field=field):
                with connect() as db:
                    db.execute('UPDATE facts SET ' + field + '=%s WHERE id=%s', (value, self.fact))
                try:
                    with self.assertRaisesRegex(RuntimeError, 'provider_scope_facts_changed'):
                        self.invoke()
                finally:
                    with connect() as db:
                        db.execute('UPDATE facts SET ' + field + '=%s WHERE id=%s', (original, self.fact))
        with connect() as db:
            db.execute("UPDATE decisions SET note='Changed human review' WHERE id=%s", (self.decision,))
        with self.assertRaisesRegex(RuntimeError, 'provider_scope_decisions_changed'):
            self.invoke()
        self.assertEqual(self.native.call_count, 1)

    def test_unscoped_prior_cannot_be_relabelled_as_scoped_grok(self):
        self.invoke()
        with connect() as db:
            db.execute("UPDATE agent_attempts SET selection=selection-'executionScope' WHERE unit_id=%s", (self.job,))
        with self.assertRaisesRegex(RuntimeError, 'provider_scope_prior_mismatch'):
            self.invoke()
        self.assertEqual(self.native.call_count, 1)

    def test_mismatched_raw_prior_is_rejected_before_recovery(self):
        self.invoke()
        with connect() as db:
            db.execute("UPDATE agent_attempts SET output_blob=NULL,provider='anthropic' WHERE unit_id=%s", (self.job,))
        with patch.object(provider.inference_capture, 'recover_response', side_effect=AssertionError('mismatched recovery')):
            with self.assertRaisesRegex(RuntimeError, 'provider_scope_prior_mismatch'):
                self.invoke()
        self.assertEqual(self.native.call_count, 1)

    def test_interruption_without_retained_response_never_relaunches(self):
        self.native.side_effect = SystemExit('simulated process loss')
        with self.assertRaises(SystemExit): self.invoke()
        self.native.side_effect = AssertionError('interrupted paid call repeated')
        with self.assertRaisesRegex(RuntimeError, 'provider_scope_interrupted'):
            self.invoke()
        self.assertEqual(self.native.call_count, 1)
        self.assertEqual(self.saved_attempt()['state'], 'running')

    def test_new_scope_id_cannot_repeat_interrupted_identical_input(self):
        self.native.side_effect = SystemExit('simulated process loss')
        with self.assertRaises(SystemExit): self.invoke()
        renewed = copy.deepcopy(self.scope)
        renewed['scopeId'] = uid()
        renewed['expiresAt'] = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
        self.native.side_effect = AssertionError('renewed scope repeated an unresolved paid call')
        with self.assertRaisesRegex(RuntimeError, 'provider_scope_interrupted'):
            self.invoke(job_id=renewed['scopeId'], execution_scope=renewed)
        self.assertEqual(self.native.call_count, 1)

    def test_failed_attempt_never_relaunches_or_falls_back(self):
        self.native.side_effect = AgentError('agent_timeout', retryable=True)
        with self.assertRaises(AgentError): self.invoke()
        self.native.side_effect = AssertionError('failed paid call repeated')
        with self.assertRaisesRegex(RuntimeError, 'agent_timeout'):
            self.invoke()
        self.assertEqual(self.native.call_count, 1)
        self.assertEqual(self.saved_attempt()['state'], 'failed')

    def test_new_scope_id_cannot_repeat_failed_identical_input(self):
        self.native.side_effect = AgentError('agent_timeout', retryable=True)
        with self.assertRaises(AgentError): self.invoke()
        renewed = copy.deepcopy(self.scope); renewed['scopeId'] = uid()
        self.native.side_effect = AssertionError('renewed scope repeated a failed paid call')
        with self.assertRaisesRegex(RuntimeError, 'provider_scope_interrupted'):
            self.invoke(job_id=renewed['scopeId'], execution_scope=renewed)
        self.assertEqual(self.native.call_count, 1)

    def test_raw_completion_survives_loss_before_parsing_without_relaunch(self):
        with patch.object(provider, 'parsed_response', side_effect=SystemExit('loss after saved raw output')):
            with self.assertRaises(SystemExit): self.invoke()
        self.assertIsNotNone(self.saved_attempt()['raw_output_blob'])
        self.native.side_effect = AssertionError('retained completion repeated')
        result = self.invoke()
        self.assertEqual(result['output'], {'reading': '6A'})
        self.assertEqual(result['provider']['usage']['input_tokens'], 40)
        self.assertEqual(self.native.call_count, 1)

    def test_direct_nonunit_admission_cannot_bypass_pause_or_change_pin(self):
        constrained = {'connection': self.account, 'choice': self.choice, 'executionScope': self.scope}
        with connect() as db: db.execute('UPDATE settings SET paused=true WHERE id=1')
        with connect() as session:
            session.autocommit = True
            with self.assertRaisesRegex(RuntimeError, 'administrative_pause'):
                with provider_admission.reserve(session, 'topo_extraction', self.job, 0, self.settings,
                        quality_first=True, needs_vision=True, pinned=constrained, execution_scope=self.scope):
                    self.fail('paused non-unit request admitted')
        with connect() as db: db.execute('UPDATE settings SET paused=false WHERE id=1')
        constrained['connection'] = self.primary_account
        with connect() as session:
            session.autocommit = True
            with self.assertRaisesRegex(RuntimeError, 'provider_scope_prior_mismatch'):
                with provider_admission.reserve(session, 'topo_extraction', self.job, 0, self.settings,
                        quality_first=True, needs_vision=True, pinned=constrained, execution_scope=self.scope):
                    self.fail('changed non-unit pin admitted')
        self.assert_no_attempt()

    def test_scope_preflight_can_run_in_database_read_only_transaction(self):
        with connect() as db:
            db.execute('SET TRANSACTION READ ONLY')
            selection = provider_scope.current(db, self.scope, 'topo_extraction', 0,
                self.settings, needs_vision=True, read_only=True)
        self.assertEqual(selection['connection']['id'], self.account['id'])
        self.assert_no_attempt()


if __name__ == '__main__':
    unittest.main()
