import hashlib
import json
import unittest

from climbing_ingest_worker.resumable_sha256 import ResumableSha256


class ResumableSha256Test(unittest.TestCase):
    def test_matches_hashlib_across_block_and_padding_boundaries(self):
        for size in (0, 1, 55, 56, 63, 64, 65, 127, 128, 129, 1024 * 1024 + 37):
            with self.subTest(size=size):
                data = (bytes(range(256)) * (size // 256 + 1))[:size]
                digest = ResumableSha256()
                prefix = size // 64 * 64
                if prefix:
                    digest.update(data[:prefix])
                    digest = ResumableSha256(json.loads(json.dumps(digest.state())))
                digest.update(data[prefix:])
                self.assertEqual(digest.hexdigest(), hashlib.sha256(data).hexdigest())
                self.assertEqual(digest.hexdigest(), hashlib.sha256(data).hexdigest())

    def test_resume_handles_bit_counter_overflow_without_buffering_source(self):
        chunk = bytes(range(256)) * 4096
        expected, digest = hashlib.sha256(), ResumableSha256()
        for index in range(514):
            expected.update(chunk)
            digest.update(chunk)
            if index in (510, 511, 512):
                digest = ResumableSha256(digest.state())
        self.assertEqual(digest.hexdigest(), expected.hexdigest())

    def test_state_rejects_unaligned_or_unbounded_native_fields(self):
        digest = ResumableSha256()
        digest.update(b'x' * 64)
        state = digest.state()
        for key, value in [('byteCount', -64), ('byteCount', True), ('byteCount', 63),
                           ('byteCount', 2**61), ('words', [2**32] * 8),
                           ('words', [True] * 8), ('words', [0] * 9), ('algorithm', 'pickle')]:
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                ResumableSha256({**state, key: value})
        digest.update(b'partial')
        with self.assertRaisesRegex(ValueError, 'complete SHA-256 blocks'):
            digest.state()
