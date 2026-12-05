"""Local controls: no actual auth, provider dispatch, registry, owner or host."""
import copy,importlib.util,json,time,unittest
from contextlib import nullcontext
from datetime import datetime,timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import native_comparison as c
import native_quota_live as live
from native_quota import project
HERE=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('native_test_routes',HERE/'route-qualify.py');route=importlib.util.module_from_spec(spec);spec.loader.exec_module(route)
FIX=json.loads((HERE/'test-fixtures/native-provider-quota-and-aliases.json').read_bytes())
S='a'*64;T='b'*64;NOW=1796486400
UID='11111111-2222-4333-8444-555555555555'

def account(provider='openai'):
    a={'id':UID,'provider':provider,'access_type':'subscription','enabled':True,'credential_file':'/private/not-used','capabilities':{'credentialGeneration':'real-fixture-generation'}}
    a['accountRef']=c.account_binding(a)['accountRef'];return a

def native_route(a,model='gpt-6.1-sol',settings=None):
    r={'accountRef':a['accountRef'],'provider':a['provider'],'model':model,'reasoningSettings':settings or {'reasoning.effort':'ultra'},'roles':['engine','automation']}
    return {**r,'routeKey':c.digest(r),'tasks':['parser_repair']}

def bound_quota(a,r,role,now=NOW,profile=S,percent=30):
    return c.normalized_receipt(c.route_binding(a,r,role,profile),'official-account-rateLimits-read' if a['provider']=='openai' else 'native-claude-usage',
        [{'bucket':'codex' if a['provider']=='openai' else 'claude-plan','window':window,'usedPercent':percent,'resetsAt':now+3600,'windowDurationMins':None} for window in (['primary'] if a['provider']=='openai' else ['five_hour','weekly:all_models'])],now)

def cross_authority(now):
    # Normal registry/route projection from independently scoped invented
    # settings; no authenticated source/account is simulated as actual.
    a=account('openai');b=account('anthropic');b['id']='99999999-2222-4333-8444-555555555555'
    b.pop('accountRef');b['accountRef']=c.account_binding(b)['accountRef']
    old=native_route(a,'gpt-6.2-astra',{'reasoning.effort':'ultra'})
    new=native_route(b,'claude-opus-5-5',{'effort':'high'})
    def choice(ac,r):
        return {'provider':r['provider'],'model':r['model'],'reasoningSettings':r['reasoningSettings'],'accessType':'subscription',
                'accountPreferences':[ac['id']],'endpoint':None}
    for ac,r in ((a,old),(b,new)):
        ac['capabilities']['verifiedConfigurations']=[{'nativeContract':'2026-10-06.1','model':r['model'],
            'reasoningSettings':r['reasoningSettings'],'vision':True}]
    policy={'primary':choice(a,old),'fallbacks':[choice(b,new)],'primaryCount':1}
    config={'connections':[a,b],'routing':{'tasks':{'parser_repair':policy}},'revision':17,'health':[]}
    base,_=route.assigned(config)
    base['roles']={}
    stamp=datetime.fromtimestamp(now,timezone.utc).isoformat()
    for role in old['roles']:
        cats=[];rows=[]
        for ac,r,profile in ((a,old,S),(b,new,T)):
            models=[{'model':r['model'],'inputModalities':['image'],'reasoningEfforts':[next(iter(r['reasoningSettings'].values()))]}]
            cat={**c.account_binding(ac),'source':'subscription_client' if ac['provider']=='openai' else 'claude_control_initialize',
                'checkedAt':stamp,'accountBinding':'registered_credential_login_confirmed','concreteIdsAccountBound':True,
                'profileAccountSha256':profile,'catalogSha256':c.digest(models),'models':models,'complete':True}
            if ac['provider']=='anthropic':
                cat['aliases']=[{'alias':'opus','resolvedModel':r['model']}];cat['aliasesSha256']=c.digest(cat['aliases'])
            cats.append(cat)
            q=bound_quota(ac,r,role,now=now,profile=profile)
            rows.append({**r,'passed':True,'attemptId':role+'-'+r['provider'],'attemptStartedAt':stamp,'checkedAt':stamp,
                         'quotaBefore':q,'quotaBeforeSha256':c.digest(q),'nativeRequestBinding':c.native_binding(r,role),
                         'nativeResponseSha256':S,'schemaSha256':S,'imageSha256':T})
        base['roles'][role]={'imageId':'sha256:'+S,'reference':role+'@sha256:'+T,'catalogs':cats,'routes':rows}
    selected={'oldRouteKey':old['routeKey'],'candidateRouteKey':new['routeKey'],'comparisonKind':'cross_provider_existing_routes',
              'tasks':old['tasks'],'new':{k:new[k] for k in ('accountRef','provider','model','reasoningSettings')},
              'targetOrder':c.cross_order_plan(base,old,new)}
    commission={'contract':'rockingest.native-client-stronger-route-commissioning.v1','assignmentSha256':base['assignmentSha256'],
                'oldRouteKey':old['routeKey'],'newRoute':new,'roles':{},'passed':True,'paidApiModelCalls':0,'providerCalls':2}
    for role in new['roles']:
        v=base['roles'][role]
        r=copy.deepcopy(next(x for x in v['routes'] if x['routeKey']==new['routeKey']));r['attemptId']='fresh-'+role
        commission['roles'][role]={**v,'routes':[r],'catalogs':[copy.deepcopy(v['catalogs'][1])]}
    return base,selected,commission,config

