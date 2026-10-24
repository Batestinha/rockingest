import json
import unittest
from unittest.mock import patch

from psycopg.types.json import Jsonb

from rockingest_engine import blobs, inference_capture, provider
from rockingest_engine.db import canonical, connect, digest, stable_id, uid
from test_engine import PersistenceTests


class InferenceCaptureTests(unittest.TestCase):
    def test_private_usage_observer_never_writes_to_the_source_database(self):
        seen=[]
        with patch.object(inference_capture,'connect',side_effect=AssertionError('unexpected source mutation')):
            with inference_capture.observe(seen.append):
                inference_capture.event(b'{"type":"turn.completed","usage":{"input_tokens":42}}\n')
            inference_capture.event(b'{"type":"turn.completed"}\n')
        self.assertEqual(len(seen),1)

    @classmethod
    def setUpClass(cls):
        PersistenceTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        PersistenceTests.tearDownClass.__func__(cls)

    def configuration(self):
        connection = {'id': uid(), 'enabled': True, 'provider': 'openai', 'access_type': 'api',
                      'credential_file': '/private/fixture', 'endpoint': None}
        choice = {'provider': 'openai', 'accessType': 'api', 'model': 'fixture-primary', 'reasoningSettings': {}}
        settings = {'revision': 1, 'configuration': {'connections': [connection], 'routing': {
            'preferredAccountId': None, 'tasks': {'topo_extraction': {'primary': choice, 'fallbacks': []}}}}}
        # Admission validates the current saved account, including accounts
        # that have never needed authentication recovery.
        with connect() as db:
            db.execute('UPDATE settings SET configuration=%s,revision=1,paused=false WHERE id=1', (Jsonb(settings['configuration']),))
        return settings

    def invoke(self, settings, job=None, **kwargs):
        return provider.invoke('topo_extraction', 'same source and instructions', {'type': 'object'},
                               job or uid(), 0, settings, **kwargs)

    def test_malformed_response_survives_and_identical_new_job_does_not_repeat_call(self):
        settings = self.configuration()
        first = uid()
        with patch.object(provider, 'native_api', return_value=('incomplete {', {'input_tokens': 812})) as native:
            for job in (first, first, uid()):
                with self.assertRaisesRegex(RuntimeError, 'provider_output_invalid_json'):
                    self.invoke(settings, job)
            self.assertEqual(native.call_count, 1)
        with connect() as db:
            rows = db.execute('SELECT * FROM agent_attempts WHERE connection_id=%s ORDER BY created_at',
                              (settings['configuration']['connections'][0]['id'],)).fetchall()
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(blobs.read(r['raw_output_blob']) == b'incomplete {' for r in rows))
        self.assertEqual(rows[1]['reused_from_id'], rows[0]['id'])
        self.assertEqual(rows[1]['usage']['input_tokens'], 812)

    def test_death_after_response_before_parsing_replays_without_another_inference(self):
        settings, job = self.configuration(), uid()
        with patch.object(provider, 'native_api', return_value=('{"entities":[]}', {'output_tokens': 9})) as native:
            with patch.object(provider, 'parsed_response', side_effect=RuntimeError('simulated_death')):
                with self.assertRaisesRegex(RuntimeError, 'simulated_death'):
                    self.invoke(settings, job)
            result = self.invoke(settings, job)
            self.assertEqual(result['output'], {'entities': []})
            self.assertEqual(native.call_count, 1)
        with connect() as db:
            row = db.execute('SELECT raw_output_blob,request_blob,state FROM agent_attempts WHERE unit_id=%s', (job,)).fetchone()
        self.assertEqual(row['state'], 'succeeded')
        self.assertIn('same source', blobs.read(row['request_blob']).decode())

    def running_attempt(self, settings, job):
        connection = settings['configuration']['connections'][0]
        choice = settings['configuration']['routing']['tasks']['topo_extraction']['primary']
        attempt = stable_id(job, 0, 'provider')
        request_hash = digest({'prompt': 'same source and instructions', 'schema': {'type': 'object'}, 'image': None})
        with connect() as db:
            db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,
                settings_revision,reasoning_settings,prompt_sha256,state,selection)
                VALUES(%s,%s,0,'topo_extraction',%s,'openai',%s,1,'{}',%s,'running',%s)''',
                       (attempt, job, connection['id'], choice['model'], request_hash,
                        Jsonb({'connection': connection, 'choice': choice})))
        return attempt

    def test_completed_official_client_events_recover_after_worker_interruption(self):
        settings, job = self.configuration(), uid()
        attempt = self.running_attempt(settings, job)
        events = '\n'.join(json.dumps(item) for item in [
            {'type': 'item.completed', 'item': {'type': 'reasoning', 'text': 'Not an answer'}},
            {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': '{"entities":[]}'}},
            {'type': 'turn.completed', 'usage': {'input_tokens': 50}}])+'\n'
        with inference_capture.capture(attempt):
            inference_capture.event(events[:65]); inference_capture.event(events[65:])
        with patch.object(provider, 'native_api', side_effect=AssertionError('paid call repeated')):
            result = self.invoke(settings, job)
        self.assertEqual(result['output'], {'entities': []})
        self.assertEqual(result['provider']['usage'], {'input_tokens': 50})

    def test_partial_events_are_not_success_and_cannot_supply_a_fact(self):
        settings, job = self.configuration(), uid()
        attempt = self.running_attempt(settings, job)
        with inference_capture.capture(attempt):
            inference_capture.event(canonical({'type': 'item.completed', 'item': {
                'type': 'agent_message', 'text': '{"unverified":"partial"}'}})+b'\n')
        with connect() as db:
            self.assertIsNone(inference_capture.completed_message(db, attempt))

    def test_native_file_checkpoint_survives_timeout_without_repeating_paid_call(self):
        from rockingest_engine import native_artifact
        settings=self.configuration();job=uid();raw=b'{"entities":[],"claims":[]}'
        def interrupted(connection,model,request):
            inference_capture.event(canonical({'type':'rockingest.output_transport','protocol':native_artifact.PROTOCOL})+b'\n')
            native_artifact.record(raw)
            raise RuntimeError('agent_timeout')
        with patch.object(provider,'native_api',side_effect=interrupted) as native:
            for identifier in (job,job,uid()):
                with self.assertRaises(RuntimeError) as failure:self.invoke(settings,identifier)
                self.assertEqual(failure.exception.raw_output,raw.decode())
            self.assertEqual(native.call_count,1)
        with connect() as db:
            row=db.execute('SELECT id,state FROM agent_attempts WHERE unit_id=%s',(job,)).fetchone()
            self.assertEqual(row['state'],'partial')
            self.assertIsNone(inference_capture.completed_message(db,row['id']))

    def test_final_checksum_without_validated_file_is_not_a_task_completion(self):
        from rockingest_engine import native_artifact
        settings,job=self.configuration(),uid();attempt=self.running_attempt(settings,job)
        with inference_capture.capture(attempt):
            for event in [
                {'type':'rockingest.output_transport','protocol':native_artifact.PROTOCOL},
                {'type':'item.completed','item':{'type':'agent_message','text':'{"sha256":"fake"}'}},
                {'type':'turn.completed','usage':{'input_tokens':100}}]:
                inference_capture.event(canonical(event)+b'\n')
            with connect() as db:self.assertIsNone(inference_capture.completed_message(db,attempt))
            native_artifact.record(b'{"entities":[]}',complete=True)
        with patch.object(provider,'native_api',side_effect=AssertionError('paid result repeated')):
            result=self.invoke(settings,job)
        self.assertEqual(result['output'],{'entities':[]})
        self.assertEqual(result['provider']['usage'],{'input_tokens':100})

    def test_completed_events_survive_recovery_to_a_new_attempt(self):
        settings=self.configuration();job=uid()
        def completed_then_died(connection,model,request):
            inference_capture.event(canonical({'type':'item.completed','item':{'type':'agent_message','text':'{"entities":[]}'}})+b'\n')
            inference_capture.event(canonical({'type':'turn.completed','usage':{'input_tokens':88}})+b'\n')
            raise KeyboardInterrupt('worker died before response storage')
        with patch.object(provider,'native_api',side_effect=completed_then_died):
            with self.assertRaises(KeyboardInterrupt):self.invoke(settings,job)
        with patch.object(provider,'native_api',side_effect=AssertionError('paid completion repeated')):
            result=provider.invoke('topo_extraction','same source and instructions',{'type':'object'},job,1,settings)
        self.assertEqual(result['output'],{'entities':[]})
        self.assertEqual(result['provider']['usage'],{'input_tokens':88})
        self.assertEqual(result['provider']['reusedFromAttemptId'],stable_id(job,0,'provider'))

    def test_same_evidence_reuses_valid_response_across_jobs_but_model_changes_do_not(self):
        settings = self.configuration()
        with patch.object(provider, 'native_api', return_value=('{"entities":[]}', {})) as native:
            first = self.invoke(settings)
            second = self.invoke(settings)
            self.assertEqual(first['output'], second['output'])
            self.assertEqual(second['provider']['reusedFromAttemptId'], first['provider']['attemptId'])
            self.assertEqual(native.call_count, 1)
            settings['configuration']['routing']['tasks']['topo_extraction']['primary']['model'] = 'other-fixture-model'
            self.invoke(settings)
            self.assertEqual(native.call_count, 2)

    def test_quality_route_does_not_cycle_models_because_a_semantic_round_changed(self):
        settings = self.configuration()
        primary = settings['configuration']['routing']['tasks']['topo_extraction']['primary']
        settings['configuration']['routing']['tasks']['topo_extraction']['fallbacks'] = [{**primary, 'model': 'fixture-fallback'}]
        with patch.object(provider, 'native_api', return_value=('{"entities":[]}', {})) as native:
            result = self.invoke(settings, route_offset=3, quality_first=True)
        self.assertEqual(native.call_args.args[1], 'fixture-primary')
        self.assertEqual(result['provider']['model'], 'fixture-primary')

    def test_api_partial_output_is_retained_and_salvageable_not_repeated(self):
        settings=self.configuration();job=uid()
        def partial(connection,model,request):
            request.response_observer({'id':'provider-response-123','status':'incomplete',
                'output':[{'type':'message','content':[{'type':'output_text','text':'{"entities":[],'}]}],
                'usage':{'output_tokens':34}})
            raise RuntimeError('agent_incomplete_output')
        with patch.object(provider,'native_api',side_effect=partial) as native:
            for identifier in (job,job,uid()):
                with self.assertRaises(RuntimeError) as failure: self.invoke(settings,identifier)
                self.assertEqual(failure.exception.raw_output,'{"entities":[],')
            self.assertEqual(native.call_count,1)
        with connect() as db:
            row=db.execute('SELECT * FROM agent_attempts WHERE unit_id=%s',(job,)).fetchone()
            self.assertEqual(row['state'],'partial');self.assertEqual(row['usage']['output_tokens'],34)
            self.assertIsNone(inference_capture.completed_message(db,row['id']))

    def test_concurrent_identical_jobs_share_one_native_call(self):
        from concurrent.futures import ThreadPoolExecutor
        import time
        settings=self.configuration()
        def slow(*_): time.sleep(.1);return '{"entities":[]}',{}
        with patch.object(provider,'native_api',side_effect=slow) as native,ThreadPoolExecutor(max_workers=2) as executor:
            futures=[executor.submit(self.invoke,settings) for _ in range(2)]
            results=[future.result() for future in futures]
        self.assertEqual(native.call_count,1)
        self.assertEqual(sum('reusedFromAttemptId' in result['provider'] for result in results),1)

    def test_native_geometry_input_is_exact_read_only_durable_and_bounds_reuse(self):
        import io
        from PIL import Image
        settings=self.configuration()
        settings['configuration']['connections'][0]['access_type']='subscription'
        settings['configuration']['routing']['tasks']['topo_extraction']['primary']['accessType']='subscription'
        encoded=io.BytesIO();Image.new('RGB',(20,20),'white').save(encoded,format='PNG')
        image_sha=blobs.put(encoded.getvalue())
        payload={'candidate':{'features':[{'id':'line','geometry':{'points':[{'x':.2,'y':.4},{'x':.6,'y':.8}]}}]}}
        files=[]
        def inspect(connection,model,request,executor):
            path=request.cwd/'task-input.json';files.append(path)
            artifact=json.loads(path.read_text())
            self.assertEqual(artifact['input'],payload)
            self.assertEqual(artifact['images'],[{'attachment':1,'file':request.images[0].name}])
            self.assertEqual(request.images[0].read_bytes(),encoded.getvalue())
            self.assertFalse(path.stat().st_mode&0o222,'The candidate input is immutable in the native workspace.')
            self.assertNotIn('credential_file',artifact)
            return '{"checked":true}',{}
        with patch.object(provider,'subscription',side_effect=inspect) as native:
            first=self.invoke(settings,image_blobs=[image_sha],quality_first=True,structured_input=payload)
            again=self.invoke(settings,image_blobs=[image_sha],quality_first=True,structured_input=payload)
            self.assertEqual(again['provider']['reusedFromAttemptId'],first['provider']['attemptId'])
            payload['candidate']['features'][0]['geometry']['points'][0]['x']=.25
            self.invoke(settings,image_blobs=[image_sha],quality_first=True,structured_input=payload)
            self.assertEqual(native.call_count,2,'Changed candidate coordinates cannot reuse a previous visual check.')
        self.assertTrue(all(not path.exists() for path in files),'Native scratch is removed after execution.')
        with connect() as db:
            first_request=db.execute('SELECT request_blob FROM agent_attempts WHERE id=%s',(first['provider']['attemptId'],)).fetchone()
        request=json.loads(blobs.read(first_request['request_blob']))
        retained=json.loads(blobs.read(request['structuredInputBlob']))
        self.assertEqual(retained['candidate']['features'][0]['geometry']['points'][0]['x'],.2)
