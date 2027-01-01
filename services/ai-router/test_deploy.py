from pathlib import Path
import importlib.util
import subprocess
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('release',Path(__file__).resolve().parents[2]/'ops/direct-release/deploy.py')
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class Guard(unittest.TestCase):
    def test_build_only_with_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            profile=Path(tmp)/'host.json'
            profile.write_text('{}')
            with patch.dict('os.environ',{'TOPOMARE_BUILD_PROFILE':str(profile)}), \
                 patch.object(release,'image_identity',side_effect=[subprocess.CalledProcessError(1,'inspect'),{}]), \
                 patch.object(release,'run') as run:
                release.build_role('ai-router','a'*40,Path(tmp),Path(tmp)/'source','topomare-guarded')
            command=run.call_args.args
            self.assertEqual(command[0],'/usr/local/libexec/topomare-guarded-build')
            self.assertEqual(command[command.index('--expected-growth-gib')+1],'3')
            self.assertEqual(command[command.index('--wait')+1],'300')
            self.assertEqual(command[command.index('--builder')+1],'topomare-guarded')
            self.assertEqual(command[command.index('--tag')+1],'rockingest-direct/ai-router:'+'a'*40)
            self.assertNotIn('--build-context',command)
            self.assertEqual(command[-2: ],('services/ai-router/Dockerfile','.'))