class QuotaComparison(unittest.TestCase):
    def test_actual_openai_sanitized_two_keyed_primary_rosters(self):
        numbers=[]
        for raw in FIX['openai']['observations']:
            now=int(datetime.fromisoformat(raw['observedAt']).timestamp())
            windows=c.normalize_openai(raw,now);self.assertEqual(len(windows),1)
            self.assertEqual(windows[0]['bucket'],'codex');numbers.append((windows[0]['usedPercent'],windows[0]['windowDurationMins']))
            bad=copy.deepcopy(raw);bad['rateLimitsByLimitId']['foreign']={'primary':'not an actual window'}
            with self.assertRaises(ValueError):c.normalize_openai(bad,now)
        self.assertEqual(numbers,[(0,43200),(45,10080)])
    def test_all_openai_limit_windows_and_conflicts(self):
        raw={'rateLimitsByLimitId':{'codex':{'primary':{'usedPercent':25,'resetsAt':NOW+60,'windowDurationMins':60},'secondary':{'usedPercent':80,'resetsAt':NOW+3600,'windowDurationMins':1440}}}}
        raw['rateLimits']={**raw['rateLimitsByLimitId']['codex'],'limitId':'codex'}
        self.assertEqual(len(c.normalize_openai(raw,NOW)),2)
        distinct=copy.deepcopy(raw);distinct['rateLimits']['limitId']='another-explicit-bucket'
        self.assertEqual({w['bucket'] for w in c.normalize_openai(distinct,NOW)},{'codex','another-explicit-bucket'})
        a=account();r=native_route(a);b=c.route_binding(a,r,'engine',S)
        q=c.normalized_receipt(b,'official-account-rateLimits-read',c.normalize_openai(raw,NOW),NOW)
        self.assertFalse(q['reserveSatisfied'])
        with self.assertRaisesRegex(ValueError,'reserve'):c.verify_quota(q,b,NOW)
        for key in ('missing','conflict','bool'):
            bad=copy.deepcopy(raw)
            if key=='missing':bad['rateLimitsByLimitId']['codex']['primary']=None
            elif key=='conflict':bad['rateLimits']['primary']={'usedPercent':29,'resetsAt':NOW+60,'windowDurationMins':60}
            else:bad['rateLimits']['primary']={'usedPercent':True,'resetsAt':NOW+60}
            with self.assertRaises(ValueError):c.normalize_openai(bad,NOW)
    def test_live_adapter_is_scope_bound_and_no_api_or_unknown_provider(self):
        a=account();r=native_route(a)
        raw={'rateLimits':{'primary':{'usedPercent':24,'resetsAt':NOW+3600,'windowDurationMins':10080}}}
        with patch.object(live,'openai_observe',return_value=(raw,S)):
            q=live.read_bound_quota(a,r,'engine',expected_profile=S,now=lambda:NOW)
            self.assertEqual(q['profileAccountSha256'],S);self.assertTrue(q['reserveSatisfied'])
            with self.assertRaisesRegex(ValueError,'profile_identity_changed'):live.read_bound_quota(a,r,'engine',expected_profile=T,now=lambda:NOW)
        for p in ('google','xai'):
            a=account(p);r=native_route(a,model='known-model')
            with self.assertRaisesRegex(ValueError,'unqualified'):live.read_bound_quota(a,r,'engine',now=lambda:NOW)
        a=account();a['access_type']='api'
        with self.assertRaisesRegex(ValueError,'uncommissioned'):live.read_bound_quota(a,native_route(a),'engine')
    def test_actual_claude_aliases_dedupe_exact_ids_without_modality_claim(self):
        rows=FIX['claude']['models'];models,aliases,conflicts=live.claude_concrete(rows)
        self.assertEqual(len(aliases),14);self.assertEqual(len({x['model'] for x in models}),len(models))
        self.assertTrue(all('inputModalities' not in m for m in models))
        # Actual Fedora result has repeated labels resolving to same model;
        # an inconsistent duplicate is not promoted into a selectable ID.
        duplicated=next(r for r in rows if r['resolvedModel'] and sum(x['resolvedModel']==r['resolvedModel'] for x in rows)>1)
        bad=copy.deepcopy(rows);bad[bad.index(duplicated)]['supportedEffortLevels']=['different']
        models,aliases,conflicts=live.claude_concrete(bad)
        self.assertIn(duplicated['resolvedModel'],conflicts);self.assertFalse(any(x['model']==duplicated['resolvedModel'] for x in models))
    def test_claude_requires_actual_complete_account_scope_and_not_alias(self):
        a=account('anthropic');r=native_route(a,'claude-opus-5-5',{'effort':'high'})
        profile={'executable':'/fixture/claude','version':'2.1.337','workspace':'/fixture','environment':{},'kwargs':{}}
        screen='Usage\nCurrent session: 25% used · resets Dec 6, 1:00am (UTC)\nCurrent week (all models): 40% used · resets Dec 10, 8:00pm (UTC)\nPress Esc to close'
        now=int(datetime(2026,12,5,22,tzinfo=timezone.utc).timestamp())
        observation={**project('anthropic',screen,now),'modelPromptSubmitted':False}
        stable='private-fixture-id';wanted=live.profile_hash('anthropic',stable)
        with patch.object(live,'stock_profile',side_effect=lambda _:nullcontext((profile,{},stable))),patch.object(live,'claude_control',return_value=([],True)),patch.object(live,'launch_in_stock_profile',return_value=observation):
            q=live.read_bound_quota(a,r,'engine',expected_profile=wanted,now=lambda:now)
            self.assertEqual(q['source'],'native-claude-usage');self.assertTrue(q['completeAccountQuotaProven'])
        with patch.object(live,'stock_profile',side_effect=lambda _:nullcontext((profile,{},stable))),patch.object(live,'claude_control',return_value=([],False)),patch.object(live,'launch_in_stock_profile') as cli:
            with self.assertRaisesRegex(ValueError,'account_unconfirmed'):live.read_bound_quota(a,r,'engine',expected_profile=wanted,now=lambda:now)
            cli.assert_not_called()
        with patch.object(live,'stock_profile',side_effect=lambda _:nullcontext((profile,{},stable))),patch.object(live,'claude_control',return_value=([],True)),patch.object(live,'launch_in_stock_profile',return_value={**observation,'completeVisibleUsageTab':False}):
            with self.assertRaisesRegex(ValueError,'coverage_unproven'):live.read_bound_quota(a,r,'engine',expected_profile=wanted,now=lambda:now)

