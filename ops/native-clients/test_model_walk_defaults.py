"""Authenticated historical metadata projection, synthetic response controls; zero real calls."""
from pathlib import Path
from datetime import datetime,timezone
from contextlib import nullcontext
import copy,json,time,unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch
import update,native_comparison as c,native_quota_live as live
from registered_select import selection
from test_native_comparison import account,S,T
from test_update import bench
from test_release import m

HIST=json.loads((Path(__file__).with_name('test-fixtures')/'native-d50-historical-models.json').read_bytes())
def fixture(now,model='gpt-6-astra',settings=None):
    a=account();settings={} if settings is None else settings
    r={'accountRef':a['accountRef'],'provider':'openai','model':model,'reasoningSettings':settings,'roles':['engine','automation']}
    r.update(routeKey=c.digest(r),tasks=['parser_repair'])
    public=c.account_binding(a)
    cat={**public,'source':'subscription_client','checkedAt':datetime.fromtimestamp(now,timezone.utc).isoformat(),
         'accountBinding':'registered_credential_login_confirmed','profileAccountSha256':S,'complete':True,
         'catalogSha256':c.digest(HIST['models']),'models':HIST['models']}
    base={'assignedRoutes':[r],'enabledAccounts':[public],'roles':{},'settingsRevision':17}
    for role in r['roles']:
        proof=synthetic_default(public,r,role,cat,now)
        b={**r,'passed':True,'attemptId':'old-'+role,'checkedAt':cat['checkedAt'],'attemptStartedAt':cat['checkedAt'],
           'nativeRequestBinding':c.native_binding(r,role),'imageSha256':S,'schemaSha256':T,'nativeResponseSha256':S}
        q=quota(public,r,role,now)
        b.update(quotaBefore=q,quotaBeforeSha256=c.digest(q),defaultEffortObservation=proof,defaultEffortObservationSha256=c.digest(proof))
        base['roles'][role]={'imageId':'sha256:'+S,'reference':role+'@sha256:'+T,'routes':[b],'catalogs':[cat]}
    base['assignmentSha256']=c.digest({k:base[k] for k in ('settingsRevision','assignedRoutes','enabledAccounts')})
    return a,r,cat,base

def quota(account,r,role,now):
    b={**account,'role':role,'model':r['model'],'reasoningSettingsSha256':c.digest(r['reasoningSettings']),'profileAccountSha256':S}
    return c.normalized_receipt(b,'official-account-rateLimits-read',[{'bucket':'codex','window':'primary','usedPercent':20,'resetsAt':now+3600,'windowDurationMins':60}],now)

def native_session(model,effort):
    return {'model':model,'modelProvider':'openai','reasoningEffort':effort,'approvalPolicy':'never',
            'thread':{'ephemeral':True,'turns':[],'cliVersion':'0.174.0','model':model,'modelProvider':'openai','reasoningEffort':effort,
              'path':None,'forkedFromId':None,'parentThreadId':None}}

def synthetic_default(account,r,role,cat,now):
    model=next(x for x in cat['models'] if x['model']==r['model']);effort=model['defaultReasoningEffort']
    response=live.default_response_projection(native_session(r['model'],effort),r['model'],'0.174.0')
    return {'contract':'rockingest.native-default-effort-observation.v1',**account,'role':role,'model':r['model'],
          'reasoningSettingsSha256':c.digest({}),'profileAccountSha256':S,'source':'official-ephemeral-thread-start',
          'catalogSha256':cat['catalogSha256'],'effectiveEffort':effort,'request':c.default_request(r),
          'response':response,'responseSha256':c.digest(response),'observedAt':now,'configuredSessionOnly':True,
          'modelPromptSubmitted':False,'providerCalls':0}

