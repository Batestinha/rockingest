import copy
from contextlib import nullcontext
from datetime import datetime,timezone
import importlib.util
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
import freeze
import update

def module(file,name):
    spec=importlib.util.spec_from_file_location(name,HERE/file)
    mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod);return mod

route=module('route-qualify.py','native_test_routes')
bench=module('benchmark-qualify.py','native_test_bench')
S='a'*64
T='b'*64
I='sha256:'+S
O='c'*40
NOW=1796480000
STAMP=datetime.now(timezone.utc).isoformat()

def manifest():
    return {'contract':'rockingest.native-client-freeze.v1','windowId':S,'releaseCommit':O,'releaseTree':O,
        'pinsSha256':T,'roleImages':{'engine':I,'automation':I},
        'clients':{n:{'version':'1.2.3','artifactSha256':S} for n in freeze.CLIENTS},
        'durationSeconds':172800,'purpose':'daily_native_client_qualification'}

def rawf(*,closure=False,now=NOW,manual=False):
    m=manifest()
    if manual:m['purpose']='manual_48h'
    return {'now':now,'event':{'id':1,'created_at':NOW,'details':{'manifest':m,'startedAt':NOW,'untilAt':NOW+172800,
        'manifestSha256':freeze.digest(m)}},
        'closed':{'id':2,'created_at':NOW,'details':{'windowId':S,'manifestSha256':freeze.digest(m),
            'qualificationReceiptSha256':T,'outcome':'qualified','closedAt':NOW}} if closure else None}

class FreezeTests(unittest.TestCase):
    def test_db_window_and_expiry(self):
        self.assertEqual(freeze.status(execute=lambda _:rawf())['state'],'frozen')
        self.assertEqual(freeze.status(execute=lambda _:rawf(closure=True))['state'],'clear')
        self.assertEqual(freeze.status(execute=lambda _:rawf(now=NOW+172800))['state'],'clear')
        with self.assertRaises(ValueError):freeze.status(execute=lambda _:rawf(closure=True,manual=True))
    def test_malformed_history_never_clear(self):
        r=rawf(closure=True);r['event']=None
        with self.assertRaises(ValueError):freeze.status(execute=lambda _:r)
    def test_direct_activation_exact_roles(self):
        read=lambda:freeze.status(execute=lambda _:rawf())
        with freeze.direct_activation({'engine':'ref'},lambda _: {'Id':I},read=read,lock=nullcontext,lease=nullcontext,active=lambda:None,event=lambda *a:None):pass
        with self.assertRaises(ValueError):
            with freeze.direct_activation({'engine':'ref'},lambda _: {'Id':'sha256:'+T},read=read,lock=nullcontext,lease=nullcontext,active=lambda:None,event=lambda *a:None):pass
        with freeze.direct_activation({'web':'ref'},lambda _:None,read=lambda:1/0,lock=nullcontext,lease=nullcontext,active=lambda:None,event=lambda *a:None):pass
    def test_create_verifies_current_before_sql(self):
        calls=[]
        def verify(value):calls.append('verify');raise ValueError('changed')
        with self.assertRaises(ValueError):freeze.freeze(manifest(),execute=lambda _:calls.append('sql'),verify=verify,lock=nullcontext)
        self.assertEqual(calls,['verify'])
        values=iter([{'now':NOW,'event':None,'closed':None},{'written':True},rawf()])
        result=freeze.freeze(manifest(),execute=lambda _:next(values),verify=lambda _:None,lock=nullcontext)
        self.assertEqual(result['state'],'frozen')

class JournalTests(unittest.TestCase):
    def test_same_result_no_second_dispatch(self):
        with TemporaryDirectory() as tmp:
            p=Path(tmp)
            with patch.object(update,'read',lambda p: (__import__('json').loads(p.read_text()),S)):
                self.assertEqual(update.stage(p,'routes',lambda: {'passed':True}),{'passed':True})
                self.assertEqual(update.stage(p,'routes',lambda: self.fail('second dispatch')),{'passed':True})
    def test_unmatched_intent_fails_closed(self):
        with TemporaryDirectory() as tmp:
            p=Path(tmp)
            with self.assertRaises(RuntimeError):update.stage(p,'routes',lambda: (_ for _ in ()).throw(RuntimeError()))
            with self.assertRaisesRegex(ValueError,'unconfirmed_stage_routes'):
                update.stage(p,'routes',lambda:self.fail('second dispatch'))
    def test_atomic_visible_mode(self):
        with TemporaryDirectory() as tmp:
            p=Path(tmp)/'status.json'
            update.dump(p,{'state':'blocked'},0o644)
            self.assertEqual(p.stat().st_mode&0o777,0o644)
    def test_control_pause(self):
        with TemporaryDirectory() as tmp:
            p=Path(tmp);update.control_clear(p)
            (p/'pause').touch()
            with self.assertRaisesRegex(ValueError,'control_frozen'):update.control_clear(p)

def account(i,provider='openai',access='subscription'):
    return {'id':f'00000000-0000-4000-8000-{i:012d}','provider':provider,'access_type':access,'enabled':True,
        'credential_file':f'/credentials/{i}/auth.json','capabilities':{'credentialGeneration':str(i),
        'verifiedConfigurations':[{'model':'gpt-6.1-sol','reasoningSettings':{'reasoning.effort':'high'},'nativeContract':'2026-10-06.1','vision':True}]}}

def roster():
    a,b=account(1),account(2);api=account(3,'anthropic','api')
    choice={'provider':'openai','accessType':'subscription','model':'gpt-6.1-sol','reasoningSettings':{'reasoning.effort':'high'}}
    return {'revision':17,'routing':{'tasks':{'runtime_review':{'primary':choice,'fallbacks':[]}}},
            'connections':[a,b,api],'health':[]}