class OldStockPagination(unittest.TestCase):
    def test_old_stock_fallback_opens_all_pages_and_fails_closed(self):
        import sys,subprocess,types,os
        from climbing_ingest_worker import agent_catalog,agent_runtime,codex_environment
        fixture_program="""import json,sys
mode=sys.argv[1]
for line in sys.stdin:
    req=json.loads(line)
    if 'id' not in req:continue
    m=req['method'];rid=req['id']
    if m=='initialize':res={}
    elif m=='model/list':
      assert req['params']['limit']==100 and req['params']['includeHidden'] is False
      cursor=req['params']['cursor']
      if cursor is None:res={'data':[{'model':'gpt-6.1-sol'}],'nextCursor':'page2'}
      else:res={'data':[{'model':'gpt-6.1-sol' if mode=='duplicate' else 'gpt-6.2-astra'}],'nextCursor':'page2' if mode=='cycle' else None}
    else:raise AssertionError(m)
    print(json.dumps({'id':rid,'result':res}),flush=True)
"""
        real_popen=subprocess.Popen
        child=types.SimpleNamespace()
        for mode in ('good','duplicate','cycle'):
            a=account()
            with TemporaryDirectory() as folder, patch.object(live,'credential_scope'), \
                patch.object(live,'actual_account',return_value=({},'stable-self')), \
                patch.object(agent_catalog,'openai_subscription_catalog',lambda path:[]), \
                patch.object(agent_runtime,'openai_renewal_lease',side_effect=lambda *_:nullcontext()), \
                patch.object(agent_runtime,'native_client_slot',side_effect=lambda:nullcontext()), \
                patch.object(codex_environment,'disposable_codex_directory',side_effect=lambda **_:nullcontext(Path(folder))), \
                patch.object(codex_environment,'codex_child_process_config',return_value=child), \
                patch.object(codex_environment,'stage_codex_home',return_value={'PATH':os.environ['PATH']}), \
                patch.object(codex_environment,'codex_popen_kwargs',return_value={}), \
                patch.object(codex_environment,'require_child_uid_reaped') as reaped, \
                patch.object(codex_environment,'synchronize_refreshed_codex_auth') as sync, \
                patch.object(live.subprocess,'Popen',side_effect=lambda argv,**kw:real_popen([sys.executable,'-u','-c',fixture_program,mode],**kw)):
                if mode=='good':
                    models,basis,profile=live.openai_catalogue(a)
                    self.assertEqual([x['model'] for x in models],['gpt-6.1-sol','gpt-6.2-astra'])
                    self.assertEqual(basis,'isolated_native_complete_model_list')
                    self.assertEqual(profile,live.profile_hash('openai','stable-self'))
                else:
                    with self.assertRaises(ValueError):live.openai_catalogue(a)
                reaped.assert_called_once_with(child);sync.assert_called_once()

