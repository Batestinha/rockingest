from copy import deepcopy
import json
from datetime import datetime,timezone,timedelta
from pathlib import Path
import unittest
from unittest.mock import patch
from climbing_ingest_worker import task_routing as routing,native_reasoning as native
from climbing_ingest_worker.agent_runtime import AgentRequest,native_api,AgentError

def configuration(model='gpt-6-luna',settings=None,**values):
    return {'provider':'openai','accessType':'subscription','endpoint':None,'model':model,'reasoningSettings':settings or {},'accountPreferences':[],**values}
def policies(primary=None,fallbacks=None):
    result={'version':3,'preferredAccountId':None,'tasks':{task:{'primary':None,'fallbacks':[]} for task in routing.TASK_ROLES}}
    result['tasks']['topo_extraction']={'primary':primary or configuration(),'fallbacks':fallbacks or []}
    return result


class EqualPrimaryTests(unittest.TestCase):
    def test_configured_order_does_not_hash_the_work_id(self):
        # The prior with no measurements: gpt-6.1-sol, claude-opus-5-5, grok-4.7.
        # sha256(work_id) % primaryCount used to ask some units for Claude first.
        policy={'primary':configuration('gpt-6.1-sol'),'fallbacks':[
            configuration('claude-opus-5-5',provider='anthropic'),configuration('grok-4.7',provider='xai')],
            'primaryCount':2}
        expect=['openai','anthropic','xai']
        for work in range(50):
            ordered=routing.ordered_choices(policy,str(work))
            self.assertEqual([item['provider'] for item in ordered],expect)
            self.assertEqual([item['model'] for item in ordered],['gpt-6.1-sol','claude-opus-5-5','grok-4.7'])
            self.assertEqual(ordered,routing.ordered_choices(policy,str(work)))
        with self.assertRaises(ValueError):routing.ordered_choices({**policy,'primaryCount':4},'work')

def account(id,model='gpt-6-luna',settings=None,vision=True,**values):
    return {'id':id,'provider':'openai','access_type':'subscription','endpoint':None,'credential_file':'private','enabled':True,
      'capabilities':{'modelCatalog':{'models':[model],'entries':[{'model':model,'reasoningEfforts':['low','medium','high'],'inputModalities':['text','image']}]},
        'verifiedConfigurations':[{'model':model,'reasoningSettings':settings or {},'nativeContract':'2026-10-06.1','vision':vision}]},**values}

