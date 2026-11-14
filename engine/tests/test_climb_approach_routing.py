import copy
import json
import os
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import jsonschema
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from rockingest_engine import climb_approach_routing as routing
from rockingest_engine.climb_preparation import schema
from rockingest_engine.fact_revisions import wire_digest


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class ApproachRoutingTests(unittest.TestCase):
    def setUp(self):
        url = urlsplit(os.environ['ENGINE_DATABASE_URL'])
        self.assertIn(url.hostname, ('localhost', '127.0.0.1', 'database-test'))
        self.assertEqual(url.path, '/rockingest_test')
        self.db = psycopg.connect(os.environ['ENGINE_DATABASE_URL'], row_factory=dict_row)
        self.addCleanup(self.db.close)
        self.db.execute("SET statement_timeout='5s'")
        self.db.execute('''CREATE TEMP TABLE units(id uuid PRIMARY KEY,version_id uuid,kind text,input_key text,
            input jsonb,receipt jsonb,completed_at timestamptz,error_code text,retry_at timestamptz)''')
        self.version = {'id': str(uuid4()), 'source_id': str(uuid4())}
        def record(kind, **fields):
            return {'id': str(uuid4()), 'fields': {'kind': kind, **fields},
                    'aliases': [], 'evidenceIds': [str(uuid4())], 'replaces': []}
        self.sector = record('SECTOR', spatial={'footprint': {'type': 'Polygon', 'coordinates': [[[0, 0], [1, 0], [1, 1], [0, 0]]]}})
        self.parking = record('PARKING', spatial={'point': {'type': 'Point', 'coordinates': [-.001, 0]}})
        self.segment = record('PATH_SEGMENT', line={'type': 'LineString', 'coordinates': [[-.001, 0], [-.0001, 0]]})
        self.approach = record('APPROACH', sectorId=self.sector['id'], parkingId=self.parking['id'], segmentIds=[self.segment['id']])
        self.candidate = {'id': str(uuid4()), 'records': [self.sector, self.parking, self.segment, self.approach],
            'dependencySha256': 'a'*64, 'errors': [], 'access': {'sectorId': self.sector['id'],
                'routing': {self.approach['id']: [-.0001, 0]}, 'distances': {self.approach['id']: {'metres': 100, 'basis': 'GEOMETRY'}},
                'complete': False, 'missing': ['sector_border']}}

    def test_neighbours_share_one_calculation_and_remain_pending_until_its_receipt(self):
        first, neighbour = copy.deepcopy(self.candidate), copy.deepcopy(self.candidate)
        neighbour['id'] = str(uuid4())
        routing.prepare(self.db, self.version, first)
        routing.prepare(self.db, self.version, neighbour)
        self.assertEqual(self.db.execute('SELECT count(*) n FROM units').fetchone()['n'], 1)
        self.assertEqual(first['errors'], ['approach_routing_pending:'+self.approach['id']])
        self.assertEqual(neighbour['errors'], first['errors'])
        self.assertFalse(first['access']['complete'])
        self.assertEqual(first['records'], self.candidate['records'])

    def receipt(self, reaches=True):
        routing.prepare(self.db, self.version, copy.deepcopy(self.candidate))
        unit = self.db.execute('SELECT * FROM units').fetchone()
        extension = {'id': str(uuid4()), 'fields': {'kind': 'PATH_SEGMENT', 'generated': True,
                     'line': {'type': 'LineString', 'coordinates': [[-.0001, 0], [0, 0]]}}} if reaches else None
        fields = {**self.approach['fields'], 'segmentIds': self.approach['fields']['segmentIds']+([extension['id']] if extension else []),
                  'approachTerminal': {'outcome': 'EXTENDED' if reaches else 'UNREACHED'}}
        result = {'approach': {'id': self.approach['id'], 'fields': fields}, 'extension': extension,
            'distance': {'metres': 120 if reaches else 100, 'basis': 'GEOMETRY'}, 'reaches': reaches,
            'unassessedContinuation': reaches, 'proofSha256': 'b'*64, 'network': None, 'recipe': routing.RECIPE}
        receipt = {'recipe': routing.RECIPE, 'dependencySha256': unit['input_key'], 'proofBlob': 'c'*64,
                   'resultSha256': wire_digest(result), 'result': result}
        self.db.execute('UPDATE units SET receipt=%s WHERE id=%s', (Jsonb(receipt), unit['id']))
        return unit, receipt

    def test_calculated_extension_precedes_measurement_and_binds_the_delivery_dependency(self):
        unit, receipt = self.receipt()
        original = copy.deepcopy(self.candidate)
        routing.prepare(self.db, self.version, self.candidate)
        self.assertEqual(self.candidate['records'][2], original['records'][2], 'Original segment remains immutable')
        self.assertEqual(self.candidate['records'][-1]['id'], receipt['result']['extension']['id'])
        self.assertTrue(self.candidate['access']['complete'])
        self.assertEqual(self.candidate['access']['distances'][self.approach['id']]['metres'], 120)
        self.assertNotEqual(self.candidate['dependencySha256'], original['dependencySha256'])
        self.assertEqual(self.candidate['approachRouting'][0]['assessmentId'], str(unit['id']))
        routing.verify_receipts(self.db, self.version['id'], self.candidate)
        replay = copy.deepcopy(original)
        routing.prepare(self.db, self.version, replay)
        self.assertEqual(replay, self.candidate, 'Replay uses one immutable calculation, not fresh proof timestamps')
        self.db.execute("UPDATE units SET receipt=jsonb_set(receipt,'{result,reaches}','false')")
        with self.assertRaisesRegex(ValueError, 'calculation_changed'):
            routing.verify_receipts(self.db, self.version['id'], self.candidate)

    def test_no_path_remains_incomplete_and_a_changed_border_gets_new_work(self):
        self.receipt(reaches=False)
        changed = copy.deepcopy(self.candidate)
        routing.prepare(self.db, self.version, self.candidate)
        self.assertFalse(self.candidate['access']['complete'])
        self.assertEqual(self.candidate['access']['missing'], ['sector_border'])
        self.assertEqual(len(self.candidate['records']), 4)
        changed['records'][0]['fields']['spatial']['footprint']['coordinates'][0][1] = [2, 0]
        routing.prepare(self.db, self.version, changed)
        self.assertIn('approach_routing_pending:'+self.approach['id'], changed['errors'])
        self.assertEqual(self.db.execute('SELECT count(*) n FROM units').fetchone()['n'], 2)


