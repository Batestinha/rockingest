"""Portable controls; actual official and local host observations separate."""
from copy import deepcopy
from datetime import datetime,timedelta,timezone
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

import native_client_drift as d

NOW=datetime(2026,12,5,16,0,tzinfo=timezone.utc)
PINS=json.loads(Path(__file__).with_name('pins.json').read_bytes())
PS=d.digest(Path(__file__).with_name('pins.json').read_bytes())

def official(pins=PINS):
    latest=[];linux=[]
    for p in pins['providers']:
        row={k:p[k] for k in ('package','version','tarball','integrity','shasum','metadataSha256','metadataUrl','unpackedBytes',
             'exactVersionMetadataSha256','runtimeDependencies','postinstall','omittedOptional')}
        row['bin']={p['command']:p['bin']}
        row['optionalDependencies']={x['alias']:x['version'] if x['alias']==x['package'] else 'npm:'+x['package']+'@'+x['version'] for x in p['linuxX64']}
        latest.append(row);linux.extend(p['linuxX64'])
    return {'contract':d.OFFICIAL,'observedAt':d.iso(NOW),'registry':'https://registry.npmjs.org','tag':'latest','releases':latest}, {'contract':d.OFFICIAL_LINUX,'observedAt':d.iso(NOW),'releases':linux}

def obs(pins=PINS,pin_sha=PS,*,image='a',commit='b'):
    versions={r['provider']:r['version'] for r in pins['providers']}
    def one(p):return {'versionStatus':'observed','version':versions[p],'observedAt':d.iso(NOW),
        'modelsStatus':'observed','models':['model-a'],'modelsObservedAt':d.iso(NOW),'accountRef':'c'*12,'modelsSource':'subscription_client','modelsComplete':True}
    return {'contract':d.OBS,'observedAt':d.iso(NOW),'host':{'providers':{p:one(p) for p in d.PROVIDERS}},
        'images':{r:{'imageId':'sha256:'+image*64,'releaseCommit':commit*40,'pinsSha256':pin_sha,
          'rolePinsSha256':d.role_pin_sha(pins,r),'providers':{p:one(p) for p in providers}} for r,providers in d.ROLES.items()}}