class TaskRoutingTests(unittest.TestCase):
    def test_configuration_order_then_explicit_global_and_other_accounts(self):
        policy=policies(configuration(accountPreferences=['b']),[configuration('gpt-6-astra')]);policy['preferredAccountId']='c'
        rows=[account('a'),account('b'),account('c'),account('d','gpt-6-astra')]
        candidates=routing.enumerate_candidates(policy,rows,'topo_extraction',{})['candidates']
        self.assertEqual([(v['position'],v['connectionId']) for v in candidates],[(0,'b'),(0,'c'),(0,'a'),(0,'d'),(1,'c'),(1,'a'),(1,'b'),(1,'d')])
        rows[1]['cooldown_until']=datetime.now(timezone.utc)+timedelta(minutes=5)
        self.assertEqual(routing.enumerate_candidates(policy,rows,'topo_extraction',{})['next']['connectionId'],'c')
        for row in rows[:3]:row['enabled']=False
        self.assertEqual(routing.enumerate_candidates(policy,rows,'topo_extraction',{})['next']['model'],'gpt-6-astra')

    def test_only_configured_models_and_efforts_are_candidates(self):
        rows=[account('one'),account('unconfigured','gpt-6-astra',{'reasoning.effort':'high'})]
        result=routing.enumerate_candidates(policies(),rows,'topo_extraction',{})
        self.assertEqual({(v['model'],str(v['reasoningSettings'])) for v in result['candidates']},{('gpt-6-luna','{}')})
        self.assertIsNone(routing.enumerate_candidates(policies(),rows,'runtime_review',{})['next'])
        self.assertIsNone(routing.enumerate_candidates(policies(),[rows[1]],'topo_extraction',{})['next'])

    def test_independent_evidence_excludes_but_never_promotes_or_reorders(self):
        row=account('one');row['capabilities']['verifiedConfigurations'].append({'model':'gpt-6-astra','reasoningSettings':{},'nativeContract':'2026-10-06.1','vision':True})
        policy=policies(fallbacks=[configuration('gpt-6-astra')]);first=routing.configuration_key(row,'gpt-6-luna',{});other=routing.configuration_key(row,'gpt-6-astra',{})
        for stats in ({},{other:{str(i):True for i in range(20)}},{first:{'a':False,'b':False}}):
            self.assertEqual(routing.enumerate_candidates(policy,[row],'topo_extraction',stats)['next']['model'],'gpt-6-luna')
        stats={first:{'a':False,'b':False,'c':False}}
        result=routing.enumerate_candidates(policy,[row],'topo_extraction',stats)
        self.assertEqual(result['next']['model'],'gpt-6-astra');self.assertIn('Independent',result['excluded'][0]['reason'])

    def test_equivalent_legacy_evidence_merges_cases_once_and_non_equivalent_settings_do_not(self):
        row=account('one');settings={'reasoning.effort':'high'}
        key=routing.configuration_key(row,'gpt-6-luna',{});old=routing.legacy_key(row,'gpt-6-luna',{})
        result=routing.enumerate_candidates(policies(),[row],'topo_extraction',{key:{'case':True},old:{'case':False}})
        self.assertEqual(result['next']['assessed'],1);self.assertEqual(result['next']['failed'],1)
        self.assertNotEqual(routing.legacy_key(row,'gpt-6-luna',settings),old)
        self.assertIsNone(routing.legacy_key({'provider':'deepseek','access_type':'api','endpoint':None},'deepseek-v4-flash',{'reasoning_effort':'high'}))

    def test_text_qualifications_do_not_enable_vision_or_inherit_another_setting(self):
        row=account('a',vision=False);row['capabilities']['testedModels']=['gpt-6-luna']
        self.assertIsNone(routing.enumerate_candidates(policies(),[row],'topo_extraction',{})['next'])
        row['capabilities']['verifiedConfigurations']=[{'model':'gpt-6-luna','reasoningEffort':'high','vision':True,'registryVersion':'2026-10-05.3'}]
        self.assertFalse(routing.access_checked(row,'gpt-6-luna',{},True));self.assertTrue(routing.access_checked(row,'gpt-6-luna',{'reasoning.effort':'high'},True))
        row['capabilities']['verifiedConfigurations'][0]['registryVersion']='unrecognized'
        self.assertFalse(routing.access_checked(row,'gpt-6-luna',{'reasoning.effort':'high'},True))

    def test_endpoint_and_access_method_isolate_candidates_and_evidence(self):
        rows=[account('sub'),account('api',access_type='api'),account('proxy',access_type='api',endpoint='https://proxy.example/v1')]
        self.assertEqual([v['connectionId'] for v in routing.enumerate_candidates(policies(),rows,'topo_extraction',{})['candidates']],['sub'])
        self.assertEqual([v['connectionId'] for v in routing.enumerate_candidates(policies(configuration(accessType='api')),rows,'topo_extraction',{})['candidates']],['api'])
        self.assertEqual(len({routing.configuration_key(row,'gpt-6-luna',{}) for row in rows}),3)

    def test_provider_default_sentinels_and_invalid_combinations(self):
        self.assertIsNone(native.settings_error('google','gemini-2.5-flash-lite','api',{}, {'thinkingConfig.thinkingBudget':0}))
        self.assertIsNone(native.settings_error('google','gemini-2.5-pro','api',{}, {'thinkingConfig.thinkingBudget':-1}))
        self.assertIsNotNone(native.settings_error('google','gemini-2.5-pro','api',{}, {'thinkingConfig.thinkingBudget':True}))
        self.assertIsNotNone(native.settings_error('anthropic','claude-opus-4-5','api',{}, {'thinking.type':'enabled'}))
        self.assertIsNotNone(native.settings_error('qwen','qwen3.8-plus','api',{}, {'reasoning_effort':'xhigh','thinking_budget':8192}))
        self.assertIsNone(native.settings_error('openai','future','subscription',{'reasoningEfforts':['ultra_2']},{'reasoning.effort':'ultra_2'}))
        self.assertIsNotNone(native.settings_error('openai','future','api',{}, {'messages':'injected'}))

    def test_claude_fable_5_2_has_the_fable_profile(self):
        # The most capable Claude model is the escalation route for exhausted topo repairs (user, 2026-11-16).
        # Read the candidate registry: an installed /app/providerRegistry.json may be an older release's.
        candidate=json.loads((Path(native.__file__).resolve().parents[4]/'packages/core/src/providerRegistry.json').read_text())
        with patch.object(native,'registry',return_value=candidate):
            for model in ('claude-fable-5-2','claude-fable-5-1','claude-mythos-5-2'):
                self.assertTrue(native.profile('anthropic',model).get('vision'),model)
            self.assertEqual(native.profile('anthropic','claude-fable-5-2'),native.profile('anthropic','claude-fable-5-1'))
            self.assertIn('claude-fable-5-2',native.registry()['suggestedModels']['anthropic'])

    def test_provider_adapters_forward_exact_parameters_without_turning_thinking_on(self):
        cases=[('deepseek','deepseek-v4-flash',{'reasoning_effort':'max'}),('qwen','qwen3.8-plus',{'reasoning_effort':'xhigh'}),
          ('mistral','mistral-small-latest',{'reasoning_effort':'none'}),('kimi','kimi-k3',{'reasoning_effort':'low'}),
          ('meta','muse-spark-1.3',{'reasoning_effort':'minimal'}),('minimax','MiniMax-M3.1',{'thinking.type':'adaptive'}),
          ('xai','grok-4.7',{'reasoning_effort':'xhigh'}),('zai','glm-5.3',{'reasoning_effort':'max'}),
          ('qwen','qwen3.7-plus',{'enable_thinking':False}),('deepseek','deepseek-v4-flash',{'thinking.type':'disabled'})]
        with patch('climbing_ingest_worker.agent_runtime.load_credential',return_value={'apiKey':'private-fixture'}):
            for provider,model,settings in cases:
                reply={'choices':[{'finish_reason':'stop','message':{'content':[{'type':'thinking','thinking':'private'},{'type':'text','text':'{}'}]}}]}
                with self.subTest(provider=provider,settings=settings),patch('climbing_ingest_worker.agent_runtime.api_post',return_value=reply) as post:
                    text,_=native_api({'provider':provider,'access_type':'api','credential_file':'private'},model,AgentRequest('test','prompt','job',Path('/tmp'),reasoning_settings=settings))
                    self.assertEqual(text,'{}');payload=post.call_args.args[2]
                    for key,value in native.expand(settings).items():self.assertEqual(payload[key],value)
                    if 'thinking.type' not in settings:self.assertNotIn('thinking',payload)
                    if 'enable_thinking' not in settings:self.assertNotIn('enable_thinking',payload)
            for provider,model,settings,reply,expected in [
              ('openai','gpt-6-luna',{'reasoning.effort':'low'},{'status':'completed','output':[]},{'reasoning':{'effort':'low'}}),
              ('anthropic','claude-opus-4-5',{'output_config.effort':'high','thinking.type':'enabled','thinking.budget_tokens':4096},{'stop_reason':'end_turn','content':[]},{'output_config':{'effort':'high'},'thinking':{'type':'enabled','budget_tokens':4096}}),
              ('google','gemini-2.5-pro',{'thinkingConfig.thinkingBudget':-1},{'candidates':[{'finishReason':'STOP','content':{'parts':[]}}]},{'generationConfig':{'maxOutputTokens':16384,'thinkingConfig':{'thinkingBudget':-1}}}),
              ('cohere','command-a-reasoning',{'thinking.token_budget':500},{'finish_reason':'COMPLETE','message':{'content':[]}},{'thinking':{'token_budget':500}})]:
                with self.subTest(provider=provider),patch('climbing_ingest_worker.agent_runtime.api_post',return_value=reply) as post:
                    native_api({'provider':provider,'access_type':'api','credential_file':'private'},model,AgentRequest('test','prompt','job',Path('/tmp'),reasoning_settings=settings))
                    for key,value in expected.items():self.assertEqual(post.call_args.args[2][key],value)