class WalkTests(unittest.TestCase):
    def test_real_historical_model_metadata_enumerates_terra_default_without_invented_tier(self):
        now=int(time.time());a,r,cat,base=fixture(now)
        self.assertEqual(c.digest(HIST['models']),HIST['catalogSha256'])
        result=selection(base,[cat],now=datetime.fromtimestamp(now,timezone.utc))
        self.assertEqual(result['decision'],'benchmark')
        pairs={p['new']['new']['model']:p for p in result['candidates']}
        self.assertIn('gpt-6.1-terra',pairs);self.assertIn('gpt-6.1-sol',pairs)
        terra=pairs['gpt-6.1-terra']['new'];self.assertEqual(terra['new']['reasoningSettings'],{})
        self.assertEqual(terra['defaultEffortBasis'],{'old':'medium','new':'low'})
        # Current native default observation is still independently required;
        # the genuine old metadata alone cannot authorize a comparison.
        absent=copy.deepcopy(base);absent['roles']['engine']['routes'][0].pop('defaultEffortObservation')
        with self.assertRaises(ValueError):c.validate_selection(absent,terra,now)
        c.validate_selection(base,terra,now) # synthetic current scope/response fixture only

    def test_walk_skips_lost_and_waiting_without_duplication_selects_next(self):
        now=int(time.time());_,r,cat,base=fixture(now)
        result=selection(base,[cat],now=datetime.fromtimestamp(now,timezone.utc))
        # Explicit invented third current comparable offer, not current entitlement.
        extra=copy.deepcopy(cat);x={**cat['models'][0],'model':'gpt-6.2-astra'}
        extra['models']=[x,*cat['models']];extra['catalogSha256']=c.digest(extra['models'])
        result=selection(base,[extra],now=datetime.fromtimestamp(now,timezone.utc))
        self.assertGreaterEqual(len(result['candidates']),3)
        images={'engine':'sha256:'+S,'automation':'sha256:'+T}
        keys=[update.model_identity(images,base,p['old'],p['new'],S) for p in result['candidates']]
        states={keys[0]:{'attemptId':keys[0],'state':'settled','benchmarkStatus':'regressed'},
                keys[1]:{'attemptId':keys[1],'state':'waiting','benchmarkStatus':'independent_replay_pending'}}
        chosen,walk=update.walk_model_candidates(result,base,images,S,lookup=states.get)
        self.assertEqual(chosen[0],keys[2]);self.assertEqual(len(walk['prior']),2)
        states[keys[1]]={**states[keys[1]],'state':'unconfirmed'}
        self.assertIsNone(update.walk_model_candidates(result,base,images,S,lookup=states.get)[0])
        changed=copy.deepcopy(base);changed['enabledAccounts'].append({'accountRef':'unrelated','provider':'anthropic'})
        self.assertEqual(update.model_identity(images,changed,result['candidates'][0]['old'],result['candidates'][0]['new'],S),keys[0])
        # Older exact legacy identity still blocks when roster matches.
        legacy=update.legacy_model_identity(images,base,result['old'],result['new'],S)
        chosen,_=update.walk_model_candidates(result,base,images,S,lookup={legacy:{'state':'settled','benchmarkStatus':'regressed'}}.get)
        self.assertEqual(chosen[0],keys[1])

    def test_normal_model_only_entry_selects_later_pair_without_redispatch(self):
        now=int(time.time());_,r,cat,base=fixture(now)
        cat=copy.deepcopy(cat);cat['models']=[{**cat['models'][0],'model':'gpt-6.2-astra'},*cat['models']]
        cat['catalogSha256']=c.digest(cat['models'])
        discovery=selection(base,[cat],now=datetime.fromtimestamp(now,timezone.utc))
        with TemporaryDirectory() as temp:
            root=Path(temp);stage=root/'stage';state=root/'state';scan=root/'scan'
            for p in (stage,state,scan):p.mkdir()
            manifest=root/'manifest';manifest.write_text('{"fixture":true}')
            signature=root/'signature';signature.write_text('{}')
            (scan/'catalogs.json').write_text(json.dumps(base))
            images={'engine':'sha256:'+S,'automation':'sha256:'+T}
            (scan/'observations.json').write_text(json.dumps({'images':{'engine':{'imageId':images['engine'],'reference':'engine-ref'},'auto_patch':{'imageId':images['automation'],'reference':'automation-ref'}}}))
            runner=update.sha256(manifest.read_bytes()).hexdigest()
            keys=[update.model_identity(images,base,x['old'],x['new'],runner) for x in discovery['candidates']]
            for i,status in enumerate(('regressed','candidate_pending')):
                p=stage/('rockingest-native-model-'+keys[i]);p.mkdir()
                (p/'terminal.json').write_text(json.dumps({'assignmentDecision':'preserve_current','benchmarkStatus':status}))
            original=update.read
            config={'controlDir':str(root),'benchmarkManifest':str(manifest)}
            decision={'liveRuntime':{'engine':{'imageId':images['engine']},'auto_patch':{'imageId':images['automation']}}}
            with patch.object(update,'ROOT',state),patch.object(update,'STAGING',stage),patch.object(update,'SIGNATURE',signature), \
                    patch.object(update,'read',side_effect=lambda path,**kw:original(path,owner=False)),patch.object(update,'control_clear'), \
                    patch.object(update,'run',return_value=discovery),patch.object(update,'live_manifest',return_value={}), \
                    patch.object(update.freeze,'freeze'),patch.object(update,'publish'),patch.object(update,'continue_model') as next_model:
                update.model_only(config,root,'a'*40,'b'*40,{},decision,scan)
                next_model.assert_called_once()
                self.assertEqual(next_model.call_args.args[2]['attemptId'],keys[2])
            chosen=json.loads((stage/('rockingest-native-model-'+keys[2])/'discovery.json').read_bytes())
            self.assertEqual(chosen['new'],discovery['candidates'][2]['new'])
            self.assertEqual(len(json.loads((scan/'model-candidate-walk.json').read_bytes())['prior']),2)

    def test_later_pair_rebound_to_fresh_registered_selection_before_dispatch(self):
        now=int(time.time());_,_,cat,base=fixture(now)
        result=selection(base,[cat],now=datetime.fromtimestamp(now,timezone.utc));self.assertGreaterEqual(len(result['candidates']),2)
        chosen=result['candidates'][1]
        with TemporaryDirectory() as temp:
            root=Path(temp);routefile=root/'route.json';manifest=root/'manifest.json';expect=root/'selected.json'
            base.update(planSha256='p',qualificationSha256='q',passed=True,paidApiModelCalls=0)
            routefile.write_text(json.dumps(base));raw=update.sha256(routefile.read_bytes()).hexdigest()
            manifest.write_text('{}');expect.write_text(json.dumps({**result,**chosen,'assignmentSha256':base['assignmentSha256']}))
            observed={**result,'contract':'rockingest.native-client-benchmark-selection.v1','assignmentSha256':base['assignmentSha256'],
                'routeEvidenceSha256':raw,'providerCalls':0,'paidApiModelCalls':0}
            def checked(routes,selected,when):
                self.assertEqual(selected,chosen['new'])
                raise ValueError('native_comparison_test_hold')
            original=update.read
            with patch.object(bench,'read',side_effect=lambda p,**kw:original(p,owner=False)), \
                    patch.object(bench,'load_manifest',return_value=({'runner':{},'maxCaseSeconds':3600},S)), \
                    patch.object(c,'validate_selection',side_effect=checked):
                receipt=bench.qualify(root,'p','q',routefile,raw,manifest,execute=lambda *a,**kw:observed,expected_selection=expect)
            self.assertEqual(receipt['benchmarkStatus'],'candidate_pending')
            self.assertEqual(receipt['providerCalls'],0)
            self.assertEqual(json.loads((root/'six-case/selection.json').read_bytes())['new'],chosen['new'])

    def test_default_response_missing_does_not_dispatch_candidate(self):
        from test_native_comparison import route
        from climbing_ingest_worker import agent_runtime
        now=int(time.time());a,r,cat,_=fixture(now)
        with TemporaryDirectory() as temp:
            p=Path(temp)
            with patch.object(agent_runtime,'credential_lock',return_value=nullcontext()), \
                    patch.object(live,'openai_default_effort',side_effect=ValueError('native_client_default_effort_response_unavailable')), \
                    patch.object(route,'native_canary') as send:
                with self.assertRaisesRegex(ValueError,'candidate_default_effort_unavailable'):
                    route.canary_observation(a,r,'engine',cat['models'],p,cat,require_default=True,expected_default='medium')
                send.assert_not_called()
            self.assertTrue((p/'default-effort-unavailable.json').is_file())
            self.assertFalse((p/'intent.json').exists())

    def test_default_rpc_no_turn_and_strict_reponse(self):
        now=int(time.time());a,r,cat,_=fixture(now);seen=[]
        def transport(account,visitor):
            def rpc(i,m,p):
                seen.append((m,p));return native_session(r['model'],'medium')
            return visitor(rpc,Path('/fixture')),S
        with patch.object(live,'isolated_openai_rpc',side_effect=transport),patch.object(live,'pinned_version',return_value='0.174.0'):
            proof=live.openai_default_effort(a,r,'engine',cat)
        self.assertEqual([x[0] for x in seen],['thread/start'])
        self.assertNotIn('model_reasoning_effort',seen[0][1]['config'])
        self.assertEqual(c.verify_default_effort(proof,c.account_binding(a),r,'engine',cat,int(time.time())),'medium')
        for mode in ('null','wrong','turn','persistent'):
            response=native_session(r['model'],None if mode=='null' else 'medium')
            if mode=='wrong':response['model']='other'
            if mode=='turn':response['thread']['turns']=[{}]
            if mode=='persistent':response['thread']['ephemeral']=False
            with self.subTest(mode=mode),self.assertRaises(ValueError):live.default_response_projection(response,r['model'],'0.174.0')

    def test_default_commission_and_release_equal_nonregression(self):
        now=int(time.time());a,old,cat,base=fixture(now)
        selected=next(p['new'] for p in selection(base,[cat],now=datetime.fromtimestamp(now,timezone.utc))['candidates'] if p['new']['new']['model']=='gpt-6.1-terra')
        new={**selected['new'],'roles':old['roles']};new.update(routeKey=c.digest(new),tasks=old['tasks'])
        commission={'contract':'rockingest.native-client-stronger-route-commissioning.v1','assignmentSha256':base['assignmentSha256'],
            'oldRouteKey':old['routeKey'],'newRoute':new,'roles':{},'passed':True,'paidApiModelCalls':0,'providerCalls':2}
        for role in new['roles']:
            previous=base['roles'][role];proof=synthetic_default(c.account_binding(a),new,role,cat,now);q=quota(c.account_binding(a),new,role,now)
            row={**new,'passed':True,'attemptId':'fresh-'+role,'checkedAt':cat['checkedAt'],'attemptStartedAt':cat['checkedAt'],
                 'nativeRequestBinding':c.native_binding(new,role),'imageSha256':S,'schemaSha256':T,'nativeResponseSha256':S,
                 'quotaBefore':q,'quotaBeforeSha256':c.digest(q),'defaultEffortObservation':proof,'defaultEffortObservationSha256':c.digest(proof)}
            commission['roles'][role]={**previous,'routes':[row]}
        self.assertTrue(c.validate_default_commission(base,selected,commission,now))
        checks=[]
        for case in sorted(m.BENCHMARK_CASES):
            def arm(replay):return {'contract':'rockingest.native-client-independent-case-check.v1','case':case,'caseSha256':S,'complete':True,
                'checkPassed':True,'independent':True,'newFailures':0,'replaySha256':replay,'checkerSha256':S,'inputSha256':S,
                'scopeSha256':T,'score':1,'maximum':1,'passedChecks':['a'],'failedChecks':[],'heldChecks':[]}
            checks.append({'case':case,'caseSha256':S,'old':arm(S),'new':arm(T),'notRegressed':True})
        b={'contract':'rockingest.native-client-benchmark-qualification.v1','planSha256':'p','qualificationSha256':'q','routeEvidenceSha256':'r',
            'paidApiModelCalls':0,'passed':True,'assignmentDecision':'candidate_eligible','assignmentSha256':base['assignmentSha256'],
            'assignedRoutes':base['assignedRoutes'],'benchmarkStatus':'qualified','independentChecksPassed':True,'independentChecks':checks,
            'candidateAssignment':selected,'candidateCommissioning':commission,'candidateCommissioningSha256':S,
            'pairedCases':[{'caseId':r['case'],'passed':True,'receiptSha256':c.digest(r)} for r in checks]}
        m.validate_benchmark_evidence(b,'r','p','q',base)
        from rockingest_engine import native_client_assignment as owner
        a['capabilities']['verifiedConfigurations']=[{'model':old['model'],'reasoningSettings':{},'vision':True,'nativeContract':'2026-10-06.1'}]
        choice={'provider':'openai','model':old['model'],'reasoningSettings':{},'accessType':'subscription','endpoint':None,'accountPreferences':[a['id']]}
        config={'connections':[a],'routing':{'tasks':{'parser_repair':{'primary':choice,'fallbacks':[],'primaryCount':1}}}}
        self.assertEqual(owner.build_change(config,base,b),['parser_repair'])
        self.assertEqual(config['routing']['tasks']['parser_repair']['primary']['reasoningSettings'],{})

        for mode in ('missing','changed','explicit','stale'):
            bb=copy.deepcopy(b);row=bb['candidateCommissioning']['roles']['engine']['routes'][0]
            if mode=='missing':row.pop('defaultEffortObservation')
            if mode=='changed':row['defaultEffortObservation']['effectiveEffort']='high'
            if mode=='explicit':bb['candidateAssignment']['new']['reasoningSettings']={'reasoning.effort':'low'}
            if mode=='stale':row['defaultEffortObservation']['observedAt']=now-1000
            with self.assertRaises(ValueError):m.validate_benchmark_evidence(bb,'r','p','q',base)

    def test_cross_tie_only_with_exact_fresh_release_date_basis(self):
        from test_cross_provider_release import CrossRelease
        b,r,cfg=CrossRelease().fixture();old=1600000000;new=1700000000
        selected=b['candidateAssignment']
        selected['newerReleaseBasis']={'oldReleasedAt':old,'newReleasedAt':new}
        for role in r['roles']:
            for cat in r['roles'][role]['catalogs']:
                for e in cat['models']:e['releasedAt']=old if cat['provider']=='openai' else new
                cat['catalogSha256']=c.digest(cat['models'])
            for cat in b['candidateCommissioning']['roles'][role]['catalogs']:
                for e in cat['models']:e['releasedAt']=new
                cat['catalogSha256']=c.digest(cat['models'])
        for x in b['independentChecks']:x['new']={**x['old'],'replaySha256':T}
        b['pairedCases']=[{'caseId':x['case'],'passed':True,'receiptSha256':c.digest(x)} for x in b['independentChecks']]
        m.validate_benchmark_evidence(b,'r','p','q',r)
        from rockingest_engine import native_client_assignment as owner
        self.assertEqual(owner.build_change(copy.deepcopy(cfg),r,b),['parser_repair'])
        b['candidateCommissioning']['roles']['engine']['catalogs'][0]['models'][0].pop('releasedAt')
        cat=b['candidateCommissioning']['roles']['engine']['catalogs'][0];cat['catalogSha256']=c.digest(cat['models'])
        with self.assertRaises(ValueError):m.validate_benchmark_evidence(b,'r','p','q',r)

if __name__=='__main__':unittest.main()
