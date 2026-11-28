import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('direct_release', Path(__file__).with_name('deploy.py'))
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)

GUARD = '/usr/local/libexec/topomare-host-portability/engine-stop-guard.sh'
SOURCE = Path(__file__).resolve().parents[2]


class DirectDropInTest(unittest.TestCase):
    def test_every_stop_goes_through_the_engine_stop_guard(self):
        lines = (SOURCE / 'ops/direct-release/direct.conf').read_text().splitlines()
        stops = [line for line in lines if line.startswith(('ExecStop=', 'ExecStopPost=')) and line.rstrip('=-').count('=') and '/' in line]
        self.assertEqual(len(stops), 2)
        for line in stops:
            command = line.split('=', 1)[1].lstrip('-')
            self.assertTrue(command.startswith(GUARD + ' /usr/bin/docker compose --project-name rockingest '), line)
            self.assertTrue(command.endswith(' stop --timeout 90'), line)
        # Start and reload stay the plain command that the platform's direct-release check reads.
        for line in lines:
            if line.startswith(('ExecStart=/', 'ExecReload=/')):
                self.assertTrue(line.split('=', 1)[1].startswith('/usr/bin/docker compose '), line)
        self.assertEqual(str(deploy.STOP_GUARD), GUARD)

    def test_the_drop_in_waits_for_the_guard_to_be_installed(self):
        with tempfile.TemporaryDirectory() as directory:
            dropin = Path(directory) / 'direct.conf'
            guard = Path(directory) / 'engine-stop-guard.sh'
            with patch.object(deploy, 'DROPIN', dropin), patch.object(deploy, 'STOP_GUARD', guard), \
                    patch.object(deploy, 'activity_compose_arguments', return_value=[]), patch.object(deploy, 'run') as run:
                text = (SOURCE / 'ops/direct-release/direct.conf').read_text().replace(GUARD, str(guard))
                source = Path(directory) / 'source'
                (source / 'ops/direct-release').mkdir(parents=True)
                (source / 'ops/direct-release/direct.conf').write_text(text)
                with self.assertRaisesRegex(RuntimeError, 'install the platform host tools first'):
                    deploy.install_dropin(source)
                self.assertFalse(dropin.exists())
                run.assert_not_called()
                guard.write_text('#!/bin/sh\n')
                os.chmod(guard, 0o755)
                deploy.install_dropin(source)
                self.assertEqual(dropin.read_text(), text)
                run.assert_called_once_with('systemctl', 'daemon-reload')

    def test_retirement_survives_reload_and_restores_dropins_on_failed_activation(self):
        with tempfile.TemporaryDirectory() as directory:
            units = Path(directory)
            dropin = units / 'topomare-rockingest.service.d' / 'direct.conf'
            dropin.parent.mkdir()
            engine = dropin.with_name('redesign-engine.conf')
            engine.write_text('old service graph')
            with patch.object(deploy, 'DROPIN', dropin), patch.object(deploy.os, 'access', return_value=True), \
                    patch.object(deploy, 'activity_compose_arguments', return_value=[]), patch.object(deploy, 'run') as run:
                previous = deploy.install_dropin(SOURCE)
                conditions = [units / (name + '.service.d') / '90-retired-processing.conf'
                              for name in deploy.RETIRED_PROCESSING_UNITS]
                self.assertTrue(all('ExecCondition=/usr/bin/false' in path.read_text() for path in conditions))
                self.assertNotIn('inference-', engine.read_text())
                self.assertEqual(deploy.install_dropin(SOURCE), {})
                deploy.restore_dropins(previous)
                self.assertEqual(engine.read_text(), 'old service graph')
                self.assertFalse(any(path.exists() for path in [dropin, *conditions]))
                self.assertEqual(run.call_count, 2)


if __name__ == '__main__':
    unittest.main()
