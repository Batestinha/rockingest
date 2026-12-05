"""Normal owner route choice order only; no provider/model/auth calls."""
import copy,unittest
from rockingest_engine import native_client_assignment as settings
from rockingest_engine.import_settings import change_routing
class CrossRouteOrder(unittest.TestCase):
    def fixture(self):
        a={'id':'11111111-2222-4333-8444-555555555555','provider':'openai','access_type':'subscription','enabled':True,'capabilities':{},'endpoint':None}
        b={'id':'99999999-2222-4333-8444-555555555555','provider':'anthropic','access_type':'subscription','enabled':True,'capabilities':{},'endpoint':None}
        refs={settings.account_ref(a):a,settings.account_ref(b):b}
        old={'accountRef':settings.account_ref(a),'provider':'openai','model':'gpt-6.2-astra','reasoningSettings':{'reasoning.effort':'ultra'},'tasks':['parser_repair'],'roles':['engine','automation']}
        new={'accountRef':settings.account_ref(b),'provider':'anthropic','model':'claude-opus-5-5','reasoningSettings':{'effort':'high'},'tasks':['parser_repair'],'roles':old['roles']}
        def choice(r):return {'model':r['model'],'provider':r['provider'],'reasoningSettings':r['reasoningSettings'],'accessType':'subscription','endpoint':None,'accountPreferences':[refs[r['accountRef']]['id']]}
        old_choice=choice(old);new_choice=choice(new);unrelated={**old_choice,'model':'gpt-6.1-sol'}
        config={'connections':[a,b],'routing':{'tasks':{'parser_repair':{'primary':old_choice,'fallbacks':[unrelated,new_choice],'primaryCount':1}},'preferredAccountId':a['id']}}
        return config,old,new,refs
    def test_exact_swap_leaves_all_choices_and_profiles(self):
        c,old,new,active=self.fixture();p=copy.deepcopy(c['routing']['tasks']['parser_repair'])
        [edit]=settings.cross_provider_order(c,old,new,active)
        self.assertTrue(change_routing(c,edit))
        q=c['routing']['tasks']['parser_repair']
        self.assertEqual(q['primary'],p['fallbacks'][1])
        self.assertEqual(q['fallbacks'],[p['fallbacks'][0],p['primary']])
        self.assertEqual(c['routing']['preferredAccountId'],active[old['accountRef']]['id'])
    def test_same_primary_peer_is_noop(self):
        c,o,n,a=self.fixture();p=c['routing']['tasks']['parser_repair'];p['fallbacks'].reverse();p['primaryCount']=2
        self.assertEqual(settings.cross_provider_order(c,o,n,a),[])
    def test_refuses_ambiguous_or_unrelated_rebinding(self):
        for mode in ('preference','effort','task','account','direction','endpoint'):
            c,o,n,a=self.fixture();p=c['routing']['tasks']['parser_repair']
            if mode=='preference':p['fallbacks'][1]['accountPreferences']=[]
            if mode=='effort':n['reasoningSettings']={'effort':'max'}
            if mode=='task':n['tasks']=['other']
            if mode=='account':a[n['accountRef']]['enabled']=False
            if mode=='direction':o,n=n,o
            if mode=='endpoint':p['fallbacks'][1]['endpoint']='other'
            with self.subTest(mode=mode),self.assertRaises(ValueError):settings.cross_provider_order(c,o,n,a)
