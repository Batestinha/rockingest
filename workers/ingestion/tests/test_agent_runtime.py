from __future__ import annotations

import base64
import json
import os
import re
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from climbing_ingest_worker.agent_runtime import (AgentError,AgentRequest,bounded_communicate,
    canonical,credential_account,image_content,native_api,
    strict_json,validated_images,reported_usage,gemini_read_policy_pattern,grok_turn_shape,grok_runtime_note,grok_failure_note,subscription_failure,is_waiting_error,
    failure_shape,unclassified_failure)


class AgentRuntimeTest(unittest.TestCase):
    def test_invalid_native_schema_is_not_an_authentication_or_retryable_failure(self):
        error=subscription_failure('', 'Invalid schema for response_format: fixture')
        self.assertEqual(error.error_code,'agent_output_schema_invalid')
        self.assertFalse(error.retryable)
        # Claude Code 2.1.286 rejects the schema locally: exit 1, empty stdout.
        error=subscription_failure('', 'Error: --json-schema is not a valid JSON Schema: '
            'data/properties/claims/items/properties/field/enum must NOT have duplicate items (items ## 1 and 32 are identical)')
        self.assertEqual(error.error_code,'agent_output_schema_invalid')
        self.assertFalse(is_waiting_error(error))

    def test_subscription_cache_rotations_cannot_overwrite_new_login_or_other_account(self):
        from climbing_ingest_worker import agent_runtime
        old={'accountUuid':'a','claudeAiOauth':{'refreshToken':'fixture-old'}}
        rotated={'claudeAiOauth':{'refreshToken':'fixture-new'}}
        with TemporaryDirectory() as directory:
            target=Path(directory)/'credentials.json';cache=Path(directory)/'child.json'
            target.write_bytes(canonical(old));cache.write_bytes(canonical(rotated))
            connection={'provider':'anthropic','credential_file':str(target)}
            with patch.object(agent_runtime,'load_credential',side_effect=lambda _:json.loads(target.read_bytes())):
                agent_runtime.synchronize_subscription_cache(connection,old,cache)
                self.assertEqual(json.loads(target.read_bytes()),{**rotated,'accountUuid':'a'})
                target.write_bytes(canonical({'accountUuid':'a','claudeAiOauth':{'refreshToken':'new-login'}}))
                agent_runtime.synchronize_subscription_cache(connection,old,cache)
                self.assertEqual(json.loads(target.read_bytes())['claudeAiOauth']['refreshToken'],'new-login')
                cache.write_bytes(canonical({'accountUuid':'other','claudeAiOauth':{'refreshToken':'fixture-other'}}))
                with self.assertRaisesRegex(AgentError,'agent_credential_account_changed'):
                    agent_runtime.synchronize_subscription_cache(connection,old,cache)
            self.assertEqual(list(Path(directory).glob('*.tmp')),[])

    def test_subscription_cache_lease_prevents_parallel_refresh_and_releases_on_failure(self):
        from climbing_ingest_worker.agent_runtime import credential_lock
        with TemporaryDirectory() as directory:
            target=Path(directory)/'credentials.json'
            with credential_lock(target,'subscription'):
                with self.assertRaisesRegex(AgentError,'agent_credential_busy'):
                    with credential_lock(target,'subscription',timeout=0):pass
                with credential_lock(target,'credential-write'):pass
            with credential_lock(target,'subscription',timeout=0):pass

    def test_failed_native_call_still_synchronizes_rotated_credentials(self):
        import types
        from climbing_ingest_worker import agent_runtime,codex_environment
        child=types.SimpleNamespace(uid=62010,gid=62010,environment={})
        class Failed:
            returncode=1
            def poll(self):return 1
        with TemporaryDirectory() as temp, \
                patch.object(codex_environment,'codex_child_process_config',return_value=child), \
                patch.object(codex_environment,'codex_popen_kwargs',return_value={}), \
                patch.object(codex_environment,'require_child_uid_reaped'), \
                patch.object(agent_runtime,'load_credential',return_value={'accountUuid':'a','claudeAiOauth':{'refreshToken':'fixture'}}), \
                patch.object(agent_runtime,'credential_lock'),patch.object(agent_runtime.os,'chown'), \
                patch.object(agent_runtime.subprocess,'Popen',return_value=Failed()), \
                patch.object(agent_runtime,'bounded_communicate',return_value=('usage_limit_reached','')), \
                patch.object(agent_runtime,'synchronize_subscription_cache') as synchronize:
            with self.assertRaisesRegex(AgentError,'subscription_rate_limited'):
                agent_runtime.subscription({'provider':'anthropic','access_type':'subscription','credential_file':'unused','capabilities':{}},
                    'claude-opus-5-5',AgentRequest('test','fixture','job',Path(temp)),None)
            synchronize.assert_called_once()

    def test_a_running_client_ticks_and_still_returns_all_output(self):
        from climbing_ingest_worker import agent_runtime
        ticks=[]
        child=subprocess.Popen([sys.executable,'-c','import sys,time;sys.stdout.write(sys.stdin.read());time.sleep(2.6)'],
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        with patch.object(agent_runtime,'TICK_SECONDS',0.4):
            stdout,_=bounded_communicate(child,'fixture',30,tick=lambda:ticks.append(1))
        self.assertEqual(stdout,'fixture')
        self.assertGreaterEqual(len(ticks),2,'ticks while the client runs')

    def test_each_rotation_of_one_client_reaches_the_commissioned_file(self):
        from climbing_ingest_worker import agent_runtime
        def grok(refresh):
            return {'https://auth.x.ai::fixture':{'user_id':'u','key':'k-'+refresh,'refresh_token':refresh,
                                                    'expires_at':'2026-11-20T03:48:25.929Z'}}
        with TemporaryDirectory() as directory:
            target=Path(directory)/'credentials.json';cache=Path(directory)/'auth.json'
            target.write_bytes(canonical(grok('r0')))
            connection={'provider':'xai','credential_file':str(target)}
            with patch.object(agent_runtime,'load_credential',side_effect=lambda _:json.loads(target.read_bytes())):
                basis=grok('r0')
                cache.write_bytes(canonical(basis))
                self.assertEqual(agent_runtime.synchronize_subscription_cache(connection,basis,cache),basis,'nothing to write')
                cache.write_bytes(canonical(grok('r1')))
                basis=agent_runtime.synchronize_subscription_cache(connection,basis,cache)
                self.assertEqual(json.loads(target.read_bytes()),grok('r1'))
                cache.write_bytes(canonical(grok('r2')))
                basis=agent_runtime.synchronize_subscription_cache(connection,basis,cache)
                self.assertEqual(json.loads(target.read_bytes()),grok('r2'),'a second rotation lands too')
                # The client's own formatting of the same rotation is not a new one: nothing is rewritten.
                cache.write_bytes(json.dumps(grok('r2'), indent=2).encode())
                before=target.stat().st_mtime_ns
                with patch.object(agent_runtime.os,'replace',side_effect=AssertionError('rewrote an unchanged credential')):
                    self.assertEqual(agent_runtime.synchronize_subscription_cache(connection,basis,cache),basis)
                self.assertEqual(target.stat().st_mtime_ns,before)
                target.write_bytes(canonical(grok('login')))
                cache.write_bytes(canonical(grok('r3')))
                agent_runtime.synchronize_subscription_cache(connection,basis,cache)
                self.assertEqual(json.loads(target.read_bytes()),grok('login'),'never overwrites a newer login')

    def test_a_grok_renewal_reaches_other_calls_while_the_renewing_call_runs(self):
        import time,types
        from climbing_ingest_worker import agent_runtime,codex_environment
        child=types.SimpleNamespace(uid=62010,gid=62010,environment={})
        def grok(refresh,seconds):
            stamp=time.strftime('%Y-%m-%dT%H:%M:%S',time.gmtime(time.time()+seconds))+'.929143703Z'
            return {'https://auth.x.ai::fixture':{'user_id':'u','key':'k-'+refresh,'refresh_token':refresh,'expires_at':stamp}}
        seen={}
        with TemporaryDirectory() as temp:
            target=Path(temp)/'credentials.json'
            target.write_bytes(canonical(grok('r0',600)))
            connection={'provider':'xai','access_type':'subscription','credential_file':str(target),'capabilities':{}}
            self.assertFalse(agent_runtime.parallel_subscription(connection),'near expiry: the call holds the sign-in')
            class Running:
                returncode=0;pid=0
                def __init__(self,args,**_):self.cache=Path(args[args.index('--leader-socket')+1]).parent
                def poll(self):return 0
            started=[]
            def popen(args,**kwargs):
                started.append(Running(args));return started[0]
            def communicate(process,prompt,timeout,tick=None):
                (process.cache/'auth.json').write_bytes(canonical(grok('r1',6*3600)))  # the client renews in flight
                tick()
                seen['file']=json.loads(target.read_bytes())['https://auth.x.ai::fixture']['refresh_token']
                seen['parallel']=agent_runtime.parallel_subscription(connection)
                try:
                    with agent_runtime.credential_lock(target,'subscription',timeout=0):seen['lock']='free'
                except AgentError as error:seen['lock']=error.error_code
                return json.dumps({'stopReason':'end_turn','result':'done','modelUsage':{}}),''
            with patch.object(codex_environment,'codex_child_process_config',return_value=child), \
                    patch.object(codex_environment,'codex_popen_kwargs',return_value={}), \
                    patch.object(codex_environment,'require_child_uid_reaped'), \
                    patch.object(agent_runtime,'load_credential',side_effect=lambda _:json.loads(target.read_bytes())), \
                    patch.object(agent_runtime.os,'chown'), \
                    patch.object(agent_runtime.subprocess,'Popen',side_effect=popen), \
                    patch.object(agent_runtime,'bounded_communicate',side_effect=communicate):
                text,_=agent_runtime.subscription(connection,'grok-4.7',AgentRequest('test','fixture','job',Path(temp)),None)
        self.assertEqual(text,'done')
        self.assertEqual(seen['file'],'r1','the renewal is written back before the call ends')
        self.assertTrue(seen['parallel'],'other calls stop waiting for the renewing call')
        self.assertEqual(seen['lock'],'agent_credential_busy','the renewing call keeps its own lease')

    def test_two_calls_in_one_worker_share_the_lease_across_a_renewal(self):
        # Three slots run two calls in one worker process (2026-11-20 trial). Near expiry the second
        # call must wait for the renewing one's exclusive lease, and run beside it once the renewal is
        # written back; only the renewing client ever used the refresh token.
        import threading,time,types
        from climbing_ingest_worker import agent_runtime,codex_environment
        child=types.SimpleNamespace(uid=62010,gid=62010,environment={})
        def grok(refresh,seconds):
            stamp=time.strftime('%Y-%m-%dT%H:%M:%S',time.gmtime(time.time()+seconds))+'.929143703Z'
            return {'https://auth.x.ai::fixture':{'user_id':'u','key':'k-'+refresh,'refresh_token':refresh,'expires_at':stamp}}
        in_call,refused,written,finished=(threading.Event() for _ in range(4))
        seen={'clients':0}
        with TemporaryDirectory() as temp:
            target=Path(temp)/'credentials.json'
            target.write_bytes(canonical(grok('r0',600)))
            connection={'provider':'xai','access_type':'subscription','credential_file':str(target),'capabilities':{}}
            class Running:
                returncode=0;pid=0
                def __init__(self,args,**_):self.cache=Path(args[args.index('--leader-socket')+1]).parent
                def poll(self):return 0
            def popen(args,**kwargs):
                seen['clients']+=1;return Running(args)
            def communicate(process,prompt,timeout,tick=None):
                in_call.set();refused.wait(5)
                (process.cache/'auth.json').write_bytes(canonical(grok('r1',6*3600)))  # renews in flight
                tick();written.set();finished.wait(5)
                return json.dumps({'stopReason':'end_turn','result':'done','modelUsage':{}}),''
            def second():
                in_call.wait(5)
                try:
                    with agent_runtime.subscription_slot(connection,timeout=0.2):seen['before']='admitted'
                except AgentError as error:seen['before']=error.error_code
                refused.set();written.wait(5)
                try:
                    with agent_runtime.subscription_slot(connection,timeout=0.2):seen['after']='admitted'
                except AgentError as error:seen['after']=error.error_code
                finished.set()
            other=threading.Thread(target=second);other.start()
            with patch.object(codex_environment,'codex_child_process_config',return_value=child), \
                    patch.object(codex_environment,'codex_popen_kwargs',return_value={}), \
                    patch.object(codex_environment,'require_child_uid_reaped'), \
                    patch.object(agent_runtime,'load_credential',side_effect=lambda _:json.loads(target.read_bytes())), \
                    patch.object(agent_runtime.os,'chown'), \
                    patch.object(agent_runtime.subprocess,'Popen',side_effect=popen), \
                    patch.object(agent_runtime,'bounded_communicate',side_effect=communicate):
                text,_=agent_runtime.subscription(connection,'grok-4.7',AgentRequest('test','fixture','job',Path(temp)),None)
            other.join(5)
            final=json.loads(target.read_bytes())['https://auth.x.ai::fixture']['refresh_token']
        self.assertEqual(text,'done')
        self.assertEqual(seen['before'],'agent_credential_busy','near expiry the second call waits for the renewing one')
        self.assertEqual(seen['after'],'admitted','after the write-back it runs beside it')
        self.assertEqual(seen['clients'],1,'only the renewing client ran while renewal was due')
        self.assertEqual(final,'r1')

    @unittest.skipUnless(os.geteuid() == 0, 'the real child-UID reaper needs root, as the inference workers run')
    def test_a_second_client_in_one_worker_is_refused_never_killed(self):
        # The child-UID reaper runs for real here (not patched): with two clients in one process, the first
        # call's cleanup SIGKILLed the second's client (3-slot trial, 2026-11-20 05:23). The second must be
        # refused before its client starts.
        import threading,time,types
        from climbing_ingest_worker import agent_runtime,codex_environment
        child=types.SimpleNamespace(uid=62010,gid=62010,environment={})
        stamp=time.strftime('%Y-%m-%dT%H:%M:%S',time.gmtime(time.time()+6*3600))+'.929143703Z'
        credential={'https://auth.x.ai::fixture':{'user_id':'u','key':'k','refresh_token':'r','expires_at':stamp}}
        in_call,refused=threading.Event(),threading.Event()
        started,seen=[],{}
        class Running:
            returncode=0;pid=0
            def poll(self):return 0
        def popen(args,**kwargs):
            started.append(threading.current_thread().name);return Running()
        def communicate(process,prompt,timeout,tick=None):
            in_call.set();refused.wait(5)
            return json.dumps({'stopReason':'end_turn','result':'done','modelUsage':{}}),''
        with TemporaryDirectory() as temp:
            target=Path(temp)/'credentials.json';target.write_bytes(canonical(credential))
            connection={'provider':'xai','access_type':'subscription','credential_file':str(target),'capabilities':{}}
            def call(name):
                try:
                    seen[name]=agent_runtime.subscription(connection,'grok-4.7',AgentRequest('test','fixture','job',Path(temp)),None)[0]
                except AgentError as error:
                    seen[name]=error.error_code
            def second():
                in_call.wait(5);call('second');refused.set()
            with patch.object(codex_environment,'codex_child_process_config',return_value=child), \
                    patch.object(codex_environment,'codex_popen_kwargs',return_value={}), \
                    patch.object(agent_runtime,'load_credential',side_effect=lambda _:json.loads(target.read_bytes())), \
                    patch.object(agent_runtime.os,'chown'), \
                    patch.object(agent_runtime.subprocess,'Popen',side_effect=popen), \
                    patch.object(agent_runtime,'bounded_communicate',side_effect=communicate):
                other=threading.Thread(target=second,name='second');other.start()
                call('first');other.join(5)
        self.assertEqual(seen['first'],'done')
        self.assertEqual(seen['second'],'agent_native_client_busy','refused, so no second client exists to be killed')
        self.assertEqual(started,['MainThread'],'only the first call started a client')

    def test_native_subscription_errors_use_both_streams_and_never_disclose_credentials(self):
        secret='fixture-secret-must-never-appear'
        cases=[
            ('The selected model is not supported for this account.','agent_model_unavailable'),
            ('model_not_found','agent_model_unavailable'),
            ('usage_limit_reached','subscription_rate_limited'),
            ('exceeded retry limit, last status: 429 Too Many Requests','subscription_rate_limited'),
            ('invalid_grant','agent_auth_invalid'),
            ('refresh token has already been used','agent_auth_refresh_reused'),
            ('refresh_token_expired','agent_auth_expired'),
            ('token_revoked','agent_auth_revoked'),
            ('Unknown native client failure','agent_subscription_unavailable'),
        ]
        for message,expected in cases:
            for streams in ((json.dumps({'type':'error','message':message,'token':secret}),'native client failed'),
                            ('',message+' '+secret)):
                with self.subTest(message=message,stream=bool(streams[0])):
                    error=subscription_failure(*streams)
                    self.assertEqual(str(error),expected)
                    self.assertNotIn(secret,str(error))
                    self.assertTrue(error.retryable)
                    self.assertTrue(is_waiting_error(error))

    def test_native_rate_limit_preserves_provider_retry_hint(self):
        error=subscription_failure(json.dumps({'type':'error','error':{
            'code':'usage_limit_reached','retry_after_seconds':7200}}),'')
        self.assertEqual(error.error_code,'subscription_rate_limited')
        self.assertGreaterEqual(error.retry_after_seconds,7200)
        self.assertLess(error.retry_after_seconds,7202)

    def test_structured_native_retry_hint_casing_and_units(self):
        now = __import__('time').time()
        cases = (
            ({'headers': {'Retry-After': '90'}}, 90),
            ({'error': {'retryAfter': 120}}, 120),
            ({'error': {'retryAfterMs': 125000}}, 125),
            ({'error': {'resetsAt': int((now + 150) * 1000)}}, 149),
            ({'error': {'resetAt': __import__('datetime').datetime.fromtimestamp(
                now + 180, __import__('datetime').timezone.utc).isoformat()}}, 178),
        )
        for hint, minimum in cases:
            with self.subTest(hint=hint):
                error = subscription_failure(json.dumps({'type': 'error', 'message': 'rate limit', **hint}), '')
                self.assertGreaterEqual(error.retry_after_seconds, minimum)
                self.assertLess(error.retry_after_seconds, minimum + 4)
        for invalid in ({'retryAfter': True}, {'retryAfterMs': 1e30}, {'resetsAt': 10**100},
                        {'resetAt': '2026-11-23T03:00:00'}, {'retryAfter': -1}):
            with self.subTest(invalid=invalid):
                self.assertEqual(subscription_failure(json.dumps({'message': 'rate limit', 'error': invalid}),
                                                      '').retry_after_seconds, 0)
        unexhausted = {'message': 'rate limit', 'rateLimits': {'primary': {
            'usedPercent': 20, 'resetsAt': int((now + 3600) * 1000)}}}
        self.assertEqual(subscription_failure(json.dumps(unexhausted), '').retry_after_seconds, 0)

    def test_local_model_is_optional_and_only_uses_the_commissioned_internal_endpoint(self):
        with TemporaryDirectory() as temp:
            request=AgentRequest('test','Inspect source','job',Path(temp))
            reply={'choices':[{'finish_reason':'stop','message':{'content':'{"digit":7}'}}]}
            connection={'provider':'compatible','access_type':'api','credential_file':None,'endpoint':'http://rockingest-local-model:8000/v1'}
            with patch('climbing_ingest_worker.agent_runtime.api_post',return_value=reply) as post:
                self.assertEqual(native_api(connection,'owner-selected-local',request)[0],'{"digit":7}')
                self.assertEqual(post.call_args.args[1],{})
            for endpoint in ('http://127.0.0.1:8000/v1','http://169.254.169.254/latest','http://rockingest-local-model:5432/v1',
                             'https://user:password@provider.test/v1','https://provider.test/v1?credential=unsafe'):
                with self.subTest(endpoint=endpoint),patch('climbing_ingest_worker.agent_runtime.api_post') as post:
                    with self.assertRaisesRegex(AgentError,'agent_endpoint_invalid'):
                        native_api({**connection,'endpoint':endpoint},'local-model',request)
                    post.assert_not_called()

    def test_provider_usage_cannot_persist_echoed_credentials_or_invalid_counters(self):
        self.assertEqual(reported_usage({'input_tokens':10,'output_tokens':False,'secret':'private',
          'prompt_tokens':-1,'cache_read_input_tokens':2,'totalTokenCount':10**13}),
          {'input_tokens':10,'cache_read_input_tokens':2})
        self.assertEqual(reported_usage(None),{})

    def test_subscription_read_policy_accepts_argument_order_and_rejects_private_paths(self):
        pattern=gemini_read_policy_pattern(Path('/tmp/source-review'))
        for value in ({'file_path':'/tmp/source-review/page.png'},
                      {'start_line':1,'file_path':'/tmp/source-review/page.txt','end_line':5}):
            self.assertIsNotNone(re.fullmatch(pattern,json.dumps(value)))
        for value in ({'file_path':'/tmp/source-review/../auth.json'},
                      {'file_path':'/etc/topomare/secrets/key'},
                      {'file_path':'/tmp/source-review/page.png','command':'cat private'},
                      {'file_path':'/tmp/source-review/page.png','start_line':'1'}):
            self.assertIsNone(re.fullmatch(pattern,json.dumps(value)))

    def test_strict_output_rejects_duplicate_keys_and_nonfinite_numbers(self):
        for value in ('{"route":1,"route":2}','{"grade":NaN}','{"grade":Infinity}','{"grade":-Infinity}'):
            with self.subTest(value=value),self.assertRaises(AgentError):strict_json(value)
        self.assertEqual(strict_json('{"name":"Baía","value":null}'),{'name':'Baía','value':None})

    def test_image_path_rejects_symlinks_parent_symlinks_and_escape_before_read(self):
        with TemporaryDirectory() as temp:
            root=Path(temp);cwd=root/'source';cwd.mkdir();outside=root/'credential.png';outside.write_bytes(b'private')
            (cwd/'link.png').symlink_to(outside);(cwd/'parent').symlink_to(root,target_is_directory=True)
            for image in (outside,cwd/'link.png',cwd/'parent'/'credential.png'):
                with self.subTest(image=image),self.assertRaisesRegex(AgentError,'agent_image_path_rejected'):
                    validated_images(AgentRequest('test','prompt','job',cwd,images=(image,)))

    def test_all_native_providers_receive_original_image_and_configured_model(self):
        with TemporaryDirectory() as temp:
            root=Path(temp);image=root/'source.png';image.write_bytes(b'original-source-pixels')
            schema={'type':'object','properties':{'digit':{'type':'integer'}},'required':['digit'],'additionalProperties':False}
            request=AgentRequest('test','Inspect source','job',root,images=(image,),output_schema=schema)
            replies={
                'openai':{'status':'completed','output':[{'type':'message','content':[{'type':'output_text','text':'{"digit":7}'}]}]},
                'anthropic':{'stop_reason':'end_turn','content':[{'type':'text','text':'{"digit":7}'}]},
                'google':{'candidates':[{'finishReason':'STOP','content':{'parts':[{'text':'{"digit":7}'}]}}]},
                'compatible':{'choices':[{'finish_reason':'stop','message':{'content':'{"digit":7}'}}]}}
            encoded=base64.b64encode(image.read_bytes()).decode()
            for provider,reply in replies.items():
                connection={'provider':provider,'access_type':'api','credential_file':'private-test-file','endpoint':'https://provider.test/v1'}
                with self.subTest(provider=provider),patch('climbing_ingest_worker.agent_runtime.load_credential',return_value={'apiKey':'test-only'}),patch(
                    'climbing_ingest_worker.agent_runtime.api_post',return_value=reply) as post:
                    text,_=native_api(connection,'model-selected-by-owner',request)
                    self.assertEqual(strict_json(text),{'digit':7})
                    url,headers,payload,timeout=post.call_args.args
                    self.assertIn(encoded,json.dumps(payload))
                    self.assertNotIn('test-only',json.dumps(payload))
                    self.assertIn('model-selected-by-owner',url if provider=='google' else payload['model'])
                    self.assertIn('additionalProperties',json.dumps(payload))
                    if provider=='openai':self.assertFalse(payload['store'])

    def test_native_truncated_and_refused_outputs_fail_closed(self):
        with TemporaryDirectory() as temp:
            request=AgentRequest('test','prompt','job',Path(temp))
            with patch('climbing_ingest_worker.agent_runtime.load_credential',return_value={'apiKey':'test-only'}):
                for provider,reply in [('openai',{'status':'incomplete'}),('anthropic',{'stop_reason':'max_tokens'}),
                    ('google',{'candidates':[{'finishReason':'MAX_TOKENS'}]}),('compatible',{'choices':[{'finish_reason':'length'}]})]:
                    with self.subTest(provider=provider),patch('climbing_ingest_worker.agent_runtime.api_post',return_value=reply),self.assertRaises(AgentError):
                        native_api({'provider':provider,'access_type':'api','credential_file':'test','endpoint':'https://test.invalid/v1'},'chosen',request)


    def test_refresh_stays_bound_to_the_commissioned_account(self):
        token=lambda sub:'header.'+base64.urlsafe_b64encode(canonical({'sub':sub})).decode().rstrip('=')+'.signature'
        self.assertEqual(credential_account('google',{'id_token':token('account-a')}),'account-a')
        self.assertNotEqual(credential_account('google',{'refresh_token':'account-a'}),credential_account('google',{'refresh_token':'account-b'}))
        self.assertEqual(credential_account('anthropic',{'claudeAiOauth':{'accountUuid':'a','accessToken':'changed'}}),'a')
        self.assertEqual(credential_account('anthropic',{'accountUuid':'a','claudeAiOauth':{'refreshToken':'rotated'}}),'a')

    def test_claude_subscription_prepares_its_home_before_the_child_owns_it(self):
        import types
        from climbing_ingest_worker import agent_runtime,codex_environment
        events=[]
        def chown(path,uid,gid,**reclaim):
            if reclaim:return  # the disposable tree's own cleanup
            path=Path(path)
            events.append((path.name,sorted(p.name for p in path.iterdir()) if path.is_dir() else None))
        class Finished:
            returncode=0
            def poll(self):return 0
        child=types.SimpleNamespace(uid=62010,gid=62010,environment={})
        reply=json.dumps({'structured_output':{'ok':True},'modelUsage':{'claude-opus-5-5':{}}})
        with TemporaryDirectory() as temp, \
                patch.object(codex_environment,'codex_child_process_config',return_value=child), \
                patch.object(codex_environment,'codex_popen_kwargs',return_value={}), \
                patch.object(codex_environment,'require_child_uid_reaped'), \
                patch.object(agent_runtime,'load_credential',return_value={'accountUuid':'a','claudeAiOauth':{'refreshToken':'r'}}), \
                patch.object(agent_runtime,'credential_lock'), \
                patch.object(agent_runtime.os,'chown',side_effect=chown), \
                patch.object(agent_runtime.subprocess,'Popen',return_value=Finished()) as popen, \
                patch.object(agent_runtime,'bounded_communicate',return_value=(reply,'')):
            request=AgentRequest('test','prompt','job',Path(temp),output_schema={'type':'object'})
            text,_=agent_runtime.subscription({'provider':'anthropic','access_type':'subscription','credential_file':'unused','capabilities':{}},'claude-opus-5-5',request,None)
        self.assertEqual(json.loads(text),{'ok':True})
        # The controller lacks DAC override: every client file exists before
        # the home directory is handed to the child, and that happens last.
        self.assertEqual(events[-1],('home',['.claude','.claude.json']))
        self.assertNotIn('--bare',popen.call_args.args[0])

    def grok_subscription(self,reply,model='grok-4.7'):
        import types
        from climbing_ingest_worker import agent_runtime,codex_environment
        events=[];files={}
        def chown(path,uid,gid,**reclaim):
            if reclaim:return
            path=Path(path)
            events.append((path.name,sorted(p.name for p in path.iterdir()) if path.is_dir() else None))
        class Finished:
            returncode=0
            def poll(self):return 0
        def communicate(process,prompt,timeout,tick=None):
            arguments=popen.call_args.args[0]
            files['prompt']=Path(arguments[arguments.index('--prompt-file')+1]).read_text()
            files['config']=(Path(popen.call_args.kwargs['env']['GROK_HOME'])/'config.toml').read_text()
            files['stdin']=prompt
            return json.dumps(reply),''
        child=types.SimpleNamespace(uid=62010,gid=62010,environment={})
        credential={'https://auth.x.ai::client':{'user_id':'user-a','refresh_token':'r','key':'k'}}
        with TemporaryDirectory() as temp, \
                patch.object(codex_environment,'codex_child_process_config',return_value=child), \
                patch.object(codex_environment,'codex_popen_kwargs',return_value={}), \
                patch.object(codex_environment,'require_child_uid_reaped'), \
                patch.object(agent_runtime,'load_credential',return_value=credential), \
                patch.object(agent_runtime,'credential_lock'), \
                patch.object(agent_runtime.os,'chown',side_effect=chown), \
                patch.object(agent_runtime.subprocess,'Popen',return_value=Finished()) as popen, \
                patch.object(agent_runtime,'bounded_communicate',side_effect=communicate):
            request=AgentRequest('test','Inspect source','job',Path(temp),output_schema={'type':'object'},
                                 reasoning_settings={'reasoning_effort':'high'})
            connection={'provider':'xai','access_type':'subscription','credential_file':'unused','capabilities':{}}
            text,usage=agent_runtime.subscription(connection,model,request,None)
            return text,usage,popen.call_args.args[0],events,files,temp

    def test_grok_subscription_reads_only_the_source_and_returns_structured_output(self):
        reply={'stopReason':'end_turn','structuredOutput':{'ok':True},'usage':{'input_tokens':5},
               'modelUsage':{'grok-4.7-build':{}}}
        text,usage,arguments,events,files,cwd=self.grok_subscription(reply)
        self.assertEqual(json.loads(text),{'ok':True})
        self.assertEqual(usage,{'input_tokens':5})
        self.assertEqual(events[-1],('home',['.grok']))
        for flag in ('--disable-web-search','--no-subagents','--no-plan'):self.assertIn(flag,arguments)
        self.assertEqual(arguments[arguments.index('--tools')+1],'read_file')
        self.assertEqual(arguments[arguments.index('--disallowed-tools')+1],'search_tool,use_tool')
        self.assertEqual(arguments[arguments.index('--permission-mode')+1],'dontAsk')
        self.assertEqual(arguments[arguments.index('--reasoning-effort')+1],'high')
        self.assertIn('--json-schema',arguments)
        self.assertIn('Inspect source',files['prompt'])
        self.assertEqual(files['stdin'],'')
        self.assertIn(f'Read({cwd}/**)',files['config'])
        self.assertRegex(files['config'],r'allow = \[.*Read\(/[^"]*/prompt\.txt\)')
        self.assertRegex(files['config'],r'deny = \[.*Read\(/[^"]*/home/\*\*\)')
        self.assertIn('auto_update = false',files['config'])

    def test_grok_subscription_rejects_substituted_models_and_unfinished_turns(self):
        for reply in ({'stopReason':'end_turn','structuredOutput':{},'modelUsage':{'grok-4.5':{}}},
                      {'stopReason':'max_turns','structuredOutput':{},'modelUsage':{'grok-4.7':{}}}):
            with self.subTest(reply=reply),self.assertRaises(AgentError) as raised:
                self.grok_subscription(reply)
            if reply['stopReason']!='end_turn':
                self.assertEqual(raised.exception.error_code,'agent_incomplete_output')

    def test_unclassified_failure_reports_enums_and_markers_without_text(self):
        stdout=json.dumps({'type':'result','subtype':'error_during_execution','is_error':True,'num_turns':7,
                           'result':'secret source words Overloaded'})
        shape=failure_shape(stdout,'secret stderr line: socket hang up',1)
        self.assertEqual(shape,'rc=1 type=result subtype=error_during_execution is_error=True num_turns=7 '
                               'markers=overloaded,socket_hang_up')
        self.assertNotIn('secret',failure_shape('secret words','more secret',2))
        with patch('sys.stderr'):
            self.assertEqual(unclassified_failure('anthropic',stdout,'',1).error_code,'agent_subscription_unavailable')
            capped=json.dumps({'type':'result','subtype':'error_max_turns','is_error':True,'num_turns':25})
            self.assertEqual(unclassified_failure('anthropic',capped,'',1).error_code,'agent_incomplete_output')
            api=json.dumps({'type':'result','subtype':'success','terminal_reason':'api_error','is_error':True})
            self.assertEqual(unclassified_failure('anthropic',api,'',1).error_code,'agent_provider_error')
            self.assertEqual(unclassified_failure('anthropic',api,'',1,900).error_code,'agent_provider_cutoff')
            grok=json.dumps({'stopReason':'cancelled','num_turns':24})
            self.assertEqual(unclassified_failure('xai',grok,'',1).error_code,'agent_incomplete_output')
            limited=json.dumps({'type':'result','terminal_reason':'api_error','api_error_status':429,'is_error':True,
                                'error':{'resets_at':__import__('time').time()+120}})
            error=unclassified_failure('anthropic',limited,'',1)
            self.assertEqual(error.error_code,'subscription_rate_limited')
            self.assertTrue(100<error.retry_after_seconds<=122)

    def test_grok_turn_shape_reports_tool_outcomes_without_text(self):
        with TemporaryDirectory() as root:
            home,cwd=Path(root)/'grok',Path(root)/'work'
            stream=home/'sessions'/'encoded'/'session'/'updates.jsonl';stream.parent.mkdir(parents=True);cwd.mkdir()
            (cwd/'page.png').write_bytes(b'x')
            wrap=lambda update:{'method':'session/update','timestamp':1,'params':{'sessionId':'s','update':update}}
            events=[wrap({'sessionUpdate':'agent_message_chunk','content':{'text':'secret source words'}}),
                    wrap({'sessionUpdate':'tool_call','toolCallId':'1','title':'Read page.png','kind':'read',
                          'rawInput':{'file_path':str(cwd/'page.png')}}),
                    wrap({'sessionUpdate':'tool_call_update','toolCallId':'1','status':'completed'}),
                    wrap({'sessionUpdate':'tool_call','toolCallId':'2','title':'grep secret words','kind':'search',
                          'rawInput':{'pattern':'secret words','glob':'*.json'}}),
                    wrap({'sessionUpdate':'tool_call_update','toolCallId':'2','status':'failed'}),
                    wrap({'sessionUpdate':'tool_call','toolCallId':'3','title':'/etc/passwd','rawInput':{'path':'/etc/passwd'}}),
                    wrap({'sessionUpdate':'tool_call_update','toolCallId':'3','status':'failed'}),
                    {'type':'message','role':'assistant','content':'secret answer'}]
            stream.write_text('\n'.join(json.dumps(e) for e in events)+'\nnot json\n')
            shape=grok_turn_shape(home,cwd)
        self.assertNotIn('secret',shape)
        self.assertIn('Read:read:completed:cwd:file:.png*1',shape)
        self.assertIn('grep:search:failed:glob.pattern*1',shape)
        self.assertIn('-:-:failed:outside:',shape)
        self.assertIn('message:content.role.type*1',shape)
        self.assertIn('unparsed*1',shape)
        self.assertEqual(grok_turn_shape(Path(root)/'gone',Path(root)),'shape=empty')

    def test_a_failed_grok_turn_names_its_result_and_tool_outcomes_without_text(self):
        with TemporaryDirectory() as root:
            home,cwd=Path(root)/'grok',Path(root)/'work'
            stream=home/'sessions'/'encoded'/'session'/'updates.jsonl';stream.parent.mkdir(parents=True);cwd.mkdir()
            copy=home/'sessions'/'encoded'/'session'/'prompts'/'prompt_0.txt';copy.parent.mkdir();copy.write_text('secret task')
            wrap=lambda update:{'method':'session/update','params':{'sessionId':'s','update':update}}
            events=[wrap({'sessionUpdate':'tool_call','toolCallId':'1','title':'Read','kind':'read',
                          'rawInput':{'target_file':str(copy),'offset':399,'limit':1}}),
                    wrap({'sessionUpdate':'tool_call_update','toolCallId':'1','status':'failed'})]
            stream.write_text('\n'.join(json.dumps(e) for e in events)+'\n')
            stdout=json.dumps({'stopReason':'cancelled','num_turns':24,'result':'secret answer'})
            note=grok_failure_note(home,cwd,stdout,'permission denied for secret path',1,212.7)
        self.assertNotIn('secret',note)
        self.assertIn('rc=1',note);self.assertIn('stopReason=cancelled',note);self.assertIn('num_turns=24',note)
        self.assertIn('permission_denied',note);self.assertIn('elapsed=212',note)
        self.assertIn('Read:read:failed:outside:file:.txt*1',note)

    def test_grok_is_told_its_only_tool_the_exact_image_files_and_not_to_read_the_task_file(self):
        with TemporaryDirectory() as root:
            cwd=Path(root)
            note=grok_runtime_note(cwd,(cwd/'context-1.png',cwd/'context-2.png'))
            self.assertIn('your only tool is read_file',note)
            self.assertIn('context-1.png, context-2.png',note)
            self.assertIn('no offset or limit',note)
            self.assertIn('do not read task-input.json',note)
            self.assertIn('no shell and no Python',note)
            self.assertNotIn(root,note,'file names relative to its working directory')
            self.assertNotIn('original images are',grok_runtime_note(cwd,()))

    def test_grok_inspection_requires_completed_reads_of_every_exact_original(self):
        from climbing_ingest_worker.agent_runtime import grok_image_inspection
        with TemporaryDirectory() as root:
            home, cwd = Path(root)/'grok', Path(root)/'work'
            stream = home/'sessions'/'task'/'updates.jsonl'
            stream.parent.mkdir(parents=True); cwd.mkdir()
            images = (cwd/'one.png', cwd/'two.png')
            events = [
                {'sessionUpdate': 'tool_call', 'toolCallId': '1', 'kind': 'read', 'rawInput': {'file_path': 'one.png'}},
                {'sessionUpdate': 'tool_call_update', 'toolCallId': '1', 'status': 'completed'},
                {'sessionUpdate': 'tool_call', 'toolCallId': '2', 'kind': 'read', 'rawInput': {'file_path': 'two.png'}},
                {'sessionUpdate': 'tool_call_update', 'toolCallId': '2', 'status': 'failed'},
                {'sessionUpdate': 'agent_message_chunk', 'content': {'text': 'I inspected everything.'}}]
            def save():
                stream.write_text('\n'.join(json.dumps({'params': {'update': e}}) for e in events))
            save()
            self.assertEqual(grok_image_inspection(home, cwd, images),
                             {'required': 2, 'readAttachments': [1], 'complete': False})
            events.append({'sessionUpdate': 'tool_call_update', 'toolCallId': '2', 'status': 'completed'})
            save()
            self.assertTrue(grok_image_inspection(home, cwd, images)['complete'])
            stream.unlink()
            self.assertFalse(grok_image_inspection(home, cwd, images)['complete'])

    def test_grok_refresh_stays_bound_to_the_signed_in_user(self):
        value=lambda user,refresh:{'https://auth.x.ai::client':{'user_id':user,'refresh_token':refresh}}
        self.assertEqual(credential_account('xai',value('user-a','one')),credential_account('xai',value('user-a','rotated')))
        self.assertNotEqual(credential_account('xai',value('user-a','one')),credential_account('xai',value('user-b','one')))
        # A second client entry of the same user is one sign-in; two users are not.
        self.assertEqual(credential_account('xai',{**value('user-a','one'),'https://other::client':{'user_id':'user-a','refresh_token':'two'}}),
                         credential_account('xai',value('user-a','one')))
        self.assertEqual(credential_account('xai',{**value('user-a','one'),'https://other::client':{'user_id':'user-b'}}),
                         credential_account('xai',value('user-a','one')))
        self.assertIsNone(credential_account('xai',{**value('user-a','one'),'https://other::client':{'user_id':'user-b','refresh_token':'r'}}))

    def test_pipe_drain_handles_output_before_stdin_is_consumed(self):
        script="import sys;sys.stdout.write('x'*200000);sys.stdout.flush();data=sys.stdin.read();sys.stderr.write(str(len(data)))"
        process=subprocess.Popen([sys.executable,'-c',script],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        stdout,stderr=bounded_communicate(process,'y'*300000,5)
        self.assertEqual(len(stdout),200000);self.assertEqual(stderr,'300000')


if __name__=='__main__':unittest.main()
