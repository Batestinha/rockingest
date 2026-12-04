"""Exercise the engineering broker with fake official clients and exact evidence identities."""
from contextlib import closing
from hashlib import sha256
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from io import BytesIO
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs,urlsplit
from uuid import UUID,uuid4

from PIL import Image

from rockingest_engine import guide_engineering_broker as broker
from rockingest_guide_observer import engineering_native_protocol as wire

read_scoped_evidence = broker.evidence_rows


class FakeRuntime:
    CANARY_SECONDS = 3600
    MAX_ROUTE_TRIES = 3

    class Refusal(Exception):
        def __init__(self,status,reason):
            super().__init__(reason)
            self.status,self.reason = status,reason

    def __init__(self):
        self.generation = 'a'
        self.calls = []
        self.ranking_input = []
        self.failure = None

    def commissioned(self,config,now,*,task):
        if task!='parser_repair':
            raise AssertionError('engineering must use commissioned parser repair routing')
        return [{'provider':name,'access':access,'route':wire.digest([name,access,self.generation]),'order':rank}
                for rank,(name,access) in enumerate((('openai','api'),('xai','subscription'),('anthropic','subscription'),
                                                    ('openai','subscription')))]

    def routing(self,routes,key):
        self.ranking_input.append((routes,key))
        # The adapter must keep the ranking returned by the shared runtime.
        first = ['anthropic','openai','xai'] if int(key[0],16)%2 else ['openai','anthropic','xai']
        return sorted(routes,key=lambda route:first.index(route['provider']))

    def call(self,db,config,key,route,prompt,schema,images,kind):
        assert schema==wire.SCHEMA and images
        self.calls.append((route['provider'],kind))
        identifier = str(uuid4())
        with db:
            db.execute('INSERT INTO calls VALUES(?,?,?)',(identifier,key,kind))
        receipt = {'route':route['route'],'attemptId':identifier,'kind':kind}
        if kind=='engineering_canary':
            assert images[0][0]=='image/png' and images[0][1].startswith(b'\x89PNG')
            return json.dumps({'decision':'canary','reason':'100042','targets':[],'edits':[]}),receipt
        if self.failure:
            raise self.Refusal(503,self.failure)
        context = json.loads(prompt.split('\n',1)[1])
        assert 'fixture-capability' not in prompt
        assert all('capability' not in item for item in context['evidence'])
        return json.dumps({'decision':'no_code','reason':'no_general_reader_change','targets':[],'edits':[]}),receipt


