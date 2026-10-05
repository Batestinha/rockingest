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
    canonical,credential_account,image_content,native_api,select_assignment,
    strict_json,validated_images,reported_usage,gemini_read_policy_pattern,subscription_failure,is_waiting_error)


class AgentRuntimeTest(unittest.TestCase):
    def test_native_subscription_errors_use_both_streams_and_never_disclose_credentials(self):
        secret='fixture-secret-must-never-appear'
        cases=[
            ('The selected model is not supported for this account.','agent_model_unavailable'),
            ('model_not_found','agent_model_unavailable'),
            ('usage_limit_reached','subscription_rate_limited'),
            ('invalid_grant','agent_auth_unavailable'),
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

    def test_local_model_is_optional_and_only_uses_the_commissioned_internal_endpoint(self):
        with TemporaryDirectory() as temp:
            request=AgentRequest('test','Inspect source','job',Path(temp))
            reply={'choices':[{'finish_reason':'stop','message':{'content':'{"digit":7}'}}]}
            connection={'provider':'compatible','credential_file':None,'endpoint':'http://rockingest-local-model:8000/v1'}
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

    def test_role_assignment_pins_provider_model_effort_and_account_order(self):
        default={'provider':'anthropic','model':'kept-model','reasoningEffort':'medium','accountPreferences':['a','b']}
        override={'provider':'openai','model':'verified-model','reasoningEffort':'high','accountPreferences':[]}
        settings={'assignments':{'default':default,'overrides':{'verification':override}}}
        self.assertEqual(select_assignment(settings,'fact_correction'),override)
        self.assertEqual(select_assignment(settings,'runtime_review'),override)
        self.assertEqual(select_assignment(settings,'candidate_review'),override)
        self.assertEqual(select_assignment(settings,'connection_test'),default)
        self.assertEqual(settings['assignments']['default']['model'],'kept-model')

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
                        native_api({'provider':provider,'credential_file':'test','endpoint':'https://test.invalid/v1'},'chosen',request)

    def test_reasoning_effort_is_mapped_per_native_provider(self):
        with TemporaryDirectory() as temp:
            request=AgentRequest('test','prompt','job',Path(temp),reasoning_effort='high')
            replies={'openai':{'status':'completed','output':[{'type':'message','content':[{'type':'output_text','text':'{}'}]}]},
                'anthropic':{'stop_reason':'end_turn','content':[{'type':'text','text':'{}'}]},
                'google':{'candidates':[{'finishReason':'STOP','content':{'parts':[{'text':'{}'}]}}]},
                'compatible':{'choices':[{'finish_reason':'stop','message':{'content':'{}'}}]}}
            for provider,reply in replies.items():
                with self.subTest(provider=provider),patch('climbing_ingest_worker.agent_runtime.load_credential',return_value={'apiKey':'test'}),patch(
                    'climbing_ingest_worker.agent_runtime.api_post',return_value=reply) as post:
                    model='gemini-2.5-pro' if provider=='google' else 'model'
                    if provider=='google':request=AgentRequest('test','prompt','job',Path(temp),reasoning_budget=24576)
                    else:request=AgentRequest('test','prompt','job',Path(temp),reasoning_effort='high')
                    native_api({'provider':provider,'credential_file':'test','endpoint':'https://provider.test/v1'},model,request)
                    payload=post.call_args.args[2]
                    if provider=='openai':self.assertEqual(payload['reasoning']['effort'],'high')
                    elif provider=='anthropic':self.assertEqual(payload['output_config']['effort'],'high')
                    elif provider=='google':self.assertEqual(payload['generationConfig']['thinkingConfig']['thinkingBudget'],24576)
                    else:self.assertEqual(payload['reasoning_effort'],'high')

    def test_refresh_stays_bound_to_the_commissioned_account(self):
        token=lambda sub:'header.'+base64.urlsafe_b64encode(canonical({'sub':sub})).decode().rstrip('=')+'.signature'
        self.assertEqual(credential_account('google',{'id_token':token('account-a')}),'account-a')
        self.assertNotEqual(credential_account('google',{'refresh_token':'account-a'}),credential_account('google',{'refresh_token':'account-b'}))
        self.assertEqual(credential_account('anthropic',{'claudeAiOauth':{'accountUuid':'a','accessToken':'changed'}}),'a')

    def test_pipe_drain_handles_output_before_stdin_is_consumed(self):
        script="import sys;sys.stdout.write('x'*200000);sys.stdout.flush();data=sys.stdin.read();sys.stderr.write(str(len(data)))"
        process=subprocess.Popen([sys.executable,'-c',script],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        stdout,stderr=bounded_communicate(process,'y'*300000,5)
        self.assertEqual(len(stdout),200000);self.assertEqual(stderr,'300000')


if __name__=='__main__':unittest.main()
