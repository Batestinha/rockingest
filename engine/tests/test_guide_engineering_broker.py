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

from fastapi.testclient import TestClient
from PIL import Image

from rockingest_engine import guide_engineering_broker as broker
from rockingest_engine import guide_proposal_broker as native
from rockingest_guide_observer import engineering_native_protocol as wire
from rockingest_guide_observer import engineering_consumer as worker

read_scoped_evidence = broker.evidence_rows
ENGINEER = {'provider':'openai','model':'gpt-6.2-sol','effort':'high'}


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
        self.admitted = None
        self.on_call = None

    def commissioned(self,config,now,*,task,policy_sha256=None):
        if task!='parser_repair':
            raise AssertionError('engineering must use commissioned parser repair routing')
        if self.admitted is not None:
            return self.admitted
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
            db.execute('INSERT INTO calls VALUES(?,?,?,NULL)',(identifier,key,kind))
        receipt = {key:route[key] for key in ('provider','model','access','route','connectionId','commissionedAt') if key in route}
        receipt.update(attemptId=identifier,kind=kind)
        if self.on_call:
            self.on_call(kind,receipt)
        if kind=='engineering_canary':
            assert images[0][0]=='image/png' and images[0][1].startswith(b'\x89PNG')
            answer = {'decision':'canary','reason':'100042','targets':[],'edits':[]}
        else:
            if self.failure:
                raise self.Refusal(503,self.failure)
            context = json.loads(prompt.split('\n',1)[1])
            assert 'fixture-capability' not in prompt
            assert all('capability' not in item for item in context['evidence'])
            answer = {'decision':'no_code','reason':'no_general_reader_change','targets':[],'edits':[]}
        raw = json.dumps(answer)
        receipt['nativeResponseSha256'] = wire.hexsum(raw.encode())
        with db:
            db.execute('UPDATE calls SET receipt=? WHERE id=?',(json.dumps(receipt),identifier))
        return raw,receipt


def commissioned_engineer(*,model=None,effort='high',access='subscription',catalogued=True):
    model = model or ENGINEER['model']
    entry = {'model':model,'reasoningEfforts':[effort]}
    return {'provider':'openai','model':model,'access':access,'settings':{'reasoning.effort':effort},
            'route':wire.digest([model,effort,access]),'order':0,'connectionId':str(UUID(int=20)),
            'credential':{'capabilities':{'modelCatalog':{'source':'subscription_client','stale':False,
                'fetchedAt':'2026-01-01T00:00:00Z','models':[model] if catalogued else [],
                'entries':[entry] if catalogued else []}}}}


