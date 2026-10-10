"""Required check against an externally resolved production Compose file."""
import json
from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
import unittest
from unittest.mock import patch

from scheduled_stack import ScheduledStack

PRODUCTION = json.loads(Path(sys.argv.pop(1)).read_text())


class ScheduledScratchTest(unittest.TestCase):
    def test_native_worker_scratch_limits_survive_fixture_substitution(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'test-only-secrets').mkdir()
            (root / 'scheduler').mkdir()
            scheduler = ScheduledStack.__new__(ScheduledStack)
            scheduler.source = Path('/app')
            scheduler.root = root / 'scheduler'
            scheduler.slices = {'heavy': 'private-heavy.slice', 'light': 'private-light.slice'}
            # This boundary checks scratch substitution. Native qualification
            # separately verifies the actual lane profile and kernel cgroups.
            scheduler.profile = {'resources': {'heavyWork': {'jobs': {
                name: {'service': name, 'lane': 'light' if name == 'web-capture' else 'heavy'}
                for name in [*PRODUCTION['services'], 'terrain-detector-worker']}}}}
            scheduler.stack = SimpleNamespace(name='isolated-scratch-contract', scratch=root, base_env={},
                args=SimpleNamespace(worker_image='fixture/worker', capture_image='fixture/capture',
                    automation_image='fixture/automation', tests_image='fixture/tests'))
            with patch('scheduled_stack.subprocess.check_output', return_value=json.dumps(PRODUCTION)):
                scheduler.make_compose()
            fixture = json.loads((scheduler.root / 'compose.json').read_text())['services']
            for name in ['ingestion-worker', 'source-preparation-worker', 'web-extraction-worker', 'evidence-worker']:
                with self.subTest(service=name):
                    self.assertEqual(fixture[name].get('tmpfs'), PRODUCTION['services'][name]['tmpfs'])
                    self.assertTrue(fixture[name].get('tmpfs'), 'Production scratch must not become a writable layer')
            self.assertEqual(fixture['source-preparation-worker']['mem_limit'], '1536m')
            self.assertEqual(fixture['ingestion-worker']['mem_limit'], '1536m')
            self.assertEqual(fixture['evidence-worker']['mem_limit'], '768m')


if __name__ == '__main__':
    unittest.main()
