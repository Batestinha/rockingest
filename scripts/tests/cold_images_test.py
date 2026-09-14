import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location('cold', Path(__file__).resolve().parents[2] / 'ops/local-release/cold-images.py')
cold = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cold)

@unittest.skipUnless(os.getuid() == 0, 'isolated root fixtures required')
class ColdImagesTest(unittest.TestCase):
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