class RouteTests(unittest.TestCase):
    def test_generation_scope_and_no_api_model_turn(self):
        public,private=route.assigned(roster())
        self.assertEqual(len(public['assignedRoutes']),2)
        self.assertEqual(len(public['enabledAccounts']),3)
        self.assertTrue(all(r['roles']==['engine','automation'] for r in public['assignedRoutes']))
        changed=roster();changed['connections'][0]['capabilities']['credentialGeneration']='changed'
        self.assertNotEqual(route.assigned(changed)[0]['assignmentSha256'],public['assignmentSha256'])
        self.assertNotIn('credential_file',str(public))
    def test_actual_model_unoffered_account_retained(self):
        pub,private=route.assigned(roster());first=pub['assignedRoutes'][0]['accountRef']
        def catalog(a,role):
            return ([{'model':'gpt-6.1-sol','inputModalities':['image']}] if a['accountRef']==first else [{'model':'gpt-6-luna'}],
                    {'accountRef':a['accountRef']})
        calls=[]
        def canary(a,r,*_):
            calls.append(a['accountRef']);return {**r,'passed':True}
        with TemporaryDirectory() as tmp:
            p=Path(tmp);scope=p/'scope.json';route.save(scope,private)
            with patch.object(route,'guard'),patch.object(route,'catalog',catalog),patch.object(route,'canary_observation',canary):
                value=route.peer(scope,p,'automation')
            self.assertEqual(calls,[first])
            self.assertEqual(len(value['unavailableRoutes']),1)
            self.assertEqual(value['unavailableRoutes'][0]['reason'],'model_not_offered')
            self.assertEqual(value['providerCalls'],1)

def check(passed,failed,held,run):
    return {'contract':'rockingest.native-client-independent-case-check.v1','case':'source-number','caseSha256':S,
            'complete':True,'checkPassed':True,'independent':True,'replaySha256':run,
            'checkerSha256':S,'inputSha256':S,'scopeSha256':S,'score':len(passed),
            'maximum':len(passed)+len(failed)+len(held),'newFailures':0,
            'passedChecks':passed,'failedChecks':failed,'heldChecks':held}

class BenchmarkTests(unittest.TestCase):
    def test_no_equal_total_substitution(self):
        base=check(['literal'],['number'],['source'],S)
        bad=check(['number'],['literal'],['source'],T)
        good=check(['literal','number'],[],['source'],T)
        self.assertFalse(bench.compare(base,bad,'source-number',S))
        self.assertTrue(bench.compare(base,good,'source-number',S))
    def test_missing_check_is_not_pass(self):
        with self.assertRaises(ValueError):bench.compare(check(['a'],['b'],[],S),check(['a'],[],[],T),'source-number',S)
    def test_copied_replay_is_not_independent(self):
        with self.assertRaises(ValueError):bench.compare(check(['a'],[],[],S),check(['a'],[],[],S),'source-number',S)


class PackageStageRestartTests(unittest.TestCase):
    def test_killed_package_stage_reopens_original_intent_only(self):
        from contextlib import nullcontext
        import json
        from hashlib import sha256
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            plan=root/'plan.json';plan_pin=update.dump(plan,{'contract':'rockingest.native-client-release-plan.v1'},immutable=True)
            spec={'planSha256':plan_pin,'pinsSha256':'1'*64,'installerSha256':'2'*64,'unitInstallerSha256':'2'*64,'sourceCommit':'3'*40}
            update.dump(root/'daily-package-spec.json',spec,immutable=True)
            update.dump(root/'daily-package-checkpoint.json',{'contract':'rockingest.native-client-daily-package-checkpoint.v1',**spec},immutable=True)
            intent=root/'build-engine.intent.json';update.dump(intent,{'stage':'build-engine','startedAt':'before crash'},immutable=True)
            old=intent.read_bytes()
            read_user=lambda p:(json.loads(p.read_bytes()),sha256(p.read_bytes()).hexdigest())
            with patch.object(update,'read',side_effect=read_user),patch.object(update,'stage_lane',return_value=nullcontext()):
                self.assertEqual(update.packaging_restart_key(root),'build-engine')
                self.assertEqual(update.stage(root,'build-engine',lambda:{'closed':True},identity='test',lane='heavy'),{'closed':True})
                self.assertEqual(intent.read_bytes(),old);self.assertEqual(len(list(root.glob('build-engine-reentry-*.json'))),1)
                self.assertEqual(update.stage(root,'build-engine',lambda:self.fail('second build'),identity='test',lane='heavy'),{'closed':True})
    def test_foreign_native_or_legacy_intent_never_reopens(self):
        import json
        from hashlib import sha256
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            plan=root/'plan.json';plan_pin=update.dump(plan,{'contract':'rockingest.native-client-release-plan.v1'},immutable=True)
            spec={'planSha256':plan_pin,'pinsSha256':'1'*64,'installerSha256':'2'*64,'unitInstallerSha256':'2'*64,'sourceCommit':'3'*40}
            update.dump(root/'daily-package-spec.json',spec,immutable=True)
            update.dump(root/'daily-package-checkpoint.json',{'contract':'rockingest.native-client-daily-package-checkpoint.v1',**spec},immutable=True)
            read_user=lambda p:(json.loads(p.read_bytes()),sha256(p.read_bytes()).hexdigest())
            (root/'routes.intent.json').write_text('{}')
            with patch.object(update,'read',side_effect=read_user):
                self.assertIsNone(update.packaging_restart_key(root))
                (root/'build-engine.intent.json').write_text('{}')
                self.assertIsNone(update.packaging_restart_key(root))
                (root/'routes.intent.json').unlink()
                update.dump(root/'packaging-recovery-held.json',{'reason':'unconfirmed'},immutable=True)
                with self.assertRaisesRegex(ValueError,'recovery_held'):update.packaging_restart_key(root)

if __name__=='__main__':unittest.main()

