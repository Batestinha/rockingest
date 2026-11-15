"""The climb seal endpoint runs its proof off the event loop; isolated PostgreSQL only."""
import os
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from rockingest_engine import api


class ClimbSealEndpointTests(unittest.TestCase):
    def test_invalid_seal_request_is_refused_by_the_threaded_proof(self):
        with tempfile.NamedTemporaryFile('w', suffix='.token') as token:
            token.write('synthetic-engine-token'); token.flush()
            with patch.dict(os.environ, {'ENGINE_TOKEN_FILE': token.name}), TestClient(api.app) as client:
                response = client.post('/climb-seal', json={'schemaVersion': 9},
                                       headers={'x-engine-token': 'synthetic-engine-token'})
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(response.json(), {'error': 'invalid_climb_seal_request'})
