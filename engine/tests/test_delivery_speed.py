import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rockingest_engine import delivery


class Response:
    status_code = 200
    is_success = True
    headers = {'content-type': 'application/json'}

    def __init__(self, body):
        self.body = body
        self.content = json.dumps(body).encode()

    def json(self):
        return self.body


class Server:
    def __init__(self, size, sha):
        self.size, self.sha, self.offset, self.posts, self.puts = size, sha, 0, 0, 0

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def progress(self):
        complete = self.offset >= self.size
        receipt = None
        return {'offset': self.offset, 'complete': complete, 'receipt': receipt}

    def post(self, url, **_):
        self.posts += 1
        if url.endswith('/complete'):
            unsigned = {'sourceDocumentId': 'v', 'sha256': self.sha, 'sizeBytes': self.size, 'objectKey': f'source-copies/objects/{self.sha}'}
            return Response({**unsigned, 'receiptSha256': delivery.digest(unsigned)})
        return Response(self.progress())

    def put(self, url, content=b'', **_):
        self.puts += 1
        self.offset += len(content)
        return Response(self.progress())


class SourceCopy(unittest.TestCase):
    def run_copy(self, size, server=None, clock=None):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'file'
            source.write_bytes(b'x' * size)
            sha = hashlib.sha256(source.read_bytes()).hexdigest()
            token = Path(folder) / 'token'
            token.write_text('t')
            server = server or Server(size, sha)
            server.sha = sha
            patches = [patch.object(delivery.blobs, 'path', return_value=source), patch.object(delivery.httpx, 'Client', return_value=server),
                       patch.dict(os.environ, {'ROCKDB_SOURCE_COPY_ORIGIN': 'http://x', 'ROCKDB_SOURCE_COPY_TOKEN_FILE': str(token)})]
            if clock:
                patches.append(patch.object(delivery.time, 'monotonic', side_effect=clock))
            for item in patches:
                item.start()
            try:
                return delivery.source_copy({'id': 'v', 'sha256': sha, 'original_blob': 'b'}), server
            finally:
                for item in patches:
                    item.stop()

    def test_a_whole_file_is_copied_in_one_turn(self):
        receipt, server = self.run_copy(3 * 1048576 + 5)
        self.assertEqual(server.puts, 4)
        self.assertEqual(receipt['sizeBytes'], 3 * 1048576 + 5)

    def test_a_very_large_file_gives_up_the_queue_and_resumes_where_it_stopped(self):
        size = 3 * 1048576
        server = Server(size, '')
        times = iter([0.0, 1.0, 1000.0, 1000.0, 1000.0])
        receipt, server = self.run_copy(size, server, lambda: next(times))
        self.assertIsNone(receipt)
        self.assertEqual(server.puts, 2)
        self.assertEqual(server.offset, 2 * 1048576)
        receipt, server = self.run_copy(size, server)
        self.assertEqual(server.offset, size)
        self.assertIsNotNone(receipt)


class Retries(unittest.TestCase):
    def test_an_out_of_order_batch_retries_in_seconds_not_an_hour(self):
        self.assertEqual(delivery.retry_delay('fact_predecessor_missing', 0), 10)
        self.assertEqual([delivery.retry_delay('fact_predecessor_missing', a) for a in (1, 2)], [20, 40])
        # Waiting behind a stuck predecessor is not polled every two minutes forever.
        self.assertEqual(delivery.retry_delay('fact_predecessor_missing', 50), delivery.PREDECESSOR_RETRY_MAX_SECONDS)
        self.assertLess(delivery.PREDECESSOR_RETRY_MAX_SECONDS, 3600)

    def test_a_revision_conflict_is_named_and_not_polled(self):
        class Response:
            status_code = 409
            content = b'{"error":"fact_revision_conflict"}'
            headers = {'content-type': 'application/json'}
            def json(self): return {'error': 'fact_revision_conflict'}
        with self.assertRaisesRegex(RuntimeError, '^fact_revision_conflict$'):
            delivery.checked_json(Response())
        self.assertEqual(delivery.retry_delay('fact_revision_conflict', 3), delivery.CONFLICT_RETRY_SECONDS)
        Response.content = b'{"error":"DELIVERY_CONFLICT"}'
        Response.json = lambda self: {'error': 'DELIVERY_CONFLICT'}
        with self.assertRaisesRegex(RuntimeError, '^delivery_conflict$'):
            delivery.checked_json(Response())
        self.assertEqual(delivery.retry_delay('delivery_conflict', 0), delivery.CONFLICT_RETRY_SECONDS)

    def test_a_real_outage_still_backs_off(self):
        self.assertEqual(delivery.retry_delay('delivery_service_unavailable', 9), 300)