class SettingsTests(unittest.TestCase):
    def test_real_stock_choice_owner_preserves_other_choices_and_rejects_partial(self):
        from rockingest_engine import native_client_assignment as settings
        fixture=roster();a=fixture['connections'][0]
        # Ordinary existing route shape uses a canonical account preference.
        choice=fixture['routing']['tasks']['runtime_review']['primary']
        choice.update(endpoint=None,accountPreferences=[a['id']])
        fallback={**choice,'model':'gpt-6.1-terra','reasoningSettings':{}}
        fixture['routing']['tasks']['runtime_review'].update(fallbacks=[fallback],primaryCount=1)
        conf={'connections':[a],'routing':fixture['routing']}
        public,_=route.assigned({'revision':17,'connections':[a],'routing':fixture['routing'],'health':[]})
        old=public['assignedRoutes'][0];new={'accountRef':old['accountRef'],'provider':'openai','model':'gpt-6.2-astra','reasoningSettings':old['reasoningSettings']}
        new_route={**new,'roles':['engine','automation'],'tasks':old['tasks'],'routeKey':T}
        catalog=[{'model':choice['model'],'inputModalities':['image']},{'model':new['model'],'inputModalities':['image']}]
        cats=[{'accountRef':old['accountRef'],'provider':'openai','accessType':'subscription','source':'subscription_client',
               'checkedAt':STAMP,'models':catalog,'catalogSha256':freeze.digest(catalog)}]
        roles={role:{'imageId':I,'catalogs':cats} for role in ('engine','automation')}
        routes={**public,'roles':roles}
        reports=[]
        for case in settings.CASES:
            report=check(['a'],[],[],S);report['case']=case
            next_report={**report,'replaySha256':T}
            reports.append({'case':case,'old':report,'new':next_report,'notRegressed':True})
        commission={'passed':True,'paidApiModelCalls':0,'assignmentSha256':public['assignmentSha256'],
            'oldRouteKey':old['routeKey'],'newRoute':new_route,'roles':{r:{'imageId':I,'routes':[{**new_route,'passed':True,
            'checkedAt':STAMP,'nativeResponseSha256':S,'imageSha256':S,'schemaSha256':S}]} for r in new_route['roles']}}
        benchmark={'assignmentDecision':'candidate_eligible','benchmarkStatus':'qualified','independentChecks':reports,
            'candidateAssignment':{'oldRouteKey':old['routeKey'],'new':new,'tasks':old['tasks']},'candidateCommissioning':commission}
        changed=settings.build_change(copy.deepcopy(conf),routes,benchmark)
        self.assertEqual(changed,['runtime_review'])
        result=copy.deepcopy(conf);settings.build_change(result,routes,benchmark)
        self.assertEqual(result['routing']['tasks']['runtime_review']['primary']['model'],new['model'])
        self.assertEqual(result['routing']['tasks']['runtime_review']['fallbacks'],[fallback])
        effort=copy.deepcopy(benchmark);different={'reasoning.effort':'ultra'}
        effort['candidateAssignment']['new']['reasoningSettings']=different
        effort['candidateCommissioning']['newRoute']['reasoningSettings']=different
        for r in effort['candidateCommissioning']['roles'].values():r['routes'][0]['reasoningSettings']=different
        with self.assertRaisesRegex(ValueError,'effort_rebind_refused'):settings.build_change(copy.deepcopy(conf),routes,effort)
        incomplete={**benchmark,'independentChecks':reports[:-1]}
        with self.assertRaises(ValueError):settings.build_change(copy.deepcopy(conf),routes,incomplete)
        stale=copy.deepcopy(conf);stale['connections'][0]['capabilities']['credentialGeneration']='rotated'
        with self.assertRaises(ValueError):settings.build_change(stale,routes,benchmark)

class ClaudeMetadataTests(unittest.TestCase):
    def test_aliases_never_become_entitlements_and_reject_native_turn(self):
        import json
        request='fixture'
        response={'type':'control_response','response':{'subtype':'success','request_id':request,'response':{
            'account':{'subscriptionType':'fixture'},'models':[{'value':'default','displayName':'Default'},
            {'value':'opus','displayName':'Opus'}]}}}
        raw=json.dumps(response).encode()
        observed=route.parse_claude_initialize(raw,request)
        self.assertEqual([r['alias'] for r in observed['aliases']],['default','opus'])
        self.assertTrue(all(r['resolvedModel'] is None for r in observed['aliases']))
        self.assertFalse(observed['accountBound'])
        with self.assertRaises(ValueError):route.parse_claude_initialize(raw+b'\n{"type":"assistant"}',request)
        with self.assertRaises(ValueError):route.parse_claude_initialize(raw,'different-request')
    def test_disabled_subscription_metadata_not_assigned(self):
        value=roster();disabled=account(8,'anthropic');disabled['enabled']=False;value['connections'].append(disabled)
        public,private=route.assigned(value)
        self.assertEqual(len(public['enabledAccounts']),3)
        self.assertEqual(len(private['registeredAccounts']),4)
        self.assertNotIn(route.aref(disabled),{r['accountRef'] for r in public['assignedRoutes']})

class BoardDeferralTests(unittest.TestCase):
    def test_pending_build_never_releases_board(self):
        calls=[]
        def invoke(script,action,*args,**kwargs):
            calls.append(action)
            return {'contract':'rockingest.native-client-board-lease.v1','attemptId':S,
                    'state':'acquired','boardLineSha256':T}
        with patch.object(update,'run',invoke):
            with self.assertRaises(update.PendingBuild):
                with update.board(S):raise update.PendingBuild()
        self.assertEqual(calls,['acquire'])
    def test_only_typed_pre_admission_deferral(self):
        import subprocess,json
        payload={'contract':'rockingest.native-client-release-deferred.v1','reason':'pressure_witness_stale',
                 'nextTrigger':'fresh_nonstarving_pressure_witness','activated':False}
        with patch.object(update.subprocess,'run',return_value=subprocess.CompletedProcess([],75,json.dumps(payload).encode(),b'')):
            with self.assertRaises(update.Deferred):update.command(['fixture'])
        payload['activated']=True
        with patch.object(update.subprocess,'run',return_value=subprocess.CompletedProcess([],75,json.dumps(payload).encode(),b'')):
            with self.assertRaises(ValueError) as error:update.command(['fixture'])
            self.assertNotIsInstance(error.exception,update.Deferred)


