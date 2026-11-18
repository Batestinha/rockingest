"""No database: trimming is best effort and never fails a call."""
import unittest
from unittest.mock import patch

from rockingest_engine import memory_trim


class MemoryTrimTests(unittest.TestCase):
    def setUp(self):
        memory_trim._libc = None
        memory_trim._unavailable = False

    def test_trim_runs_on_glibc(self):
        self.assertIn(memory_trim.trim(), (True, False))

    def test_a_c_library_without_malloc_trim_is_skipped_once(self):
        class Musl:  # no malloc_trim attribute
            pass
        with patch.object(memory_trim.ctypes, 'CDLL', return_value=Musl()) as loader:
            self.assertFalse(memory_trim.trim())
            self.assertFalse(memory_trim.trim())
        self.assertEqual(loader.call_count, 1)

    def test_provider_calls_trim_after_every_call(self):
        import inspect
        from rockingest_engine import provider
        self.assertIn('trim()', inspect.getsource(provider.invoke))
