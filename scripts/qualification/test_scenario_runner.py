"""Exercise orchestration boundaries without launching application workers."""
import importlib.util
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO

from scenario_policy import ProgressOracle, ScenarioFailure
from scenario_suite import REQUIRED
from scheduled_stack import ScheduledStack
from test_scenario_policy import observation
from test_scenario_suite import good_receipt

spec=importlib.util.spec_from_file_location('qualification_runner',Path(__file__).with_name('run-stack-e2e.py'))
runner=importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


class RunnerTests(unittest.TestCase):
    def cli_arguments(self, output):
        return ['run-stack-e2e.py','--tests-image','tests','--worker-image','worker',
                '--capture-image','capture','--automation-image','automation',
                '--gateway-image','gateway','--source','/source','--output',str(output)]

    def test_default_cli_runs_each_case_with_fresh_stack_arguments_after_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            calls=[]
            def execute(args):
                calls.append((args.scenario,args.phase,args.fixture_scale))
                if args.scenario=='journey':
                    raise ScenarioFailure('product_defect','healthy journey failed')
                return good_receipt(args.scenario)
            with patch.object(runner.sys,'argv',self.cli_arguments(temp)),\
                 patch.object(runner,'execute_case',side_effect=execute),redirect_stdout(StringIO()):
                with self.assertRaises(SystemExit) as exited:runner.main()
            self.assertEqual(exited.exception.code,1)
            self.assertEqual(calls,[('contracts','unit','smoke'),('database','database','smoke'),
                ('journey','stack','smoke'),('providers','stack','smoke'),
                ('scheduler','stack','soak'),('retained-pdfs','stack','smoke')])
            files=list(Path(temp).glob('rockingest-suite-*/receipt.json'))
            self.assertEqual(len(files),1)
            report=json.loads(files[0].read_text())
            self.assertTrue(report['finished']);self.assertFalse(report['qualifiedForSoak'])
            self.assertEqual(report['scenarios'][-1]['status'],'passed')

    def test_full_cli_success_requires_all_cases_but_stack_only_never_qualifies(self):
        for phase, qualified in [('all',True),('stack',False)]:
            with tempfile.TemporaryDirectory() as temp:
                with patch.object(runner.sys,'argv',self.cli_arguments(temp)+['--phase',phase]),\
                     patch.object(runner,'execute_case',side_effect=lambda a:good_receipt(a.scenario)),\
                     redirect_stdout(StringIO()):
                    with self.assertRaises(SystemExit) as exited:runner.main()
                self.assertEqual(exited.exception.code,0)
                report=json.loads(next(Path(temp).glob('rockingest-suite-*/receipt.json')).read_text())
                self.assertEqual(report['qualifiedForLiveVerification'],qualified)
                self.assertFalse(report['qualifiedForSoak'])

    def test_multi_case_debug_holds_rejected_before_resources_are_created(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(runner.sys,'argv',self.cli_arguments(temp)+['--keep-failed']),\
                 patch.object(runner,'execute_case') as execute,redirect_stderr(StringIO()):
                with self.assertRaises(SystemExit) as exited:runner.main()
            self.assertEqual(exited.exception.code,2);execute.assert_not_called()
            self.assertEqual(list(Path(temp).iterdir()),[])

    def test_defect_is_checked_before_success_predicate(self):
        stack=runner.Stack.__new__(runner.Stack)
        stack.oracle=ProgressOracle();stack.waits=[];stack.record=lambda:None
        o=observation()
        o['sources'][0]['progress']['issues']=[{'kind':'defect','stage':'Extraction','code':'durable_progress_stalled'}]
        wait=stack.observer(SimpleNamespace(probe=lambda:o))
        with self.assertRaises(ScenarioFailure):wait('premature success',lambda o:True)
        self.assertEqual(stack.waits[0]['status'],'failed')
        self.assertEqual(stack.waits[0]['classification'],'product_defect')

    def test_deadline_records_capacity_separately_and_cannot_pass_late(self):
        stack=runner.Stack.__new__(runner.Stack)
        stack.oracle=ProgressOracle();stack.waits=[];stack.record=lambda:None
        samples=iter([observation(1000,capacity='memory_capacity'),observation(1031,capacity='memory_capacity')])
        wait=stack.observer(SimpleNamespace(probe=lambda:next(samples)))
        # The first observation establishes capacity; the next 31 seconds
        # exceed its explicit 30-second allowance, even with a true predicate.
        calls=[]
        def predicate(o):calls.append(o);return len(calls)>1
        with patch.object(runner.time,'monotonic',side_effect=[1000,1000,1031]),patch.object(runner.time,'sleep'):
            with self.assertRaises(ScenarioFailure) as failed:wait('capacity',predicate,120,capacity_seconds=30)
        self.assertEqual(failed.exception.classification,'environment_capacity_timeout')
        self.assertEqual(stack.waits[0]['timing']['capacityWaitSeconds'],31)
        self.assertEqual(stack.waits[0]['timing']['eligibleSeconds'],0)
        self.assertEqual(len(calls),1)

    def test_default_profile_preserves_production_quanta_and_source_profile(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);platform=root/'platform';(platform/'ops/host-portability/profiles').mkdir(parents=True)
            jobs={name:{'app':'rockingest','quantumSeconds':120,'memoryMiB':2048} for name in
                  ['rockingest-ingestion','rockingest-preparation','rockingest-web-extraction']}
            jobs['rockdev-detector']={'app':'rockdev','quantumSeconds':780,'memoryMiB':1024}
            profile={'services':{'rockingest':{},'rockdev':{}},'resources':{'hostReserveMiB':1536,'heavyWork':{'jobs':jobs}}}
            file=platform/'ops/host-portability/profiles/production-01.json'
            original=json.dumps(profile);file.write_text(original)
            args=SimpleNamespace(source=str(root),platform_source=str(platform),diagnostic_host_reserve_mib=None,scenario='scheduler')
            stack=SimpleNamespace(args=args,scratch=root/'scratch',name='test-stack',own=lambda kind,name:name)
            stack.scratch.mkdir()
            with patch('scheduled_stack.os.chown'),patch.object(ScheduledStack,'make_compose'),\
                 patch('scheduled_stack.SchedulerUnits'),\
                 patch.object(ScheduledStack,'prepare_lane_slices',autospec=True,
                     side_effect=lambda s:setattr(s,'slices',{'heavy':'private-heavy.slice','light':'private-light.slice'})) as prepare,\
                 patch('scheduled_stack.subprocess.check_output',return_value='{"app":"rockingest","quantumSeconds":120}'):
                scheduler=ScheduledStack(stack)
            prepare.assert_called_once_with(scheduler)
            self.assertEqual(file.read_text(),original)
            self.assertEqual(scheduler.profile['resources']['heavyWork']['jobs']['rockingest-web-extraction']['quantumSeconds'],120)
            self.assertEqual(scheduler.profile['resources']['hostReserveMiB'],1536)
            self.assertEqual(json.loads((scheduler.root/'faults.json').read_text())['negativeControl'],'suppress-web-discovery')

    def test_running_canary_prevents_global_capacity_allowance(self):
        stack=runner.Stack.__new__(runner.Stack)
        stack.oracle=ProgressOracle();stack.waits=[];stack.record=lambda:None
        def sample(now):
            o=observation(now,verified=27,capacity='memory_capacity')
            o['schedulerAdmission']['running']=[{'applicationKey':'climbing-ingest','activityKey':'connection-check'}]
            return o
        samples=iter([sample(1000),sample(1031)])
        wait=stack.observer(SimpleNamespace(probe=lambda:next(samples)))
        with patch.object(runner.time,'monotonic',side_effect=[1000,1000,1031]),patch.object(runner.time,'sleep'):
            with self.assertRaises(ScenarioFailure) as failed:
                wait('all technical work',lambda o:o['observedAt']==1031,30)
        self.assertEqual(failed.exception.classification,'progress_deadline')
        self.assertEqual(stack.waits[0]['timing']['capacityWaitSeconds'],0)
        self.assertEqual(stack.waits[0]['timing']['eligibleSeconds'],31)

    def test_failed_case_and_unreadable_source_still_clean_up(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);events=[]
            class FakeStack:
                def __init__(self,args):
                    self.root=root;self.results=[];self.finished=False;self.source_sha256='before'
                def unit_checks(self):
                    events.append('checks');raise ScenarioFailure('product_defect','injected failure')
                def record(self):
                    (root/'receipt.json').write_text(json.dumps({'checks':self.results,'passed':False}))
                def cleanup(self):
                    events.append('cleanup');self.record()
            args=SimpleNamespace(phase='unit',scenario='contracts',source='unused',platform_source=None,keep_failed=False)
            with patch.object(runner,'Stack',FakeStack),patch.object(runner,'source_digest',side_effect=OSError('snapshot missing')):
                result=runner.execute_case(args)
            self.assertEqual(events,['checks','cleanup'])
            self.assertFalse(result['passed'])
            self.assertEqual(result['checks'][0]['classification'],'product_defect')
            self.assertTrue(any(c['name']=='source-integrity-read' for c in result['checks']))

    def test_retained_pdfs_are_not_called_from_the_healthy_journey(self):
        # This is the actual case router with its expensive boundaries replaced.
        events=[]
        stack=runner.Stack.__new__(runner.Stack)
        stack.args=SimpleNamespace(scenario='retained-pdfs',retained_fixtures='/private')
        stack.observer=lambda scheduler:lambda *a,**k:None
        stack.retained_preparation=lambda *a:events.append('retained')
        fake=SimpleNamespace(stop=lambda:events.append('stop'),retain=lambda:events.append('retain'))
        with patch.object(runner,'ScheduledStack',return_value=fake):
            stack.scheduled_checks([],None,None)
        self.assertEqual(events,['retained','stop','retain'])

    def test_cleanup_removes_containers_before_their_slices_and_preserves_changed_ownership(self):
        for owner in ['test-stack','another-task']:
            with self.subTest(owner=owner),tempfile.TemporaryDirectory() as temp:
                stack=runner.Stack.__new__(runner.Stack)
                stack.name='test-stack';stack.root=Path(temp);stack.scratch=stack.root/'scratch';stack.scratch.mkdir()
                stack.results=[];stack.record=lambda:None
                stack.resources=[{'kind':kind,'name':name,'removed':False} for kind,name in [
                    ('systemd','teststack.slice'),('systemd','teststack-heavy.slice'),
                    ('systemd','test-stack-scheduler.timer'),
                    ('systemd','test-stack-heavy-executor.service'),('container','test-stack-heavy-job')]]
                events=[]
                def execute(args,**kwargs):
                    if args[:2]==['systemctl','stop']:
                        events.append(args[2])
                        if args[2].endswith('.slice'):
                            self.assertIn('container-removed',events)
                    if args[:2]==['docker','rm']:
                        events.append('container-removed')
                    output=''
                    if args[:2]==['systemctl','is-active']:output='inactive'
                    if args[:3]==['docker','container','inspect']:
                        output=json.dumps([{'Config':{'Labels':{'rockingest.qualification':owner}}}])
                    empty='' if kwargs.get('text') else b''
                    return SimpleNamespace(returncode=0,stdout=output or empty,stderr=empty)
                with patch.object(runner.subprocess,'run',side_effect=execute):
                    if owner==stack.name:
                        stack.cleanup()
                        self.assertEqual(events,['test-stack-scheduler.timer','test-stack-heavy-executor.service','container-removed',
                                                 'teststack-heavy.slice','teststack.slice'])
                        self.assertTrue(all(r['removed'] for r in stack.resources))
                        self.assertFalse(stack.scratch.exists())
                    else:
                        with self.assertRaisesRegex(RuntimeError,'Ownership mismatch'):stack.cleanup()
                        self.assertEqual(events,['test-stack-scheduler.timer','test-stack-heavy-executor.service'])
                        self.assertTrue(stack.scratch.exists())

    def test_changed_scheduler_unit_preserves_dependent_resources(self):
        for kind in ['timer', 'service']:
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as temp:
                root = Path(temp); units = root / 'units'; units.mkdir()
                name = 'test-stack-scheduler.' + kind
                changed = units / name; changed.write_text('another owner')
                stack = runner.Stack.__new__(runner.Stack)
                stack.name = 'test-stack'; stack.root = root; stack.scratch = root / 'scratch'
                stack.scratch.mkdir(); stack.results = []; stack.record = lambda: None
                stack.resources = [
                    {'kind': 'container', 'name': 'test-stack-api', 'removed': False},
                    {'kind': 'systemd', 'name': 'test-stack-scheduler.timer', 'removed': False},
                    {'kind': 'systemd', 'name': 'test-stack-scheduler.service', 'removed': False}]
                owned = next(item for item in stack.resources if item['name'] == name)
                owned.update(unitFile='/run/systemd/system/' + name, unitFileSha256='old-owner-hash')
                def private_path(value):
                    value = str(value)
                    if value == '/run/systemd/system': return units
                    if value.startswith('/run/systemd/system/'): return units / Path(value).name
                    return Path(value)
                result = SimpleNamespace(returncode=0, stdout='inactive', stderr='')
                with patch.object(runner, 'Path', side_effect=private_path), \
                     patch.object(runner.subprocess, 'run', return_value=result) as run:
                    with self.assertRaisesRegex(RuntimeError, 'ownership changed'):
                        stack.cleanup()
                self.assertFalse(any(call.args[0][0] == 'docker' for call in run.call_args_list))
                self.assertFalse(stack.resources[0]['removed'])
                self.assertEqual(changed.read_text(), 'another owner')
                self.assertTrue(stack.scratch.exists())


if __name__ == '__main__':unittest.main()
