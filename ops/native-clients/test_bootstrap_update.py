import importlib.util
import json
from pathlib import Path
import tempfile
import time
import unittest
from datetime import datetime, timezone
from unittest.mock import patch,Mock
from contextlib import nullcontext
import route_retry

spec=importlib.util.spec_from_file_location('bootstrap',Path(__file__).with_name('bootstrap-update.py'))
b=importlib.util.module_from_spec(spec);spec.loader.exec_module(b)

class TestBootstrap(unittest.TestCase):
    def witness(self,used):
        t=int(time.time())
        h={'primary':{'usedPercent':5,'resetsAt':t+1800,'windowDurationMins':300},
           'secondary':{'usedPercent':used,'resetsAt':t+604800,'windowDurationMins':10080}}
        m={'engineRoleSha256':'a'*64,'engineIsolationSha256':'b'*64}
        a={'provider':'openai','access':'subscription','endedAt':datetime.fromtimestamp(t,timezone.utc).isoformat(),
           'quota':{'primaryLimit':h,'byLimit':{'codex':h}},'quotaReserveAvailable':used<70}
        w={'contract':'rockingest.parent.authenticated-model-and-quota-witness.v1','planSha256':b.PLAN,
           'nativePinsSha256':b.PINS,'engineRoleReceiptSha256':m['engineRoleSha256'],
           'engineIsolationSha256':m['engineIsolationSha256'],'modelCalls':0,'usageResets':0,'removed':True,
           'accounts':[a],'comparisonEligibility':{'quotaReserveAvailable':used<70,'pressureAdmissionPassed':True}}
        return w,m,t
    def test_weekly_reserve_and_fresh_recovery(self):
        w,m,t=self.witness(96)
        self.assertFalse(b.quota_projection(w,m,t)['reserveAvailable'])
        self.assertEqual(max(x['usedPercent'] for x in b.quota_projection(w,m,t)['windows']),96)
        new,m,t=self.witness(68)
        self.assertTrue(b.quota_projection(new,m,t)['reserveAvailable'])
        bad,m,t=self.witness(70)
        self.assertFalse(b.quota_projection(bad,m,t)['reserveAvailable'])
    def test_missing_stale_crossed_or_disagree(self):
        for k in ('stale','crossed','missing','mismatch','spend'):
            w,m,t=self.witness(96)
            if k=='stale':t+=121
            if k=='crossed':w['engineRoleReceiptSha256']='c'*64
            if k=='missing':w['accounts'][0]['quota']={'primaryLimit':{},'byLimit':{}}
            if k=='mismatch':w['comparisonEligibility']['quotaReserveAvailable']=True
            if k=='spend':w['modelCalls']=1
            with self.subTest(k=k),self.assertRaises((ValueError,KeyError)):b.quota_projection(w,m,t)
    def test_daily_tick_rechecks_and_does_not_dispatch_while_held(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);source=root/'candidate';source.mkdir()
            live={'commit':b.OLD,'tree':b.OLD_TREE,'engineImageId':b.BASE_ID};report=Mock();advance=Mock(return_value='bootstrap_automation_packaging_pending')
            cfg={'controlDir':str(root)}
            held={'reserveAvailable':False,'pressure':True,'windows':[{'usedPercent':96}],'candidateCatalogSha256':'a'*64,'candidateNativeCliVersion':'0.174','candidateModelIds':['gpt-6.2-astra']}
            ready={**held,'reserveAvailable':True,'windows':[{'usedPercent':10}]}
            # All mocked boundaries in this test, no host or provider.
            with patch.multiple(b,live_identity=Mock(return_value=(root,live)),
                file_pin=Mock(return_value=json.dumps({'sourcePath':str(source)}).encode()),
                directory=Mock(side_effect=lambda p:p.mkdir()),fresh_official=Mock(return_value=[]),
                observe_quota=Mock(side_effect=[held,ready]),read_prior_catalogue=Mock(return_value={'activeCatalogStatus':'observed_authenticated_same_registered_generation','missingCandidateModels':['gpt-6.2-astra']}),state=report,advance=advance), \
                patch.multiple(b.u,checkout=Mock(return_value=(b.BBA,b.TREE)),
                    git=Mock(side_effect=lambda _,*args:b.u.PUBLIC_ORIGIN if args[0]=='remote' else b.BBA+'\trefs/heads/main'),
                    dump=Mock(),control_clear=Mock(),board=Mock(side_effect=lambda *a:nullcontext()),run=Mock(return_value={'state':'observed','observation':{'host':'fedora','accountIdentityBinding':'not_proven'}})), \
                patch.multiple(b.freeze,status=Mock(return_value={'state':'clear'}),host_lock=Mock(side_effect=nullcontext),database_lease=Mock(side_effect=nullcontext)):
                b.tick(root,{'engineRoleSha256':'f'*64},cfg)
                advance.assert_not_called()
                self.assertEqual(report.call_args.args[1],'bootstrap_candidate_quota_reserve_held')
                b.tick(root,{'engineRoleSha256':'f'*64},cfg)
                advance.assert_called_once()
                self.assertEqual(report.call_args.args[1],'bootstrap_automation_packaging_pending')
    def test_changed_main_holds_and_new_official_still_observed(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);source=root/'candidate';source.mkdir()
            live={'commit':b.OLD,'tree':b.OLD_TREE,'engineImageId':b.BASE_ID};report=Mock()
            probe=Mock(return_value={'reserveAvailable':True,'pressure':True,'candidateCatalogSha256':'a'*64,
                'candidateNativeCliVersion':'0.174','candidateModelIds':['gpt-6.2-astra']})
            advance=Mock()
            with patch.multiple(b,live_identity=Mock(return_value=(root,live)),
                  file_pin=Mock(return_value=json.dumps({'sourcePath':str(source)}).encode()),
                  directory=Mock(side_effect=lambda p:p.mkdir()),fresh_official=Mock(return_value=[]),
                  observe_quota=probe,state=report,advance=advance,read_prior_catalogue=Mock(return_value={'activeCatalogStatus':'fresh_authenticated_catalogue_unavailable','missingCandidateModels':[]})), \
                  patch.multiple(b.u,checkout=Mock(return_value=(b.BBA,b.TREE)),
                    git=Mock(side_effect=lambda _,*args:b.u.PUBLIC_ORIGIN if args[0]=='remote' else 'f'*40+'\trefs/heads/main'),
                    dump=Mock(),control_clear=Mock(),board=Mock(side_effect=lambda *a:nullcontext()),
                    run=Mock(return_value={'state':'observed','observation':{'host':'fedora','accountIdentityBinding':'not_proven'}})), \
                  patch.multiple(b.freeze,status=Mock(return_value={'state':'clear'}),host_lock=Mock(side_effect=nullcontext),database_lease=Mock(side_effect=nullcontext)):
                b.tick(root,{}, {})
                self.assertEqual(report.call_args.args[1],'bootstrap_authenticated_main_changed')
                probe.assert_not_called()
                b.u.git.side_effect=lambda _,*args:b.u.PUBLIC_ORIGIN if args[0]=='remote' else b.BBA+'\trefs/heads/main'
                b.fresh_official.return_value=['openai']
                b.tick(root,{'engineRoleSha256':'a'*64},{'controlDir':str(root)})
                self.assertEqual(report.call_args.args[1],'bootstrap_official_pin_drift_requires_successor')
                probe.assert_called_once();advance.assert_not_called()
    def test_quota_refusal_exact_scope_no_intent(self):
        a={'id':'12345678-1234-4234-8234-123456789012','enabled':True,'access_type':'subscription','provider':'openai',
           'capabilities':{'credentialGeneration':'v1'}}
        a['accountRef']=b.comparison.account_binding(a)['accountRef']
        route={'accountRef':a['accountRef'],'provider':'openai','model':'gpt-6.1-sol','reasoningSettings':{'reasoning_effort':'high'},'routeKey':'e'*64}
        t=int(time.time());q=b.comparison.normalized_receipt(b.comparison.route_binding(a,route,'engine','b'*64),
          'official-account-rateLimits-read',[{'bucket':'codex','window':'secondary','usedPercent':96,'resetsAt':t+86400,'windowDurationMins':10080}],t)
        refusal={'contract':'rockingest.native-client-route-refusal.v1','planSha256':b.PLAN,'qualificationSha256':'a'*64,
                 'allNativeDispatchSettled':True,'providerCalls':0,'receipts':[],'passed':False}
        with tempfile.TemporaryDirectory() as d,patch.object(route_retry,'read',side_effect=lambda p: (json.loads(p.read_text()),'f'*64)):
            root=Path(d);item=root/'engine'/route['routeKey'];item.mkdir(parents=True)
            def save(path,value):path.write_text(json.dumps(value))
            save(root/'route-refusal.json',refusal);save(item/'quota.json',q)
            save(root/'engine-inference-private.json',{'assignedRoutes':[route],'accounts':[a]})
            self.assertTrue(b.no_calls_refusal(root,b.PLAN,'a'*64))
            save(item/'intent.json',{})
            self.assertFalse(b.no_calls_refusal(root,b.PLAN,'a'*64))
            (item/'intent.json').unlink()
            save(item/'quota.json',{**q,'credentialGenerationSha256':'8'*64})
            self.assertFalse(b.no_calls_refusal(root,b.PLAN,'a'*64))
            save(item/'quota.json',q)
            self.assertFalse(b.no_calls_refusal(root,b.PLAN,'2'*64))
            save(root/'route-refusal.json',{**refusal,'providerCalls':1})
            self.assertFalse(b.no_calls_refusal(root,b.PLAN,'a'*64))

if __name__=='__main__':unittest.main()
