import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, ANY

spec = importlib.util.spec_from_file_location('direct_release', Path(__file__).with_name('deploy.py'))
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)


class MigrationOnlyTest(unittest.TestCase):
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


if __name__ == '__main__':
    unittest.main()