class EngineeringBrokerTests(unittest.TestCase):
    def setUp(self):
        root = self.root = Path(self.enterContext(TemporaryDirectory(prefix='reader-native-broker-')))
        self.runtime = FakeRuntime()
        self.config = {'pauseFile':str(root/'pause')}
        self.db = self.enterContext(closing(sqlite3.connect(root/'state.sqlite')))
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''CREATE TABLE jobs(key TEXT PRIMARY KEY,started INTEGER,input_sha TEXT,status TEXT,receipt TEXT);
            CREATE TABLE calls(id TEXT PRIMARY KEY,job TEXT,kind TEXT);
            CREATE TABLE canaries(route TEXT PRIMARY KEY,expires INTEGER,id TEXT,receipt TEXT);
            CREATE TABLE route_wait(route TEXT PRIMARY KEY,next_at INTEGER);''')
        self.enterContext(patch.object(broker.secrets,'randbelow',return_value=42))
        gate_file = Path(__file__).resolve().parents[2]/'workers/guide_observer/engineering_gate.py'
        self.gate = wire.gate_module(gate_file,sha256(gate_file.read_bytes()).hexdigest())
        self.evidence = self.enterContext(patch.object(broker,'evidence_rows',side_effect=self.readback))
        self.availability = 'available'

    def request(self,n=1):
        reader = 'threshold = 2\n'
        source,edition,inventory = (str(UUID(int=n+value)) for value in (10,20,30))
        hold = {'workId':wire.digest(['work',n]),'scope':'independent-sector','sourceId':source,'editionId':edition,
                'originalSha256':'e'*64,'section':'Cited sector','inventoryId':inventory,'itemKey':'f'*64,
                'row':['Cliff','1',None],'view':[1,None,None],'code':'ambiguous_junction'}
        request = {'contract':wire.CONTRACT,'baseline':'a'*40,'format':'website','primaryWorkId':hold['workId'],'holds':[hold],
                   'readers':[{'path':'scripts/qualification/website_printed_grades.py','sha256':wire.hexsum(reader.encode()),
                               'content':reader}],
                   'refs':[{'workId':hold['workId'],'itemKey':hold['itemKey'],'evidenceId':'d'*64,'snapshot':'c'*64,
                            'capability':'fixture-capability'}],
                    'routeEpoch':broker.configured_routes(self.config,self.runtime,'0'*64)[1]}
        request['key'] = wire.request_key(request)
        return wire.parse_request(self.gate,request)

    def readback(self,config,request):
        if self.availability=='transient':
            return [],[],{request['primaryWorkId']}
        refs = request['refs']
        evidence = [{**{key:ref[key] for key in ('workId','evidenceId')},'bytesSha256':'e'*64,'sourceSha256':'d'*64,
                     'kind':'image','attachment':1} for ref in refs]
        return evidence,[('image/png',b'fixture-image')],set()

    def run_request(self,request):
        return broker.propose(self.db,self.config,self.runtime,request)

    def test_exact_vision_canary_and_routing_epoch_are_bound_to_admitted_policy(self):
        case = self.request()
        profiles,epoch = broker.configured_routes(self.config,self.runtime,case['key'])
        self.assertEqual(epoch,case['routeEpoch'])
        self.assertEqual(profiles[-1]['provider'],'xai')
        self.assertEqual({route['access'] for route in profiles},{'subscription'})
        result = self.run_request(case)
        self.assertEqual(result['reason'],'no_general_reader_change')
        self.assertEqual(self.runtime.calls,[(profiles[0]['provider'],'engineering_canary'),
                                             (profiles[0]['provider'],broker.JOB_KIND)])
        self.assertEqual(self.run_request(case),result)
        self.assertEqual(len(self.runtime.calls),2)
        self.runtime.generation = 'b'
        changed = self.request()
        self.assertNotEqual(case['key'],changed['key'])
        self.assertNotEqual(case['routeEpoch'],changed['routeEpoch'])
        self.run_request(changed)
        self.assertEqual(sum(kind=='engineering_canary' for _,kind in self.runtime.calls),2)

    def test_pre_dispatch_route_change_and_evidence_wait_do_not_reserve_inference(self):
        case = self.request()
        self.runtime.generation = 'b'
        with self.assertRaisesRegex(FakeRuntime.Refusal,'reader_engineering_route_changed_before_dispatch'):
            self.run_request(case)
        self.availability = 'transient'
        with self.assertRaisesRegex(FakeRuntime.Refusal,'reader_engineering_source_feed_temporarily_unavailable'):
            self.run_request(self.request())
        self.assertEqual(self.runtime.calls,[])
        self.assertEqual(self.db.execute('SELECT count(*) FROM jobs').fetchone()[0],0)

    def test_killed_before_inference_reservation_can_resume_same_key(self):
        case = self.request()
        records,_,_ = self.readback(self.config,case)
        input_sha = wire.digest([case['key'],broker.signatures(records)])
        with self.db:
            self.db.execute("INSERT INTO jobs VALUES(?,0,?,'running',NULL)",(case['key'],input_sha))
        self.assertEqual(self.run_request(case)['reason'],'no_general_reader_change')
        self.assertEqual(sum(kind==broker.JOB_KIND for _,kind in self.runtime.calls),1)

    def test_unconfirmed_network_attempt_never_falls_through_to_another_peer(self):
        case = self.request()
        self.runtime.failure = 'agent_timeout'
        result = self.run_request(case)
        self.assertEqual(result['reason'],'native_attempt_unconfirmed')
        self.assertEqual(self.run_request(case),result)
        self.assertEqual(sum(kind==broker.JOB_KIND for _,kind in self.runtime.calls),1)

    def test_interrupted_after_inference_reservation_has_no_second_native_call(self):
        case = self.request()
        with self.db:
            self.db.execute("INSERT INTO jobs VALUES(?,0,?,'running',NULL)",(case['key'],'e'*64))
            self.db.execute('INSERT INTO calls VALUES(?,?,?)',(str(uuid4()),case['key'],broker.JOB_KIND))
        self.assertEqual(self.run_request(case)['reason'],'native_attempt_unconfirmed')
        self.assertEqual(self.runtime.calls,[])
        self.evidence.assert_not_called()

    def test_scoped_evidence_fetch_preserves_bearer_privacy_and_exact_edition_binding(self):
        request = self.request()
        hold,ref = request['holds'][0],request['refs'][0]
        token = 'read-token-fixture-only-0123456789'
        token_path = self.root/'read.token'
        token_path.write_text(token)
        with Image.new('RGB',(16,12),'white') as image, BytesIO() as raw:
            image.save(raw,format='PNG')
            frame = raw.getvalue()
        digest = sha256(frame).hexdigest()

        class SourcePeer(BaseHTTPRequestHandler):
            def log_message(self,*_):
                pass

            def do_GET(self):
                url = urlsplit(self.path)
                path = (f"/guide-observer/v1/editions/{hold['sourceId']}/{hold['editionId']}/sections/"
                        f"{hold['inventoryId']}/evidence/{ref['evidenceId']}")
                if (url.path!=path or parse_qs(url.query)!={'item':[ref['itemKey']],'snapshot':[ref['snapshot']]} or
                        self.headers['X-Guide-Observer-Token']!=token or
                        self.headers['X-Guide-Evidence-Capability']!=ref['capability']):
                    self.send_error(403)
                    return
                self.send_response(200)
                self.send_header('Content-Type','image/png')
                self.send_header('Content-Length',str(len(frame)))
                self.send_header('X-Evidence-Id',ref['evidenceId'])
                self.send_header('X-Evidence-Edition-Sha256',self.server.original)
                self.send_header('X-Evidence-Sha256',digest)
                self.send_header('X-Evidence-Source-Sha256',digest)
                self.end_headers()
                self.wfile.write(frame)

        peer = self.enterContext(ThreadingHTTPServer(('127.0.0.1',0),SourcePeer))
        peer.original = hold['originalSha256']
        thread = Thread(target=peer.serve_forever)
        thread.start()
        self.addCleanup(thread.join,3)
        self.addCleanup(peer.shutdown)
        config = {'feedOrigin':f'http://127.0.0.1:{peer.server_port}','feedTokenFile':str(token_path),'callSeconds':15}
        records,images,transient = read_scoped_evidence(config,request)
        self.assertEqual(images,[('image/png',frame)])
        self.assertEqual(records[0]['bytesSha256'],digest)
        self.assertEqual(records[0]['readFrame'],{'width':16,'height':12})
        self.assertFalse(transient)
        self.assertNotIn(ref['capability'],json.dumps(records))
        self.assertNotIn(token,json.dumps(records))
        peer.original = '0'*64
        self.assertEqual(read_scoped_evidence(config,request),([],[],set()))
