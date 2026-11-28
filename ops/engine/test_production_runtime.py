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
        path = self.root / 'authorization.json'
        path.write_text(json.dumps(self.authorization))
        path.chmod(0o600)
        config={**self.config,'authorizationFile':str(path)}
        with patch.object(Path,'stat',return_value=SimpleNamespace(st_uid=0,st_mode=0o100600)),patch.object(Path,'is_symlink',return_value=False):
            consumer.validate_scope(config)
            with self.assertRaisesRegex(ValueError,'runtime_binding'):
                consumer.validate_scope({**config,'runtimeCommand':['unrelated']})
            with self.assertRaisesRegex(ValueError,'database_file_required'):
                consumer.validate_scope({**config,'databaseUrl':'postgresql://password-in-argv'})
        path.chmod(0o644)
        with self.assertRaisesRegex(ValueError,'permissions'):consumer.validate_scope(config)

    def test_production_runtime_refuses_every_activation_request(self):
        for action in ('preflight', 'checkpoint', 'stage', 'resume'):
            with self.subTest(action=action):
                result = subprocess.run(
                    ['python3', '-B', str(Path(__file__).with_name('production-runtime.py')),
                     '--config', str(self.root / 'absent')],
                    input=json.dumps({'action': action}), capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(json.loads(result.stdout), {'ok': False, 'errorCode': 'ingestion_scheduler_retired'})


if __name__ == '__main__':
    unittest.main()
