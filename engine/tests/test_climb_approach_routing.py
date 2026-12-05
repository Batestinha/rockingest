import copy
import json
import os
import subprocess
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
    """Rules 5: every delivered PATH_SEGMENT is compared (TRACE) or routed (ROUTE) before access is measured."""
    def setUp(self):
        url = urlsplit(os.environ['ENGINE_DATABASE_URL'])
        self.assertIn(url.hostname, ('localhost', '127.0.0.1', 'database-test'))
        self.assertEqual(url.path, '/rockingest_test')
        self.db = psycopg.connect(os.environ['ENGINE_DATABASE_URL'], row_factory=dict_row)
        self.addCleanup(self.db.close)
        self.db.execute("SET statement_timeout='5s'")
        self.db.execute('''CREATE TEMP TABLE units(id uuid PRIMARY KEY,version_id uuid,kind text,input_key text,
            input jsonb,receipt jsonb,completed_at timestamptz,error_code text,retry_at timestamptz,UNIQUE(version_id,kind,input_key))''')
        self.version = {'id': str(uuid4()), 'source_id': str(uuid4())}
        def record(kind, **fields):
            return {'id': str(uuid4()), 'fields': {'kind': kind, **fields},
                    'aliases': [], 'evidenceIds': [str(uuid4())], 'replaces': []}
        source = {'sourceId': self.version['source_id'], 'edition': str(uuid4()), 'kind': 'GUIDEBOOK',
                  'permission': 'UNKNOWN', 'recordedAt': '2026-11-14T00:00:00Z'}
        def section(coordinates, segment_id, classification='UNVERIFIED'):
            return {'mode': 'FREE', 'coordinates': coordinates, 'backing': 'ROCKDEV', 'path': {'schemaVersion': 1,
                    'segmentId': segment_id, 'revision': 1, 'classification': classification, 'sources': [source],
                    'evidence': {'method': 'UNKNOWN', 'notes': 'evidence', 'photoIds': []}, 'attributes': {}, 'derivedFrom': []}}
        self.section = section
        self.sector = record('SECTOR', spatial={'footprint': {'type': 'Polygon', 'coordinates': [[[0, 0], [1, 0], [1, 1], [0, 0]]]}})
        self.parking = record('PARKING', spatial={'point': {'type': 'Point', 'coordinates': [-.001, 0]}})
        self.guide = record('PATH_SEGMENT', line={'type': 'LineString', 'coordinates': [[-.001, 0], [-.0005, .0001], [-.0001, 0]]})
        self.guide['fields']['pathSections'] = [section(self.guide['fields']['line']['coordinates'], self.guide['id'])]
        self.gap = record('PATH_SEGMENT', generated=True, line={'type': 'LineString', 'coordinates': [[-.0001, 0], [0, 0]]})
        self.gap['fields']['pathSections'] = [section([[-.0001, 0], [0, 0]], self.gap['id'], 'ESTIMATED_CONNECTOR')]
        self.approach = record('APPROACH', sectorId=self.sector['id'], parkingId=self.parking['id'],
                               segmentIds=[self.guide['id'], self.gap['id']])
        self.candidate = {'_foreground': True, 'id': str(uuid4()), 'records': [self.sector, self.parking, self.guide, self.gap, self.approach],
            'dependencySha256': 'a'*64, 'errors': [], 'access': {'sectorId': self.sector['id'], 'routing': {},
                'distances': {self.approach['id']: {'metres': 100, 'basis': 'ESTIMATED_GEOMETRY'}}, 'complete': True, 'missing': []}}
        self.measured = []
        def compiler(operation, value):
            self.assertEqual(operation, 'recomputeAccess')
            self.measured.append(copy.deepcopy(value))
            return {'sectorId': value['sectorId'], 'routing': {}, 'complete': True, 'missing': [], 'measured': True,
                    'distances': {self.approach['id']: {'metres': 130, 'basis': 'GEOMETRY'}}}
        patcher = patch('rockingest_engine.climb_assembly.compiler', side_effect=compiler)
        patcher.start()
        self.addCleanup(patcher.stop)

    def units(self, operation=None):
        return self.db.execute("SELECT * FROM units WHERE %s::text IS NULL OR input->>'operation'=%s ORDER BY input_key",
                               (operation, operation)).fetchall()

    def answer(self, operation, result):
        unit = self.units(operation)[-1]
        receipt = {'recipe': routing.evidence_recipe(operation, unit['input']), 'dependencySha256': unit['input_key'], 'proofBlob': 'c'*64,
                   'resultSha256': wire_digest(result), 'result': result}
        self.db.execute('UPDATE units SET receipt=%s WHERE id=%s', (Jsonb(receipt), unit['id']))
        return unit, receipt

    def comparison(self, unit, mode, outcome, first=0, last=1):
        data = unit['input']
        return {'mode': mode, 'proofSha256': 'b'*64, 'graphSha256': 'd'*64, 'chunkId': data['chunkId'],
                'first': first, 'last': last, 'traceSha256': 'e'*64, 'outcome': outcome}

    def test_neighbours_share_one_trace_and_connectors_wait_for_compared_ends(self):
        first, neighbour = copy.deepcopy(self.candidate), copy.deepcopy(self.candidate)
        neighbour['id'] = str(uuid4())
        routing.prepare(self.db, self.version, first)
        routing.prepare(self.db, self.version, neighbour)
        units = self.units()
        self.assertEqual([u['input']['operation'] for u in units], ['trace'])
        self.assertEqual(units[0]['input']['first'], 0)
        self.assertEqual(units[0]['input']['last'], 2)
        self.assertEqual(first['errors'], ['approach_routing_pending:'+self.guide['id']])
        self.assertEqual(neighbour['errors'], first['errors'])
        self.assertEqual(first['records'], self.candidate['records'])
        self.assertEqual(self.measured, [])

    def test_compared_stretch_and_routed_gap_are_applied_exactly_then_measured(self):
        routing.prepare(self.db, self.version, copy.deepcopy(self.candidate))
        trace_unit = self.units('trace')[0]
        runs = [self.section([[-.001, 0], [-.0005, .0001]], str(uuid4())),
                self.section([[-.0005, .0001], [-.0001, 0]], str(uuid4()))]
        self.answer('trace', {'outcome': 'ALIGNED', 'sections': runs,
                              'comparison': self.comparison(trace_unit, 'TRACE', 'ALIGNED', 0, 2)})
        waiting = copy.deepcopy(self.candidate)
        routing.prepare(self.db, self.version, waiting)
        self.assertEqual(waiting['errors'], ['approach_routing_pending:'+self.gap['id']], 'The gap is routed once its ends are compared')
        route_unit = self.units('route')[0]
        self.assertEqual(route_unit['input']['section']['coordinates'], [[-.0001, 0], [0, 0]])
        walk = [[-.0001, 0], [-.00005, .00002], [0, 0]]
        routed = {**self.section(walk, self.gap['id']), 'backing': 'OSM'}
        self.answer('route', {'outcome': 'ROUTED', 'sections': [routed],
                              'comparison': self.comparison(route_unit, 'ROUTE', 'ROUTED')})
        original = copy.deepcopy(self.candidate)
        routing.prepare(self.db, self.version, self.candidate)
        self.assertEqual(self.candidate['errors'], [])
        guide, gap = self.candidate['records'][2]['fields'], self.candidate['records'][3]['fields']
        self.assertEqual(guide['pathSections'], runs)
        self.assertEqual(guide['line']['coordinates'], [[-.001, 0], [-.0005, .0001], [-.0001, 0]])
        self.assertEqual([c['mode'] for c in guide['traceComparisons']], ['TRACE'])
        self.assertEqual(gap['line']['coordinates'], walk)
        self.assertEqual(gap['traceComparisons'][0]['outcome'], 'ROUTED')
        self.assertTrue(self.candidate['access']['measured'], 'Access is measured over the routed walk')
        self.assertEqual(self.measured[-1]['records'][3]['fields']['line']['coordinates'], walk)
        self.assertEqual({r['assessmentId'] for r in self.candidate['traceReceipts']}, {str(trace_unit['id']), str(route_unit['id'])})
        self.assertNotEqual(self.candidate['dependencySha256'], original['dependencySha256'])
        routing.verify_receipts(self.db, self.version['id'], self.candidate)
        replay = copy.deepcopy(original)
        routing.prepare(self.db, self.version, replay)
        self.assertEqual(replay, self.candidate, 'Replay uses the retained calculations, not fresh proofs')
        self.db.execute("UPDATE units SET receipt=jsonb_set(receipt,'{result,outcome}','\"NO_ROUTE\"') WHERE id=%s", (route_unit['id'],))
        with self.assertRaisesRegex(ValueError, 'approach_routing_receipt_mismatch'):
            routing.prepare(self.db, self.version, copy.deepcopy(original))
        with self.assertRaisesRegex(ValueError, 'calculation_changed'):
            routing.verify_receipts(self.db, self.version['id'], self.candidate)

    def test_opted_route_has_a_distinct_key_and_keeps_all_sections_on_replay(self):
        legacy, changed = copy.deepcopy(self.candidate), copy.deepcopy(self.candidate)
        with patch.dict(os.environ, {'ENGINE_APPROACH_ROUTE_STUBS': 'off'}):
            self.assertTrue(routing.route_connectors(self.db, self.version, legacy)[0])
        old = self.units('route')[0]
        self.assertNotIn('stubs', old['input'])
        with patch.dict(os.environ, {'ENGINE_APPROACH_ROUTE_STUBS': 'on'}):
            self.assertTrue(routing.route_connectors(self.db, self.version, changed)[0])
        new = next(unit for unit in self.units('route') if unit['input'].get('stubs'))
        self.assertNotEqual(new['input_key'], old['input_key'])
        start, end = self.gap['fields']['line']['coordinates']
        snap = [-.00004, .00022]
        sections = [self.section([start, snap], self.gap['id']),
                    self.section([snap, end], self.gap['id'], 'ESTIMATED_CONNECTOR')]
        result = {'outcome': 'ROUTED', 'sections': sections, 'comparison': self.comparison(new, 'ROUTE', 'ROUTED')}
        receipt = {'recipe': routing.ROUTE_STUB_RECIPE, 'dependencySha256': new['input_key'], 'proofBlob': 'c'*64,
                   'resultSha256': wire_digest(result), 'result': result}
        self.db.execute('UPDATE units SET receipt=%s WHERE id=%s', (Jsonb(receipt), new['id']))
        candidate = copy.deepcopy(self.candidate)
        with patch.dict(os.environ, {'ENGINE_APPROACH_ROUTE_STUBS': 'on'}):
            self.assertEqual(routing.route_connectors(self.db, self.version, candidate), (False, set(), True))
        segment = next(record for record in candidate['records'] if record['id'] == self.gap['id'])
        self.assertEqual(segment['fields']['line']['coordinates'], [start, snap, end])
        self.assertEqual(segment['fields']['pathSections'], sections)
        self.assertEqual(candidate['traceReceipts'][0]['assessmentId'], str(new['id']))

        previous_route = self.section([start, end], self.gap['id'])
        previous_route['path']['sources'].append({**previous_route['path']['sources'][0], 'sourceId': 'osm', 'kind': 'OSM'})
        previous = {'records': [{'record': {'id': segment['id'], 'pathSections': [previous_route]}}]}
        changed = copy.deepcopy(candidate)
        routing.pin_physical_revisions(changed, previous)
        changed_segment = next(record for record in changed['records'] if record['id'] == self.gap['id'])
        changed_stub = changed_segment['fields']['pathSections'][-1]
        self.assertEqual([source['kind'] for source in changed_stub['path']['sources']], ['GUIDEBOOK'])

        accepted = copy.deepcopy(sections)
        for number, section in enumerate(accepted, 7):
            section['path']['revision'] = number
        owner = {'records': [{'record': {'id': segment['id'], 'pathSections': accepted}}]}
        routing.pin_physical_revisions(candidate, owner)
        self.assertEqual(segment['fields']['pathSections'], accepted, 'each section keeps its own accepted revision')
        self.assertIsNone(next(unit for unit in self.units('route') if unit['id'] == old['id'])['receipt'])

    def test_a_definite_no_route_keeps_the_straight_estimated_connector(self):
        routing.prepare(self.db, self.version, copy.deepcopy(self.candidate))
        trace_unit = self.units('trace')[0]
        self.answer('trace', {'outcome': 'GUIDEBOOK', 'sections': self.guide['fields']['pathSections'],
                              'comparison': self.comparison(trace_unit, 'TRACE', 'GUIDEBOOK', 0, 2)})
        routing.prepare(self.db, self.version, copy.deepcopy(self.candidate))
        route_unit = self.units('route')[0]
        self.answer('route', {'outcome': 'NO_ROUTE', 'sections': self.gap['fields']['pathSections'],
                              'comparison': self.comparison(route_unit, 'ROUTE', 'NO_ROUTE')})
        routing.prepare(self.db, self.version, self.candidate)
        self.assertEqual(self.candidate['errors'], [])
        gap = self.candidate['records'][3]['fields']
        self.assertEqual(gap['line']['coordinates'], [[-.0001, 0], [0, 0]])
        self.assertEqual(gap['pathSections'][0]['path']['classification'], 'ESTIMATED_CONNECTOR')
        self.assertEqual(self.measured, [], 'Unchanged geometry needs no new measurement')

    def test_outside_coverage_leaves_written_directions_only(self):
        routing.prepare(self.db, self.version, copy.deepcopy(self.candidate))
        self.answer('trace', {'outcome': 'OUTSIDE_COVERAGE', 'proofSha256': 'b'*64})
        routing.prepare(self.db, self.version, self.candidate)
        self.assertEqual(self.units('route'), [], 'A connector of a withheld approach is never routed')
        self.assertEqual(self.candidate['errors'], [])
        self.assertEqual(self.candidate['records'][-1]['fields']['segmentIds'], [])
        self.assertEqual([r['fields']['kind'] for r in self.candidate['records']], ['SECTOR', 'PARKING', 'APPROACH'])
        self.assertTrue(self.candidate['access']['measured'])
        self.assertEqual(len(self.candidate['traceReceipts']), 1, 'The withholding proof is retained')

    def test_a_v3_recheck_keeps_the_chunks_retained_owner_proof(self):
        """Rule v3 (2.3.0) re-reads the proof an earlier recipe retained: no owner call, no routing wait."""
        from rockingest_engine.db import stable_id
        routing.prepare(self.db, self.version, copy.deepcopy(self.candidate))
        data = self.units('trace')[0]['input']
        self.assertNotIn('retainedProof', data)
        self.db.execute('DELETE FROM units')
        earlier_key = wire_digest(['rocksuite-guide-trace-v2', data])
        earlier_id = stable_id(self.version['id'], 'climb_approach_route', earlier_key)
        self.db.execute('INSERT INTO units(id,version_id,kind,input_key,input,receipt) VALUES(%s,%s,%s,%s,%s,%s)',
            (earlier_id, self.version['id'], 'climb_approach_route', earlier_key, Jsonb(data),
             Jsonb({'recipe': 'rocksuite-guide-trace-v2', 'dependencySha256': earlier_key, 'proofBlob': 'c'*64})))
        candidate = copy.deepcopy(self.candidate)
        routing.prepare(self.db, self.version, candidate)
        key = wire_digest([routing.LEGACY_TRACE_RECIPE, data])
        recheck = next(u for u in self.units('trace') if u['input_key'] == key)
        self.assertEqual(str(recheck['id']), stable_id(self.version['id'], 'climb_approach_route', key), 'the reference is no part of the key')
        self.assertEqual(recheck['input'], {**data, 'retainedProof': {'unitId': str(earlier_id), 'proofBlob': 'c'*64}})
        self.assertEqual(candidate['errors'], ['approach_routing_pending:'+self.guide['id']])

    def test_a_later_recheck_names_the_request_the_retained_proof_was_issued_for(self):
        """v4 re-reading a proof that v3 itself re-read keeps the ORIGINAL request id (the proof is bound to it)."""
        from rockingest_engine.db import stable_id
        routing.prepare(self.db, self.version, copy.deepcopy(self.candidate))
        data = {k: v for k, v in self.units('trace')[0]['input'].items() if k != 'retainedProof'}
        self.db.execute('DELETE FROM units')
        original = str(uuid4())
        v3_key = wire_digest(['rocksuite-guide-trace-v3', data])
        v3_id = stable_id(self.version['id'], 'climb_approach_route', v3_key)
        self.db.execute('INSERT INTO units(id,version_id,kind,input_key,input,receipt) VALUES(%s,%s,%s,%s,%s,%s)',
            (v3_id, self.version['id'], 'climb_approach_route', v3_key,
             Jsonb({**data, 'retainedProof': {'unitId': original, 'proofBlob': 'c'*64}}),
             Jsonb({'recipe': 'rocksuite-guide-trace-v3', 'dependencySha256': v3_key, 'proofBlob': 'c'*64})))
        routing.prepare(self.db, self.version, copy.deepcopy(self.candidate))
        recheck = next(u for u in self.units('trace') if u['input_key'] == wire_digest([routing.LEGACY_TRACE_RECIPE, data]))
        self.assertEqual(recheck['input']['retainedProof'], {'unitId': original, 'proofBlob': 'c'*64})

    def test_rules6_replay_and_current_delivery_have_distinct_shared_immutable_requirements(self):
        from rockingest_engine.climb_assembly import EvidenceChanged
        from rockingest_engine.db import stable_id
        routing.prepare(self.db,self.version,copy.deepcopy(self.candidate))
        legacy=self.units('trace')[0]
        self.assertEqual(legacy['input_key'],wire_digest([routing.LEGACY_TRACE_RECIPE,legacy['input']]))
        old_result={'outcome':'GUIDEBOOK','sections':[legacy['input']['section']],
                    'comparison':self.comparison(legacy,'TRACE','GUIDEBOOK',last=2)}
        _,old_receipt=self.answer('trace',old_result)
        data=legacy['input']
        with patch('rockingest_engine.climb_requirements.unit') as req:
            old_binding,_=routing._proof_unit(self.db,self.version,self.candidate,'trace:'+data['chunkId'],'trace',data)
            self.assertEqual(req.call_args.args[5],data)
            current=dict(self.candidate,_approachCurrent=True)
            self.assertEqual(routing._proof_unit(self.db,self.version,current,'trace:'+data['chunkId'],'trace',data),(None,None))
            self.assertEqual(req.call_args.args[5],{**data,'comparisonRecipe':routing.TRACE_RECIPE})
            fresh=next(u for u in self.units('trace') if u['id']!=legacy['id'])
            self.assertEqual(fresh['input']['retainedProof'],{'unitId':str(legacy['id']),'proofBlob':'c'*64})
            self.assertEqual(str(fresh['id']),stable_id(self.version['id'],'climb_approach_route',wire_digest([routing.TRACE_RECIPE,data])))
            self.assertEqual(routing._proof_unit(self.db,self.version,{**current,'id':str(uuid4())},'trace:'+data['chunkId'],'trace',data),(None,None))
            self.assertEqual(len(self.units('trace')),2)
            result={**old_result,'comparison':{**old_result['comparison'],'gaps':[{'first':0,'last':2,'reason':'OFF_NETWORK'}]}}
            receipt={**old_receipt,'recipe':routing.TRACE_RECIPE,'dependencySha256':fresh['input_key'],
                     'result':result,'resultSha256':wire_digest(result)}
            with patch('rockingest_engine.progress.mark') as mark:
                routing.commit(self.db,fresh,receipt,dispatch=False)
                routing.commit(self.db,fresh,receipt,dispatch=False)
                mark.assert_called_once()
                changed_result={**result,'diagnostic':'different'}
                with self.assertRaisesRegex(ValueError,'approach_routing_receipt_immutable'):
                    routing.commit(self.db,fresh,{**receipt,'result':changed_result,
                        'resultSha256':wire_digest(changed_result)},dispatch=False)
            binding,actual=routing._proof_unit(self.db,self.version,current,'trace:'+data['chunkId'],'trace',data)
            self.assertEqual(actual,receipt)
        with self.assertRaisesRegex(EvidenceChanged,'climb_evidence_changed'):
            routing.assert_current_delivery(self.db,self.version['id'],{'traceReceipts':[old_binding]})
        bound={'traceReceipts':[binding],'records':[{'fields':{'kind':'PATH_SEGMENT',
                'traceComparisons':[result['comparison']]}}]}
        routing.assert_current_delivery(self.db,self.version['id'],bound)
        bound['records'][0]['fields']['traceComparisons']=[old_result['comparison']]
        with self.assertRaisesRegex(EvidenceChanged,'climb_evidence_changed'):
            routing.assert_current_delivery(self.db,self.version['id'],bound)
        self.assertEqual(self.db.execute('SELECT receipt FROM units WHERE id=%s',(legacy['id'],)).fetchone()['receipt'],old_receipt)

    def test_retired_work_fails_without_calling_the_owner(self):
        with patch.object(routing, 'fetch_proof') as fetch:
            for data in ({'sourceId': str(uuid4()), 'point': [0, 0], 'approach': {}},
                         {'operation': 'trace', 'sourceId': str(uuid4()), 'chunkId': str(uuid4()), 'section': {}}):
                with self.assertRaisesRegex(ValueError, 'approach_routing_recipe_retired'):
                    routing.perform({'id': uuid4(), 'input': data, 'input_key': 'f'*64})
            fetch.assert_not_called()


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

    def test_owner_proof_reaches_the_assembler_as_sent_and_each_unit_trims(self):
        for stubs in (False, True):
            with self.subTest(stubs=stubs):
                self.check_owner_proof_transport(stubs)

    def check_owner_proof_transport(self, stubs):
        from rockingest_engine import climb_assembly
        proof = json.dumps({'proofSha256': 'a'*64, 'network': None, 'coordinates': [[1.25, 2.5]]}).encode()
        sent = {}
        def run(args, input, **kwargs):
            sent['input'] = input
            return subprocess.CompletedProcess(args, 0, stdout=b'{"outcome":"NO_ROUTE"}', stderr=b'')
        start, end = [-8.0, 40.0], [-8.0001, 40.0001]
        unit = {'id': uuid4(), 'input_key': 'f'*64, 'input': {'operation': 'route', 'sourceId': str(uuid4()),
                'chunkId': str(uuid4()), 'section': {'mode': 'FREE', 'coordinates': [start, end]}}}
        if stubs:
            unit['input']['stubs'] = True
        with patch.object(climb_assembly.subprocess, 'run', side_effect=run), \
                patch.object(routing, 'fetch_proof', return_value=proof), \
                patch.object(routing.blobs, 'put', return_value='c'*64), \
                patch('rockingest_engine.memory_trim.trim') as trim:
            result = routing.perform(unit)
        self.assertIn(b'"proof":' + proof + b'}}', sent['input'], 'spliced as the owner sent it')
        decoded = json.loads(sent['input'])
        self.assertEqual(decoded['operation'], 'routeConnector')
        self.assertEqual(decoded['input']['proof'], json.loads(proof))
        self.assertEqual(decoded['input']['request']['route'], {'from': start, 'to': end, **({'stubs': True} if stubs else {})})
        self.assertEqual(result['recipe'], routing.ROUTE_STUB_RECIPE if stubs else routing.ROUTE_RECIPE)
        self.assertEqual(result['result'], {'outcome': 'NO_ROUTE'})
        trim.assert_called_once_with()

    def test_a_retained_proof_is_reread_as_issued_and_a_refusal_falls_back_to_a_fresh_one(self):
        from rockingest_engine import climb_assembly
        proof = json.dumps({'proofSha256': 'a'*64, 'issuedAt': '2026-11-19T06:09:01.650Z'}).encode()
        earlier, trace = str(uuid4()), [[-8.0, 40.0], [-8.0001, 40.0001]]
        unit = {'id': uuid4(), 'input_key': 'f'*64, 'input': {'operation': 'trace', 'sourceId': str(uuid4()), 'chunkId': str(uuid4()),
                'first': 0, 'last': 1, 'section': {'mode': 'FREE', 'coordinates': trace},
                'retainedProof': {'unitId': earlier, 'proofBlob': 'c'*64}}}
        unit['input']['comparisonRecipe'] = routing.TRACE_RECIPE
        unit['input_key'] = wire_digest([routing.TRACE_RECIPE, routing.trace_input(unit['input'])])
        sent = []
        def answer(refuse_retained):
            def run(args, input, **kwargs):
                decoded = json.loads(input); sent.append(decoded['input'])
                if refuse_retained and decoded['input'].get('retained'):
                    return subprocess.CompletedProcess(args, 1, stdout=b'', stderr=b'Invalid or expired approach evidence')
                return subprocess.CompletedProcess(args, 0, stdout=b'{"outcome":"ALIGNED"}', stderr=b'')
            return run
        with patch.object(climb_assembly.subprocess, 'run', side_effect=answer(False)), \
                patch.object(routing, 'fetch_proof') as fetch, patch.object(routing.blobs, 'read', return_value=proof) as read, \
                patch.object(routing.blobs, 'put') as put, patch('rockingest_engine.memory_trim.trim'):
            result = routing.perform(unit)
        fetch.assert_not_called(); put.assert_not_called(); read.assert_called_once_with('c'*64)
        self.assertEqual(sent[0]['retained'], True)
        self.assertEqual(sent[0]['comparisonRules'], 7)
        self.assertEqual(sent[0]['request'], {'requestId': earlier, 'point': trace[-1], 'trace': trace}, 'the request the proof was issued for')
        self.assertNotIn('retainedProof', sent[0])
        self.assertEqual((result['recipe'], result['proofBlob'], result['result']), (routing.TRACE_RECIPE, 'c'*64, {'outcome': 'ALIGNED'}))
        sent.clear()
        with patch.object(climb_assembly.subprocess, 'run', side_effect=answer(True)), \
                patch.object(routing, 'fetch_proof', return_value=proof) as fetch, patch.object(routing.blobs, 'read', return_value=proof), \
                patch.object(routing.blobs, 'put', return_value='d'*64), patch('rockingest_engine.memory_trim.trim'):
            result = routing.perform(unit)
        fetch.assert_called_once()
        self.assertEqual(sent[-1]['request']['requestId'], str(unit['id']))
        self.assertNotIn('retained', sent[-1])
        self.assertEqual(result['proofBlob'], 'd'*64)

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


