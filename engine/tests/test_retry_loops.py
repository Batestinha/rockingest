"""Failures that retrying cannot fix settle or wait with a reason instead of failing every hour (2026-11-12)."""
import os
import tempfile
import unittest
from unittest import mock

import httpx

from rockingest_engine import capture, linked_maps


class Client:
    def __init__(self, error):
        self.error = error

    def stream(self, method, url):
        raise self.error

    def close(self):
        pass


class RetryLoopTests(unittest.TestCase):
    def test_an_untrusted_certificate_waits_a_day_with_its_reason(self):
        error = httpx.ConnectError('[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get local issuer certificate')
        with self.assertRaises(capture.CaptureError) as raised:
            capture.fetch('https://example.org/', client=Client(error), validate=lambda url: url)
        self.assertEqual((raised.exception.code, raised.exception.retry_after), ('website_tls_untrusted', 86400))
        # Other connection failures keep their usual handling.
        with self.assertRaises(httpx.ConnectError):
            capture.fetch('https://example.org/', client=Client(httpx.ConnectError('connection refused')), validate=lambda url: url)

    def test_a_web_source_archive_is_never_read_as_a_pdf(self):
        # Cabo da Roca's linked-map reading opened its captured web archive as a PDF: 584 failed attempts.
        with tempfile.NamedTemporaryFile(suffix='.zip', delete=False) as handle:
            handle.write(b'PK\x03\x04 a captured web archive')

        class Result:
            def __init__(self, one, many): self.one, self.many = one, many
            def fetchone(self): return self.one
            def fetchall(self): return self.many

        class Db:
            def __enter__(self): return self
            def __exit__(self, *exc): return False
            def execute(self, sql, args=()):
                return Result({'original_blob': 'archive'}, []) if 'original_blob' in sql else Result(None, [])

        try:
            with mock.patch('rockingest_engine.db.connect', return_value=Db()), \
                 mock.patch('rockingest_engine.blobs.path', return_value=handle.name), \
                 mock.patch.object(linked_maps, 'document_links', side_effect=AssertionError('opened as a PDF')):
                self.assertEqual(linked_maps.perform({'version_id': 'v'}, {}), {'maps': [], 'spots': []})
        finally:
            os.unlink(handle.name)

if __name__ == '__main__':
    unittest.main()