class CurrentRoleReceiptTests(unittest.TestCase):
    def test_two_thin_prefixes_only_live_executable_identity(self):
        from role_receipt import active_receipt
        import json,hashlib
        with TemporaryDirectory() as tmp:
            base=Path(tmp);prefixes=[base/'old',base/'new'];paths={}
            for prefix,pin in zip(prefixes,(S,T)):
                rows=[]
                for name in ('codex','claude','gemini','grok'):
                    f=prefix/'bin'/name;f.parent.mkdir(parents=True,exist_ok=True);f.write_bytes((name+pin).encode())
                    rows.append({'command':name,'version':'1.2.3','actualBin':'bin/'+name,'executableSha256':hashlib.sha256(f.read_bytes()).hexdigest()})
                receipt=prefix/'share/rockingest/native-client-build.json';receipt.parent.mkdir(parents=True)
                receipt.write_text(json.dumps({'contract':'rockingest.native-client-build.v1','role':'engine','pinSha256':pin,'providers':rows}))
            for prefix,pin in zip(prefixes,(S,T)):
                which=lambda name,prefix=prefix:str(prefix/'bin'/name)
                self.assertEqual(active_receipt('engine',pin,which=which,prefixes=prefixes)['pinSha256'],pin)
            with self.assertRaises(ValueError):
                active_receipt('engine',S,which=lambda name:str(prefixes[1]/'bin'/name),prefixes=prefixes)

class UnattendedWindowTests(unittest.TestCase):
    def fixture(self):
        from rockingest_engine import native_client_qualification as q
        m=manifest();m['purpose']=q.PURPOSE
        witness={'contract':'rockingest.unattended-client-witness.v1','freeze':m,
                 'roles':{r:{'imageId':i,'buildReceiptSha256':T} for r,i in m['roleImages'].items()}}
        source={'nativeClientFreeze':m,'nativeClientWitness':witness,'nativeClientWitnessSha256':q.digest(witness)}
        row={'manifest':m,'manifestSha256':q.digest(m),'auditId':3,'startedAt':NOW,'untilAt':NOW+172800,'closure':None}
        return source,row
    def test_durable_start_resume_not_reset(self):
        from rockingest_engine import unattended_report as report
        source,row=self.fixture()
        with TemporaryDirectory() as tmp:
            base=Path(tmp)/'baseline.json'
            verify=lambda _: {'engineBuildReceiptSha256':T}
            with self.assertRaisesRegex(ValueError,'baseline_missing'):
                report.qualified_window(source,base,verify=verify,acquire=lambda _:(row,False))
            actual,marker=report.qualified_window(source,base,verify=verify,acquire=lambda _:(row,True))
            self.assertEqual(marker['startedAt'],NOW)
            base.write_text('{}')
            _,reopened=report.qualified_window(source,base,verify=verify,acquire=lambda _:(row,False))
            self.assertEqual(marker,reopened)
            row['closure']={'outcome':'interrupted'}
            with self.assertRaisesRegex(ValueError,'aborted'):
                report.qualified_window(source,base,verify=verify,acquire=lambda _:(row,False))
    def test_changed_role_and_witness_refused_before_acquire(self):
        from rockingest_engine import unattended_report as report
        source,row=self.fixture()
        with TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                report.qualified_window(source,Path(tmp)/'base',verify=lambda _:{'engineBuildReceiptSha256':S},
                                        acquire=lambda _:self.fail('must not open'))


class FutureAssignedAccessTests(unittest.TestCase):
    def test_non_subscription_assignment_remains_visible_unqualified(self):
        value=roster();p=value['routing']['tasks']['runtime_review']
        p['fallbacks']=[{'provider':'anthropic','model':'claude-haiku-5-5','accessType':'api','reasoningSettings':{}}]
        public,_=route.assigned(value)
        self.assertEqual(public['unavailableConfigured'][0]['reason'],'assigned_api_canary_not_authorized')
        self.assertEqual(public['unavailableConfigured'][0]['accessType'],'api')
        self.assertEqual(public['unavailableConfigured'][0]['model'],'claude-haiku-5-5')

class IntegratedObservationTests(unittest.TestCase):
    @unittest.skipUnless(__import__('importlib').util.find_spec('native_client_drift') is not None,
                         'requires adjacent integrated reviewed native policy module')
    def test_host_six_two_not_overwritten_by_two_commissioned_accounts(self):
        import native_client_drift as policy
        from test_native_client_drift import obs,official,PINS,PS,NOW as observation_time
        observer=module('observe.py','daily_test_observe')
        ob=obs()
        ob['host']['providers']['openai'].update(models=['gpt-6.2-astra','gpt-6.1-sol','gpt-6-luna'],
            accountRef=None,modelsSource='local_cache',modelsComplete=True,modelsAccessType='subscription')
        expected=copy.deepcopy(ob['host'])
        registered=[{'accountRef':a*12,'provider':'openai','accessType':'subscription'} for a in ('a','b')]
        public={'enabledAccounts':registered,'assignedRoutes':[]}
        result={role:[{'accountRef':registered[0]['accountRef'],'provider':'openai','accessType':'subscription',
            'source':'subscription_client','checkedAt':policy.iso(observation_time),'models':[{'model':'gpt-6-luna'}]},
            {'accountRef':registered[1]['accountRef'],'provider':'openai','accessType':'subscription',
            'source':'subscription_client','checkedAt':policy.iso(observation_time),'models':[{'model':'gpt-6.1-sol'}]}]
            for role in ('engine','auto_patch')}
        result['host']=[]
        observer.merge_pipeline_observations(ob,public,result)
        self.assertEqual(ob['host'],expected)
        a,b=official()
        with TemporaryDirectory() as tmp:
            decision=policy.plan(PINS,PS,a,policy.digest(policy.encode(a)),b,policy.digest(policy.encode(b)),ob,
                                 Path(tmp),observation_time)
            key='catalogue-discrepancy:openai:gpt-6.2-astra'
            self.assertIn(key,decision['nextState']['alerts'])
            self.assertTrue(decision['nextState']['alerts'][key]['detail']['possibleEntitlementDifference'])
            with patch.object(update,'ROOT',Path(tmp)),patch.object(update,'STATUS',Path(tmp)/'visible.json'):
                update.publish('no_change','test_only',decision=decision)
                visible=__import__('json').loads((Path(tmp)/'visible.json').read_text())
                self.assertIn({'provider':'openai','role':'pipeline','code':'host_model_catalogue_discrepancy','model':'gpt-6.2-astra'},visible['signals'])
    def test_api_catalog_real_pagination_shape_no_hidden_truncation(self):
        import json
        def fetch(cursor):
            if cursor is None:return json.dumps({'data':[{'id':'a'}],'has_more':True,'last_id':'a'}).encode()
            return json.dumps({'data':[{'id':'b'}],'has_more':False,'last_id':'b'}).encode()
        items,proof=route.fetch_api_pages('anthropic',fetch)
        self.assertEqual(items,[{'id':'a'},{'id':'b'}]);self.assertEqual(proof['pageCount'],2)
        with self.assertRaises(ValueError):route.fetch_api_pages('anthropic',lambda _:fetch(None))

