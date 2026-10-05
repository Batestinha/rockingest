from copy import deepcopy
from datetime import datetime,timezone,timedelta
from pathlib import Path
import unittest
from unittest.mock import patch
from climbing_ingest_worker import task_routing as routing
from climbing_ingest_worker.agent_catalog import public_identity
from climbing_ingest_worker.agent_runtime import AgentRequest,native_api

def policies():
    return {'version':2,'preferredAccountId':None,'tasks':{role:{'startingCategory':category,'startingEffort':effort,
        'allowedCategories':['efficient','balanced','frontier'],'override':None} for role,category,effort in
        [('extraction','efficient','medium'),('verification','balanced','high'),('recovery','frontier','high')]}}

def account(id,model='gpt-6-luna',effort='medium',vision=True):
    return {'id':id,'provider':'openai','access_type':'subscription','credential_file':'private','enabled':True,
        'capabilities':{'modelCatalog':{'models':[model],'entries':[{'model':model,'reasoningEfforts':['low','medium','high'],'inputModalities':['text','image']}]},
        'verifiedConfigurations':[{'model':model,'reasoningEffort':effort,'reasoningBudget':None,'vision':vision,'registryVersion':routing.registry()['version']}]}}

class TaskRoutingTests(unittest.TestCase):
    def test_preference_order_and_same_configuration_fallback_precede_automatic_policy(self):
        policy=policies();policy['tasks']['extraction']['override']={'provider':'openai','model':'gpt-6.1-sol','reasoningEffort':'high','accountPreferences':['second','first']}
        rows=[account('first','gpt-6.1-sol','high'),account('second','gpt-6.1-sol','high'),account('other','gpt-6.1-sol','high'),account('automatic')]
        preview=routing.enumerate_candidates(policy,rows,'topo_extraction',{})
        self.assertEqual([v['connectionId'] for v in preview['candidates'] if v['accessChecked']][:3],['second','first','other'])
        rows[1]['cooldown_until']=datetime.now(timezone.utc)+timedelta(minutes=5)
        self.assertEqual(routing.enumerate_candidates(policy,rows,'topo_extraction',{})['next']['connectionId'],'first')
        for row in rows[:3]:row['enabled']=False
        self.assertEqual(routing.enumerate_candidates(policy,rows,'topo_extraction',{})['next']['connectionId'],'automatic')

    def test_evidence_can_cross_categories_but_never_override_hard_eligibility(self):
        policy=policies();rows=[account('start'),account('evidence','gpt-6-astra')]
        key=routing.configuration_key(rows[1],'gpt-6-astra','medium',None)
        stats={key:{'assessed':10,'passed':10,'failed':0}}
        preview=routing.enumerate_candidates(policy,rows,'topo_extraction',stats)
        self.assertEqual(preview['next']['connectionId'],'evidence')
        self.assertEqual(preview['next']['basis'],'observed_results')
        policy['tasks']['extraction']['allowedCategories']=['efficient']
        self.assertEqual(routing.enumerate_candidates(policy,rows,'topo_extraction',stats)['next']['connectionId'],'start')
        policy=policies();rows[1]['capabilities']['modelCatalog']['entries'][0]['inputModalities']=['text']
        self.assertEqual(routing.enumerate_candidates(policy,rows,'topo_extraction',stats)['next']['connectionId'],'start')

    def test_request_success_and_small_samples_do_not_replace_the_prior(self):
        rows=[account('start'),account('other','gpt-6-astra')]
        key=routing.configuration_key(rows[1],'gpt-6-astra','medium',None)
        for stats in [{},{key:{'assessed':2,'passed':2,'failed':0}},{key:{'succeeded':1000}}]:
            self.assertEqual(routing.enumerate_candidates(policies(),rows,'topo_extraction',stats)['next']['connectionId'],'start')

    def test_text_access_check_does_not_qualify_vision_and_unknown_models_need_classification(self):
        row=account('a',vision=False)
        row['capabilities']['testedModels']=['gpt-6-luna']
        self.assertIsNone(routing.enumerate_candidates(policies(),[row],'topo_extraction',{})['next'])
        unknown=account('unknown','future-model','model_default')
        self.assertIsNone(routing.enumerate_candidates(policies(),[unknown],'topo_extraction',{})['next'])
        unknown['capabilities']['modelCategories']={'future-model':'efficient'}
        self.assertIsNotNone(routing.enumerate_candidates(policies(),[unknown],'topo_extraction',{})['next'])

    def test_native_controls_keep_budget_and_fixed_reasoning_distinct(self):
        self.assertEqual(routing.starting_configuration('google','gemini-2.5-flash',{},'medium'),('model_default',8192))
        self.assertEqual(routing.starting_configuration('minimax','MiniMax-M2.7',{},'high'),('model_default',None))
        self.assertEqual(routing.starting_configuration('qwen','qwen3.8-plus',{},'high'),('xhigh',None))
        self.assertEqual(routing.starting_configuration('openai','gpt-6-luna',{'reasoningEfforts':[]},'high'),('model_default',None))
        self.assertEqual(routing.starting_configuration('anthropic','claude-sonnet-5-5',{},'medium'),('medium',None))
        self.assertEqual(routing.starting_configuration('anthropic','claude-haiku-4-5',{},'medium'),('model_default',8192))

    def test_thinking_budget_cannot_exceed_model_output_capacity(self):
        row=account('limited','gemini-2.5-flash','model_default')
        row.update(provider='google',access_type='api')
        row['capabilities']['verifiedConfigurations']=[{'model':'gemini-2.5-flash','reasoningEffort':'model_default','reasoningBudget':8192,'vision':True}]
        row['capabilities']['modelCatalog']['entries'][0].update(reasoningEfforts=[],outputLimit=4096)
        result=routing.enumerate_candidates(policies(),[row],'topo_extraction',{},output_tokens=1024)
        self.assertIsNone(result['next'])
        self.assertTrue(any('thinking budget' in item['reason'].lower() for item in result['excluded']))

    def test_identity_exports_only_provider_display_metadata(self):
        self.assertEqual(public_identity({'email':'a@example.org','planType':'plus','accessToken':'secret','accountId':'secret-id'}),
            {'email':'a@example.org','source':'provider','plan':'plus'})
        self.assertEqual(public_identity({'email':'not-an-email','tokens':{'email':'wrong@example.org'}})['email'],None)

    def test_provider_adapters_send_only_native_controls_and_exclude_thinking_text(self):
        with patch('climbing_ingest_worker.agent_runtime.load_credential',return_value={'apiKey':'private-fixture'}):
            for provider,model,effort in [('deepseek','deepseek-v4-flash','max'),('qwen','qwen3.8-plus','xhigh'),('mistral','mistral-small-latest','high'),('kimi','kimi-k3','high'),('meta','muse-spark-1.3','low'),('minimax','MiniMax-M2.7',None),('xai','grok-4.7','high'),('zai','glm-5.3','max')]:
                reply={'choices':[{'finish_reason':'stop','message':{'content':[{'type':'thinking','thinking':'private'},{'type':'text','text':'{}'}]}}]}
                with self.subTest(provider=provider),patch('climbing_ingest_worker.agent_runtime.api_post',return_value=reply) as post:
                    text,_=native_api({'provider':provider,'access_type':'api','credential_file':'private'},model,AgentRequest('test','prompt','job',Path('/tmp'),reasoning_effort=effort))
                    self.assertEqual(text,'{}');payload=post.call_args.args[2]
                    self.assertNotIn('reasoning_budget',payload)
                    self.assertEqual(payload.get('reasoning_effort'),effort)
                    if provider=='qwen':self.assertTrue(payload['enable_thinking'])
            reply={'finish_reason':'COMPLETE','message':{'content':[{'type':'thinking','text':'private'},{'type':'text','text':'{}'}]}}
            with patch('climbing_ingest_worker.agent_runtime.api_post',return_value=reply) as post:
                native_api({'provider':'cohere','credential_file':'private'},'command-a-reasoning',AgentRequest('test','prompt','job',Path('/tmp'),reasoning_budget=8192))
                self.assertEqual(post.call_args.args[2]['thinking'],{'type':'enabled','token_budget':8192})

if __name__=='__main__':unittest.main()