class SubscriptionsFirst(unittest.TestCase):
    def configuration(self,access,model):
        return {'provider':'openai','accessType':access,'model':model,'reasoningSettings':{},'accountPreferences':[]}

    def test_a_subscription_comes_before_an_api_account_set_ahead_of_it(self):
        from climbing_ingest_worker.task_routing import ordered_choices
        api,subscription=self.configuration('api','a'),self.configuration('subscription','s')
        self.assertEqual(ordered_choices({'primary':api,'fallbacks':[subscription]},'work'),[subscription,api])

    def test_equal_primaries_keep_subscription_order_and_do_not_hash_the_work(self):
        from climbing_ingest_worker.task_routing import ordered_choices
        api,one,two=self.configuration('api','a'),self.configuration('subscription','1'),self.configuration('subscription','2')
        policy={'primary':api,'fallbacks':[one,two],'primaryCount':3}
        order=ordered_choices(policy,'work')
        self.assertEqual(order,[one,two,api])
        self.assertEqual(order,ordered_choices(policy,'other-work'))

    def test_candidates_list_subscriptions_before_an_api_primary(self):
        api=configuration(accessType='api',endpoint='https://api.openai.com/v1')
        policy=policies(api,[configuration()])
        rows=[account('paid',access_type='api',endpoint='https://api.openai.com/v1'),account('plan')]
        candidates=routing.enumerate_candidates(policy,rows,'topo_extraction',{})['candidates']
        self.assertEqual([item['accessType'] for item in candidates][0],'subscription')

    def test_only_api_accounts_still_work(self):
        from climbing_ingest_worker.task_routing import ordered_choices
        api=self.configuration('api','a')
        self.assertEqual(ordered_choices({'primary':api,'fallbacks':[]},'work'),[api])