class EgressPolicyTests(unittest.TestCase):
    def test_exact_stock_agent_controller_and_labels(self):
        import os,json,subprocess
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            env=root/'current.env';env.write_text('ROCKINGEST_AGENT_EGRESS_NETWORK=topomare-rockingest-agent-egress-v1\n')
            installed=root/'installed';reviewed=root/'reviewed'
            for item in (installed,reviewed):item.write_bytes(b'reviewed controller');item.chmod(0o700)
            payload={'Name':'topomare-rockingest-agent-egress-v1','Driver':'bridge','Labels':{
                'topomare.owner':'rockingest','topomare.network-policy':'restricted-egress-v1','topomare.egress-class':'agent'}}
            calls=[]
            def run(argv,**kwargs):
                calls.append(argv)
                if argv[0]==str(installed):
                    return subprocess.CompletedProcess(argv,0,b'Rockingest restricted-egress firewall and networks validated.\n')
                return subprocess.CompletedProcess(argv,0,json.dumps(payload).encode())
            def check():return route.provider_network(env_path=env,installed=installed,reviewed=reviewed,execute=run,owner_uid=os.getuid())
            self.assertEqual(check(),payload['Name'])
            self.assertEqual(calls,[[str(installed),'validate'],['docker','network','inspect','--format','{{json .}}',payload['Name']]])
            payload['Labels']['topomare.egress-class']='automation'
            with self.assertRaisesRegex(ValueError,'egress_policy_changed'):check()
            reviewed.write_bytes(b'unreviewed')
            count=len(calls)
            with self.assertRaisesRegex(ValueError,'egress_controller_changed'):check()
            self.assertEqual(len(calls),count)
            env.write_text('OTHER_NETWORK=wrong\n')
            with self.assertRaisesRegex(ValueError,'egress_unavailable'):check()

class RawApiModelRosterTests(unittest.TestCase):
    def test_raw_openai_non_agent_ids_and_invalid_duplicates_separate(self):
        # Pure exact response projection, no credential or provider operation.
        items=[{'id':'gpt-6.1-sol'},{'id':'gpt-image-1'},{'id':'text-embedding-3-large'},
               {'id':'omni-moderation-latest'},{'id':'gpt-6.1-sol'},{'id':'bad unsafe id'},{'missing':True}]
        eligible=[items[0],items[4]]
        entries=[{'model':'gpt-6.1-sol'}]
        proof=route.api_roster_evidence('openai',items,eligible,entries,{'complete':True,'rawItemCount':len(items)})
        self.assertEqual(proof['rawModelIds'],['gpt-6.1-sol','gpt-image-1','omni-moderation-latest','text-embedding-3-large'])
        self.assertEqual(proof['eligibleModelIds'],['gpt-6.1-sol'])
        self.assertEqual(proof['eligibleReturnedModelIds'],['gpt-6.1-sol'])
        self.assertEqual(proof['rawInvalidItemCount'],2);self.assertEqual(proof['rawDuplicateItemCount'],1)
        self.assertEqual(proof['rawDuplicateModelIds'],['gpt-6.1-sol'])
        self.assertFalse(proof['complete']);self.assertTrue(proof['pagesComplete'])
        self.assertNotIn('bad unsafe id',str(proof))
    def test_stock_openai_agent_filter_does_not_use_raw_nontext_ids(self):
        from climbing_ingest_worker.agent_catalog import openai_agent_catalog,catalog_entries
        items=[{'id':x} for x in ('gpt-6.2-astra','gpt-image-1','text-embedding-3-large',
                 'gpt-4o-mini-audio-preview','omni-moderation-latest','tts-1','whisper-1')]
        eligible=openai_agent_catalog(items);entries=catalog_entries(eligible)
        proof=route.api_roster_evidence('openai',items,eligible,entries,{'complete':True,'rawItemCount':len(items)})
        self.assertEqual({x['model'] for x in entries},{'gpt-6.2-astra'})
        self.assertEqual(set(proof['rawModelIds']),{x['id'] for x in items})
        self.assertTrue(proof['complete']);self.assertEqual(proof['eligibleReturnedModelIds'],['gpt-6.2-astra'])
    def test_agent_projection_cap_does_not_erase_raw_or_claim_complete(self):
        items=[{'id':'gpt-6-'+str(i)} for i in range(520)]
        proof=route.api_roster_evidence('openai',items,items,[{'model':x['id']} for x in items[:500]],{'complete':True,'rawItemCount':len(items)})
        self.assertEqual(proof['rawUniqueModelCount'],520);self.assertEqual(len(proof['rawModelIds']),520)
        self.assertEqual(proof['eligibleUniqueModelCount'],520);self.assertEqual(proof['eligibleItemCount'],500)
        self.assertFalse(proof['complete']);self.assertIn('native_client_api_catalog_eligible_roster_truncated',proof['issues'])
    def test_actual_partial_pagination_is_explicit_bounded_metadata(self):
        import json
        def fetch(cursor):
            return json.dumps({'data':[{'id':'m-a'}],'has_more':True,'last_id':'a'}).encode()
        rows,partial=route.fetch_api_pages('anthropic',fetch,retain_partial=True)
        self.assertEqual(rows,[{'id':'m-a'},{'id':'m-a'}])
        self.assertFalse(partial['complete']);self.assertEqual(partial['paginationIssue'],'native_client_api_catalog_pagination_repeated')
        proof=route.api_roster_evidence('anthropic',rows,rows,[{'model':'m-a'}],partial)
        self.assertEqual(proof['rawModelIds'],['m-a']);self.assertFalse(proof['pagesComplete'])
        self.assertIn('native_client_api_catalog_duplicate_model_ids',proof['issues'])
        result,info=route.fetch_api_pages('openai',lambda _:json.dumps({'data':[{'id':'gpt-'+str(i)} for i in range(2001)]}).encode(),retain_partial=True)
        self.assertEqual(len(result),2000);self.assertEqual(info['observedItemCount'],2001);self.assertFalse(info['complete'])
    def test_metadata_only_account_without_text_models_remains_observable(self):
        items=[{'id':'text-embedding-3-large'}]
        proof=route.api_roster_evidence('openai',items,[],[],{'complete':True,'rawItemCount':1})
        self.assertTrue(proof['complete']);self.assertEqual(proof['rawModelIds'],['text-embedding-3-large'])
        self.assertEqual(proof['eligibleItemCount'],0);self.assertEqual(proof['eligibleModelIds'],[])