class Selection(unittest.TestCase):
    def fixture(self,provider='openai'):
        a=account(provider)
        old=native_route(a,'gpt-6.1-sol' if provider=='openai' else 'claude-opus-5-4',
            {'reasoning.effort':'ultra'} if provider=='openai' else {'effort':'high'})
        candidate='gpt-6.2-astra' if provider=='openai' else 'claude-opus-5-5'
        models=[{'model':m,'inputModalities':['image'],'reasoningEfforts':[next(iter(old['reasoningSettings'].values()))]} for m in (old['model'],candidate)]
        binding=c.account_binding(a)
        cat={**binding,'source':'subscription_client' if provider=='openai' else 'claude_control_initialize',
             'checkedAt':datetime.fromtimestamp(NOW,timezone.utc).isoformat(),'accountBinding':'registered_credential_login_confirmed',
             'concreteIdsAccountBound':True,'profileAccountSha256':S,'catalogSha256':c.digest(models),'models':models,'complete':True}
        roles={}
        for role in old['roles']:
            q=bound_quota(a,old,role)
            roles[role]={'catalogs':[copy.deepcopy(cat)],'routes':[{**old,'passed':True,'attemptStartedAt':datetime.fromtimestamp(NOW,timezone.utc).isoformat(),'quotaBefore':q,'quotaBeforeSha256':c.digest(q)}]}
        base={'assignedRoutes':[old],'enabledAccounts':[binding],'roles':roles}
        choice={'oldRouteKey':old['routeKey'],'new':{k:old[k] for k in ('accountRef','provider','reasoningSettings')}|{'model':candidate},'tasks':old['tasks']}
        return base,choice
    def test_same_scope_current_openai_and_claude_positive_and_adverse(self):
        for provider in ('openai','anthropic'):
            base,choice=self.fixture(provider);self.assertEqual(c.validate_selection(base,choice,NOW)[0],base['assignedRoutes'][0])
            for mode in ('other-account','other-provider','effort','profile','generation','quota','old-route','stale'):
                b,v=copy.deepcopy(base),copy.deepcopy(choice)
                if mode=='other-account':v['new']['accountRef']='f'*12
                if mode=='other-provider':v['new']['provider']='google'
                if mode=='effort':v['new']['reasoningSettings']={'effort':'low'}
                if mode=='profile':b['roles']['automation']['catalogs'][0]['profileAccountSha256']=T
                if mode=='generation':b['roles']['engine']['catalogs'][0]['credentialGenerationSha256']=T
                if mode=='quota':b['roles']['engine']['routes'][0]['quotaBefore']['windows'][0]['usedPercent']=99
                if mode=='old-route':b['roles']['automation']['routes']=[]
                if mode=='stale':b['roles']['engine']['catalogs'][0]['checkedAt']='2020-01-01T00:00:00Z'
                with self.subTest(provider=provider,mode=mode),self.assertRaises(ValueError):c.validate_selection(b,v,NOW)
    def test_independently_commissioned_cross_provider_pair(self):
        old,choice,commission,conf=cross_authority(NOW)
        self.assertEqual(c.validate_selection(old,choice,NOW)[1]['provider'],'anthropic')
        self.assertTrue(c.validate_cross_commission(old,choice,commission,NOW))
        from registered_select import selection
        found=selection(old,old['roles']['engine']['catalogs'],now=datetime.fromtimestamp(NOW,timezone.utc))
        self.assertEqual(found['decision'],'benchmark');self.assertEqual(found['new'],choice)
        # Rebuild from a genuinely reversed normal settings projection: the
        # direction follows actual policy order, not lexical route identity.
        flipped=copy.deepcopy(conf);p=flipped['routing']['tasks']['parser_repair']
        p['primary'],p['fallbacks'][0]=p['fallbacks'][0],p['primary']
        reversed_public,_=route.assigned(flipped)
        result=selection(reversed_public,old['roles']['engine']['catalogs'],now=datetime.fromtimestamp(NOW,timezone.utc))
        self.assertEqual(result['decision'],'benchmark')
        self.assertEqual(result['old']['provider'],'anthropic')
        self.assertEqual(result['new']['new']['provider'],'openai')
        p['primaryCount']=2;peers,_=route.assigned(flipped)
        self.assertEqual(selection(peers,old['roles']['engine']['catalogs'],now=datetime.fromtimestamp(NOW,timezone.utc))['decision'],'candidate_pending')

        for mode in ('uncommissioned','wrong-tasks','wrong-role','wrong-effort','crossed-profile','changed-order','wrong-target','ambiguous-choice','missing-order'):
            b,v=copy.deepcopy(old),copy.deepcopy(choice)
            if mode=='uncommissioned':b['assignedRoutes']=[r for r in b['assignedRoutes'] if r['provider']!='anthropic']
            if mode=='wrong-tasks':v['tasks']=['other']
            if mode=='wrong-role':b['roles']['automation']['routes'].pop()
            if mode=='wrong-effort':v['new']['reasoningSettings']={'effort':'max'}
            if mode=='crossed-profile':b['roles']['engine']['routes'][1]['quotaBefore']['profileAccountSha256']=S
            if mode=='changed-order':b['taskOrder']['parser_repair']['choices'].reverse()
            if mode=='wrong-target':v['targetOrder'][0]['after'].reverse()
            if mode=='ambiguous-choice':b['taskOrder']['parser_repair']['choices'][1]['routeKey']=None
            if mode=='missing-order':b.pop('taskOrder')
            with self.subTest(mode=mode),self.assertRaises(ValueError):c.validate_selection(b,v,NOW)
        for mode in ('prior-attempt','fresh-quota','profile','native-echo','role'):
            v=copy.deepcopy(commission);row=v['roles']['engine']['routes'][0]
            if mode=='prior-attempt':row['attemptId']='engine-anthropic'
            if mode=='fresh-quota':row['quotaBefore']['windows'][0]['usedPercent']=99
            if mode=='profile':v['roles']['automation']['catalogs'][0]['profileAccountSha256']=S
            if mode=='native-echo':row['nativeRequestBinding']['providerModelEcho']='unknown'
            if mode=='role':v['roles']['engine']['imageId']='wrong'
            with self.subTest(mode=mode),self.assertRaises(ValueError):c.validate_cross_commission(old,choice,v,NOW)

    def test_legacy_incomplete_evidence_never_switches_model(self):
        b,v=self.fixture();b['roles']['engine']['routes'][0].pop('quotaBefore')
        with self.assertRaises(ValueError):c.validate_selection(b,v,NOW)

if __name__=='__main__':unittest.main()
