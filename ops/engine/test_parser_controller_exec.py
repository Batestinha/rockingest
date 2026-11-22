"""The resident parser controller container (2026-11-10: one-shot teardowns cost a whole-filesystem sync each)."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

spec=importlib.util.spec_from_file_location('consumer_exec',Path(__file__).with_name('parser-consumer.py'))
consumer=importlib.util.module_from_spec(spec);spec.loader.exec_module(consumer)



def setUpModule():
    # These tests are not about the slice memory gate (test_parser_consumer_pacing is): a quiet slice, as on a calm host.
    global _quiet_slice
    _quiet_slice = patch.object(consumer.Consumer, 'quiet_slice', return_value=True)
    _quiet_slice.start()


def tearDownModule():
    _quiet_slice.stop()

class FakeDocker:
    """Just enough of the Docker CLI for the resident controller: one fixed-name container."""
    def __init__(self):
        self.container=None;self.calls=[];self.exec=lambda data:b'null';self.race=None

    def __call__(self,args,data=None,timeout=180,**kwargs):
        self.calls.append(args);verb=args[1]
        if verb=='inspect':
            if not self.container:raise consumer.CommandError('parser_command_failed',exit_code=1)
            return json.dumps({'Id':self.container['id'],'State':{'Running':self.container['running']},
                               'Config':{'Labels':self.container['labels']}}).encode()
        if verb=='create':
            if self.race:self.container,self.race=self.race,None
            if self.container:raise consumer.CommandError('parser_command_failed',exit_code=125)
            labels=dict(args[i+1].split('=',1) for i,v in enumerate(args) if v=='--label')
            self.container={'id':'c%d'%len(self.calls),'running':False,'labels':labels,'args':args}
            return self.container['id'].encode()+b'\n'
        if verb=='start':self.container['running']=True;return b''
        if verb=='rm':self.container=None;return b''
        if verb=='exec':
            if not self.container or not self.container['running']:raise consumer.CommandError('parser_command_failed',exit_code=1)
            return self.exec(json.loads(data))
        raise AssertionError(args)

    def count(self,verb):return sum(1 for args in self.calls if args[1]==verb)


class ControllerExecTests(unittest.TestCase):
    def consumer(self,directory,**extra):
        secret=Path(directory)/'url';secret.write_text('postgresql://x\n')
        return consumer.Consumer({'stateDir':directory,'repository':directory,'controllerImage':'sha256:'+'a'*64,
            'databaseNetwork':'db-net','evidenceDir':directory,'databaseUrlFile':str(secret),**extra})

    def test_idle_ticks_reuse_one_container_and_ask_each_question_once(self):
        with tempfile.TemporaryDirectory() as directory:
            c=self.consumer(directory);docker=FakeDocker();asked=[]
            docker.exec=lambda data:(asked.append((data['operation'],data.get('forwardOnly',False))),b'null')[1]
            with patch.object(consumer,'run',side_effect=docker):
                for _ in range(3):self.assertEqual(c.tick(),{'idle':True})
            self.assertEqual(docker.count('create'),1);self.assertEqual(docker.count('start'),1)
            self.assertEqual(docker.count('rm'),0)
            # Forward visual, retrospective visual, repair claim: the same retrospective question is not asked twice.
            self.assertEqual(asked[:3],[('visual_claim',True),('visual_claim',False),('claim',False)])
            self.assertEqual(len(asked),9)

    def test_resident_container_keeps_the_one_shot_confinement(self):
        with tempfile.TemporaryDirectory() as directory:
            c=self.consumer(directory);docker=FakeDocker()
            with patch.object(consumer,'run',side_effect=docker):c.rpc('status')
            resident=docker.container['args']
            shot=FakeDocker();shot.calls=[]
            def oneshot(args,**kwargs):
                shot.calls.append(args)
                return b'x' if args[1]=='create' else (b'0' if args[1]=='inspect' and '{{.State.ExitCode}}' in args else (b'{}' if args[1]=='inspect' else b'null'))
            with patch.object(consumer,'run',side_effect=oneshot),patch.object(c,'controller_exec_enabled',return_value=False):c.rpc('status')
            one=shot.calls[0]
            flags=lambda args:args[args.index('--label'):args.index('--entrypoint')]
            strip=lambda values:[v for i,v in enumerate(values) if not (v.startswith('rockingest.parser-controller') or (v=='--label' and i+1<len(values) and values[i+1].startswith('rockingest.parser-controller')))]
            self.assertEqual(strip(flags(resident)),flags(one))
            for flag,value in (('--network','db-net'),('--cap-drop','ALL'),('--cgroup-parent','topomare-rockingest.slice'),('--restart','no')):
                self.assertEqual(resident[resident.index(flag)+1],value)
            self.assertIn('--read-only',resident);self.assertNotIn('-p',resident);self.assertNotIn('--publish',resident)
            self.assertEqual(resident[resident.index('--name')+1],'rockingest-parsectl')
            # Named outside the "rockingest-parser-" family, so it never shows as a running self-check.
            self.assertFalse('rockingest-parsectl'.startswith('rockingest-parser-'))

    def test_changed_configuration_recreates_and_stopped_container_is_replaced(self):
        with tempfile.TemporaryDirectory() as directory:
            c=self.consumer(directory);docker=FakeDocker()
            with patch.object(consumer,'run',side_effect=docker):
                c.rpc('status');first=docker.container['labels']['rockingest.parser-controller.fingerprint']
                c.config['databaseNetwork']='other-net';c.rpc('status')
                self.assertNotEqual(docker.container['labels']['rockingest.parser-controller.fingerprint'],first)
                self.assertEqual(docker.count('rm'),1)
                # The storage contract stops every container in the app slices; the next rpc starts afresh.
                docker.container['running']=False;c.rpc('status')
                self.assertTrue(docker.container['running']);self.assertEqual(docker.count('create'),3)

    def test_create_race_reuses_the_container_the_other_run_made(self):
        with tempfile.TemporaryDirectory() as directory:
            c=self.consumer(directory);docker=FakeDocker()
            with patch.object(consumer,'run',side_effect=docker):
                c.rpc('status');made=dict(docker.container);docker.container=None
                docker.race={**made,'id':'other'}
                c.rpc('status')
            self.assertEqual(docker.container['id'],'other');self.assertEqual(c.resources['controller']['id'],'other')

    def test_hung_rpc_removes_the_container_and_two_failures_fall_back_to_one_shot(self):
        with tempfile.TemporaryDirectory() as directory:
            c=self.consumer(directory);docker=FakeDocker()
            def hang(data):raise consumer.CommandError('parser_command_timeout')
            docker.exec=hang
            with patch.object(consumer,'run',side_effect=docker),patch.object(c,'container',return_value=b'{"ok":true}') as shot:
                for _ in range(2):
                    with self.assertRaisesRegex(RuntimeError,'parser_command_timeout'):c.rpc('claim',owner='o')
                    # Whatever the execution left running inside goes with the container.
                    self.assertIsNone(docker.container)
                self.assertEqual(c.rpc('claim',owner='o'),{'ok':True});shot.assert_called_once()
                self.assertEqual(docker.count('exec'),2)
                # After the fallback window the resident path is tried again, and a success clears the count.
                c.resources['controllerExec']['retryAt']=time.time()-1;docker.exec=lambda data:b'{"ok":1}'
                self.assertEqual(c.rpc('claim',owner='o'),{'ok':1})
            self.assertEqual(c.resources['controllerExec'],{'failures':0})

    def test_other_images_keep_one_shot_containers(self):
        with tempfile.TemporaryDirectory() as directory:
            c=self.consumer(directory);docker=FakeDocker()
            with patch.object(consumer,'run',side_effect=docker),patch.object(c,'container',return_value=b'{}') as shot:
                c.rpc('verified',exec_image='sha256:'+'b'*64)
            shot.assert_called_once();self.assertEqual(docker.calls,[])

    def test_execution_is_bounded_inside_the_container(self):
        # Killing the docker exec client leaves its process running, so the runner bounds the controller itself.
        with tempfile.TemporaryDirectory() as directory:
            package=Path(directory)/'rockingest_engine';package.mkdir();(package/'__init__.py').write_text('')
            (package/'parser_controller.py').write_text('import signal,sys,time\n'
                'signal.signal(signal.SIGTERM,signal.SIG_IGN) if "stubborn" in sys.stdin.read() else None\n'
                'open(sys.argv[0]+".pid","w").write(str(__import__("os").getpid()))\ntime.sleep(60)\n')
            for payload in ('plain','stubborn'):
                started=time.monotonic()
                result=subprocess.run([sys.executable,'-c',consumer.CONTROLLER_RUNNER.replace("'/tmp/alive'",repr(directory+'/alive')),'1'],
                                      input=payload,text=True,cwd=directory,env={'PYTHONPATH':directory},timeout=20)
                self.assertEqual(result.returncode,124)
                self.assertLess(time.monotonic()-started,1+5+3)
                pid=int((package/'parser_controller.py.pid').read_text())
                self.assertFalse(Path(f'/proc/{pid}').exists() and 'Z' not in Path(f'/proc/{pid}/stat').read_text().split()[2])
            self.assertTrue(Path(directory,'alive').exists())

    def test_keeper_exits_once_nothing_has_run_for_the_idle_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            keeper=consumer.CONTROLLER_KEEPER.replace("'/tmp/alive'",repr(directory+'/alive')).replace('time.sleep(15)','time.sleep(.1)')
            started=time.monotonic()
            subprocess.run([sys.executable,'-c',keeper,'1'],timeout=10,check=True)
            self.assertLess(time.monotonic()-started,5)


if __name__=='__main__':unittest.main()