class SectorParkingTests(unittest.TestCase):
    """A sector with a placed parking does not also deliver parkings that have no position."""
    def parking(self, sector, point=None):
        return {'id': str(uuid4()), 'fields': {'kind': 'PARKING', 'sources': [{'sourceId': 's'}], 'sectorIds': [sector],
                'spatial': {'point': {'type': 'Point', 'coordinates': point} if point else None}}}

    def test_unplaced_text_parkings_beside_the_map_parking_are_left_out(self):
        # Praia da Ursa, 2026-11-19: "Parking" and "parque de estacionamento" had no point; the guide map has
        # "Parking Farol Cabo Roca".
        placed, text1, text2 = self.parking('ursa', [-9.4967643, 38.781799]), self.parking('ursa'), self.parking('ursa')
        approach = {'id': 'a', 'fields': {'kind': 'APPROACH', 'parkingId': text1['id'], 'sectorIds': ['ursa'], 'spatial': {}}}
        other = self.parking('adraga')
        candidate = {'records': [placed, text1, text2, approach, other], 'errors': []}
        self.assertEqual(routing.suppress_unplaced_parkings(candidate), {text1['id'], text2['id']})
        self.assertEqual([r['id'] for r in candidate['records']], [placed['id'], 'a', other['id']])
        self.assertIsNone(approach['fields']['parkingId'])
        # A sector whose only parking is unplaced keeps it: the access gate holds it, and recovery can still place it.
        self.assertIn(other['id'], [r['id'] for r in candidate['records']])

    def test_nothing_changes_without_a_placed_parking(self):
        candidate = {'records': [self.parking('s'), self.parking('s')], 'errors': []}
        self.assertEqual(routing.suppress_unplaced_parkings(candidate), set())
        self.assertEqual(len(candidate['records']), 2)

    def test_a_sector_with_a_placed_parking_needs_no_road_estimate(self):
        placed, text = self.parking('ursa', [-9.49, 38.78]), self.parking('ursa')
        sector = {'id': 'ursa', 'fields': {'kind': 'SECTOR', 'spatial': {'point': {'type': 'Point', 'coordinates': [-9.5, 38.78]}}}}
        candidate = {'records': [placed, text, sector], 'errors': []}
        with patch.object(routing, '_proof_unit', side_effect=AssertionError('no estimate expected')):
            self.assertFalse(routing.estimate_parkings(None, {'source_id': 's'}, candidate))


