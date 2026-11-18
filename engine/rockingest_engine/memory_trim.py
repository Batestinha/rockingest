"""Give a long-lived worker's freed heap back to the operating system.

A provider call decodes images, writes attachments and reads up to 16 MiB of
client output. glibc serves such buffers from the main heap once its dynamic
mmap threshold has risen, and a few live objects above them keep the heap from
shrinking. The inference workers' Python heap therefore only grew: 520-560 MB
of [heap] after half an hour on 2026-11-18, which with the CLI child pushed the
containers past their 1 GiB limit and killed them (no model call for three hours).

The workers also run with fixed MALLOC_MMAP_THRESHOLD_/MALLOC_TRIM_THRESHOLD_
(ops/production/compose.engine.yaml); trimming after each call returns what
fragmentation still holds. Neither changes any result.
"""
import ctypes
import ctypes.util

_libc = None
_unavailable = False


def trim():
    """Best effort; a C library without malloc_trim (musl) is simply skipped."""
    global _libc, _unavailable
    if _unavailable:
        return False
    try:
        if _libc is None:
            _libc = ctypes.CDLL(ctypes.util.find_library('c') or 'libc.so.6')
        _libc.malloc_trim(0)
        return True
    except (OSError, AttributeError):
        _unavailable = True
        return False
