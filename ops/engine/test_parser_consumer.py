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
