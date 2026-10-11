"""Portable SHA-256 block state, computed by the image's OpenSSL 3 runtime.

hashlib deliberately exposes no serializable state. OpenSSL's public SHA256_CTX
ABI does; retain only its eight chaining words and byte count at block boundaries,
never native memory, pointers, or pickle. EVP cannot import/export this state.
The pinned Linux images qualify this compatibility ABI against hashlib at startup.
https://github.com/openssl/openssl/blob/openssl-3.0/include/openssl/sha.h
"""
from __future__ import annotations

import ctypes as c
import hashlib
from functools import lru_cache
from typing import Any


class _Context(c.Structure):
    _fields_ = [('h', c.c_uint * 8), ('Nl', c.c_uint), ('Nh', c.c_uint),
                ('data', c.c_uint * 16), ('num', c.c_uint), ('md_len', c.c_uint)]


def _checked(result: int) -> None:
    if result != 1:
        raise RuntimeError('OpenSSL source hash computation failed')


@lru_cache(maxsize=1)
def _library():
    if c.sizeof(c.c_uint) != 4 or c.sizeof(_Context) != 112:
        raise RuntimeError('Unsupported source hash ABI')
    library = c.CDLL('libcrypto.so.3')
    library.SHA256_Init.argtypes = [c.POINTER(_Context)]
    library.SHA256_Update.argtypes = [c.POINTER(_Context), c.c_void_p, c.c_size_t]
    library.SHA256_Final.argtypes = [c.c_void_p, c.POINTER(_Context)]
    for function in (library.SHA256_Init, library.SHA256_Update, library.SHA256_Final):
        function.restype = c.c_int
    # Exercise the exact field layout, a restored block state, and a partial tail.
    prefix, tail = bytes(range(256)), b'qualified source hash\x00tail'
    context = _Context()
    _checked(library.SHA256_Init(c.byref(context)))
    _checked(library.SHA256_Update(c.byref(context), prefix, len(prefix)))
    if (context.Nl, context.Nh, context.num, context.md_len) != (2048, 0, 0, 32):
        raise RuntimeError('Source hash ABI qualification failed')
    restored = _Context()
    _checked(library.SHA256_Init(c.byref(restored)))
    restored.h[:] = context.h[:]
    restored.Nl = context.Nl
    _checked(library.SHA256_Update(c.byref(restored), tail, len(tail)))
    digest = c.create_string_buffer(32)
    _checked(library.SHA256_Final(digest, c.byref(restored)))
    if digest.raw != hashlib.sha256(prefix + tail).digest():
        raise RuntimeError('Source hash resume qualification failed')
    return library


class ResumableSha256:
    def __init__(self, state: Any = None):
        self._library = _library()
        self._context = _Context()
        _checked(self._library.SHA256_Init(c.byref(self._context)))
        self.byte_count = 0
        if state is not None:
            if not isinstance(state, dict) or set(state) != {'algorithm', 'byteCount', 'words'}:
                raise ValueError('Invalid source hash state')
            count, words = state['byteCount'], state['words']
            if (state['algorithm'] != 'sha256-block-state-v1' or type(count) is not int
                    or not 0 < count < 2**61 or count % 64 or not isinstance(words, list)
                    or len(words) != 8 or any(type(word) is not int or not 0 <= word < 2**32 for word in words)):
                raise ValueError('Invalid source hash state')
            self._context.h[:] = words
            self._context.Nl = (count * 8) & 0xffffffff
            self._context.Nh = (count * 8) >> 32
            self.byte_count = count

    def update(self, data: bytes) -> None:
        if not isinstance(data, bytes) or self.byte_count + len(data) >= 2**61:
            raise ValueError('Invalid source hash input')
        _checked(self._library.SHA256_Update(c.byref(self._context), data, len(data)))
        self.byte_count += len(data)

    def state(self) -> dict:
        if not self.byte_count or self._context.num != 0:
            raise ValueError('Source hash checkpoints require complete SHA-256 blocks')
        return {'algorithm': 'sha256-block-state-v1', 'byteCount': self.byte_count,
                'words': list(self._context.h)}

    def hexdigest(self) -> str:
        # Finalization must not destroy the resumable state.
        context = _Context.from_buffer_copy(self._context)
        digest = c.create_string_buffer(32)
        _checked(self._library.SHA256_Final(digest, c.byref(context)))
        return digest.raw.hex()