class EngineeringBrokerTests(unittest.TestCase):
    def setUp(self):
        root = self.root = Path(self.enterContext(TemporaryDirectory(prefix='reader-native-broker-')))
        self.runtime = FakeRuntime()
        self.config = {'pauseFile':str(root/'pause')}
        self.db = self.enterContext(closing(sqlite3.connect(root/'state.sqlite')))
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''CREATE TABLE jobs(key TEXT PRIMARY KEY,started INTEGER,input_sha TEXT,status TEXT,receipt TEXT);
            CREATE TABLE calls(id TEXT PRIMARY KEY,job TEXT,kind TEXT,receipt TEXT);
            CREATE TABLE canaries(route TEXT PRIMARY KEY,expires INTEGER,id TEXT,receipt TEXT);
            CREATE TABLE route_wait(route TEXT PRIMARY KEY,next_at INTEGER);''')
        self.enterContext(patch.object(broker.secrets,'randbelow',return_value=42))
        gate_file = Path(__file__).resolve().parents[2]/'workers/guide_observer/engineering_gate.py'
        self.gate = wire.gate_module(gate_file,sha256(gate_file.read_bytes()).hexdigest())
        self.evidence = self.enterContext(patch.object(broker,'evidence_rows',side_effect=self.readback))
        self.availability = 'available'

    def request(self,n=1,*,runtime=None):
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
                    'routeEpoch':broker.configured_routes(self.config,runtime or self.runtime,'0'*64)[1]}
        if 'engineer' in self.config:
            request['engineer'] = self.config['engineer']
        if 'policySha256' in self.config:
            request['policySha256'] = self.config['policySha256']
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

    def commissioned_policy(self):
        routes,accounts = [],[]
        for i,(provider,model,access,settings,enabled) in enumerate((
                ('openai','gpt-6.1-sol','subscription',{'reasoning.effort':'high'},True),
                ('anthropic','claude-sonnet-4-6','subscription',{'effort':'medium'},True),
                ('openai','gpt-5.2','api',{'reasoning.effort':'low'},True),
                ('xai','grok-4','subscription',{},True),
                ('anthropic','claude-opus-4-6','subscription',{},False)),1):
            route = {'provider':provider,'model':model,'accessType':access,'reasoningSettings':settings}
            routes.append(route)
            path = self.root/f'account-{i}'
            path.touch()
            accounts.append({'id':str(UUID(int=i)),'provider':provider,'access_type':access,'enabled':enabled,
                             'credential_file':str(path),'capabilities':{'verifiedConfigurations':[
                                 {'model':model,'reasoningSettings':settings,'vision':True,'nativeContract':native.WIRE,
                                  'verifiedAt':'2026-01-01T00:00:00Z'}]}})
        policy = {'primary':routes[0],'fallbacks':routes[1:]}
        cfg = {'connections':accounts,'routing':{'tasks':{'parser_repair':policy}}}
        path = self.root/'commissioned.json'
        path.write_text(json.dumps(cfg))
        self.config.update(policySha256=wire.digest(policy),credentialDirectory=str(self.root),
                           commissionedFile=str(path),state=str(self.root/'native.sqlite'),dailyAttempts=15,
                           outputTokens=1000,callSeconds=20)
        return path,cfg

    def test_changed_response_contract_recovery_reopens_exact_settled_receipt_once(self):
        self.commissioned_policy()
        legacy = self.request(runtime=native)
        calls = []
        def inference(route,prompt,schema,images,config,attempt):
            calls.append((schema,attempt))
            if images[0][1].startswith(b'\x89PNG'):
                result={'decision':'canary','reason':'100042','targets':[],'edits':[]}
                if schema==wire.CANARY_SCHEMA:
                    result.update(targets=[wire.CANARY_TARGET],edits=[wire.CANARY_EDIT])
                return json.dumps(result),{}
            if schema==wire.SCHEMA:
                return '{"decision":',{}  # settled old parser-invalid bytes
            context=json.loads(prompt.split('\n',1)[1])
            self.assertIn('Candidate reason MUST be the empty string',prompt)
            self.assertEqual(schema,wire.scoped_schema(legacy,context['evidence']))
            self.assertEqual(context['responseOptions']['targets'][0]['workId'],legacy['primaryWorkId'])
            return json.dumps({'decision':'no_code','reason':'invalid explanatory prose',
                               'targets':[],'edits':[]}),{}
        with patch.object(native,'native',side_effect=inference):
            old=broker.process(self.config,native,self.gate,legacy)
            self.assertEqual(old['reason'],wire.INVALID_REASON)
            self.assertNotIn('validation',old)
            changed={**legacy,'responseContract':wire.RESPONSE_CONTRACT,
                     'previousInvalid':{'key':legacy['key'],'resultSha256':wire.digest(old)}}
            changed['key']=wire.request_key(changed)
            outcome=broker.process(self.config,native,self.gate,changed)
            self.assertEqual((outcome['reason'],outcome['validation']),(wire.INVALID_REASON,'no_code_reason'))
            self.assertEqual(len(calls),4)
            self.assertEqual(broker.process(self.config,native,self.gate,changed),outcome)
            self.assertEqual(broker.process(self.config,native,self.gate,legacy),old)
            self.assertEqual(len(calls),4)
            # An altered new request cannot acquire the single prior invalid reservation.
            other={**changed,'holds':[{**changed['holds'][0],'code':'different_hold'}]}
            other['key']=wire.request_key(other)
            with self.assertRaisesRegex(native.Refusal,'response_recovery_already_bound'):
                broker.process(self.config,native,self.gate,other)
            self.assertEqual(len(calls),4)
            # No proof of the old receipt, no charge.
            false={**changed,'previousInvalid':{**changed['previousInvalid'],'resultSha256':'0'*64}}
            false['key']=wire.request_key(false)
            denied=broker.process(self.config,native,self.gate,false)
            self.assertEqual(denied['reason'],'reader_engineering_previous_invalid_unavailable')
            self.assertEqual(len(calls),4)

    def test_precise_response_contract_diagnostics_and_real_native_replay(self):
        request=self.request()
        request['responseContract']=wire.RESPONSE_CONTRACT
        request['key']=wire.request_key(request)
        inputs,_,_=self.readback(self.config,request)
        evidence=broker.signatures(inputs)
        target={'workId':request['primaryWorkId'],'namedVariant':False,'evidenceIds':['d'*64]}
        edit={'path':request['readers'][0]['path'],'baseSha256':request['readers'][0]['sha256'],
              'before':'threshold = 2','after':'threshold = 3'}
        good={'decision':'candidate','reason':'','targets':[target],'edits':[edit]}
        self.assertEqual(wire.parse_answer(good,request,evidence),good)
        no_code={'decision':'no_code','reason':'insufficient_source_evidence','targets':[],'edits':[]}
        self.assertEqual(wire.parse_answer(no_code,request,evidence),no_code)
        controls=[
            ({**good,'reason':'explanation'},'candidate_reason'),
            ({**good,'targets':[{**target,'workId':'a'*64}]},'target_work'),
            ({**good,'targets':[{**target,'evidenceIds':[]}]},'target_evidence_count'),
            ({**good,'targets':[{**target,'evidenceIds':['a'*64]}]},'target_evidence_scope'),
            ({**good,'edits':[{**edit,'path':'protected.py'}]},'edit_path'),
            ({**good,'edits':[{**edit,'baseSha256':'a'*64}]},'edit_base_digest'),
            ({**good,'edits':[{**edit,'before':'absent'}]},'edit_anchor_missing'),
            ({**good,'edits':[edit,edit]},'edit_anchor_overlap'),
            ({**no_code,'reason':'unknown'},'no_code_reason'),
            ({**no_code,'targets':[target]},'no_code_payload'),
        ]
        for value,code in controls:
            with self.subTest(code=code),self.assertRaises(wire.AnswerInvalid) as error:
                wire.parse_answer(value,request,evidence)
            self.assertEqual(error.exception.code,code)
        for raw,code in [('{"a":','json_syntax'),('{"a":1,"a":2}','json_duplicate_key'),('NaN','json_nonfinite')]:
            with self.subTest(code=code),self.assertRaises(wire.AnswerInvalid) as error:
                wire.strict_json(raw)
            self.assertEqual(error.exception.code,code)

    def test_v2_candidate_and_no_code_and_uncertain_dispatch_through_stock_runtime(self):
        self.commissioned_policy()
        requests=[]
        for idx in range(1,5):
            request=self.request(n=idx,runtime=native)
            request['responseContract']=wire.RESPONSE_CONTRACT
            request['key']=wire.request_key(request)
            requests.append(request)
        calls=[]
        mode='candidate'
        def inference(route,prompt,schema,images,config,attempt):
            calls.append(attempt)
            if schema==wire.CANARY_SCHEMA:
                return json.dumps({'decision':'canary','reason':'100042','targets':[wire.CANARY_TARGET],
                                   'edits':[wire.CANARY_EDIT]}),{}
            if mode=='crash':
                raise SystemExit(137)
            context=json.loads(prompt.split('\n',1)[1])
            if mode=='no_code':
                return json.dumps({'decision':'no_code','reason':'insufficient_source_evidence','targets':[],'edits':[]}),{}
            return json.dumps({'decision':'candidate','reason':'','targets':[{
                'workId':context['primaryWorkId'],'namedVariant':False,
                'evidenceIds':[context['evidence'][0]['evidenceId']]}],
                'edits':[{'path':context['readers'][0]['path'],'baseSha256':context['readers'][0]['sha256'],
                  'before':'threshold = 2','after':'threshold = 3'}]}),{}
        with patch.object(native,'native',side_effect=inference):
            result=broker.process(self.config,native,self.gate,requests[0])
            routes,_=broker.configured_routes(self.config,native,requests[0]['key'])
            answer=worker.confirmed_reply(result,requests[0],policy_routes=[broker.public_route(r) for r in routes])
            self.assertEqual(answer['decision'],'candidate')
            self.assertIsNone(result['validation'])
            count=len(calls)
            self.assertEqual(broker.process(self.config,native,self.gate,requests[0]),result)
            self.assertEqual(len(calls),count)
            mode='no_code'
            result=broker.process(self.config,native,self.gate,requests[1])
            self.assertEqual(result['reason'],'insufficient_source_evidence')
            self.assertIsNone(result['validation'])
            count=len(calls)
            with patch.object(broker,'evidence_rows',return_value=([],[],set())):
                absent=broker.process(self.config,native,self.gate,requests[2])
            self.assertEqual(absent['reason'],'scoped_source_evidence_unavailable')
            self.assertEqual(len(calls),count)
            mode='crash'
            with self.assertRaises(SystemExit):
                broker.process(self.config,native,self.gate,requests[3])
            count=len(calls)
            uncertain=broker.process(self.config,native,self.gate,requests[3])
            self.assertEqual(uncertain['reason'],'native_attempt_unconfirmed')
            self.assertEqual(len(calls),count)

    def test_native_timeout_exposes_attempts_without_retry_or_old_receipt_mutation(self):
        self.commissioned_policy()
        request=self.request(runtime=native)
        request['responseContract']=wire.RESPONSE_CONTRACT
        request['key']=wire.request_key(request)
        calls=[]
        self.config['callSeconds']=75
        def inference(route,prompt,schema,images,config,attempt):
            calls.append(attempt)
            if schema==wire.CANARY_SCHEMA:
                return json.dumps({'decision':'canary','reason':'100042','targets':[wire.CANARY_TARGET],
                                   'edits':[wire.CANARY_EDIT]}),{}
            raise native.AgentError('agent_timeout')
        with patch.object(native,'native',side_effect=inference):
            result=broker.process(self.config,native,self.gate,request)
            routes,_=broker.configured_routes(self.config,native,request['key'])
            allowed=[broker.public_route(r) for r in routes]
            self.assertIsNone(worker.confirmed_reply(result,request,policy_routes=allowed))
            self.assertEqual(result['reason'],'native_attempt_unconfirmed')
            diagnostics=result['uncertainCalls']
            self.assertEqual([r['attemptId'] for r in diagnostics],calls)
            self.assertEqual([r['outcome'] for r in diagnostics],['response_recorded','agent_timeout'])
            self.assertEqual(diagnostics[-1]['dispatch'],'unconfirmed')
            self.assertEqual(diagnostics[-1]['deadlineSeconds'],75)
            self.assertEqual(diagnostics[0]['route'],diagnostics[-1]['route'])
            self.assertEqual(diagnostics[0]['provider'],diagnostics[-1]['provider'])
            self.assertEqual(diagnostics[0]['model'],diagnostics[-1]['model'])
            self.assertIsNone(result['provider'])
            self.assertEqual(broker.process(self.config,native,self.gate,request),result)
            self.assertEqual(len(calls),2)
            forged={**result,'uncertainCalls':[dict(diagnostics[-1],dispatch='invented')]}
            with self.assertRaises(worker.WorkBlocked):
                worker.confirmed_reply(forged,request,policy_routes=allowed)
            with closing(native.db_state(self.config)) as db:
                # Historical no-code receipt is left EXACTLY as recorded. Simulate
                # old version lacking diagnostic fields; read-only exact-key
                # inspection uses the immutable original journal, not a new call.
                old={key:value for key,value in result.items() if key!='uncertainCalls'}
                with db:
                    db.execute('UPDATE jobs SET receipt=? WHERE key=?',(json.dumps(old),request['key']))
                    row=db.execute('SELECT receipt FROM calls WHERE id=?',(calls[-1],)).fetchone()
                    raw=json.loads(row['receipt']);raw.pop('deadlineSeconds')
                    db.execute('UPDATE calls SET receipt=? WHERE id=?',(json.dumps(raw),calls[-1]))
                before=db.total_changes
                observed=broker.uncertain_observation(db,request['key'],wire.digest(old))
                self.assertEqual([row['attemptId'] for row in observed['calls']],calls)
                self.assertIsNone(observed['calls'][-1]['deadlineSeconds'])
                self.assertFalse(observed['redispatchAllowed'])
                with self.assertRaises(ValueError):
                    broker.uncertain_observation(db,request['key'],'a'*64)
                self.assertEqual(db.total_changes,before)
            self.assertEqual(broker.process(self.config,native,self.gate,request),old)
            self.assertEqual(len(calls),2)

    def test_policy_fallback_uses_stock_journal_and_authenticates_the_actual_alternate_receipt(self):
        self.commissioned_policy()
        request = self.request(runtime=native)
        routes,epoch = broker.configured_routes(self.config,native,request['key'])
        self.assertEqual(routes[-1]['provider'],'xai')
        self.assertEqual({route['provider'] for route in routes},{'anthropic','openai','xai'})
        self.assertTrue(all(route['access']=='subscription' for route in routes))
        self.assertEqual(broker.configured_routes(self.config,native,'0'*64)[0][0]['provider'],'anthropic')
        self.assertEqual(broker.configured_routes(self.config,native,'1'*64)[0][0]['provider'],'openai')
        seen = []

        def inference(route,prompt,schema,images,config,attempt):
            is_canary = images[0][1].startswith(b'\x89PNG')
            seen.append((route['route'],is_canary,attempt))
            if is_canary:
                # First choice definitively fails its optical/schema canary.
                digits = '100043' if route['route']==routes[0]['route'] else '100042'
                result = {'decision':'canary','reason':digits,'targets':[],'edits':[]}
            else:
                hold = request['holds'][0]
                result = {'decision':'candidate','reason':'',
                          'targets':[{'workId':hold['workId'],'namedVariant':False,'evidenceIds':['d'*64]}],
                          'edits':[{'path':request['readers'][0]['path'],'baseSha256':request['readers'][0]['sha256'],
                                    'before':'threshold = 2','after':'threshold = 3'}]}
            return json.dumps(result),{}

        with patch.object(native,'native',side_effect=inference):
            result = broker.process(self.config,native,self.gate,request)
            self.assertEqual(broker.process(self.config,native,self.gate,request),result)
        self.assertEqual([(route,canary) for route,canary,_ in seen],
                         [(routes[0]['route'],True),(routes[1]['route'],True),(routes[1]['route'],False)])
        self.assertEqual(result['routeEpoch'],epoch)
        self.assertEqual(result['provider']['canaryId'],seen[1][2])
        self.assertEqual(wire.route_receipt(result['provider']),broker.public_route(routes[1]))
        authorized = [broker.public_route(route) for route in routes]
        self.assertEqual(worker.confirmed_reply(result,request,policy_routes=authorized)['decision'],'candidate')
        for changed in ({'connectionId':str(UUID(int=999))},{'reasoningSettings':{'effort':'low'}},
                        {'canaryId':result['provider']['attemptId']},{'access':'api'}):
            bad = {**result,'provider':{**result['provider'],**changed}}
            with self.assertRaisesRegex(worker.WorkBlocked,wire.PROVIDER_MISMATCH):
                worker.confirmed_reply(bad,request,policy_routes=authorized)

    def test_policy_fallback_stops_on_uncertain_dispatch_even_with_previously_allowlisted_reason(self):
        self.commissioned_policy()
        for i,uncertain in enumerate(('canary','reader','restart'),1):
            request = self.request(i,runtime=native)
            error = native.AgentError('agent_account_busy')
            observed = []

            def inference(route,prompt,schema,images,config,attempt):
                observed.append(route['route'])
                if uncertain=='reader' and len(observed)==1:
                    return json.dumps({'decision':'canary','reason':'100042','targets':[],'edits':[]}),{}
                if uncertain=='restart':
                    raise SystemExit(137)
                raise error

            with patch.object(native,'native',side_effect=inference):
                if uncertain=='restart':
                    with self.assertRaises(SystemExit):
                        broker.process(self.config,native,self.gate,request)
                result = broker.process(self.config,native,self.gate,request)
                self.assertEqual(result['reason'],'native_attempt_unconfirmed')
                self.assertEqual(broker.process(self.config,native,self.gate,request),result)
                self.assertEqual(len(set(observed)),1)
            with closing(native.db_state(self.config)) as db, db:
                db.execute('DELETE FROM route_wait')
                db.execute('DELETE FROM canaries')

    def test_confirmed_predispatch_refusal_can_fall_back_after_restart(self):
        self.commissioned_policy()
        request = self.request(runtime=native)
        routes,_ = broker.configured_routes(self.config,native,request['key'])
        first,second,*_ = routes
        entered = []

        def inference(route,prompt,schema,images,config,attempt):
            is_canary = images[0][1].startswith(b'\x89PNG')
            entered.append((route['route'],is_canary))
            if is_canary:
                return json.dumps({'decision':'canary','reason':'100042','targets':[],'edits':[]}),{}
            if route==first:
                raise native.AgentNotDispatched('agent_account_busy')
            return json.dumps({'decision':'no_code','reason':'no_general_reader_change','targets':[],'edits':[]}),{}

        ensure = broker.ensure_current_route
        def stop_before_next_route(config,runtime,key,epoch,route):
            if route==second:
                raise SystemExit(137)
            ensure(config,runtime,key,epoch,route)

        with patch.object(native,'native',side_effect=inference):
            with patch.object(broker,'ensure_current_route',side_effect=stop_before_next_route):
                with self.assertRaises(SystemExit):
                    broker.process(self.config,native,self.gate,request)
            result = broker.process(self.config,native,self.gate,request)
            self.assertEqual(broker.process(self.config,native,self.gate,request),result)
        self.assertEqual(entered,[(first['route'],True),(first['route'],False),
                                  (second['route'],True),(second['route'],False)])
        self.assertEqual(result['reason'],'no_general_reader_change')
        self.assertEqual(result['provider']['route'],second['route'])
        with closing(native.db_state(self.config)) as db:
            readers = db.execute('SELECT receipt FROM calls WHERE kind=? ORDER BY rowid',(broker.JOB_KIND,)).fetchall()
            self.assertEqual(json.loads(readers[0]['receipt'])['dispatch'],'not_dispatched')
            self.assertEqual(json.loads(readers[1]['receipt'])['attemptId'],result['provider']['attemptId'])

    def test_policy_refuses_changed_policy_and_unfunded_api_without_native_calls(self):
        path,config = self.commissioned_policy()
        request = self.request(runtime=native)
        policy = config['routing']['tasks']['parser_repair']
        policy['fallbacks'].reverse()
        path.write_text(json.dumps(config))
        with patch.object(native,'native') as inference:
            with self.assertRaisesRegex(native.Refusal,'reader_engineering_route_changed_before_dispatch'):
                broker.process(self.config,native,self.gate,request)
            config['connections'] = [account for account in config['connections'] if account['access_type']=='api']
            path.write_text(json.dumps(config))
            self.config['policySha256'] = wire.digest(policy)
            api_request = self.request(runtime=native)
            with self.assertRaisesRegex(native.Refusal,wire.POLICY_UNAVAILABLE):
                broker.process(self.config,native,self.gate,api_request)
            inference.assert_not_called()

    def test_authenticated_route_status_matches_policy_and_blocks_generic_candidate(self):
        self.commissioned_policy()
        token = b'fixture-authorization-token-credential'
        request = self.request(runtime=native)
        with TestClient(broker.application(self.config,token,native,self.gate)) as client, \
                patch.object(native,'native') as inference:
            response = client.get(wire.ROUTING_PATH)
            self.assertEqual(response.status_code,403)
            headers = {'X-Guide-Engineering-Token':token.decode()}
            response = client.get(wire.ROUTING_PATH,headers=headers)
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.headers['cache-control'],'private, no-store')
            routing = response.json()
            self.assertEqual(routing['policySha256'],self.config['policySha256'])
            self.assertEqual(routing['routeEpoch'],request['routeEpoch'])
            self.assertEqual(routing['apiAuthorization'],'shared_budget_unavailable')
            self.assertEqual(routing['routeCount'],3)
            self.assertTrue(all(wire.valid_route_receipt(route) for route in routing['routes']))
            self.assertNotIn(str(self.root),response.text)
            generic = {key:value for key,value in request.items() if key!='policySha256'}
            generic['key'] = wire.request_key(generic)
            reply = client.post(wire.PATH,headers=headers,json=generic)
            self.assertEqual((reply.status_code,reply.json()),(409,{'error':wire.PIN_MISMATCH}))
            inference.assert_not_called()
        token_file = self.root/'broker-token'
        token_file.write_bytes(token)
        token_file.chmod(0o600)
        consumer = worker.Broker('http://127.0.0.1:8123',token_file,20,self.gate,
                                 policy_sha256=self.config['policySha256'])
        with patch.object(consumer.opener,'open') as http:
            model = http.return_value.__enter__.return_value
            model.read.return_value = json.dumps({**routing,'routes':[routing['routes'][0]]*3}).encode()
            with self.assertRaisesRegex(worker.BrokerUnavailable,'reader_engineering_route_status_invalid'):
                consumer.routes()
            model.read.return_value = json.dumps(routing).encode()
            self.assertEqual(consumer.routes(),routing)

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

    def test_pinned_engineer_absent_from_catalog_cannot_launch_any_canary_or_peer(self):
        self.config['engineer'] = ENGINEER
        exact_model_wrong_effort = commissioned_engineer()
        model, = exact_model_wrong_effort['credential']['capabilities']['modelCatalog']['entries']
        model['reasoningEfforts'] = ['medium']
        self.runtime.admitted = [commissioned_engineer(catalogued=False),commissioned_engineer(model='gpt-6.1-sol'),
                                 commissioned_engineer(effort='medium'),commissioned_engineer(access='api'),
                                 exact_model_wrong_effort]
        case = self.request()
        self.assertEqual(broker.configured_routes(self.config,self.runtime,case['key'])[0],[])
        with self.assertRaisesRegex(FakeRuntime.Refusal,wire.PIN_UNAVAILABLE):
            self.run_request(case)
        self.assertEqual(self.runtime.calls,[])
        self.assertEqual(self.db.execute('SELECT count(*) FROM jobs').fetchone()[0],0)
        self.evidence.assert_not_called()
        generic = {key:v for key,v in case.items() if key!='engineer'}
        generic['key'] = wire.request_key(generic)
        with self.assertRaisesRegex(FakeRuntime.Refusal,wire.PIN_REQUIRED):
            self.run_request(generic)
        with self.assertRaisesRegex(FakeRuntime.Refusal,wire.PIN_MISMATCH):
            broker.propose(self.db,{'pauseFile':self.config['pauseFile']},self.runtime,case)

    def test_pinned_receipt_and_canary_bind_exact_effort_and_renewed_catalog(self):
        self.config['engineer'] = ENGINEER
        exact = commissioned_engineer()
        self.runtime.admitted = [commissioned_engineer(model='gpt-6-astra'),exact]
        case = self.request()
        result = self.run_request(case)
        self.assertEqual((result['engineer'],result['routeEpoch']),(ENGINEER,case['routeEpoch']))
        self.assertTrue(wire.provider_matches(result['provider'],ENGINEER))
        canary = json.loads(self.db.execute('SELECT receipt FROM canaries').fetchone()[0])
        self.assertEqual(canary['catalogSha256'],result['provider']['catalogSha256'])
        self.assertTrue(wire.provider_matches(canary,ENGINEER))
        self.assertEqual(self.runtime.calls,[('openai','engineering_canary'),('openai',broker.JOB_KIND)])
        self.assertEqual(self.run_request(case),result)
        exact['credential']['capabilities']['modelCatalog']['fetchedAt'] = '2026-01-02T00:00:00Z'
        changed = self.request()
        self.assertNotEqual(case['routeEpoch'],changed['routeEpoch'])
        self.run_request(changed)
        self.assertEqual(sum(kind=='engineering_canary' for _,kind in self.runtime.calls),2)

    def test_policy_rotation_after_canary_never_dispatches_reader_work(self):
        self.config['engineer'] = ENGINEER
        self.runtime.admitted = [commissioned_engineer()]
        case = self.request()

        def rotate(kind,_):
            if kind=='engineering_canary':
                self.runtime.admitted = [commissioned_engineer(model='gpt-6.1-sol')]

        self.runtime.on_call = rotate
        with self.assertRaisesRegex(FakeRuntime.Refusal,'reader_engineering_route_changed_before_dispatch'):
            self.run_request(case)
        self.assertEqual(self.runtime.calls,[('openai','engineering_canary')])
        self.assertEqual(self.db.execute('SELECT count(*) FROM jobs WHERE receipt IS NOT NULL').fetchone()[0],0)

    def test_wrong_provider_receipt_never_confirms_reader_attempt(self):
        self.config['engineer'] = ENGINEER
        self.runtime.admitted = [commissioned_engineer()]
        case = self.request()

        def mismatch(kind,receipt):
            if kind==broker.JOB_KIND:
                receipt['model'] = 'gpt-6.1-sol'

        self.runtime.on_call = mismatch
        result = self.run_request(case)
        self.assertEqual((result['engineer'],result['status'],result['reason']),
                         (ENGINEER,'no_code',wire.PROVIDER_MISMATCH))
        self.assertIsNone(result['provider'])
        self.assertEqual(self.run_request(case),result)
        self.assertEqual(sum(kind==broker.JOB_KIND for _,kind in self.runtime.calls),1)

    def test_policy_rotation_during_reader_attempt_preserves_uncertainty_without_another_call(self):
        self.config['engineer'] = ENGINEER
        self.runtime.admitted = [commissioned_engineer()]
        case = self.request()

        def rotate(kind,_):
            if kind==broker.JOB_KIND:
                self.runtime.admitted = [commissioned_engineer(model='gpt-6.1-sol')]

        self.runtime.on_call = rotate
        result = self.run_request(case)
        self.assertEqual((result['status'],result['reason']),('no_code','reader_engineering_route_changed_after_dispatch'))
        self.assertTrue(wire.provider_matches(result['provider'],ENGINEER))
        self.assertEqual(self.run_request(case),result)
        self.assertEqual(sum(kind==broker.JOB_KIND for _,kind in self.runtime.calls),1)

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
            self.db.execute('INSERT INTO calls VALUES(?,?,?,NULL)',(str(uuid4()),case['key'],broker.JOB_KIND))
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

class ExpandedBrokerTests(unittest.TestCase):
    readback=EngineeringBrokerTests.readback
    def setUp(self):
        EngineeringBrokerTests.setUp(self)
        from subprocess import check_output
        source=self.root/'historical'; bare=self.root/'historical.git'
        def git(*args):
            return check_output(['/usr/bin/git',*args]).decode().strip()
        git('init','-q','-b','main',str(source))
        path=source/'scripts/qualification';path.mkdir(parents=True)
        (path/'website_printed_grades.py').write_text('threshold = 2\n\ndef fixture_symbol():\n    return threshold\n')
        (path/'source_extra.py').write_text('é'*8000+'\n')
        (path/'website_station_spans.py').write_text('# bounded prior code\n'+'#'*(wire.READ_PAGE_BYTES+20)+'\nthreshold = 4\n')
        (path/'gold').mkdir();(path/'gold/answer.py').write_text('secret expected answer')
        tests=source/'engine/tests';tests.mkdir(parents=True)
        (tests/'test_website_printed_grades.py').write_text('def test_prior_threshold():\n    assert threshold == 2\n')
        git('-C',str(source),'add','.')
        git('-C',str(source),'-c','user.name=Fixture','-c','user.email=fixture@invalid','commit','-qm','baseline')
        self.baseline=git('-C',str(source),'rev-parse','HEAD')
        git('clone','-q','--bare',str(source),str(bare))
        git('--git-dir',str(bare),'remote','remove','origin')
        local=worker.CandidateRepo(bare,self.baseline,self.gate,self.root,access_profile=wire.EXTENDED_PROFILE)
        self.catalog=local.source_index()
        self.readers=local.readers('website')
        self.config.update(accessProfile=wire.EXTENDED_PROFILE,readRepository=str(bare),readBaseline=self.baseline,diagnosticTurns=1,
                           callSeconds=20)
        self.code='scripts/qualification/source_extra.py'

    def expanded(self):
        request=EngineeringBrokerTests.request(self)
        request.update(baseline=self.baseline,sourceIndex=self.catalog,sourceIndexSha256=wire.digest(self.catalog),
                       readers=self.readers,editableIndex=[{'path':r['path'],'sha256':r['sha256']} for r in self.readers],
                       accessProfile=wire.EXTENDED_PROFILE,responseContract=wire.EXTENDED_RESPONSE_CONTRACT)
        request['key']=wire.request_key(request)
        return wire.parse_request(self.gate,request)

    def exercise(self,budget=False,interrupt=False,ambiguous=False):
        request=self.expanded(); calls=[];cut=[bool(interrupt)]
        def invoke(db,config,key,route,prompt,schema,images,kind):
            self.assertEqual(key,request['key'])
            if kind=='engineering_canary':
                self.assertEqual(schema,wire.EXTENDED_CANARY_SCHEMA)
                output={'decision':'canary','reason':'100042','targets':[wire.CANARY_TARGET],
                        'edits':[wire.CANARY_EDIT,wire.EXTENDED_CANARY_EDIT],'reads':[wire.EXTENDED_CANARY_READ]}
            elif not any(row[0]=='reader_engineering' for row in calls):
                output={'decision':'read_context','reason':'','targets':[],'edits':[],
                        'reads':[{'kind':'code','key':self.code,'page':0}]}
            elif budget:
                raise self.runtime.Refusal(429,'budget_exhausted')
            elif cut[0]:
                cut[0]=False
                if ambiguous:
                    attempt=str(uuid4())
                    with db:db.execute('INSERT INTO calls VALUES(?,?,?,NULL)',(attempt,key,kind))
                    calls.append((kind,attempt))
                raise KeyboardInterrupt
            else:
                self.assertIn('continueAfterReads',prompt)
                self.assertIn('éééé',prompt)
                output={'decision':'no_code','reason':'outside_reader_scope','targets':[],'edits':[],'reads':[]}
            attempt=str(uuid4());raw=json.dumps(output);sha=wire.hexsum(raw.encode())
            receipt={'provider':route['provider'],'access':route['access'],'route':route['route'],
                     'attemptId':attempt,'kind':kind,'nativeResponseSha256':sha}
            with db:
                db.execute('INSERT INTO calls VALUES(?,?,?,?)',(attempt,key,kind,json.dumps(receipt)))
            calls.append((kind,attempt))
            return raw,receipt
        self.runtime.call=invoke
        if interrupt:
            with self.assertRaises(KeyboardInterrupt):
                broker.propose(self.db,self.config,self.runtime,request,self.gate)
        result=broker.propose(self.db,self.config,self.runtime,request,self.gate)
        return result,calls,request

    def test_auth_runtime_dependency_refusal_is_precise_and_pre_dispatch(self):
        from urllib.error import HTTPError
        from io import BytesIO
        token=b'fixture-authorization-token-credential'
        headers={'X-Guide-Engineering-Token':token.decode()}
        request=self.expanded()
        token_file=self.root/'broker-token'
        token_file.write_bytes(token);token_file.chmod(0o600)
        consumer=worker.Broker('http://127.0.0.1:8123',token_file,20,self.gate)
        before=self.db.execute('SELECT COUNT(*) FROM calls').fetchone()[0]
        with patch.object(self.gate,'GIT','/nonexistent/immutable-git'):
            app=broker.application(self.config,token,self.runtime,self.gate)
            self.assertEqual(app.state.diagnostic_startup_issue,'reader_diagnostic_git_unavailable')
            with TestClient(app) as client:
                self.assertEqual(client.get(wire.ROUTING_PATH).status_code,403)
                route=client.get(wire.ROUTING_PATH,headers=headers)
                post=client.post(wire.PATH,headers=headers,json=request)
            for response in (route,post):
                self.assertEqual((response.status_code,response.json()),(503,{'error':'reader_diagnostic_git_unavailable'}))
            for operation in (consumer.routes,lambda:consumer.propose(request)):
                with patch.object(consumer.opener,'open',side_effect=HTTPError(consumer.url,503,'unavailable',{},BytesIO(route.content))):
                    with self.assertRaisesRegex(worker.BrokerUnavailable,'reader_diagnostic_git_unavailable'):
                        operation()
        self.assertIsNone(broker.diagnostic_preflight(self.gate,self.config))
        with patch.dict(self.config,readBaseline='a'*40):
            self.assertEqual(broker.diagnostic_preflight(self.gate,self.config),'reader_diagnostic_baseline_unavailable')
        with patch.dict(self.config,readRepository=str(self.root/'missing')):
            self.assertEqual(broker.diagnostic_preflight(self.gate,self.config),'reader_diagnostic_repository_unavailable')
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM calls').fetchone()[0],before)

    def test_new_index_mode_canary_and_scoped_paged_catalogue(self):
        request=self.expanded()
        request['codeIndexMode']='paged-v1';request['key']=wire.request_key(request)
        request=wire.parse_request(self.gate,request)
        self.assertIn('code_index',wire.PAGED_CANARY_SCHEMA['properties']['reads']['items']['properties']['kind']['enum'])
        reads=[{'kind':'code_index','key':'scripts','page':0}]
        self.assertEqual(wire.parse_answer({'decision':'read_context','reason':'','targets':[],'edits':[],'reads':reads},
                                           request,[] )['reads'],reads)
        page=broker.diagnostic_read(self.gate,self.config,request,reads[0],[])
        self.assertIn('source_extra.py',page['content'])
        row={'turn':1,'attemptId':str(uuid4()),'route':'b'*64,'nativeResponseSha256':'c'*64,
             'requestsSha256':'d'*64,'resultsSha256':'e'*64,'pages':[{k:v for k,v in page.items() if k!='content'}]}
        self.assertTrue(wire.valid_diagnostics([row],request))
        row['pages'][0]['catalogueSha256']='0'*64
        self.assertFalse(wire.valid_diagnostics([row],request))
        with self.assertRaises(ValueError):
            broker.diagnostic_read(self.gate,self.config,request,{'kind':'code_index','key':'gold','page':0},[])

    def test_v5_historical_real_source_test_caller_and_contract_discovery(self):
        import os
        base=os.getenv('ROCKINGEST_ACTUAL_BENCHMARK_ROOT')
        if not base:self.skipTest('optional actual reserved pre-fix source trees')
        root=Path(base)
        names=('prepared-source-number-v3','prepared-legend-cliff-v3','prepared-grade-systems-v2b')
        for name in names:
            with self.subTest(case=name):
                client=root/name/'client'
                observation=json.loads((client/'observation.json').read_bytes())
                repo=worker.CandidateRepo(client/'baseline.git',observation['baseline'],self.gate,self.root,
                                          access_profile=wire.EXTENDED_PROFILE)
                hold=observation['hold']
                request={'contract':wire.CONTRACT,'baseline':repo.baseline,'format':observation['format'],
                         'primaryWorkId':hold['workId'],'holds':[hold],'refs':observation['refs']}
                worker.expanded_reader_context(repo,observation['format'],[hold],request,mode='trace-v1')
                request['key']=wire.request_key(request)
                request=wire.parse_request(self.gate,request)
                self.assertLess(len(wire.packed(request).encode()),wire.MAX_BODY)
                index={row['path'] for row in request['sourceIndex']}
                self.assertIn('packages/climb-assembly/test/assemble.test.ts',index)
                self.assertIn('engine/rockingest_engine/contracts/rockexplorer.climb_delivery.schema.json',index)
                self.assertTrue('docs/rocksuite-climb-delivery.md' in index,'missing docs/rocksuite-climb-delivery.md')
                self.assertTrue('ops/production/rockingest-container-launcher' in index,'missing ops/production/rockingest-container-launcher')
                self.assertTrue('workers/guide_observer/tests/test_observer.py' in index,'missing workers/guide_observer/tests/test_observer.py')
                self.assertNotIn('scripts/qualification/compare_sources.py',index)
                editable={row['path'] for row in request['editableIndex']}
                self.assertNotIn('packages/climb-assembly/test/assemble.test.ts',editable)
                self.assertNotIn('engine/rockingest_engine/contracts/rockexplorer.climb_delivery.schema.json',editable)
                self.assertFalse(any('/gold/' in path or path.startswith('docs/evidence/') for path in index))
                config={**self.config,'readRepository':str(repo.path),'readBaseline':repo.baseline}
                query='printedLabel' if name==names[0] else 'physical_rock_unresolved' if name==names[1] else 'stage_printed_table_grade'
                read={'kind':'tree_search','key':'$tests' if name==names[0] else '$production','page':0,'query':query,'line':0}
                self.assertTrue(wire.search_selection(read,request,{hold['workId']}))
                page=broker.tree_search(self.gate,config,request,read)
                result=json.loads(page['content'])
                self.assertTrue(result['files'])
                self.assertGreater(result['scopeFileCount'],10)
                self.assertLessEqual(page['byteSize'],wire.READ_PAGE_BYTES)
                for row in result['files']:
                    self.assertIn(row['path'],index)
                if name==names[0]:
                    file=next(row for row in result['files'] if row['path']=='packages/climb-assembly/test/assemble.test.ts')
                    requirement=next(row for row in file['matches'] if 'toBeUndefined' in row['text'])
                    self.assertEqual(requirement['line'],184)
                    check=broker.code_query(self.gate,config,request,{'kind':'code_window','key':file['path'],
                        'page':0,'query':'','line':requirement['line']})
                    self.assertIn('printedLabel).toBeUndefined()',check['content'])
                if name==names[2]:
                    self.assertTrue(any(row['path']=='scripts/qualification/foreground_website_rows.py' for row in result['files']))
                refused={'kind':'tree_search','key':'scripts/qualification/gold','page':0,'query':'answer','line':0}
                self.assertFalse(wire.search_selection(refused,request,{hold['workId']}))

    def test_v5_native_tree_search_and_cited_abstention_journal(self):
        request=self.expanded();request['codeIndexMode']='trace-v1';request['responseContract']=wire.TRACE_RESPONSE_CONTRACT
        request['key']=wire.request_key(request);request=wire.parse_request(self.gate,request)
        calls=[];testpath='engine/tests/test_website_printed_grades.py'
        eid=request['refs'][0]['evidenceId']
        def invoke(db,config,key,route,prompt,schema,images,kind):
            calls.append(kind)
            if kind=='engineering_canary':
                self.assertEqual(schema,wire.TRACE_CANARY_SCHEMA)
                output={'decision':'canary','reason':'100042','targets':[wire.CANARY_TARGET],
                        'edits':[wire.CANARY_EDIT,wire.EXTENDED_CANARY_EDIT],
                        'reads':[wire.TRACE_CANARY_READ,wire.SEARCH_CANARY_WINDOW],'diagnosis':wire.EMPTY_DIAGNOSIS}
            elif len(calls)==2:
                self.assertIn('ordinaryTestCandidates',prompt)
                self.assertIn(testpath,prompt)
                output={'decision':'read_context','reason':'','targets':[],'edits':[],
                    'reads':[{'kind':'tree_search','key':'$tests','page':0,'query':'threshold','line':0}],
                    'diagnosis':wire.EMPTY_DIAGNOSIS}
            else:
                self.assertIn('assert threshold == 2',prompt)
                output={'decision':'no_code','reason':'outside_reader_scope','targets':[],'edits':[],'reads':[],
                    'diagnosis':{'cause':'test_or_invariant_conflict','action':'external_engineering_review',
                                 'explanation':'The existing test constrains the proposed change.',
                                 'codeRefs':[{'path':testpath,'line':2}],'evidenceIds':[eid]}}
            attempt=str(uuid4());raw=json.dumps(output);sha=wire.hexsum(raw.encode())
            receipt={'provider':route['provider'],'access':route['access'],'route':route['route'],
                'attemptId':attempt,'kind':kind,'nativeResponseSha256':sha}
            with db:db.execute('INSERT INTO calls VALUES(?,?,?,?)',(attempt,key,kind,json.dumps(receipt)))
            return raw,receipt
        self.runtime.call=invoke
        result=broker.propose(self.db,self.config,self.runtime,request,self.gate)
        self.assertEqual(result['reason'],'outside_reader_scope')
        self.assertEqual(calls,['engineering_canary','reader_engineering','reader_engineering'])
        self.assertTrue(wire.valid_diagnostics(result['diagnostics'],request))
        repo=worker.CandidateRepo(Path(self.config['readRepository']),self.baseline,self.gate,self.root,access_profile=wire.EXTENDED_PROFILE)
        self.assertIsNone(worker.confirmed_reply(result,request,repo=repo))
        bad=json.loads(json.dumps(result));bad['output']['diagnosis']['codeRefs'][0]['line']=99
        with self.assertRaisesRegex(worker.WorkBlocked,'reader_native_receipt_invalid'):
            worker.confirmed_reply(bad,request,repo=repo)
        self.assertEqual(result,broker.propose(self.db,self.config,self.runtime,request,self.gate))
        self.assertEqual(len(calls),3)
        page=result['diagnostics'][0]['pages'][0]
        self.assertEqual(page['locations'][0]['path'],testpath)
        bad=json.loads(json.dumps(result));bad['diagnostics'][0]['pages'][0]['locations'][0]['path']='reference.json'
        self.assertFalse(wire.valid_diagnostics(bad['diagnostics'],request))

    def test_v4_search_window_actual_historical_pre_fix_file_and_native_turn(self):
        import os
        actual_repo=os.getenv('ROCKINGEST_ACTUAL_CODE_REPOSITORY')
        actual_commit=os.getenv('ROCKINGEST_ACTUAL_GRADE_BASELINE')
        if actual_repo and actual_commit:
            path='scripts/qualification/foreground_website_rows.py'
            raw=self.gate.git(Path(actual_repo),'show',actual_commit+':'+path)
            symbols=broker.code_symbols(raw,path)
            self.assertGreater(len(raw),wire.READ_PAGE_BYTES*5)
            symbol=next(item for item in symbols if item['name']=='stage_printed_table_grade')
            found=broker.source_context(raw,'printed_grade_fields',path)
            self.assertTrue(any(row['symbol'] and row['symbol']['name']=='stage_printed_table_grade' for row in found['matches']))
            window=broker.code_window(raw,{'kind':'code_window','key':path,'page':0,'query':'','line':symbol['line']},
                                      {'sha256':wire.hexsum(raw)})
            self.assertIn('def stage_printed_table_grade(',window['content'])
            self.assertIn('printed_grade_fields(',window['content'])
            self.assertLessEqual(window['end']-window['start'],wire.READ_PAGE_BYTES+3)
        request=self.expanded();request['codeIndexMode']='search-v1';request['responseContract']=wire.SEARCH_RESPONSE_CONTRACT
        request['key']=wire.request_key(request);request=wire.parse_request(self.gate,request)
        calls=[]
        def invoke(db,config,key,route,prompt,schema,images,kind):
            calls.append(kind)
            if kind=='engineering_canary':
                self.assertEqual(schema,wire.SEARCH_CANARY_SCHEMA)
                output={'decision':'canary','reason':'100042','targets':[wire.CANARY_TARGET],
                    'edits':[wire.CANARY_EDIT,wire.EXTENDED_CANARY_EDIT],
                    'reads':[wire.SEARCH_CANARY_READ,wire.SEARCH_CANARY_WINDOW]}
            elif len(calls)==2:
                self.assertIn('"editableSymbols"',prompt)
                self.assertIn('"remainingDiagnosticTurns":1',prompt)
                output={'decision':'read_context','reason':'','targets':[],'edits':[],
                        'reads':[{'kind':'code_search','key':'scripts/qualification/website_printed_grades.py',
                                  'page':0,'query':'threshold','line':0},
                                 {'kind':'code_symbol','key':'scripts/qualification/website_printed_grades.py',
                                  'page':0,'query':'fixture_symbol','line':0}]}
            else:
                self.assertIn('submit a supported candidate or abstain now',prompt)
                self.assertIn('"remainingDiagnosticTurns":0',prompt)
                self.assertIn('threshold = 2',prompt)
                output={'decision':'no_code','reason':'outside_reader_scope','targets':[],'edits':[],'reads':[]}
            attempt=str(uuid4());raw=json.dumps(output);sha=wire.hexsum(raw.encode())
            receipt={'provider':route['provider'],'access':route['access'],'route':route['route'],
                'attemptId':attempt,'kind':kind,'nativeResponseSha256':sha}
            with db:db.execute('INSERT INTO calls VALUES(?,?,?,?)',(attempt,key,kind,json.dumps(receipt)))
            return raw,receipt
        self.runtime.call=invoke
        result=broker.propose(self.db,self.config,self.runtime,request,self.gate)
        self.assertEqual(result['reason'],'outside_reader_scope')
        self.assertEqual(calls,['engineering_canary','reader_engineering','reader_engineering'])
        self.assertTrue(wire.valid_diagnostics(result['diagnostics'],request))
        self.assertEqual(result['diagnostics'][0]['pages'][1]['selectedLine'],3)
        self.assertEqual(result,broker.propose(self.db,self.config,self.runtime,request,self.gate))
        self.assertEqual(len(calls),3)
        self.assertEqual(broker.structured_search({'field':{'grade':'6c'}},'grade')['matches'][0]['field'],'field.grade')

    def test_real_broker_structured_code_read_then_final_or_budget_stop(self):
        result,calls,request=self.exercise()
        self.assertEqual(result['reason'],'outside_reader_scope')
        self.assertEqual([x[0] for x in calls],['engineering_canary','reader_engineering','reader_engineering'])
        self.assertTrue(wire.valid_diagnostics(result['diagnostics'],request))
        [turn]=result['diagnostics'];self.assertEqual(turn['pages'][0]['key'],self.code)
        self.assertEqual(result,broker.propose(self.db,self.config,self.runtime,request,self.gate))
        self.assertEqual(len(calls),3)
        page=broker.code_page(self.gate,self.config,request,{'kind':'code','key':self.code,'page':1})
        self.assertEqual(turn['pages'][0]['end'],page['start'])
        self.assertIsNone(page['nextPage'])
        with self.assertRaises(ValueError):
            broker.code_page(self.gate,self.config,request,{'kind':'code','key':'scripts/qualification/gold/answer.py','page':0})

    def test_restart_continues_only_documented_read_and_never_ambiguous_attempt(self):
        result,calls,request=self.exercise(interrupt=True)
        self.assertEqual(result['reason'],'outside_reader_scope')
        self.assertEqual(len(calls),3)
        self.assertEqual(len(result['diagnostics']),1)

    def test_restart_with_unconfirmed_second_call_never_dispatches(self):
        result,calls,request=self.exercise(interrupt=True,ambiguous=True)
        self.assertEqual(result['reason'],'native_attempt_unconfirmed')
        self.assertEqual(len(calls),3)
        self.assertEqual(result,broker.propose(self.db,self.config,self.runtime,request,self.gate))
        self.assertEqual(len(calls),3)

    def test_deferred_edit_needs_the_actual_anchor_page(self):
        request=self.expanded()
        path='scripts/qualification/website_station_spans.py'
        request['readers']=[r for r in request['readers'] if r['path']!=path]
        request['key']=wire.request_key(request)
        wire.parse_request(self.gate,request)
        digest=next(r['sha256'] for r in request['editableIndex'] if r['path']==path)
        read=lambda page:{'kind':'code','key':path,'page':page}
        edit={'path':path,'baseSha256':digest,'before':'threshold = 4','after':'threshold = 5'}
        prov={'attemptId':str(uuid4()),'route':'a'*64,'nativeResponseSha256':'b'*64}
        broker.save_diagnostic(self.db,request,1,prov,[read(0)],[broker.code_page(self.gate,self.config,request,read(0))])
        with self.assertRaises(ValueError):
            broker.deferred_reader(self.db,self.gate,self.config,request,path,edit)
        prov['attemptId']=str(uuid4())
        broker.save_diagnostic(self.db,request,2,prov,[read(1)],[broker.code_page(self.gate,self.config,request,read(1))])
        raw=broker.deferred_reader(self.db,self.gate,self.config,request,path,edit)
        self.assertIn(edit['before'].encode(),raw)

    def test_external_finding_nullable_inventory_only_exact_independent_marker(self):
        request=self.expanded();hold=request['holds'][0];ref=request['refs'][0]
        hold.update(inventoryId=None,section=None)
        request['key']=wire.request_key(request)
        with self.assertRaises(ValueError):wire.parse_request(self.gate,request)
        request['externalFinding']={'contract':wire.EXTERNAL_FINDING,'findingId':'e'*64,
            **{k:hold[k] for k in ('sourceId','editionId','originalSha256')},
            'snapshot':ref['snapshot'],'evidenceSetSha256':'a'*64}
        request['key']=wire.request_key(request)
        self.assertEqual(wire.parse_request(self.gate,request),request)
        with self.assertRaises(self.runtime.Refusal) as blocked:
            broker.propose(self.db,self.config,self.runtime,request,self.gate)
        self.assertEqual(blocked.exception.reason,'reader_external_finding_not_commissioned')
        request['externalFinding']['sourceId']=str(uuid4());request['key']=wire.request_key(request)
        with self.assertRaises(ValueError):wire.parse_request(self.gate,request)

    def test_context_stop_does_not_charge_or_replay_budget_block(self):
        result,calls,request=self.exercise(budget=True)
        self.assertEqual(result['reason'],'diagnostic_budget_exhausted')
        self.assertEqual(len(calls),2)
        self.assertEqual(result,broker.propose(self.db,self.config,self.runtime,request,self.gate))
        self.assertEqual(len(calls),2)