class ApproachEvidenceTransportTests(unittest.TestCase):
    def test_unavailable_and_oversized_evidence_never_become_empty_network_success(self):
        client = httpx.Client
        with patch.dict(os.environ, {'ROCKDB_APPROVED_DELIVERY_ORIGIN': 'https://owner.invalid'}), \
                patch.object(routing, 'token', return_value='synthetic-test-token'):
            for response in (httpx.Response(503), httpx.Response(200, content=b'x'*101)):
                with patch.object(routing.httpx, 'Client', side_effect=lambda **kwargs: client(
                        transport=httpx.MockTransport(lambda request: response), **kwargs)), \
                        patch.object(routing, 'MAX_PROOF_BYTES', 100):
                    with self.assertRaises((RuntimeError, ValueError)):
                        routing.fetch_proof(str(uuid4()), {'requestId': str(uuid4()), 'point': [0, 0]})

    def test_geographic_continuation_does_not_invent_terrain_ratings(self):
        evidence = str(uuid4())
        result = {'verified': True, 'steepness': {'rating': 'GENTLE', 'reason': 'Printed source section', 'evidenceIds': [evidence]},
                  'exposure': {'rating': 'LOW', 'reason': 'Printed source section', 'evidenceIds': [evidence]}}
        jsonschema.validate(result, schema([evidence]))
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate(result, schema([evidence], True))
        for key in ('steepness', 'exposure'):
            result[key]['rating'] = 'UNKNOWN'
            result[key]['reason'] = 'Source section described; continuation has no terrain survey'
        jsonschema.validate(result, schema([evidence], True))


if __name__ == '__main__':
    unittest.main()