class Drift(unittest.TestCase):
    def setUp(self):self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
    def plan(self,ob=None,prev=None,freeze=None,release=None,now=NOW):
        a,b=release or official()
        return d.plan(PINS,PS,a,d.digest(d.encode(a)),b,d.digest(d.encode(b)),ob or obs(),self.root,now,prev,freeze)
    def test_actual_manifest_and_same_version_no_rebuild(self):
        report=self.plan();self.assertEqual(report['decision'],'no_change');self.assertIsNone(report['candidatePinsSha256'])
        a,b=official();a['releases'][0]['integrity']='sha512-'+'A'*86+'=='
        self.assertEqual(self.plan(release=(a,b))['decision'],'blocked')
    def test_host_hidden_requires_fresh_same_account_and_is_held_when_unavailable(self):
        ob=obs();ob['host']['providers']['openai']['models'].append('model-b')
        first=self.plan(ob);key='visibility:engine:openai:model-b'
        self.assertEqual(first['decision'],'blocked');self.assertEqual(first['nextState']['alerts'][key]['state'],'open')
        for change in ('unavailable','different_account','stale','documentation_only','truncated'):
            ob2=deepcopy(ob)
            if change=='unavailable':ob2['host']['providers']['openai'].update(versionStatus='unavailable',version=None,modelsStatus='unavailable',models=None,accountRef=None,modelsObservedAt=None)
            elif change=='different_account':ob2['images']['engine']['providers']['openai']['accountRef']='d'*12
            elif change=='stale':ob2['images']['engine']['providers']['openai']['modelsObservedAt']=d.iso(NOW-timedelta(days=2))
            elif change=='documentation_only':ob2['images']['engine']['providers']['openai']['modelsSource']='provider_documentation'
            else:ob2['images']['engine']['providers']['openai']['modelsComplete']=False
            report=self.plan(ob2,first['nextState']);self.assertEqual(report['nextState']['alerts'][key]['state'],'held')
            self.assertEqual(report['nextState']['alerts'][key]['firstSeen'],first['nextState']['alerts'][key]['firstSeen'])
        ob['images']['engine']['providers']['openai']['models'].append('model-b')
        self.assertEqual(self.plan(ob,first['nextState'])['nextState']['alerts'][key]['state'],'resolved')
    def test_fedora_unbound_catalogue_discrepancy_requires_all_enabled_accounts(self):
        ob=obs()
        host=ob['host']['providers']['openai']
        host.update(models=['gpt-6.2-astra','gpt-6.1-sol'],accountRef=None,modelsSource='local_cache',modelsAccessType='subscription')
        accounts=[{'accountRef':a*12,'provider':'openai','accessType':'subscription','roles':['engine']} for a in ('c','d')]
        catalogue=[{'role':'engine','accountRef':a['accountRef'],'provider':'openai','accessType':'subscription',
                    'source':'subscription_client','checkedAt':d.iso(NOW),'models':['gpt-6.1-sol'],'complete':True} for a in accounts]
        ob['pipelineCatalogs']={'accounts':accounts,'catalogs':catalogue}
        first=self.plan(ob);key='catalogue-discrepancy:openai:gpt-6.2-astra'
        detail=first['nextState']['alerts'][key]['detail']
        self.assertEqual(first['decision'],'no_change')
        self.assertEqual(detail['hostIdentityConfidence'],'unbound');self.assertEqual(detail['enabledAccountCount'],2)
        self.assertTrue(detail['possibleEntitlementDifference']);self.assertFalse(detail['clientPinCauseProven'])
        self.assertNotIn('visibility:engine:openai:gpt-6.2-astra',first['nextState']['alerts'])
        for mode in ('missing','stale','incomplete','docs','unknown_host'):
            partial=deepcopy(ob)
            if mode=='missing':partial['pipelineCatalogs']['catalogs'].pop()
            elif mode=='stale':partial['pipelineCatalogs']['catalogs'][1]['checkedAt']=d.iso(NOW-timedelta(days=3))
            elif mode=='incomplete':partial['pipelineCatalogs']['catalogs'][1]['complete']=False
            elif mode=='docs':partial['pipelineCatalogs']['catalogs'][1]['source']='provider_documentation'
            else:partial['host']['providers']['openai']['modelsComplete']=False
            self.assertNotIn(key,self.plan(partial)['nextState']['alerts'])
            self.assertEqual(self.plan(partial,first['nextState'])['nextState']['alerts'][key]['state'],'held')
        ob['pipelineCatalogs']['catalogs'][1]['models'].append('gpt-6.2-astra')
        self.assertEqual(self.plan(ob,first['nextState'])['nextState']['alerts'][key]['state'],'resolved')
        ob['pipelineCatalogs']['catalogs'][1]['models'].pop()
        host.update(accountRef='e'*12,modelsSource='subscription_client')
        self.assertEqual(self.plan(ob)['nextState']['alerts'][key]['detail']['hostIdentityConfidence'],'different_account')

    def test_host_missing_is_not_image_hidden_or_blocking(self):
        ob=obs();ob['host']['providers']['google'].update(versionStatus='not_installed',version=None,modelsStatus='not_requested',models=None,accountRef=None,modelsObservedAt=None)
        report=self.plan(ob);self.assertEqual(report['decision'],'no_change')
        self.assertIn('unavailable:host:google',report['nextState']['alerts'])
        ob['images']['engine']['providers']['google'].update(versionStatus='not_installed',version=None)
        self.assertEqual(self.plan(ob)['decision'],'candidate_required')
        ob['images']['engine']['providers']['google'].update(versionStatus='unavailable',version=None)
        self.assertEqual(self.plan(ob)['decision'],'blocked')
    def test_stale_image_observation_cannot_clear_prior_drift(self):
        ob=obs();ob['images']['engine']['providers']['openai']['version']='0.159.3'
        first=self.plan(ob);self.assertEqual(first['decision'],'candidate_required')
        old=deepcopy(ob);old['observedAt']=d.iso(NOW-timedelta(days=3))
        result=self.plan(old,first['nextState']);self.assertEqual(result['decision'],'blocked')
        self.assertEqual(result['nextState']['alerts']['image:engine:openai']['state'],'held')
    def test_new_stable_proposal_and_unchanged_other_role_digest(self):
        a,b=official();target=a['releases'][-1];target['version']='1.0.105';target['tarball']=target['tarball'].replace('1.0.104','1.0.105')
        target['optionalDependencies']['@xai-official/grok-linux-x64']='1.0.105'
        row=next(x for x in b['releases'] if x['alias']=='@xai-official/grok-linux-x64');row['version']='1.0.105';row['tarball']=row['tarball'].replace('1.0.104','1.0.105')
        result=self.plan(release=(a,b));self.assertEqual(result['decision'],'candidate_required')
        self.assertEqual(result['candidatePinsSha256'],d.digest(d.encode(result['candidatePins'])))
        self.assertEqual(d.role_pin_sha(result['candidatePins'],'auto_patch'),d.role_pin_sha(PINS,'auto_patch'))
        self.assertNotEqual(d.role_pin_sha(result['candidatePins'],'engine'),d.role_pin_sha(PINS,'engine'))
    def test_exact_formal_freeze_end_abort_and_intentional_pause(self):
        start=NOW-timedelta(hours=1);f={'contract':d.FREEZE,'status':'active','startedAt':d.iso(start),
          'deadlineAt':d.iso(start+timedelta(hours=48)),'closedAt':None,'cohortSha256':'a'*64,'releaseSha256':'b'*64,'routingSha256':'c'*64}
        self.assertEqual(self.plan(freeze=f)['decision'],'frozen')
        self.assertEqual(d.freeze_status(self.root,f,start+timedelta(hours=48)),[])
        f.update(status='aborted',closedAt=d.iso(NOW));self.assertEqual(self.plan(freeze=f)['decision'],'no_change')
        (self.root/'pause').write_text('')
        self.assertEqual(self.plan(freeze=f)['decision'],'frozen')
        f['deadlineAt']=d.iso(start+timedelta(hours=49))
        with self.assertRaisesRegex(ValueError,'freeze_window_invalid'):self.plan(freeze=f)

