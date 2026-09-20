import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location('cold', Path(__file__).resolve().parents[2] / 'ops/local-release/cold-images.py')
cold = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cold)

class ColdEngineReadinessTest(unittest.TestCase):
    def test_startup_timeouts_and_transient_errors_are_retried(self):
        timeout = subprocess.TimeoutExpired(['docker', 'info'], 5)
        with patch.object(cold.artifacts, 'run', side_effect=[timeout, RuntimeError('starting'), b'{"ID":"ready"}']) as run, \
                patch.object(cold.time, 'sleep') as sleep:
            self.assertEqual(cold.wait_for_engine(['docker', '--host', 'fixture'], attempts=3), {'ID': 'ready'})
            self.assertEqual(run.call_count, 3)
            self.assertEqual(sleep.call_count, 2)

    def test_readiness_window_still_fails_closed(self):
        timeout = subprocess.TimeoutExpired(['docker', 'info'], 5)
        with patch.object(cold.artifacts, 'run', side_effect=[timeout, RuntimeError('starting')]), \
                patch.object(cold.time, 'sleep') as sleep:
            with self.assertRaisesRegex(RuntimeError, 'offline engine did not become ready'):
                cold.wait_for_engine(['docker', '--host', 'fixture'], attempts=2)
            self.assertEqual(sleep.call_count, 2)

@unittest.skipUnless(os.getuid() == 0, 'isolated root fixtures required')
class ColdImagesTest(unittest.TestCase):
    def test_engine_cleanup_requires_owned_and_stopped_invocation(self):
        invocation = 'a' * 32
        running = f'InvocationID={invocation}\nActiveState=active\nMainPID=123\n'.encode()
        stopped = b'InvocationID=\nActiveState=inactive\nMainPID=0\n'
        with patch.object(cold.artifacts, 'run', side_effect=[running, b'', stopped]) as run:
            cold.stop_owned_engine('fixture.service', invocation)
            self.assertEqual(run.call_args_list[1].args[0], ['systemctl', 'stop', 'fixture.service'])
        for owner in (None, 'b' * 32):
            with self.subTest(owner=owner), patch.object(cold.artifacts, 'run', return_value=running) as run:
                with self.assertRaisesRegex(AssertionError, 'ownership uncertain'):
                    cold.stop_owned_engine('fixture.service', owner)
                self.assertEqual(run.call_count, 1)
        with patch.object(cold.artifacts, 'run', side_effect=[running, b'', running]):
            with self.assertRaisesRegex(AssertionError, 'still be running'):
                cold.stop_owned_engine('fixture.service', invocation)
        with patch.object(cold.artifacts, 'run', return_value=stopped) as run:
            cold.stop_owned_engine('fixture.service', None)
            self.assertEqual(run.call_count, 1)

    def test_only_bound_restored_archives_can_enter_the_empty_engine(self):
        with tempfile.TemporaryDirectory(dir='/run') as temporary:
            root = Path(temporary)
            original = cold.artifacts.ROOT / 'artifacts/provider-image-archives/fixture.tar'
            restored = root / original.relative_to('/')
            restored.parent.mkdir(parents=True)
            restored.write_bytes(b'disposable archive fixture')
            image = {'imageId': 'sha256:' + 'a' * 64, 'format': 'docker', 'archive': str(original),
                'archiveBytes': restored.stat().st_size, 'archiveSha256': cold.artifacts.sha(restored)}
            self.assertEqual(cold.restored_image(image, root), restored)
            for changes in [{'format': 'url'}, {'archive': '/etc/shadow'}, {'imageId': 'latest'},
                            {'archiveSha256': 'b' * 64}, {'archiveBytes': 0},
                            {'archive': str(cold.artifacts.ROOT / 'artifacts/../../escape')}]:
                with self.subTest(changes=changes), self.assertRaises(AssertionError):
                    cold.restored_image(image | changes, root)
            restored.unlink()
            restored.symlink_to('/etc/hostname')
            with self.assertRaises(AssertionError): cold.restored_image(image, root)

if __name__ == '__main__':
    unittest.main()
