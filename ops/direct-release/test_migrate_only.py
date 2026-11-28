import importlib.util
import json
import subprocess
from contextlib import contextmanager, ExitStack
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, ANY

spec = importlib.util.spec_from_file_location('direct_release', Path(__file__).with_name('deploy.py'))
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)


class MigrationOnlyTest(unittest.TestCase):
    def test_engine_deployment_keeps_the_commissioned_compose_graph(self):
        with patch.object(deploy, 'read_env', return_value={}):
            self.assertEqual(deploy.engine_compose_arguments(), [])
        with patch.object(deploy, 'read_env', return_value={'ROCKINGEST_ENGINE_IMAGE': 'sha256:abc'}):
            self.assertEqual(deploy.engine_compose_arguments(), ['--file', str(deploy.CURRENT / 'ops/production/compose.engine.yaml')])
        self.assertEqual(deploy.ROLES['engine'][0], 'ROCKINGEST_ENGINE_IMAGE')

    def test_engine_release_becomes_the_parser_baseline(self):
        with tempfile.TemporaryDirectory() as directory:
            config=Path(directory)/'config.json';config.write_text(json.dumps({'repository':'/repo'}))
            commit='a'*40;calls=[]
            def run(*args,**kwargs):
                calls.append(args)
                if 'list-heads' in args:return commit+' refs/heads/main'
                if 'inspect' in args:return 'sha256:'+'b'*64
                return '{}'
            with patch.object(deploy,'PARSER_CONFIG',config),patch.object(deploy,'run',side_effect=run):
                deploy.register_parser_release(commit,Path('/bundle'))
            self.assertIn(f'refs/heads/main:refs/heads/engine-releases/{commit}',calls[1])
            self.assertEqual(calls[-1][-3:],('rockingest_engine.parser_release',commit,'sha256:'+'b'*64))
            # A failed registration must not undo a release that is already active.
            with patch.object(deploy,'PARSER_CONFIG',config),patch.object(deploy,'run',side_effect=RuntimeError('no')):
                deploy.register_parser_release(commit,Path('/bundle'))

    def test_a_release_cannot_silently_remove_a_landed_parser_improvement(self):
        from types import SimpleNamespace
        with patch.object(deploy,'run',return_value='c'*40+'\n'),patch.object(deploy.subprocess,'run',return_value=SimpleNamespace(returncode=1)):
            with self.assertRaisesRegex(RuntimeError,'Merge parser improvement'):deploy.require_live_parser_improvement('/source')
        with patch.object(deploy,'run',return_value='c'*40+'\n'),patch.object(deploy.subprocess,'run',return_value=SimpleNamespace(returncode=0)):
            deploy.require_live_parser_improvement('/source')
        with patch.object(deploy,'run',return_value=''),patch.object(deploy.subprocess,'run') as ancestry:
            deploy.require_live_parser_improvement('/source');ancestry.assert_not_called()

    def test_expected_base_is_checked_after_the_exclusive_release_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);metadata=root/'.direct-source.json'
            metadata.write_text(json.dumps({'commit':'a'*40}))
            def concurrent_release(*args):metadata.write_text(json.dumps({'commit':'c'*40}))
            with patch.object(deploy.sys,'argv',['deploy.py','deploy','--source',directory,'--expected-current','a'*40]),\
                 patch.object(deploy.os,'geteuid',return_value=0),\
                 patch.object(deploy,'source_identity',return_value=('b'*40,'d'*40)),\
                 patch.object(deploy,'CURRENT',root),patch.object(deploy,'LOCK',root/'lock'),\
                 patch.object(deploy.fcntl,'flock',side_effect=concurrent_release),\
                 patch.object(deploy,'stage_source') as stage,patch.object(deploy,'activate') as activate:
                with self.assertRaisesRegex(RuntimeError,'release base changed'):deploy.main()
                stage.assert_not_called();activate.assert_not_called()

    def test_expected_base_allows_its_exact_target_to_resume(self):
        for active in ('a'*40,'b'*40):
            with self.subTest(active=active),tempfile.TemporaryDirectory() as directory:
                root=Path(directory);(root/'.direct-source.json').write_text(json.dumps({'commit':active}))
                with patch.object(deploy.sys,'argv',['deploy.py','deploy','--source',directory,'--expected-current','a'*40]),\
                     patch.object(deploy.os,'geteuid',return_value=0),\
                     patch.object(deploy,'source_identity',return_value=('b'*40,'d'*40)),\
                     patch.object(deploy,'CURRENT',root),patch.object(deploy,'LOCK',root/'lock'),\
                     patch.object(deploy,'stage_source',return_value=(root,root/'source.bundle')),\
                     patch.object(deploy,'activate') as activate:
                    deploy.main()
                    activate.assert_called_once()

    def test_only_migration_uses_a_shared_release_lease(self):
        for action, mode in [('migrate', deploy.fcntl.LOCK_SH), ('build', deploy.fcntl.LOCK_EX)]:
            with self.subTest(action=action), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                with patch.object(deploy.sys, 'argv', ['deploy.py', action, '--source', directory]), \
                        patch.object(deploy.os, 'geteuid', return_value=0), \
                        patch.object(deploy, 'source_identity', return_value=('a' * 40, 'b' * 40)), \
                        patch.object(deploy, 'stage_source', return_value=(root, root / 'source.bundle')), \
                        patch.object(deploy, 'migrate_only') as migrate, \
                        patch.object(deploy, 'LOCK', root / 'release.lock'), \
                        patch.object(deploy.fcntl, 'flock') as flock, \
                        patch.object(deploy, 'activate') as activate:
                    deploy.main()
                    flock.assert_called_once_with(ANY, mode)
                    activate.assert_not_called()
                    if action == 'migrate': migrate.assert_called_once_with(root, 'a' * 40)
                    else: migrate.assert_not_called()

    def test_uses_clean_source_sql_without_activation_and_reuses_completed_migration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'source'
            (source / 'db/migrations').mkdir(parents=True)
            (source / 'db/migrations/052_partial_snapshot_maintenance.sql').write_text('-- fixture\n')
            with patch.object(deploy, 'STATE', root / 'state'), \
                    patch.object(deploy, 'backup_database') as backup, \
                    patch.object(deploy, 'compose') as compose, \
                    patch.object(deploy, 'activate') as activate, \
                    patch.object(deploy, 'atomic_link') as link:
                deploy.migrate_only(source, 'a' * 40)
                deploy.migrate_only(source, 'a' * 40)
                self.assertEqual(backup.call_count, 2)
                compose.assert_called_once_with('--profile', 'migration', 'run', '--rm', '--volume',
                    f'{source / "db/migrations"}:/app/db/migrations:ro,z', '--env',
                    'ROCKINGEST_MIGRATION_CEILING=052_partial_snapshot_maintenance.sql', 'migration')
                activate.assert_not_called()
                link.assert_not_called()

    def test_empty_source_cannot_trigger_backup_or_migration(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(deploy, 'STATE', Path(directory) / 'state'), \
                    patch.object(deploy, 'backup_database') as backup, \
                    patch.object(deploy, 'compose') as compose:
                with self.assertRaisesRegex(RuntimeError, 'no migrations'):
                    deploy.migrate_only(Path(directory), 'b' * 40)
                backup.assert_not_called()
                compose.assert_not_called()

    def test_activity_overlay_is_selected_only_with_complete_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory) / 'runtime.env'
            release = Path(directory) / 'release.env'
            with patch.object(deploy, 'RUNTIME_ENV', runtime), patch.object(deploy, 'ENV_STORE', release):
                self.assertEqual(deploy.activity_compose_arguments(), [])
                runtime.write_text('TOPOMARE_ACTIVITY_NETWORK=activity-test\n')
                with self.assertRaisesRegex(RuntimeError, 'activity_configuration_invalid'):
                    deploy.activity_compose_arguments()
                runtime.write_text('TOPOMARE_ACTIVITY_NETWORK=activity-test\nTOPOMARE_ACTIVITY_PROVIDER_DIRECTORY=/run/activity-test\n')
                self.assertEqual(deploy.activity_compose_arguments(), ['--file', str(deploy.CURRENT / 'ops/production/compose.activity.yaml')])

    def test_service_restart_retains_the_same_activity_overlay(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'ops/direct-release').mkdir(parents=True)
            (root / 'ops/direct-release/direct.conf').write_text('[Service]\nExecStart=docker compose --profile core up\nExecReload=docker compose --profile core up\n')
            with patch.object(deploy, 'DROPIN', root / 'installed.conf'), \
                    patch.object(deploy, 'activity_compose_arguments', return_value=['--file', 'activity.yaml']), \
                    patch.object(deploy, 'run'):
                deploy.install_dropin(root)
                self.assertEqual((root / 'installed.conf').read_text().count('--file ops/production/compose.activity.yaml'), 2)