class Qualification(unittest.TestCase):
    def setUp(self):self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
    def put(self,name,value):
        path=self.root/name;path.write_bytes(d.encode(value) if not isinstance(value,bytes) else value)
        return {'path':name,'sha256':d.digest(path.read_bytes())}
    def fixture(self,after='pass'):
        baseline=obs();baseline['images']['engine']['providers']['openai']['version']='0.159.3'
        current=d.runtime_identity(baseline,NOW);target_obs=obs(image='d',commit='e')
        # auto_patch did not change; its actual same role stays bound.
        target_obs['images']['auto_patch']=deepcopy(baseline['images']['auto_patch']);target=d.runtime_identity(target_obs,NOW)
        checker=self.put('checker.py',b'fixed independent checker');runner=self.put('runner.py',b'fixed independent runner')
        authority={'contract':d.AUTH,'artifactRoot':str(self.root),'generationSha256':'1'*64,'policySha256':'2'*64,
            'checkerSha256':checker['sha256'],'checkerArtifact':checker,'runnerSha256':runner['sha256'],'runnerArtifact':runner,
            'budgetSha256':'3'*64,'cases':[{'id':'case-a','inputSha256':'4'*64,'referenceSha256':'5'*64,'checks':['root','unmeasured']}],
            'routes':[{'routeId':'6'*64,'role':'engine','provider':'openai','accountRef':'c'*12,'model':'model-a','reasoningSettings':{'reasoning.effort':'high'},'schemaSha256':'7'*64}],
            'isolationChecks':{r:sorted(d.REQUIRED_ISOLATION_CHECKS) for r in d.ROLES}}
        authority_sha=d.digest(d.encode(authority))
        checkrows=[]
        for side,runtime,root_status in [('baseline',current,'pass'),('candidate',target,after)]:
            entries=[{'id':'root','status':root_status,'evidence':self.put(side+'-root',b'actual fixed test observation')},
                     {'id':'unmeasured','status':'unmeasured','evidence':self.put(side+'-unmeasured',b'independent scope absence')}]
            case_result={'contract':'rockingest.native-client-fixed-case-result.v1','caseId':'case-a','side':side,
                 'inputSha256':'4'*64,'referenceSha256':'5'*64,'generationSha256':authority['generationSha256'],
                 'checkerSha256':authority['checkerSha256'],'runnerSha256':authority['runnerSha256'],'budgetSha256':authority['budgetSha256'],
                 'pinSha256':PS,'runtime':runtime,'checks':[{'id':e['id'],'status':e['status'],'evidenceSha256':e['evidence']['sha256']} for e in entries]}
            checkrows.append({'checks':entries,'result':self.put(side+'-result.json',case_result)})
        comparison={'contract':d.COMPARISON,**{k:authority[k] for k in ('generationSha256','policySha256','checkerSha256','runnerSha256','budgetSha256')},
          'baselinePinSha256':PS,'candidatePinSha256':PS,'baselineRuntime':current,'candidateRuntime':target,
          'cases':[{'id':'case-a','inputSha256':'4'*64,'referenceSha256':'5'*64,'baseline':checkrows[0],'candidate':checkrows[1]}]}
        isolation={'contract':d.ISOLATION,'role':'engine','imageId':target['engine']['imageId'],'pinsSha256':PS,'checkerSha256':checker['sha256'],
          'observedAt':d.iso(NOW),'controllerUid':0,'childUid':62010,'checks':[{'id':k,'status':'pass','evidence':self.put('isolation-'+k,b'actual isolated check output')} for k in authority['isolationChecks']['engine']]}
        route=authority['routes'][0];attempt=str(uuid4())
        native=self.put('native.json',{'attemptId':attempt,'provider':'openai','model':'model-a','accountRef':'c'*12,'route':route['routeId'],'nativeResponseSha256':'8'*64})
        request=self.put('request.json',{'schemaSha256':'7'*64,'inputSha256':'9'*64})
        canary={'contract':d.CANARY,**route,'imageId':target['engine']['imageId'],'pinsSha256':PS,'policySha256':authority['policySha256'],'observedAt':d.iso(NOW),
            'vision':True,'structured':True,'sourceFree':True,'passed':True,'attemptId':attempt,'jobId':str(uuid4()),'inputSha256':'9'*64,
            'nativeResponseSha256':'8'*64,'receiptSha256':native['sha256'],'nativeReceipt':native,'request':request}
        plan={'contract':d.DECISION,'decision':'candidate_required','pinSha256':PS,'candidatePinsSha256':PS,'candidatePins':PINS,'liveRuntime':current,'affectedRoles':['engine']}
        q={'contract':d.GATE,'assignmentDecision':'compare_model','baselinePinSha256':PS,'candidatePinSha256':PS,'authoritySha256':authority_sha,
           'baselineRuntime':current,'candidateRuntime':target,'candidateCommit':'e'*40,'plan':self.put('plan.json',plan),
           'candidateObservations':self.put('candidate.json',target_obs),'benchmark':self.put('comparison.json',comparison),
           'isolation':{'engine':self.put('isolation.json',isolation)},'canaries':{route['routeId']:self.put('canary.json',canary)}}
        return baseline,q,authority,authority_sha
    def evaluate(self,f):
        ob,q,authority,sha=f
        return d.qualify(PINS,PS,PINS,PS,ob,q,authority,sha,sha,self.root,NOW)
    def test_equal_independent_fixed_results_and_real_bound_artifact_shapes(self):
        f=self.fixture();r=self.evaluate(f);self.assertEqual(r['decision'],'qualified');self.assertEqual(r['nativeCanaries'],1)

    def test_client_only_preserves_current_routes_without_model_benchmark(self):
        f=self.fixture(after='held');q=f[1];q['assignmentDecision']='preserve_current'
        q.pop('benchmark');(self.root/'comparison.json').unlink()
        r=self.evaluate(f)
        self.assertEqual(r['decision'],'qualified')
        self.assertEqual(r['qualificationScope'],'client_refresh')
        self.assertEqual(r['assignmentDecision'],'preserve_current')
        self.assertFalse(r['benchmark']['required'])
        # Client-only cannot bypass actual same-account commissioning.
        q['canaries'].clear()
        with self.assertRaisesRegex(ValueError,'native_qualification_canary_roster_changed'):self.evaluate(f)

    def test_incumbent_pass_loss_denies_even_equal_larger_aggregate(self):
        f=self.fixture(after='held');r=self.evaluate(f);self.assertEqual(r['decision'],'blocked');self.assertEqual(len(r['benchmark']['regressions']),1)
    def test_forged_bare_digest_missing_evidence_and_wrong_account_refuse(self):
        f=self.fixture();(self.root/'baseline-root').unlink()
        with self.assertRaises(OSError):self.evaluate(f)
        f=self.fixture();proof=json.loads((self.root/'canary.json').read_bytes())
        proof['accountRef']='d'*12;f[1]['canaries']['6'*64]=self.put('canary.json',proof)
        with self.assertRaisesRegex(ValueError,'native_qualification_native_canary_failed'):self.evaluate(f)
        f=self.fixture();proof=json.loads((self.root/'comparison.json').read_bytes())
        proof['cases'][0]['candidate']['checks'][0]['evidence']['sha256']='0'*64
        f[1]['benchmark']=self.put('comparison.json',proof)
        with self.assertRaisesRegex(ValueError,'native_qualification_artifact_changed'):self.evaluate(f)

if __name__=='__main__':unittest.main()
