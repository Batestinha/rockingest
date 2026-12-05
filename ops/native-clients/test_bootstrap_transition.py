"""Production-shape boundaries with local doubles only; no provider or Docker."""
from contextlib import contextmanager, nullcontext
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from datetime import datetime, timezone
import fcntl
import importlib.util
import json
import subprocess
import time
import unittest
from unittest.mock import patch, Mock

import update
import freeze
import work_lane
import route_retry
from test_bootstrap_update import b
import test_release

def module(name,file):
    spec=importlib.util.spec_from_file_location(name,Path(__file__).with_name(file))
    value=importlib.util.module_from_spec(spec);spec.loader.exec_module(value);return value

routes=module('local_route_test','route-qualify.py')
bench=module('local_benchmark_test','benchmark-qualify.py')
release=module('local_release_test','release.py')

def read(path):
    raw=Path(path).read_bytes();return json.loads(raw),sha256(raw).hexdigest()

class Transition(unittest.TestCase):
    def test_actual_role_host_owns_board_and_kernel_lane(self):
        with TemporaryDirectory() as d:
            root=Path(d);scope=root/'scope.json';scope.write_text('{}')
            lock=root/'heavy.lock';lock.touch();events=[]
            real=work_lane.heavy_slot
            @contextmanager
            def board(*args):
                events.append('acquired');yield;events.append('released')
            def actual(*args,heartbeat):
                with lock.open('rb') as other:
                    with self.assertRaises(BlockingIOError):fcntl.flock(other,fcntl.LOCK_EX|fcntl.LOCK_NB)
                self.assertEqual(events,['acquired'])
                return {'providerCalls':0}
            with patch.object(update,'board',side_effect=board),patch.object(work_lane,'heavy_slot',side_effect=lambda:real(lock)),patch.object(routes,'guard'),patch.object(routes,'_run_role',side_effect=actual):
                self.assertEqual(routes.run_role(root,'engine','image',scope,{},True),{'providerCalls':0})
            self.assertEqual(events,['acquired','released'])
            with lock.open('rb') as other:fcntl.flock(other,fcntl.LOCK_EX|fcntl.LOCK_NB)
    def test_role_pressure_wabp_heartbeat_sets_pause_not_cancellation(self):
        with TemporaryDirectory() as d:
            root=Path(d);scope=root/'scope.json';scope.write_text('{}')
            h=sha256(scope.read_bytes()).hexdigest()
            value={'scopeSha256':h,'providerCalls':1}
            process=Mock();process.__enter__=Mock(return_value=process);process.__exit__=Mock(return_value=False)
            def communicate(timeout):
                if not (root/'engine'/'pause').exists():raise subprocess.TimeoutExpired('docker',timeout)
                return json.dumps(value).encode(),b''
            process.communicate.side_effect=communicate;process.returncode=0
            with patch.object(routes,'guard'),patch.object(routes,'provider_network',return_value='fixture-network'),patch.object(routes,'credential_scope'),patch.object(routes,'verify_removed') as removed,patch.object(routes.subprocess,'Popen',return_value=process):
                got=routes._run_role(root,'engine','only-test-image',scope,{'assignedRoutes':[],'accounts':[]},heartbeat=Mock(side_effect=ValueError('WABP')))
                self.assertEqual(got,value);self.assertTrue((root/'engine'/'pause').is_file())
                removed.assert_called_once()
                process.kill.assert_not_called();process.terminate.assert_not_called()
    def test_client_only_stock_gate_and_real_allocator_shape(self):
        # Existing normal release validator fixture, not any fake main state.
        evidence,qual,now=test_release.NativeReleaseTest().route()
        with TemporaryDirectory() as d,patch.object(bench,'read',side_effect=read):
            p=Path(d)/'route.json'
            h=update.dump(p,evidence,immutable=True)
            v=bench.initial_client_only('p','q',p,h)
            release.validate_route_evidence(evidence,'p','q',qual,now)
            release.validate_benchmark_evidence(v,h,'p','q',evidence)
            self.assertEqual(v['assignmentDecision'],'preserve_current')
            self.assertEqual(v['providerCalls'],0)
            self.assertEqual(v['independentChecks'],[])
            for bad in ({**v,'candidateAssignment':{'fake':'new'}},{**v,'assignmentDecision':'candidate_eligible'}):
                with self.assertRaises((ValueError,KeyError)):release.validate_benchmark_evidence(bad,h,'p','q',evidence)
    def test_bootstrap_full_stock_gate_order_and_activation_readback(self):
        evidence,qual,now=test_release.NativeReleaseTest().route()
        with TemporaryDirectory() as d:
            root=Path(d);stage=root/'stage';stage.mkdir();state=root/'state';state.mkdir();scan=root/'scan';scan.mkdir();source=root/'source';source.mkdir()
            (stage/'automation-qualified.json').write_text('{}')
            qual={**qual,'planSha256':b.PLAN,'retiredProcessingRemainOff':True}
            qsha=update.dump(stage/'qualification.json',qual,immutable=True)
            proof={'passed':True,'providerCalls':0,'qualificationSha256':qsha}
            psha=update.dump(stage/'isolation-qualification.json',proof,immutable=True)
            evidence.update(planSha256=b.PLAN,qualificationSha256=qsha,isolationSha256=psha)
            events=[]
            @contextmanager
            def board(identity,seconds):
                events.append('board_acquired');yield;events.append('board_released')
            def sub(script,*argv,timeout):
                name=Path(script).name
                if name=='route-qualify.py':
                    attempt=Path(argv[argv.index('--root')+1]);events.append('routes')
                    update.dump(attempt/'route-qualification.json',evidence,immutable=True);return evidence
                if name=='benchmark-qualify.py':
                    attempt=Path(argv[argv.index('--root')+1]);rp=Path(argv[argv.index('--route-evidence')+1]);pin=argv[argv.index('--route-sha')+1]
                    v=bench.initial_client_only(b.PLAN,qsha,rp,pin)
                    update.dump(attempt/'benchmark-qualification.json',v,immutable=True);events.append('client_only');return v
                self.assertEqual(name,'bootstrap-trusted-registry.py')
                if argv[0]=='promote':
                    self.assertIn('board_acquired',events);events.append('promote')
                    a=Path(argv[argv.index('--approval')+1]);self.assertEqual(a,stage/'approval.json')
                    av,ah=read(a);rv,rh=read(av['routeEvidence']['path']);bv,bh=read(av['benchmarkEvidence']['path'])
                    release.validate_route_evidence(rv,b.PLAN,qsha,qual,now)
                    release.validate_benchmark_evidence(bv,rh,b.PLAN,qsha,rv)
                    return {'contract':'rockingest.native-client-direct-release.v1','automaticUnitsRemainRetired':True,
                        'schemaMigration':False,'approvalSha256':ah,'stockActiveReceiptSha256':'a'*64}
                self.assertEqual(argv[0],'verify');events.append('verify');return {'activationState':'candidate_active','stockActiveReceiptSha256':'a'*64}
            with patch.multiple(b,STAGE=stage,directory=Mock(side_effect=lambda p:p.mkdir()),sub=Mock(side_effect=sub),registry_public=Mock(return_value=evidence)),patch.object(bench,'read',side_effect=read),patch.multiple(update,read=Mock(side_effect=read),control_clear=Mock(),git=Mock(return_value=b.BBA+'\trefs/heads/main'),board=Mock(side_effect=board)),patch.object(work_lane,'preflight'),patch.object(freeze,'status',return_value={'state':'clear'}):
                status=b.advance(state,{'releaseOperator':{'path':'/fixture/bootstrap-trusted-registry.py'}},source,scan,{'controlDir':str(root)},'a'*64)
            self.assertEqual(status,'bootstrap_clients_active_followon_controller_pending')
            self.assertEqual(events,['routes','client_only','board_acquired','promote','verify','board_released'])
            self.assertTrue((state/'activation.json').is_file())
    def test_generic_zero_dispatch_quota_scope_not_permanently_blacklisted(self):
        with TemporaryDirectory() as d:
            root=Path(d);staging=root/'staging';staging.mkdir();state=root/'state';state.mkdir()
            identity='a'*64;generation='b'*64;attempt=staging/('rockingest-native-release-'+identity);attempt.mkdir()
            routekey='c'*64;item=attempt/'engine'/routekey;item.mkdir(parents=True)
            ph=update.dump(attempt/'plan.json',{'plan':'fixture'},immutable=True);qh=update.dump(attempt/'qualification.json',{'roles':'fixture'},immutable=True)
            update.dump(attempt/'release-generation.json',{'generation':generation},immutable=True)
            update.dump(state/'active-attempt.json',{'attemptId':identity,'root':str(attempt)},immutable=True)
            update.dump(attempt/'routes.intent.json',{'stage':'routes'},immutable=True)
            a={'id':'12345678-1234-4234-8234-123456789012','enabled':True,'access_type':'subscription','provider':'openai','capabilities':{'credentialGeneration':'v1'}}
            a['accountRef']=routes.comparison.account_binding(a)['accountRef']
            r={'accountRef':a['accountRef'],'provider':'openai','model':'gpt-6.1-sol','reasoningSettings':{'reasoning_effort':'high'},'routeKey':routekey}
            q=routes.comparison.normalized_receipt(routes.comparison.route_binding(a,r,'engine','e'*64),'official-account-rateLimits-read',
                [{'bucket':'codex','window':'primary','usedPercent':96,'resetsAt':int(time.time())+86400,'windowDurationMins':10080}],int(time.time()))
            update.dump(item/'quota.json',q,immutable=True)
            update.dump(attempt/'engine-inference-private.json',{'assignedRoutes':[r],'accounts':[a]},immutable=True)
            refusal={'contract':'rockingest.native-client-route-refusal.v1','planSha256':ph,'qualificationSha256':qh,'allNativeDispatchSettled':True,'providerCalls':0,'receipts':[],'passed':False}
            pin=update.dump(attempt/'route-refusal.json',refusal,immutable=True)
            with patch.multiple(update,ROOT=state,STAGING=staging,read=Mock(side_effect=read)),patch.object(route_retry,'read',side_effect=read),patch.object(freeze,'status',return_value={'fence':None}):
                self.assertEqual(update.settle_safe_failure('native_client_update_step_failed'),'native_client_subscription_quota_reserve_held')
            self.assertFalse((state/'active-attempt.json').exists())
            self.assertFalse((state/'refused-client-generations'/(generation+'.json')).exists())
            value,_=read(state/'quota-deferred-client-generations'/generation/(identity+'.json'))
            self.assertEqual(value['routeRefusalSha256'],pin)
            self.assertEqual(value['providerCalls'],0)
            self.assertEqual(read(attempt/'route-refusal.json')[1],pin)