class RuntimeMigrationRecoveryTest(unittest.TestCase):
    @contextmanager
    def release(self, workflow=True):
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            root=Path(directory);source=root/'new';previous=root/'old'
            (source/'db/migrations').mkdir(parents=True);previous.mkdir()
            migration='076_durable_workflows.sql' if workflow else '052_partial_snapshot_maintenance.sql'
            (source/'db/migrations'/migration).write_text('-- isolated migration\n')
            (root/'current').symlink_to(previous)
            (root/'old.bundle').write_text('old');(root/'new.bundle').write_text('new')
            (root/'bundle').symlink_to(root/'old.bundle')
            (root/'release.env').write_text('ROCKINGEST_API_IMAGE=old\n')
            for name,value in {'STATE':root/'state','CURRENT':root/'current','BUNDLE_LINK':root/'bundle',
                               'ENV_STORE':root/'release.env','DROPIN':root/'dropin'}.items():
                stack.enter_context(patch.object(deploy,name,value))
            for name in ['install_dropin','backup_database','image_identity']:
                stack.enter_context(patch.object(deploy,name))
            stack.enter_context(patch.object(deploy,'native_routing_snapshot',return_value=None))
            compose=stack.enter_context(patch.object(deploy,'compose'))
            command=stack.enter_context(patch.object(deploy,'run'))
            def activate(migrate=True):
                deploy.activate(source,'a'*40,'c'*40,source,root/'new.bundle',{'api':'new'},migrate)
            yield root,source,previous,compose,command,activate

    def test_recovered_reload_keeps_the_new_release_and_records_activation(self):
        with self.release(workflow=False) as (root,source,previous,compose,command,activate):
            command.side_effect = [subprocess.CalledProcessError(1, 'systemctl'), None]
            with patch.object(deploy, 'engine_compose_arguments', return_value=['--file', 'engine.yaml']), \
                    patch.object(deploy, 'wait_for_engine_health') as health:
                activate(migrate=False)
                health.assert_called_once()
            self.assertEqual(command.call_count, 2)
            self.assertEqual((root/'current').resolve(), source)
            self.assertTrue((root/'state'/('a'*40)/'active.json').exists())

    def test_failed_health_recovery_restores_previous_release_without_success_receipt(self):
        with self.release(workflow=False) as (root,source,previous,compose,command,activate):
            command.side_effect = [subprocess.CalledProcessError(1, 'systemctl'), None, None]
            with patch.object(deploy, 'engine_compose_arguments', return_value=['--file', 'engine.yaml']), \
                    patch.object(deploy, 'wait_for_engine_health', side_effect=RuntimeError('health deadline')):
                with self.assertRaisesRegex(RuntimeError, 'health deadline'):
                    activate(migrate=False)
            self.assertEqual((root/'current').resolve(), previous)
            self.assertEqual((root/'release.env').read_text(), 'ROCKINGEST_API_IMAGE=old\n')
            self.assertFalse((root/'state'/('a'*40)/'active.json').exists())

    def test_cutover_without_migration_cannot_activate_new_workers(self):
        with self.release() as (root,source,previous,compose,command,activate):
            with self.assertRaisesRegex(RuntimeError,'coordinated deployment with --migrate'):
                activate(migrate=False)
            self.assertEqual((root/'current').resolve(),previous)
            self.assertEqual((root/'release.env').read_text(),'ROCKINGEST_API_IMAGE=old\n')
            compose.assert_not_called();command.assert_not_called()

    def test_cutover_cannot_be_applied_as_additive_maintenance(self):
        with self.release() as (root,source,previous,compose,command,activate):
            with patch.object(deploy,'backup_database') as backup:
                with self.assertRaisesRegex(RuntimeError,'deploy --migrate'):
                    deploy.migrate_only(source,'a'*40)
                backup.assert_not_called()
            self.assertEqual((root/'current').resolve(),previous)
            compose.assert_not_called();command.assert_not_called()

    def test_partial_workflow_migration_retains_new_runtime_and_resumes(self):
        with self.release() as (root,source,previous,compose,command,activate):
            def fail(*args):
                if args[-1]=='migration':
                    self.assertTrue((root/'state'/('a'*40)/'runtime-migration.started').exists())
                    raise RuntimeError('injected partial migration or lost acknowledgement')
            compose.side_effect=fail
            with self.assertRaisesRegex(RuntimeError,'injected partial'):activate()
            self.assertEqual((root/'current').resolve(),source)
            self.assertIn('ROCKINGEST_API_IMAGE=new\n',(root/'release.env').read_text())
            command.assert_not_called()
            with self.assertRaisesRegex(RuntimeError,'--migrate'):activate(migrate=False)
            compose.reset_mock();compose.side_effect=None
            activate()
            self.assertEqual(sum(call.args[-1]=='migration' for call in compose.call_args_list),1)
            self.assertTrue((root/'state'/('a'*40)/'migration.done').exists())
            self.assertEqual((root/'current').resolve(),source)

    def test_activation_failure_reuses_completed_migration_without_old_worker_rollback(self):
        with self.release() as (root,source,previous,compose,command,activate):
            command.side_effect=RuntimeError('injected activation failure')
            with self.assertRaisesRegex(RuntimeError,'injected activation'):activate()
            self.assertEqual((root/'current').resolve(),source)
            self.assertTrue((root/'state'/('a'*40)/'migration.done').exists())
            command.assert_called_once_with('systemctl','reload','topomare-rockingest.service')
            compose.reset_mock();command.side_effect=None
            activate()
            self.assertFalse(any(call.args[-1]=='migration' for call in compose.call_args_list))
            self.assertTrue((root/'state'/('a'*40)/'active.json').exists())

    def test_native_engine_schema_failure_keeps_candidate_and_never_restores_old_workers(self):
        with self.release(workflow=False) as (root,source,previous,compose,command,activate):
            with patch.object(deploy,'engine_schema_receipt',return_value={'to':74}),\
                 patch.object(deploy,'engine_first',side_effect=RuntimeError('injected native schema acknowledgement loss')):
                with self.assertRaisesRegex(RuntimeError,'acknowledgement loss'):
                    deploy.activate(source,'a'*40,'c'*40,source,root/'new.bundle',{'engine':'new-engine'},False,root/'receipt.json')
            self.assertEqual((root/'current').resolve(),source)
            self.assertTrue((root/'state'/('a'*40)/'engine-schema.started').exists())
            command.assert_not_called()

    def test_configuration_failure_before_migration_can_restore_the_prior_runtime(self):
        with self.release() as (root,source,previous,compose,command,activate):
            compose.side_effect=RuntimeError('injected invalid configuration')
            with self.assertRaisesRegex(RuntimeError,'injected invalid'):activate()
            self.assertEqual((root/'current').resolve(),previous)
            self.assertEqual((root/'release.env').read_text(),'ROCKINGEST_API_IMAGE=old\n')
            self.assertFalse((root/'state'/('a'*40)/'runtime-migration.started').exists())

    def test_additive_migration_keeps_existing_rollback_behavior(self):
        with self.release(workflow=False) as (root,source,previous,compose,command,activate):
            compose.side_effect=lambda *args: (_ for _ in ()).throw(RuntimeError('injected additive failure')) if args[-1]=='migration' else None
            with self.assertRaisesRegex(RuntimeError,'injected additive'):activate()
            self.assertEqual((root/'current').resolve(),previous)
            self.assertFalse((root/'state'/('a'*40)/'runtime-migration.started').exists())


if __name__ == '__main__':
    unittest.main()
