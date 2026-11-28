import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from rockingest_engine import api, db


class RetirementTests(unittest.TestCase):
    def test_old_worker_commands_exit_before_connecting(self):
        for args in (['--worker', '--queue', 'capture'], ['--inference-worker']):
            with self.subTest(args=args):
                result = subprocess.run([sys.executable, '-B', '-m', 'rockingest_engine.main', *args],
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn('unrecognized arguments', result.stderr)

    def test_topo_cli_and_old_unit_runner_are_retired(self):
        from rockingest_engine import workflows
        self.assertFalse(hasattr(workflows, 'schedule_repair'))
        self.assertFalse(hasattr(workflows, 'perform'))
        for command in ('work', 'queue'):
            with self.subTest(command=command):
                result = subprocess.run([sys.executable, '-B', '-m', 'rockingest_engine.topo_repair', command],
                                        capture_output=True, text=True, timeout=10)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('ingestion_scheduler_retired', result.stderr)

    def test_retired_publishers_never_touch_the_database(self):
        connection = Mock()
        for submit in (lambda: db.enqueue(connection, 'review', 'key', []),
                       lambda: db.add_unit(connection, 'edition', 'extract', 'key', {}),
                       lambda: db.dispatch_units(connection, 'edition', v2=True, ordering=[]),
                       lambda: db.schedule_next(connection, 'edition')):
            with self.assertRaisesRegex(db.SchedulerRetired, 'ingestion_scheduler_retired'):
                submit()
        self.assertEqual(connection.mock_calls, [])

    def test_serving_connections_default_to_read_only_after_bootstrap(self):
        with patch.dict(os.environ, {'PGOPTIONS': '-c jit=off'}), patch.object(db, 'migrate') as migrate, \
                patch.object(db, '_open') as opening:
            db.prepare_read_only_workspace()
            migrate.assert_called_once_with()
            opening.assert_called_once_with(30000)
            self.assertIn('WHERE id=1 AND NOT paused', opening.return_value.__enter__.return_value.execute.call_args.args[0])
            self.assertEqual(os.environ['PGOPTIONS'], '-c jit=off -c default_transaction_read_only=on')

    def test_read_only_api_and_authentication(self):
        with tempfile.TemporaryDirectory() as directory:
            token_file = Path(directory) / 'token'
            token_file.write_text('test-token')
            headers = {'x-engine-token': 'test-token', 'x-engine-actor': '00000000-0000-4000-8000-000000000001'}
            with patch.dict(os.environ, {'ENGINE_TOKEN_FILE': str(token_file)}), TestClient(api.app) as client, \
                    patch.object(api, 'connect') as connect:
                self.assertEqual(client.post('/web-sources', json={}).status_code, 403)
                self.assertEqual(client.post('/uploads', headers={'x-engine-token': 'test-token'}, json={}).status_code, 403)
                for method, path, body in [('POST', '/web-sources', {}), ('POST', '/uploads', {}),
                                           ('POST', '/automation-control', {'action': 'continue'}),
                                           ('PUT', '/source-defaults', {})]:
                    with self.subTest(path=path):
                        result = client.request(method, path, json=body, headers=headers)
                        self.assertEqual((result.status_code, result.json()['error']), (410, 'ingestion_scheduler_retired'))
                connect.assert_not_called()
                connection = connect.return_value.__enter__.return_value
                connection.execute.return_value.fetchone.return_value = {'revision': 13}
                self.assertEqual(client.get('/health', headers=headers).json()['scheduler'], 'retired')
                for response in (client.get('/automation-control', headers=headers),
                                 client.post('/automation-control', headers=headers, json={'action': 'suspend'})):
                    self.assertEqual(response.json(), {'state': 'suspended', 'revision': 13})
                self.assertTrue(all(call.args[0].startswith('SELECT') for call in connection.execute.call_args_list))
                with patch.object(api.review, 'proof', return_value={'receipt': 'retained'}), \
                        patch.object(api, '_climb_seal', return_value={'receipt': 'retained'}):
                    for path in ('/approval-seal', '/climb-seal'):
                        self.assertEqual(client.post(path, headers=headers, json={}).json(), {'receipt': 'retained'})


if __name__ == '__main__':
    unittest.main()
