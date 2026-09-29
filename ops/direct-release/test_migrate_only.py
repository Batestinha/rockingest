import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('direct_release', Path(__file__).with_name('deploy.py'))
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)


class MigrationOnlyTest(unittest.TestCase):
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


if __name__ == '__main__':
    unittest.main()