class FormalWindowEarlyAdmissionTests(unittest.TestCase):
    def fence(self,purpose,state='frozen'):
        return {'state':state,'fence':{'manifest':{'purpose':purpose,'windowId':S}}}
    def test_actual_formal_window_reads_no_active_state_or_account_before_return(self):
        for purpose in ('unattended_48h_qualification','manual_48h'):
            with TemporaryDirectory() as tmp,patch.object(update,'ROOT',Path(tmp)),patch.object(update.freeze,'host_lock',return_value=nullcontext()),patch.object(update.freeze,'status',return_value=self.fence(purpose)),patch.object(update,'publish') as publish,patch.object(update,'recover_transition') as recover,patch.object(update,'active_identity') as active,patch.object(update,'run') as run:
                update.update({})
                publish.assert_called_once_with('frozen','formal_48h_qualification_active',window=S)
                recover.assert_not_called();active.assert_not_called();run.assert_not_called()
                self.assertFalse((Path(tmp)/'observations').exists())
    def test_daily_own_window_preserves_exact_recovery_before_observe(self):
        with patch.object(update.freeze,'host_lock',return_value=nullcontext()),patch.object(update.freeze,'status',return_value=self.fence('daily_native_client_qualification')),patch.object(update,'recover_transition',return_value=True) as recover,patch.object(update,'run') as run,patch.object(update,'publish') as publish:
            update.update({})
            recover.assert_called_once_with({});run.assert_not_called();publish.assert_not_called()
    def test_formal_window_opens_between_initial_check_and_observation(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            with patch.object(update,'ROOT',root),patch.object(update,'CURRENT',root),patch.object(update.freeze,'host_lock',side_effect=lambda:nullcontext()),patch.object(update.freeze,'database_lease',side_effect=lambda:nullcontext()),patch.object(update.freeze,'status',side_effect=[self.fence('daily_native_client_qualification','clear'),self.fence('unattended_48h_qualification')]),patch.object(update,'recover_transition',return_value=False),patch.object(update,'active_identity',return_value=('a'*40,'b'*40)),patch.object(update,'run') as run,patch.object(update,'publish') as publish:
                update.update({'sourceCheckout':str(root),'controlDir':str(root)})
                run.assert_not_called();publish.assert_called_once_with('frozen','formal_48h_qualification_active',window=S)
                self.assertFalse((root/'observations').exists())

class ActualHeavyLaneTests(unittest.TestCase):
    def test_real_flock_deferral_no_intent_then_exact_single_resume(self):
        import json
        with TemporaryDirectory() as tmp:
            root=Path(tmp);lock=root/'heavy.lock'
            with patch.object(update.work_lane,'HEAVY_LOCK',lock),patch.object(update,'board',side_effect=lambda *a:nullcontext()):
                with update.work_lane.heavy_slot():
                    with self.assertRaises(update.work_lane.LaneDeferred):
                        update.stage(root,'build',lambda:self.fail('blocked build'),identity=S,lane='heavy')
                self.assertFalse((root/'build.intent.json').exists())
                d=json.loads((root/'lane-deferral.json').read_text())
                self.assertEqual(d['stage'],'build')
                calls=[]
                def build():
                    calls.append('build')
                    with self.assertRaises(update.work_lane.LaneDeferred):
                        with update.work_lane.heavy_slot():self.fail('not serialized')
                    self.assertIsNotNone(update._HEAVY_FD)
                    return {'passed':True}
                with patch.object(update,'read',lambda p:(json.loads(p.read_text()),S)):
                    self.assertEqual(update.stage(root,'build',build,identity=S,lane='heavy'),{'passed':True})
                    self.assertEqual(update.stage(root,'build',build,identity=S,lane='heavy'),{'passed':True})
                self.assertEqual(calls,['build']);self.assertIsNone(update._HEAVY_FD)
    def test_activation_and_light_leave_stock_inner_lock_available(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp);lock=root/'heavy.lock'
            with patch.object(update.work_lane,'HEAVY_LOCK',lock),patch.object(update,'board',side_effect=lambda *a:nullcontext()) as board:
                calls=[]
                def active():
                    with update.work_lane.heavy_slot():calls.append('inner')
                    return {'passed':True}
                for lane in ('activation','light'):
                    update.stage(root,lane,active,identity=S,lane=lane)
                self.assertEqual(calls,['inner','inner']);self.assertEqual(board.call_count,1)
    def test_typed_stock_prestart_defers_but_actual_build_marker_refuses_retry(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp);lock=root/'heavy.lock'
            def adapter():raise update.Deferred({'contract':'rockingest.native-client-release-deferred.v1','activated':False,'reason':'wabp_refused'})
            with patch.object(update.work_lane,'HEAVY_LOCK',lock),patch.object(update,'board',side_effect=lambda *a:nullcontext()):
                with self.assertRaises(update.work_lane.LaneDeferred):
                    update.stage(root,'build-engine',adapter,identity=S,lane='heavy')
                self.assertFalse((root/'build-engine.intent.json').exists())
                self.assertEqual(len(list((root/'deferrals').glob('*-intent.json'))),1)
                (root/'engine-build.log').touch()
                with self.assertRaisesRegex(ValueError,'unconfirmed_stage_build-engine'):
                    update.stage(root,'build-engine',adapter,identity=S,lane='heavy')
                self.assertTrue((root/'build-engine.intent.json').exists())
    def test_build_command_passes_only_real_lease_to_stock_child(self):
        import subprocess
        with TemporaryDirectory() as tmp,patch.object(update.work_lane,'HEAVY_LOCK',Path(tmp)/'lock'),patch.object(update,'board',side_effect=lambda *a:nullcontext()),patch.object(update.subprocess,'run',return_value=subprocess.CompletedProcess([],0,b'{}',b'')) as command:
            with update.stage_lane(S,'build-engine','heavy',60):
                update.command(['python3','release.py','build'])
                kw=command.call_args.kwargs;fd=kw['pass_fds'][0]
                self.assertEqual(kw['env']['ROCKINGEST_HEAVY_WORK_FD'],str(fd))
                update.command(['fixture'])
                self.assertNotIn('pass_fds',command.call_args.kwargs)

    def test_actual_relay_exit75_only_definite_collision_defers(self):
        import json,subprocess
        receipt={'contract':'rockingest.native-client-board-lease.v1','operation':'acquire','attemptId':S,
                 'state':'blocked','boardLineSha256':None,'reason':'shared_board_conflict'}
        args=['python','board-relay.py','acquire','--attempt',S]
        with patch.object(update.subprocess,'run',return_value=subprocess.CompletedProcess([],75,json.dumps(receipt).encode(),b'')):
            with self.assertRaises(update.work_lane.LaneDeferred):update.command(args)
        receipt['reason']='fedora_board_ack_unavailable'
        with patch.object(update.subprocess,'run',return_value=subprocess.CompletedProcess([],75,json.dumps(receipt).encode(),b'')):
            with self.assertRaisesRegex(ValueError,'native_client_update_step_failed'):update.command(args)

    def test_exact_resume_context_refuses_new_intent_or_expired_window(self):
        import json
        from hashlib import sha256
        with TemporaryDirectory() as tmp:
            base=Path(tmp);attempt=base/('rockingest-native-model-'+S);attempt.mkdir()
            current=base/'current';current.mkdir()
            signed=base/'signed';signed.write_bytes(b'signed')
            config={'controlDir':str(base)}
            ctx={'kind':'model','attemptId':S,'priorCommit':O,'priorTree':O,'config':config,
                 'activePath':str(current),'signedReleaseSha256':sha256(b'signed').hexdigest()}
            pin=update.dump(attempt/'resume-context.json',ctx,immutable=True)
            pending={'attemptId':S,'root':str(attempt),'contextSha256':pin}
            d=attempt/'deferrals';d.mkdir()
            receipt=d/'isolation-123.json';digest=update.dump(receipt,{'contract':'rockingest.native-client-stage-deferral.v1','stage':'isolation','started':False})
            update.dump(attempt/'lane-deferral.json',{'stage':'isolation','receipt':str(receipt),'sha256':digest})
            f={'state':'frozen','fence':{'manifest':{'purpose':'daily_native_client_qualification','windowId':S},'closure':None}}
            def read_user(p):return json.loads(p.read_bytes()),sha256(p.read_bytes()).hexdigest()
            with patch.object(update,'CURRENT',current),patch.object(update,'SIGNATURE',signed),patch.object(update,'read',side_effect=read_user),patch.object(update,'active_identity',return_value=(O,O)),patch.object(update.freeze,'status',return_value=f),patch.object(update,'continue_model') as cont:
                self.assertTrue(update.resume_lane_deferral(config,pending,attempt))
                cont.assert_called_once_with(config,attempt,ctx)
                (attempt/'routes.intent.json').touch()
                with self.assertRaisesRegex(ValueError,'unconfirmed_predecessor'):update.resume_lane_deferral(config,pending,attempt)
                (attempt/'routes.intent.json').unlink();f['state']='clear'
                with self.assertRaisesRegex(ValueError,'resume_window_expired'):update.resume_lane_deferral(config,pending,attempt)
                self.assertEqual(cont.call_count,1)

class CheckerContinuationTests(unittest.TestCase):
    def test_checker_only_budget_and_expired_remaining_no_actor(self):
        with TemporaryDirectory() as root:
            root=Path(root);d=root/'six-case';d.mkdir()
            manifest={'cases':{case:S for case in bench.CASES},'checker':{'sha256':S}}
            update.dump(root/'benchmark-qualification.json',{'benchmarkStatus':'independent_replay_pending',
                        'assignmentDecision':'preserve_current','runnerManifestSha256':S})
            pending=None
            for case in bench.CASES:
                for arm,sha in [('old',S),('new',T)]:
                    r=d/(case+'-'+arm);r.mkdir()
                    update.dump(r/'run.json',{'settled':True,'case':case,'arm':arm,'replaySha256':sha})
                    current={**check(['a'],[],[],sha),'case':case}
                    if arm=='new':
                        current.update(complete=False,checkPassed=False,status='independent_replay_pending')
                    update.dump(r/'check.json',current)
                    if pending is None and arm=='new':pending=r
            call=[]
            times=iter([0.,0.,0.,600.,600.,600.,600.,600.,600.,600.,600.,600.,600.])
            def execute(tool,*argv,timeout):
                call.append((tool,argv,timeout));self.assertEqual(tool,manifest['checker'])
                self.assertIn('--mode',argv);self.assertIn('continue',argv)
                self.assertIn('--deadline-seconds',argv);self.assertIn(pending/'run.json',argv)
                return {**check(['a'],[],[],T),'case':bench.CASES[0]}
            with patch.object(bench,'load_manifest',return_value=(manifest,S)),patch.object(bench,'read',side_effect=lambda p:update.read(p,owner=False)):
                result=bench.recheck_only(root,root/'manifest',execute=execute,deadline_seconds=600,clock=lambda:next(times))
            self.assertEqual(len(call),1);self.assertEqual(call[0][2],720)
            self.assertEqual(result['benchmarkStatus'],'independent_replay_pending')
            self.assertEqual(len(result['pendingIndependentChecks']),len(bench.CASES)-1)
            self.assertEqual(result['providerCalls'],0)
            self.assertEqual(result['assignmentDecision'],'preserve_current')

class PendingProviderComparisonTests(unittest.TestCase):
    def test_pending_selector_is_not_no_stronger_or_paid_work(self):
        pending={'decision':'candidate_pending','old':None,'new':None,
                 'opportunities':[{'provider':'anthropic','model':'claude-opus-4-7','status':'pending','reason':'subscription_quota_comparator_unavailable'}],
                 'pendingOpportunityCount':1,'accountCoverage':[]}
        self.assertEqual(bench.selection_visibility(pending)['pendingOpportunityCount'],1)
        with self.assertRaises(ValueError):bench.selection_visibility({**pending,'decision':'no_stronger_candidate'})
        with self.assertRaises(ValueError):bench.selection_visibility({**pending,'pendingOpportunityCount':0})
        with TemporaryDirectory() as d:
            root=Path(d);manifest=root/'manifest';manifest.touch();routefile=root/'routes.json';routefile.touch()
            routes={'planSha256':S,'qualificationSha256':T,'passed':True,'paidApiModelCalls':0,
                    'assignmentSha256':S,'assignedRoutes':[]}
            result={**pending,'contract':'rockingest.native-client-benchmark-selection.v1','assignmentSha256':S,
                    'routeEvidenceSha256':S,'providerCalls':0,'paidApiModelCalls':0}
            with patch.object(bench,'read',side_effect=lambda p:(routes,S)),patch.object(bench,'load_manifest',return_value=({'runner':{},'maxCaseSeconds':3600},T)),patch.object(bench,'dump',return_value=T):
                calls=[]
                def select(*args,**kwargs):
                    calls.append(args[1]);return result
                q=bench.qualify(root,S,T,routefile,S,manifest,execute=select)
                self.assertEqual(calls,['select'])
                self.assertEqual((q['benchmarkStatus'],q['assignmentDecision'],q['providerCalls'],q['paidApiModelCalls']),('candidate_pending','preserve_current',0,0))
                self.assertTrue(q['passed']) # verified client-only release may proceed
                self.assertIsNone(q['candidateAssignment'])
    def test_model_only_surfaces_pending_without_qualification_or_model_dispatch(self):
        with TemporaryDirectory() as d:
            root=Path(d);context={'controlDir':str(root),'benchmarkManifest':str(root/'manifest')}
            value={'decision':'candidate_pending','pendingOpportunityCount':1}
            with patch.object(update,'run',return_value=value) as run,patch.object(update,'stage') as stage,patch.object(update,'publish') as publish:
                update.model_only(context,root,'a'*40,'b'*40,{}, {},root)
                self.assertEqual(run.call_count,1)
                publish.assert_called_once_with('blocked','clients_current_observed_model_comparison_pending',decision={})
                self.assertEqual(stage.call_count,1)

class EngineStreamCheckpointDeferralTests(unittest.TestCase):
    def test_completed_seed_checkpoint_deferral_is_not_claimed_never_started(self):
        import json
        from hashlib import sha256
        with TemporaryDirectory() as tmp:
            root=Path(tmp);seed=root/'engine-cache-seed.json'
            update.dump(seed,{'contract':'rockingest.native-client-daily-cache-seed.v1'},immutable=True)
            receipt={'contract':'rockingest.native-client-release-deferred.v1','reason':'kernel_io_pressure_refused',
                     'nextTrigger':'fresh_nonstarving_pressure_witness','activated':False,
                     'engineCheckpoint':{'path':str(seed),'sha256':sha256(seed.read_bytes()).hexdigest()}}
            read_user=lambda p:(json.loads(p.read_bytes()),sha256(p.read_bytes()).hexdigest())
            with patch.object(update,'read',side_effect=read_user):
                with self.assertRaises(update.work_lane.LaneDeferred):
                    update.stage(root,'build-engine',lambda:(_ for _ in ()).throw(update.Deferred(receipt)))
                self.assertFalse((root/'build-engine.intent.json').exists())
                pointer=read_user(root/'lane-deferral.json')[0];value=read_user(Path(pointer['receipt']))[0]
                self.assertTrue(value['started']);self.assertTrue(value['checkpointed']);self.assertEqual(value['contract'],'rockingest.native-client-stage-deferral.v2')
                self.assertTrue(update.checked_engine_deferral(root,receipt))
                stale={**receipt,'engineCheckpoint':{**receipt['engineCheckpoint'],'sha256':'f'*64}}
                with self.assertRaises(ValueError):update.checked_engine_deferral(root,stale)
                self.assertEqual(update.stage(root,'build-engine',lambda:{'verified':True}),{'verified':True})
                self.assertEqual(update.stage(root,'build-engine',lambda:self.fail('repeated stage')),{'verified':True})
