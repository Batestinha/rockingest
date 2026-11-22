import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

spec=importlib.util.spec_from_file_location('consumer',Path(__file__).with_name('parser-consumer.py'))
consumer=importlib.util.module_from_spec(spec);spec.loader.exec_module(consumer)



def setUpModule():
    # These tests are not about the slice memory gate (test_parser_consumer_pacing is): a quiet slice, as on a calm host.
    global _quiet_slice
    _quiet_slice = patch.object(consumer.Consumer, 'quiet_slice', return_value=True)
    _quiet_slice.start()


def tearDownModule():
    _quiet_slice.stop()

class ConsumerTests(unittest.TestCase):
    def test_private_service_umask_does_not_make_candidate_checkout_unreadable(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);repo=root/'repo';repo.mkdir()
            subprocess.run(['git','init','-q',str(repo)],check=True)
            source=repo/(consumer.PREFIX+'parser_types.py');source.parent.mkdir(parents=True);source.write_text('fixture = True\n')
            subprocess.run(['git','-C',str(repo),'add','.'],check=True)
            subprocess.run(['git','-c','user.name=Test','-c','user.email=test@localhost','-C',str(repo),'commit','-qm','base'],check=True)
            c=consumer.Consumer({'stateDir':str(root/'private'),'repository':str(repo),'controllerImage':'image'})
            previous=os.umask(0o077)
            try:
                checkout=c.worktree({'baseCommit':c.git('rev-parse','HEAD')})
                p=checkout/consumer.PREFIX/'parser_types.py'
                self.assertEqual(p.stat().st_mode&0o777,0o644)
                while p.parent!=checkout:
                    p=p.parent;self.assertEqual(p.stat().st_mode&0o777,0o755)
                self.assertEqual(checkout.stat().st_mode&0o777,0o755)
                private=root/'private'/'receipt.json';consumer.save(private,{'private':True})
                self.assertEqual(private.stat().st_mode&0o777,0o600)
                probe=root/'private'/'probe';probe.write_text('private')
                self.assertEqual(probe.stat().st_mode&0o777,0o600)
            finally:os.umask(previous)

    def test_failed_checkout_removes_its_exact_disposable_resource(self):
        with tempfile.TemporaryDirectory() as directory:
            c=consumer.Consumer({'stateDir':directory,'repository':str(Path(directory)/'absent'),'controllerImage':'image'})
            with self.assertRaisesRegex(consumer.CommandError,'parser_command_failed'):
                c.worktree({'baseCommit':'a'*40})
            entry=c.resources['scratch'][-1]
            self.assertTrue(entry['removed']);self.assertFalse(Path(entry['path']).exists())

    def test_failure_diagnostics_keep_exception_type_without_private_stderr(self):
        import sys
        with self.assertRaises(consumer.CommandError) as caught:
            consumer.run([sys.executable,'-c',"raise ModuleNotFoundError('private-evidence-and-credential-content')"])
        self.assertEqual(caught.exception.diagnostics,{'exitCode':1,'exception':'ModuleNotFoundError'})
        self.assertNotIn('private',json.dumps(caught.exception.diagnostics))

    def test_visual_upgrade_retries_checkpoint_and_staging_after_interrupted_resume(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);repo=root/'repo';repo.mkdir()
            subprocess.run(['git','init','-q',str(repo)],check=True)
            source=repo/(consumer.PREFIX+'candidates.py');source.parent.mkdir(parents=True);source.write_text('source\n')
            subprocess.run(['git','-C',str(repo),'add','.'],check=True)
            subprocess.run(['git','-c','user.name=Test','-c','user.email=test@localhost','-C',str(repo),'commit','-qm','base'],check=True)
            c=consumer.Consumer({'stateDir':str(root/'state'),'repository':str(repo),'controllerImage':'old',
                'databaseNetwork':'isolated','databaseUrl':'postgresql://isolated/test'})
            commit=c.git('rev-parse','HEAD');image='sha256:'+'a'*64
            identity={'visualAvailable':True,'files':{'candidates.py':hashlib.sha256(b'source\n').hexdigest(),'visualRuntime':'b'*64}}
            real_run=consumer.run;calls=[]
            def run(args,**kwargs):
                if args[:3]==['docker','image','inspect']:
                    return json.dumps([{'Config':{'Env':['ROCKINGEST_ENGINE_REVISION='+commit]}}]).encode()
                return real_run(args,**kwargs)
            def runtime(action,*args):
                calls.append(action)
                if calls==['checkpoint','stage','resume']:raise RuntimeError('interrupted')
                return {'backupVerified':True,'restoreVerified':True,'ok':True,'action':action}
            def rpc(operation,**kwargs):
                return {'release':{'image_id':'old','commit_sha':'b'*40}} if operation=='status' else {'commissioned':True}
            with patch.object(consumer,'run',side_effect=run),patch.object(c,'container',return_value=json.dumps(identity).encode()),patch.object(c,'runtime',side_effect=runtime),patch.object(c,'rpc',side_effect=rpc):
                with self.assertRaisesRegex(RuntimeError,'interrupted'):c.visual_upgrade(image)
                self.assertFalse(c.resources['activations'][0]['finished'])
                self.assertTrue(c.tick()['commissioned'])
            self.assertTrue(c.resources['activations'][0]['finished'])
            self.assertEqual(calls,['checkpoint','stage','resume']*2)

    def test_visual_evaluation_keeps_assertions_out_of_candidate_container(self):
        from contextlib import nullcontext
        with tempfile.TemporaryDirectory() as directory:
            c=consumer.Consumer({'stateDir':directory,'repository':directory,'controllerImage':'image'})
            request={'component':'ocr_text','evidence':{'cropSha256':'a'*64},'input':{'regions':[]}}
            fixture={'schemaVersion':'extraction-component-fixture.v2','request':request,
                'expected':{'mustInclude':[{'admittedText':'protected'}]}}
            with patch.object(c,'evidence',return_value=nullcontext(Path(directory))),patch.object(c,'container',return_value=b'{}') as execute,patch.object(c,'rpc',return_value={'ok':True}) as rpc:
                self.assertTrue(c.evaluate([fixture])['ok'])
                self.assertEqual(execute.call_args.kwargs['data'],request)
                self.assertNotIn('protected',json.dumps(execute.call_args.kwargs['data']))
                self.assertTrue(execute.call_args.kwargs['visual'])
                self.assertEqual(rpc.call_args.args,('judge',))

    def test_text_fixtures_share_one_sandbox_in_order_and_renew_sparingly(self):
        from contextlib import nullcontext
        with tempfile.TemporaryDirectory() as directory:
            c=consumer.Consumer({'stateDir':directory,'repository':directory,'controllerImage':'image'})
            text=[{'page':{'pageNumber':n},'expected':{'mustInclude':[{'name':'protected'}]}} for n in range(5)]
            visual={'schemaVersion':'extraction-component-fixture.v2','request':{'evidence':{}},'expected':{}}
            fixtures=[*text[:3],visual,*text[3:]]
            def container(image,command,**kwargs):
                if command[1]=='rockingest_engine.parser_sandbox':
                    return json.dumps([{'n':v['page']['pageNumber']} for v in kwargs['data']]).encode()
                return b'{"n":"visual"}'
            binding={'owner':'o','jobId':'j','baseCommit':'c'}
            with patch.object(c,'evidence',return_value=nullcontext(Path(directory))),\
                    patch.object(c,'container',side_effect=container) as execute,\
                    patch.object(c,'rpc',return_value={'ok':True}) as rpc:
                c.evaluate(fixtures,binding=binding)
            # Production ran two containers per fixture (renew + one-item sandbox).
            self.assertEqual(execute.call_count,3)
            self.assertNotIn('protected',json.dumps([call.kwargs['data'] for call in execute.call_args_list]))
            self.assertEqual([call.args[0] for call in rpc.call_args_list],['renew','judge'])
            self.assertEqual(rpc.call_args.kwargs['outputs'],[{'n':0},{'n':1},{'n':2},{'n':'visual'},{'n':3},{'n':4}])

    def test_sandbox_output_must_cover_every_fixture(self):
        with tempfile.TemporaryDirectory() as directory:
            c=consumer.Consumer({'stateDir':directory,'repository':directory,'controllerImage':'image'})
            with patch.object(c,'container',return_value=b'[{}]'),patch.object(c,'rpc',return_value={'ok':True}):
                with self.assertRaisesRegex(RuntimeError,'parser_sandbox_output_invalid'):
                    c.evaluate([{'page':{}},{'page':{}}])

    def test_ledger_keeps_live_entries_and_only_recent_removed_history(self):
        with tempfile.TemporaryDirectory() as directory:
            c=consumer.Consumer({'stateDir':directory,'repository':directory,'controllerImage':'image'})
            live={'name':'live','id':'x','removed':False}
            c.resources['containers']=[live,*[{'name':str(n),'removed':True} for n in range(consumer.KEEP_REMOVED+50)]]
            c.record('containers',{'name':'new','removed':False})
            names=[item['name'] for item in json.loads(c.ledger.read_text())['containers']]
            self.assertEqual(names[0],'live');self.assertEqual(names[-1],'new')
            self.assertEqual(len(names),consumer.KEEP_REMOVED+2)
            self.assertEqual(names[1],'50')
            self.assertIs(c.resources['containers'][0],live)

    def test_promotion_builds_on_the_configured_runtime_not_the_release(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime,release='sha256:'+'c'*64,'sha256:'+'b'*64
            c=consumer.Consumer({'stateDir':directory,'repository':directory,'controllerImage':release,'runtimeImage':runtime})
            calls=[]
            def run(args,**kwargs):
                calls.append(args)
                return b'sha256:'+b'd'*64 if args[:3]==['docker','image','inspect'] else b''
            job={'jobId':'j','baseImage':release,'promotion':{'candidateCommit':'e'*40}}
            destination=Path(directory)/'promotion';destination.mkdir()
            with patch.object(consumer,'run',side_effect=run),patch.object(consumer,'GUARD','/nonexistent'):
                c.build(job,Path(directory),destination)
            copy=next(a for a in calls if 'skopeo' in a)
            self.assertIn('docker-daemon:'+runtime,copy);self.assertNotIn('docker-daemon:'+release,copy)
            c.config.pop('runtimeImage');calls.clear();(destination/'image.json').unlink()
            with patch.object(consumer,'run',side_effect=run),patch.object(consumer,'GUARD','/nonexistent'):
                c.build(job,Path(directory),destination)
            self.assertIn('docker-daemon:'+release,next(a for a in calls if 'skopeo' in a),'Unconfigured hosts keep the old base')

    def test_native_patch_is_not_given_network_credentials_or_assertions(self):
        with tempfile.TemporaryDirectory() as directory:
            c=consumer.Consumer({'stateDir':directory,'repository':directory,'controllerImage':'sha256:'+'a'*64})
            calls=[]
            def run(args,**kwargs):
                calls.append((args,kwargs))
                if args[1]=='create':return b'b'*64
                if args[1]=='inspect':return b'0'
                if args[1]=='start':return b'[]'
                return b''
            with patch.object(consumer,'run',side_effect=run):
                c.container(c.image,['-m','rockingest_engine.parser_sandbox'],data=[{'page':{}}])
            args=calls[0][0]
            self.assertEqual(args[args.index('--network')+1],'none')
            self.assertNotIn('-v',args);self.assertNotIn('ENGINE_DATABASE_URL',' '.join(args))
            self.assertEqual(args[args.index('--cap-drop')+1],'ALL')
            self.assertTrue(c.resources['containers'][0]['removed'])

    def test_export_preserves_exact_patch_tree_and_fixture_hashes_across_restarts(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);repo=root/'repo';repo.mkdir()
            subprocess.run(['git','init','-q',str(repo)],check=True)
            for path in consumer.FILES:
                p=repo/path;p.parent.mkdir(parents=True,exist_ok=True);p.write_text('original\n')
            subprocess.run(['git','-C',str(repo),'add','.'],check=True)
            subprocess.run(['git','-c','user.name=Test','-c','user.email=test@localhost','-C',str(repo),'commit','-qm','base'],check=True)
            c=consumer.Consumer({'stateDir':str(root/'state'),'repository':str(repo),'controllerImage':'sha256:'+'a'*64})
            commit=c.git('rev-parse','HEAD');job={'jobId':'11111111-1111-1111-1111-111111111111','baseCommit':commit,
                'fixtures':[{'expected':{'mustInclude':[{'entityType':'sport_route'}]}}]}
            destination=root/'promotion';destination.mkdir()
            source=c.worktree(job)
            for path in consumer.FILES:(source/path).write_text('changed\n')
            first=c.export(job,source,destination)
            self.assertEqual(first['baseCommit'],commit)
            self.assertEqual(first['fixtures'][0]['sha256'],hashlib.sha256(json.dumps(job['fixtures'][0],sort_keys=True,separators=(',',':')).encode()).hexdigest())
            again=c.worktree(job)
            for path in consumer.FILES:(again/path).write_text('changed\n')
            second=c.export(job,again,destination)
            self.assertEqual(first,second)
            c.retain_commit({**job,'promotion':first},destination)
            self.assertEqual(c.git('rev-parse','refs/heads/parser-releases/'+first['candidateCommit']),first['candidateCommit'])
            next_base=c.worktree({**job,'baseCommit':first['candidateCommit']})
            self.assertEqual(c.git('rev-parse','HEAD',cwd=next_base),first['candidateCommit'])

    def test_stderr_never_becomes_success_and_timeout_is_bounded(self):
        import sys
        with self.assertRaisesRegex(RuntimeError,'parser_command_failed'):
            consumer.run([sys.executable,'-c','raise SystemExit(1)'])
        with self.assertRaisesRegex(RuntimeError,'parser_command_timeout'):
            consumer.run([sys.executable,'-c','import time; time.sleep(10)'],timeout=.05)

    def test_failed_checkpoint_forgets_its_unstaged_activation(self):
        import hashlib
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);c=consumer.Consumer({'stateDir':directory,'repository':directory,'controllerImage':'old'})
            bundle_bytes=b'bundle'
            manifest={'candidateCommit':'b'*40,'bundleSha256':hashlib.sha256(bundle_bytes).hexdigest()}
            job={'jobId':'job','attempts':3,'stage':'promotion_queued','owner':'o','baseCommit':'a'*40,'baseImage':'old',
                 'fixtures':[],'patch':{'files':[{'path':'x'}]},'patchBlob':'p','promotion':manifest}
            destination=root/'promotions'/'job'/'3';destination.mkdir(parents=True)
            consumer.save(destination/'request.json',manifest);(destination/'candidate.bundle').write_bytes(bundle_bytes)
            source=root/'source';source.mkdir()
            def rpc(operation,**kwargs):
                return {'claim':job,'verified':{'verified':True}}.get(operation,{})
            def failing(action):
                if action=='checkpoint':raise consumer.CommandError('parser_command_failed',exit_code=1)
                return {}
            # Production 2026-10-24: a draining checkpoint left an unfinished entry
            # that never finished and kept the visual lane disabled.
            with patch.object(c,'rpc',side_effect=rpc) as calls,patch.object(c,'worktree',return_value=source),\
                    patch.object(c,'apply'),patch.object(c,'evaluate',return_value={'cases':[]}),patch.object(c,'tests',return_value=True),\
                    patch.object(c,'git',return_value='tree'),patch.object(c,'build',return_value='new'),\
                    patch.object(c,'runtime',side_effect=lambda action,*_:failing(action)):
                self.assertEqual(c.tick(),{'errorCode':'parser_command_failed'})
            self.assertEqual(c.resources.get('activations'),[])
            self.assertIn('defer',[call.args[0] for call in calls.call_args_list])
            self.assertEqual(json.loads((destination/'last-error.json').read_text())['phase'],'checkpoint')

    def test_failed_stage_before_its_barrier_forgets_its_activation(self):
        import hashlib
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);c=consumer.Consumer({'stateDir':directory,'repository':directory,'controllerImage':'old'})
            bundle_bytes=b'bundle'
            manifest={'candidateCommit':'b'*40,'bundleSha256':hashlib.sha256(bundle_bytes).hexdigest()}
            job={'jobId':'job','attempts':3,'stage':'promotion_queued','owner':'o','baseCommit':'a'*40,'baseImage':'old',
                 'fixtures':[],'patch':{'files':[{'path':'x'}]},'patchBlob':'p','promotion':manifest}
            destination=root/'promotions'/'job'/'3';destination.mkdir(parents=True)
            consumer.save(destination/'request.json',manifest);(destination/'candidate.bundle').write_bytes(bundle_bytes)
            source=root/'source';source.mkdir()
            def rpc(operation,**kwargs):
                return {'claim':job,'verified':{'verified':True}}.get(operation,{})
            def fail_stage(action,*_):
                if action=='stage':raise consumer.CommandError('parser_command_failed',exit_code=1)
                return {}
            with patch.object(c,'rpc',side_effect=rpc),patch.object(c,'worktree',return_value=source),\
                    patch.object(c,'apply'),patch.object(c,'evaluate',return_value={'cases':[]}),patch.object(c,'tests',return_value=True),\
                    patch.object(c,'git',return_value='tree'),patch.object(c,'build',return_value='new'),patch.object(c,'runtime',side_effect=fail_stage):
                self.assertEqual(c.tick(),{'errorCode':'parser_command_failed'})
            # Production 2026-11-03: the retained entry kept the job claiming while paused.
            self.assertEqual(c.resources.get('activations'),[])

    def test_stale_promotion_stops_before_any_work(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);c=consumer.Consumer({'stateDir':directory,'repository':directory,'controllerImage':'old'})
            job={'jobId':'job','attempts':1,'stage':'promotion_queued','owner':'o','baseCommit':'a'*40,'baseImage':'old','promotion':{}}
            def rpc(operation,**kwargs):
                return {'claim':job}.get(operation,{})
            with patch.object(c,'rpc',side_effect=rpc) as calls,patch.object(c,'worktree') as worktree,\
                    patch.object(c,'runtime',side_effect=consumer.CommandError('parser_command_failed',exit_code=1)) as runtime:
                self.assertEqual(c.tick(),{'errorCode':'parser_command_failed'})
            worktree.assert_not_called()
            self.assertEqual(runtime.call_args.args[0],'preflight')
            self.assertIn('defer',[call.args[0] for call in calls.call_args_list])

    def test_runtime_owned_pause_keeps_claiming_while_paused(self):
        with tempfile.TemporaryDirectory() as directory:
            c=consumer.Consumer({'stateDir':directory,'repository':directory,'controllerImage':'old'})
            consumer.save(Path(directory)/'runtime-pause.json',{'wasPaused':False})
            with patch.object(c,'rpc',return_value=None) as rpc:
                self.assertEqual(c.tick(),{'idle':True})
            self.assertEqual([call.args[0] for call in rpc.call_args_list],['claim'])
            self.assertTrue(rpc.call_args.kwargs['whilePaused'])

    def test_forward_visual_run_goes_before_repair_even_right_after_a_visual_turn(self):
        # Production 2026-10-25: strict alternation made each 30-second forward
        # run wait behind a 9-minute repair job, holding pending roots 19 minutes.
        with tempfile.TemporaryDirectory() as directory:
            c=consumer.Consumer({'stateDir':directory,'repository':directory,'controllerImage':'old'})
            c.resources['lastLane']='visual'
            def rpc(operation,**kwargs):
                return {'runId':'r'} if operation=='visual_claim' and kwargs.get('forwardOnly') else None
            with patch.object(c,'rpc',side_effect=rpc) as calls,patch.object(c,'visual',return_value={'ran':True}) as ran:
                self.assertEqual(c.tick(),{'ran':True})
            self.assertEqual([call.args[0] for call in calls.call_args_list],['visual_claim'])
            ran.assert_called_once_with({'runId':'r'})
            # With no forward run, a retrospective run still waits its turn behind repair.
            with patch.object(c,'rpc',return_value=None) as calls:
                self.assertEqual(c.tick(),{'idle':True})
            self.assertEqual([(call.args[0],call.kwargs.get('forwardOnly',False)) for call in calls.call_args_list],
                             [('visual_claim',True),('claim',False),('visual_claim',False)])

    def test_crash_around_activation_resumes_owned_pause_and_finished_release(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);c=consumer.Consumer({'stateDir':directory,'repository':directory,'controllerImage':'old'})
            job={'jobId':'job','baseImage':'old','baseCommit':'a'*40,'promotion':{'candidateCommit':'b'*40}}
            path=root/'activation.json';consumer.save(path,{'image':'new','job':job})
            c.resources['activations']=[{'path':str(path),'finished':False}]
            with patch.object(c,'rpc',side_effect=[{'release':{'commit_sha':'a'*40,'image_id':'old'}},None]) as rpc:
                self.assertEqual(c.tick(),{'idle':True})
                self.assertTrue(rpc.call_args.kwargs['whilePaused'])
            with patch.object(c,'rpc',return_value={'release':{'commit_sha':'b'*40,'image_id':'new'}}),patch.object(c,'retain_commit'),patch.object(c,'runtime') as runtime:
                self.assertTrue(c.tick()['recoveredActivation'])
                self.assertEqual(runtime.call_args.args[0],'resume')
                self.assertTrue(c.resources['activations'][0]['finished'])


if __name__=='__main__':unittest.main()