class ParkingRoadCheckTests(unittest.TestCase):
    """User 2026-11-19, Monte Rodel "Place P2", 50 m into the forest: "you're expect to drive thru 50 meters of forest
    to park. this is obviously non sensical and can be detected". A parking is on or beside a mapped road or path."""
    P2 = [-9.415322, 38.7806791]

    def setUp(self):
        self.version = {'id': str(uuid4()), 'source_id': str(uuid4())}

    def parking(self, sector='rodel', point=P2, **extra):
        return {'id': str(uuid4()), 'evidenceIds': [str(uuid4())], **extra, 'fields': {
            'kind': 'PARKING', 'name': 'Place P2', 'sources': [{'sourceId': 's'}], 'sectorIds': [sector],
            'spatial': {'point': {'type': 'Point', 'coordinates': list(point)} if point else None, 'footprint': None,
                        'precision': 'SKETCH', 'horizontalUncertaintyMetres': 40, 'evidenceIds': []}}}

    def candidate(self, *records):
        return {'records': list(records), 'errors': [], 'dependencySha256': 'a'*64}

    def check(self, candidate, answers):
        """check_parkings with each parking's owner proof answered by answers[parking id] (None: still pending)."""
        asked = []
        def unit(db, version, cand, resource, operation, data):
            self.assertEqual((operation, resource), ('parking_check', 'parking-check:'+data['parkingId']))
            asked.append(data)
            result = answers[data['parkingId']]
            if result is None:
                return None, None
            return {'assessmentId': str(uuid4()), 'dependencySha256': 'k', 'resultSha256': wire_digest(result)}, {'result': result}
        with patch.object(routing, '_proof_unit', side_effect=unit):
            return routing.check_parkings(None, self.version, candidate), asked

    def test_a_parking_beside_a_road_or_path_stays_where_the_source_put_it(self):
        parking = self.parking()
        before = copy.deepcopy(parking)
        candidate = self.candidate(parking)
        (pending, revised), asked = self.check(candidate, {parking['id']: {
            'covered': True, 'way': {'metres': 4.2, 'highway': 'path'}, 'road': None}})
        self.assertEqual((pending, revised), (False, []))
        self.assertEqual(parking, before)
        self.assertEqual(asked, [{'operation': 'parking_check', 'sourceId': self.version['source_id'], 'parkingId': parking['id'],
                                  'point': self.P2, 'reviseMetres': routing.PARKING_REVISE_METRES}])
        self.assertEqual(candidate['parkingChecks'][0]['outcome'], 'ON_WAY')
        # A parking left as it is changes nothing the climb holds: no re-delivery from the check alone.
        self.assertEqual(candidate['dependencySha256'], 'a'*64)
        self.assertNotIn('traceReceipts', candidate)

    def test_a_parking_in_the_forest_moves_onto_the_nearest_road(self):
        parking = self.parking()
        candidate = self.candidate(parking)
        road = [-9.4149, 38.7801]
        (pending, revised), _ = self.check(candidate, {parking['id']: {
            'covered': True, 'way': {'metres': 50.0, 'highway': 'path'}, 'road': {'point': road, 'metres': 62.4, 'highway': 'unclassified'}}})
        self.assertEqual((pending, revised), (False, [parking['id']]))
        spatial = parking['fields']['spatial']
        self.assertEqual(spatial['point'], {'type': 'Point', 'coordinates': road})
        self.assertEqual((spatial['precision'], spatial['horizontalUncertaintyMetres']), ('APPROXIMATE', 62))
        self.assertEqual(parking['fields']['parkingEstimate'], {'basis': 'NEARBY_ROAD', 'evidenceIds': parking['evidenceIds']})
        self.assertEqual(candidate['parkingChecks'][0], {'parkingId': parking['id'], 'outcome': 'MOVED_TO_ROAD',
                                                          'point': self.P2, 'wayMetres': 50.0, 'roadMetres': 62.4})
        self.assertNotEqual(candidate['dependencySha256'], 'a'*64)
        self.assertEqual(len(candidate['traceReceipts']), 1)

    def test_with_no_clear_road_it_is_unplaced_and_the_sectors_placed_parking_serves(self):
        p1, p2 = self.parking(point=[-9.4195, 38.778389]), self.parking()
        approach = {'id': 'a', 'fields': {'kind': 'APPROACH', 'parkingId': p2['id'], 'sectorIds': ['rodel'], 'spatial': {}}}
        candidate = self.candidate(p1, p2, approach)
        (pending, revised), _ = self.check(candidate, {
            p1['id']: {'covered': True, 'way': {'metres': 1.5, 'highway': 'tertiary'}, 'road': {'point': [-9.4195, 38.77839], 'metres': 1.5, 'highway': 'tertiary'}},
            p2['id']: {'covered': True, 'way': {'metres': 50.0, 'highway': 'path'}, 'road': None}})
        self.assertEqual((pending, revised), (False, [p2['id']]))
        self.assertIsNone(p2['fields']['spatial']['point'])
        self.assertEqual(p2['fields']['spatial']['precision'], 'UNKNOWN')
        self.assertNotIn('parkingEstimate', p2['fields'])
        # The existing rule then leaves the unplaced parking out beside the placed one.
        self.assertEqual(routing.suppress_unplaced_parkings(candidate), {p2['id']})
        self.assertIsNone(approach['fields']['parkingId'])

    def test_a_sectors_only_parking_off_every_way_is_estimated_on_the_sectors_road(self):
        parking = self.parking()
        sector = {'id': 'rodel', 'evidenceIds': [], 'fields': {'kind': 'SECTOR', 'spatial': {
            'point': {'type': 'Point', 'coordinates': [-9.4188, 38.7822]}, 'footprint': None}}}
        candidate = self.candidate(parking, sector)
        self.check(candidate, {parking['id']: {'covered': True, 'way': {'metres': 50.0, 'highway': 'path'}, 'road': None}})
        estimate = {'point': [-9.4186, 38.7811], 'distance': 120.0}
        with patch.object(routing, '_proof_unit', return_value=({'assessmentId': 'e', 'dependencySha256': 'k',
                                                                  'resultSha256': wire_digest(estimate)}, {'result': estimate})) as unit:
            self.assertFalse(routing.estimate_parkings(None, self.version, candidate))
        self.assertEqual(unit.call_args.args[4], 'parking')
        self.assertEqual(parking['fields']['spatial']['point']['coordinates'], estimate['point'])
        self.assertEqual(parking['fields']['parkingEstimate']['basis'], 'NEARBY_ROAD')

    def test_outside_the_network_or_unmeasurable_the_parking_is_kept_and_stated(self):
        outside, big = self.parking(), self.parking()
        candidate = self.candidate(outside, big)
        before = copy.deepcopy([outside, big])
        (pending, revised), _ = self.check(candidate, {
            outside['id']: {'covered': False, 'way': None, 'road': None},
            big['id']: {'covered': False, 'unmeasured': 'approach_evidence_selection_too_large', 'way': None, 'road': None}})
        self.assertEqual((pending, revised), (False, []))
        self.assertEqual([outside, big], before)
        self.assertEqual([c['outcome'] for c in candidate['parkingChecks']], ['OUTSIDE_NETWORK', 'UNMEASURED'])

    def test_an_unanswered_check_holds_the_climb(self):
        parking = self.parking()
        candidate = self.candidate(parking)
        (pending, revised), _ = self.check(candidate, {parking['id']: None})
        self.assertEqual((pending, revised), (True, []))
        self.assertEqual(candidate['errors'], ['approach_routing_pending:'+parking['id']])

    def test_references_estimates_and_unplaced_parkings_are_not_checked(self):
        reference = self.parking(referenceRevision=3)
        estimated = self.parking()
        estimated['fields']['parkingEstimate'] = {'basis': 'NEARBY_ROAD', 'evidenceIds': estimated['evidenceIds']}
        unplaced = self.parking(point=None)
        candidate = self.candidate(reference, estimated, unplaced)
        with patch.object(routing, '_proof_unit', side_effect=AssertionError('no check expected')):
            self.assertEqual(routing.check_parkings(None, self.version, candidate), (False, []))
        self.assertNotIn('parkingChecks', candidate)

    def test_the_performer_asks_the_owner_for_the_parkings_point_alone(self):
        unit = {'id': str(uuid4()), 'input_key': 'k', 'input': {'operation': 'parking_check', 'sourceId': self.version['source_id'],
                'parkingId': 'p', 'point': self.P2, 'reviseMetres': 100}}
        answer = {'covered': True, 'way': {'metres': 50.0, 'highway': 'path'}, 'road': None, 'network': None, 'proofSha256': 'f'*64}
        calls = []
        with patch.object(routing, 'fetch_proof', return_value=b'proof') as fetch, \
                patch('rockingest_engine.climb_assembly.compiler', side_effect=lambda name, value, raw: calls.append((name, value, raw)) or answer), \
                patch.object(routing.blobs, 'put', return_value='blob-sha'):
            receipt = routing.perform(unit)
        fetch.assert_called_once_with(self.version['source_id'], {'requestId': unit['id'], 'point': self.P2})
        self.assertEqual(calls, [('checkParking', {'sourceId': self.version['source_id'], 'reviseMetres': 100,
                                                    'request': {'requestId': unit['id'], 'point': self.P2}}, {'proof': b'proof'})])
        self.assertEqual(receipt, {'recipe': routing.PARKING_CHECK_RECIPE, 'dependencySha256': 'k', 'proofBlob': 'blob-sha',
                                   'resultSha256': wire_digest(answer), 'result': answer})

    def test_an_owner_selection_too_large_states_the_check_unmeasured_but_holds_other_proofs(self):
        unit = {'id': str(uuid4()), 'input_key': 'k', 'input': {'operation': 'parking_check', 'sourceId': self.version['source_id'],
                'parkingId': 'p', 'point': self.P2, 'reviseMetres': 100}}
        with patch.object(routing, 'fetch_proof', side_effect=routing.EvidenceTooLarge('approach_evidence_selection_too_large')):
            receipt = routing.perform(unit)
            self.assertEqual(receipt['result'], {'covered': False, 'unmeasured': 'approach_evidence_selection_too_large', 'way': None, 'road': None})
            self.assertIsNone(receipt['proofBlob'])
            self.assertEqual(receipt['recipe'], routing.PARKING_CHECK_RECIPE)
            route = {**unit, 'input': {'operation': 'route', 'sourceId': self.version['source_id'], 'chunkId': 'c',
                                       'section': {'coordinates': [self.P2, [-9.41, 38.78]]}}}
            with self.assertRaises(routing.EvidenceTooLarge):
                routing.perform(route)
