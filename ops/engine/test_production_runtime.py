import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import subprocess
import unittest
from unittest.mock import patch


def module(name,filename):
    spec=importlib.util.spec_from_file_location(name,Path(__file__).with_name(filename))
    value=importlib.util.module_from_spec(spec);spec.loader.exec_module(value);return value


runtime=module('production_runtime','production-runtime.py')
consumer=module('production_consumer','parser-consumer.py')


class ProductionRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temporary=tempfile.TemporaryDirectory();self.addCleanup(self.temporary.cleanup)
        self.root=Path(self.temporary.name);self.destination=self.root/'activation';self.destination.mkdir()
        self.command=['/usr/bin/python3','/installed/production-runtime.py','--config','/owner/config.json']
        self.config={'mode':'production-qualification','stateDir':str(self.root),'repository':str(self.root/'repository'),
                     'runtimeCommand':self.command,'databaseUrlFile':'/etc/topomare/rockingest/secrets/engine-database-url'}
        self.authorization={'scope':'rockingest.production-qualification.v1','enabled':True,
            'stateDir':str(self.root),'repository':self.config['repository'],'runtimeCommand':self.command,
            'initialCommit':'a'*40,'initialImage':'sha256:'+'a'*64,'isolatedContainerIds':['isolated']}
        self.request={'action':'checkpoint','stateDir':str(self.destination),'commit':'a'*40,'baseCommit':'b'*40,
                      'image':'sha256:'+'a'*64,'baseImage':'sha256:'+'b'*64,'jobId':'initial'}
        self.direct=SimpleNamespace(LOCK=self.root/'release.lock',read_env=lambda:{'ROCKINGEST_ENGINE_IMAGE':'live'})

    def raw(self):return runtime.Runtime(self.config,self.authorization,self.request,self.direct)

    def instance(self):
        value=self.raw();value.live_engine_image=lambda:self.request['baseImage'];return value

    def test_only_explicit_production_qualification_scope_is_admitted(self):
        self.assertEqual(runtime.validate(self.config,self.authorization,self.request),(self.root,self.destination))
        for change in ({'enabled':False},{'scope':'qualification'},{'stateDir':'/elsewhere'},{'runtimeCommand':['other']}):
            with self.subTest(change=change),self.assertRaises(ValueError):
                runtime.validate(self.config,{**self.authorization,**change},self.request)

    def test_production_database_and_state_directory_are_fixed(self):
        for config,request in [({**self.config,'databaseUrlFile':'/unrelated'},self.request),
                               (self.config,{**self.request,'stateDir':str(self.root)}),
                               (self.config,{**self.request,'stateDir':'/tmp'}),
                               (self.config,{**self.request,'image':'mutable:tag'})]:
            with self.subTest(request=request),self.assertRaises(ValueError):runtime.validate(config,self.authorization,request)

    def test_production_rpc_mounts_database_secret_without_reading_it_or_putting_it_in_argv(self):
        c=consumer.Consumer({**self.config,'controllerImage':'image','databaseNetwork':'production','evidenceDir':'/evidence'})
        # Both the resident controller and the one-shot fallback get the same confinement.
        with patch.object(c,'controller_exec',return_value=b'{}') as resident:
            c.rpc('status')
        with patch.object(c,'controller_exec_enabled',return_value=False),patch.object(c,'container',return_value=b'{}') as execute:
            c.rpc('status')
        for options in (resident.call_args.args[2],execute.call_args.kwargs):
            self.assertIn((self.config['databaseUrlFile'],'/run/secrets/engine-database-url','ro'),options['mounts'])
            self.assertIn('ENGINE_DATABASE_URL_FILE=/run/secrets/engine-database-url',options['environment'])
            self.assertFalse(any(value.startswith('ENGINE_DATABASE_URL=') for value in options['environment']))

    def test_consumer_requires_private_authorization_and_runtime_binding(self):
        path=self.root/'authorization.json';runtime.save(path,self.authorization)
        config={**self.config,'authorizationFile':str(path)}
        with patch.object(Path,'stat',return_value=SimpleNamespace(st_uid=0,st_mode=0o100600)),patch.object(Path,'is_symlink',return_value=False):
            consumer.validate_scope(config)
            with self.assertRaisesRegex(ValueError,'runtime_binding'):
                consumer.validate_scope({**config,'runtimeCommand':['unrelated']})
            with self.assertRaisesRegex(ValueError,'database_file_required'):
                consumer.validate_scope({**config,'databaseUrl':'postgresql://password-in-argv'})
        path.chmod(0o644)
        with self.assertRaisesRegex(ValueError,'permissions'):consumer.validate_scope(config)

    def database(self,instance,*,paused='f',running=(0,),live=({'facts':1},),restored=None):
        """A stand-in for production SQL: pause state, native work and table counts."""
        state={'paused':paused,'running':list(running),'live':list(live),'restored':restored or live[-1],'unpaused':0}
        def take(key):
            return state[key].pop(0) if len(state[key])>1 else state[key][0]
        def sql(statement,database=runtime.DATABASE):
            if statement.startswith('SELECT paused'):return state['paused']
            if statement.startswith('SELECT revision'):return '428'
            if statement.startswith('UPDATE settings SET paused=true'):state['paused']='t';return ''
            if statement.startswith('UPDATE settings SET paused=false'):
                self.assertEqual(statement,'UPDATE settings SET paused=false WHERE id=1 AND revision=428')
                state['paused']='f';state['unpaused']+=1;return ''
            if statement==runtime.COUNT_SQL:
                return json.dumps(state['restored'] if database!=runtime.DATABASE else take('live'))
            if 'agent_attempts' in statement:return str(take('running'))
            raise AssertionError(statement)
        return state,patch.object(instance,'sql',side_effect=sql)

    def external(self):
        return patch.object(runtime.subprocess,'run'),patch.object(runtime,'run',return_value='')

    def test_checkpoint_waits_for_native_work_and_keeps_original_pause_ownership(self):
        instance=self.instance();state,sql=self.database(instance,running=(1,0))
        dump,commands=self.external()
        with sql,dump,commands,patch.object(runtime.time,'sleep') as sleep:
            saved=instance.checkpoint()
        sleep.assert_called_once()
        self.assertTrue(saved['restoreVerified']);self.assertFalse(saved['wasPaused'])
        self.assertEqual(saved['settingsRevision'],428);self.assertEqual(state['paused'],'t')

    def test_drain_timeout_releases_only_the_runtime_pause(self):
        instance=self.instance();state,sql=self.database(instance,running=(1,))
        with sql,patch.object(runtime,'DRAIN_SECONDS',0):
            with self.assertRaisesRegex(ValueError,'draining'):instance.checkpoint()
        # Production 2026-10-24: a failed drain left production paused for 13 minutes.
        self.assertEqual((state['paused'],state['unpaused']),('f',1))
        self.assertFalse(instance.pause_owner.exists())
        owner=self.root/'owner';owner.mkdir();self.request['stateDir']=str(owner)
        paused=self.instance();state,sql=self.database(paused,paused='t',running=(1,))
        with sql,patch.object(runtime,'DRAIN_SECONDS',0):
            with self.assertRaisesRegex(ValueError,'draining'):paused.checkpoint()
        self.assertEqual((state['paused'],state['unpaused']),('t',0),'An owner pause stays')

    def test_backup_must_match_the_counts_it_captured(self):
        instance=self.instance()
        # Pausing stops native calls, not engine maintenance.
        state,sql=self.database(instance,live=({'units':1},{'units':2},{'units':2},{'units':2}),restored={'units':2})
        dump,commands=self.external()
        with sql,dump,commands:
            saved=instance.checkpoint()
        self.assertEqual(saved['counts'],{'units':2});self.assertEqual(saved['dumpCounts'],{'units':2})
        moving=self.root/'moving';moving.mkdir();self.request['stateDir']=str(moving)
        unstable=self.instance();state,sql=self.database(unstable,live=tuple({'units':n} for n in range(10)))
        dump,commands=self.external()
        with sql,dump,commands:
            with self.assertRaisesRegex(ValueError,'backup_unstable'):unstable.checkpoint()
        self.assertEqual((state['paused'],state['unpaused']),('f',1))
        self.assertFalse((moving/'before-parser-release.dump').exists())

    def test_failed_restore_discards_its_dump_and_the_pause(self):
        instance=self.instance()
        state,sql=self.database(instance,live=({'units':1},),restored={'units':0})
        dump,commands=self.external()
        with sql,dump,commands:
            with self.assertRaisesRegex(ValueError,'restore_counts_changed'):instance.checkpoint()
        # Production 2026-10-24: the retry reused the unverifiable dump.
        self.assertFalse((self.destination/'before-parser-release.dump').exists())
        self.assertNotIn('dumpCounts',json.loads(instance.checkpoint_path.read_text()))
        self.assertEqual((state['paused'],state['unpaused']),('f',1));self.assertFalse(instance.pause_owner.exists())

    def test_a_failed_checkpoints_pause_is_not_inherited_as_an_owner_pause(self):
        first=self.instance();state,sql=self.database(first)
        # A killed runtime runs no cleanup; its pause record remains.
        with sql,patch.object(first,'backup',side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):first.checkpoint()
        self.assertTrue(first.pause_owner.exists());self.assertEqual(state['paused'],'t')
        other=self.root/'other';other.mkdir()
        self.request.update(stateDir=str(other),commit='c'*40,jobId='other')
        second=self.instance();state,sql=self.database(second,paused='t')
        dump,commands=self.external()
        with sql,dump,commands:
            saved=second.checkpoint()
        self.assertFalse(saved['wasPaused'])
        active='c'*40+'|'+self.request['image']
        with patch.object(second,'sql',side_effect=[active,'','f']) as sql:
            self.assertFalse(second.resume(saved)['paused'])
            self.assertEqual(sql.call_args_list[1].args[0],'UPDATE settings SET paused=false WHERE id=1 AND revision=428')
        self.assertFalse(second.pause_owner.exists())

    def test_an_owner_pause_is_kept_and_creates_no_runtime_ownership(self):
        instance=self.instance();state,sql=self.database(instance,paused='t',running=(1,))
        with sql,patch.object(runtime,'DRAIN_SECONDS',0):
            with self.assertRaisesRegex(ValueError,'draining'):instance.checkpoint()
        self.assertTrue(json.loads(instance.checkpoint_path.read_text())['wasPaused'])
        self.assertFalse(instance.pause_owner.exists())

    def test_checkpoint_cannot_be_reused_for_a_different_commit(self):
        instance=self.instance();runtime.save(instance.checkpoint_path,{'commit':'c'*40,'restoreVerified':True})
        with self.assertRaisesRegex(ValueError,'checkpoint_changed'):instance.checkpoint()

    def test_stage_requires_verified_checkpoint_and_current_release(self):
        instance=self.instance();self.request['action']='stage'
        runtime.save(instance.checkpoint_path,{'commit':self.request['commit'],'restoreVerified':False})
        with patch.object(instance,'stage') as stage:
            with self.assertRaisesRegex(ValueError,'checkpoint_required'):instance.execute()
            stage.assert_not_called()
        instance.live_engine_image=lambda:'sha256:'+'c'*64
        with patch.object(instance,'quiet'),patch.object(runtime.subprocess,'run',return_value=SimpleNamespace(returncode=1)),patch.object(instance,'source') as source:
            with self.assertRaisesRegex(ValueError,'release_base_changed'):instance.stage()
            source.assert_not_called()

    def test_a_stale_promotion_is_refused_without_pausing(self):
        instance=self.instance();instance.live_engine_image=lambda:'sha256:'+'c'*64;state,sql=self.database(instance)
        with sql:
            with self.assertRaisesRegex(ValueError,'release_base_changed'):instance.checkpoint()
        self.assertEqual(state['paused'],'f');self.assertFalse(instance.checkpoint_path.exists())
        self.request['action']='preflight'
        with patch.object(runtime,'run',return_value='sha256:'+'c'*64):
            with self.assertRaisesRegex(ValueError,'release_base_changed'):self.raw().execute()

    def test_only_the_live_engine_decides_staleness_not_a_web_release(self):
        self.request['action']='preflight'
        self.direct.read_env=lambda:{'ROCKINGEST_ENGINE_IMAGE':'live','ROCKINGEST_RELEASE_COMMIT':'c'*40}
        with patch.object(runtime,'run',return_value=self.request['baseImage']+'\n'):
            self.assertEqual(self.raw().execute(),{'action':'preflight','ok':True})

    def test_a_stage_failing_before_its_barrier_releases_only_its_own_pause(self):
        self.request['action']='stage';instance=self.instance()
        runtime.save(instance.checkpoint_path,{'commit':self.request['commit'],'restoreVerified':True,'wasPaused':False,'settingsRevision':428})
        runtime.save(instance.pause_owner,{'wasPaused':False})
        statements=[]
        with patch.object(instance,'stage',side_effect=ValueError('production_runtime_isolation_not_stopped')),patch.object(instance,'sql',side_effect=statements.append):
            with self.assertRaisesRegex(ValueError,'isolation_not_stopped'):instance.execute()
        self.assertEqual(statements,['UPDATE settings SET paused=false WHERE id=1 AND revision=428']);self.assertFalse(instance.pause_owner.exists())
        # An owner pause, or a stage past its barrier, stays paused for recovery.
        runtime.save(instance.checkpoint_path,{'commit':self.request['commit'],'restoreVerified':True,'wasPaused':True,'settingsRevision':428})
        statements.clear()
        with patch.object(instance,'stage',side_effect=ValueError('x')),patch.object(instance,'sql',side_effect=statements.append):
            with self.assertRaises(ValueError):instance.execute()
        self.assertEqual(statements,[])
        runtime.save(instance.checkpoint_path,{'commit':self.request['commit'],'restoreVerified':True,'wasPaused':False,'settingsRevision':428})
        runtime.save(self.destination/'runtime-activation-barrier.json',{})
        with patch.object(instance,'stage',side_effect=ValueError('x')),patch.object(instance,'sql',side_effect=statements.append):
            with self.assertRaises(ValueError):instance.execute()
        self.assertEqual(statements,[])

    def test_stage_refuses_to_overlap_the_isolated_runtime(self):
        instance=self.instance()
        active=SimpleNamespace(returncode=0,stdout=json.dumps([{'State':{'Running':True}}]))
        with patch.object(instance,'quiet'),patch.object(runtime.subprocess,'run',return_value=active):
            with self.assertRaisesRegex(ValueError,'isolation_not_stopped'):instance.stage()

    def test_resume_preserves_a_newer_settings_revision_and_preexisting_pause(self):
        instance=self.instance();active=self.request['commit']+'|'+self.request['image']
        with patch.object(instance,'sql',side_effect=[active,'','t']) as sql:
            self.assertTrue(instance.resume({'wasPaused':False,'settingsRevision':428})['paused'])
            self.assertEqual(sql.call_args_list[1].args[0],'UPDATE settings SET paused=false WHERE id=1 AND revision=428')
        with patch.object(instance,'sql',side_effect=[active,'t']) as sql:
            self.assertTrue(instance.resume({'wasPaused':True,'settingsRevision':428})['paused'])
            self.assertEqual(sql.call_count,2)

    def test_resume_requires_the_committed_exact_release(self):
        with patch.object(runtime.Runtime,'sql',return_value='different'):
            with self.assertRaisesRegex(ValueError,'release_not_active'):self.instance().resume({'wasPaused':False,'settingsRevision':428})

    def test_selected_source_archive_and_bundle_bind_the_exact_authorized_commit(self):
        spec=importlib.util.spec_from_file_location('production_direct',Path(__file__).parents[1]/'direct-release/deploy.py')
        direct=importlib.util.module_from_spec(spec);spec.loader.exec_module(direct)
        repo=self.root/'repo';repo.mkdir();(repo/'source.txt').write_text('reviewed source\n')
        subprocess.run(['git','init','-q',str(repo)],check=True)
        subprocess.run(['git','-C',str(repo),'add','.'],check=True)
        subprocess.run(['git','-c','user.name=Test','-c','user.email=test@localhost','-C',str(repo),'commit','-qm','source'],check=True)
        commit=direct.git(repo,'rev-parse','HEAD');tree=direct.git(repo,'rev-parse','HEAD^{tree}')
        with patch.object(direct,'RELEASES',self.root/'releases'),patch.object(direct,'BUNDLES',self.root/'bundles'):
            source,bundle=direct.stage_source(repo,commit,tree,source_ref='HEAD')
            self.assertEqual((source/'source.txt').read_text(),'reviewed source\n')
            self.assertEqual(direct.run('git','bundle','list-heads',str(bundle),capture=True),commit+' HEAD')
            self.assertEqual(direct.stage_source(repo,commit,tree,source_ref='HEAD'),(source,bundle))


if __name__=='__main__':unittest.main()
