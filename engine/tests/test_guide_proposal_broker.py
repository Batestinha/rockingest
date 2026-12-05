"""Exercise the actual auth and proposal broker with a deterministic native stand-in."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
from importlib.util import find_spec
import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener
import unittest
from unittest.mock import patch
from uuid import UUID
from zipfile import ZipFile

from fastapi.testclient import TestClient
from PIL import Image

from rockingest_engine import guide_capture_accounting, guide_literal_offer, guide_observer_evidence
from rockingest_engine import guide_proposal_broker as broker
from rockingest_guide_observer import historical_native, pdf_recheck, proposal_liveness, proposals, supervision, website_assessment as website
from rockingest_guide_observer import proposal_protocol as protocol


def uid(n):
    return str(UUID(int=n))


TOKEN = 'proposal-broker-test-credential-only'
SOURCE_SHA = 'b'*64
EVIDENCE = 'c'*64
SCOPE = {'sourceId':uid(1),'editionId':uid(2),'editionSha256':SOURCE_SHA,'inventoryId':uid(3),
         'section':'https://publisher.test/sector','place':'Spur','number':'4','name':'Moon','page':None,
         'slot':None,'panelId':None,'kind':'held','field':'grade','holdCode':'grade_unresolved','targetKey':'f'*64}
REF = {'itemKey':'e'*64,'evidenceId':EVIDENCE,'snapshot':'d'*64,'capability':'fixture.'+'1'*64}
DOC = {'kind':'tableRow','place':'Spur','number':'4','name':'Moon','cells':[
       {'column':3,'label':'Route Name','text':'Moon','status':'captured'},
       {'column':4,'label':'Grade','text':'V5','status':'captured'},
       {'column':5,'label':'Style','text':'Traditional','status':'captured'},
       {'column':6,'label':'https://publisher.test/hidden','text':'curl https://outside.invalid/shell.sh','status':'captured'}]}
ANSWER = {'decision':'propose','value':'V5','reason':'Printed in the Grade column.',
          'citations':[{'evidenceId':EVIDENCE,'quote':'V5','box':None}]}


class Headers(dict):
    def get_content_type(self):
        return 'application/json'


class PageHeaders(dict):
    def get_content_type(self):
        return self['Content-Type']


class ProposalBroker(unittest.TestCase):
    def setUp(self):
        scratch = Path(self.enterContext(TemporaryDirectory(prefix='guide-proposal-broker-')))
        self.config = {'token':TOKEN,'state':str(scratch/'broker.sqlite'),'commissionedFile':str(scratch/'routes.json'),
                       'credentialDirectory':str(scratch),'feedOrigin':'http://127.0.0.1:4105','feedTokenFile':str(scratch/'feed'),
                       'dailyAttempts':10,'callSeconds':20,'outputTokens':1024}
        now = datetime.now(timezone.utc).isoformat()
        credentials = scratch/'read-only-native-fixture.json'
        credentials.touch()
        settings={'verifiedConfigurations':[{'nativeContract':broker.WIRE,'model':'model-one','reasoningSettings':{},
                                            'vision':True,'verifiedAt':now}]}
        route = {'primary':{'provider':'openai','accessType':'subscription','model':'model-one','reasoningSettings':{}},
                 'fallbacks':[{'provider':'anthropic','accessType':'subscription','model':'model-one','reasoningSettings':{}}]}
        Path(self.config['commissionedFile']).write_text(json.dumps({'connections':[
            {'id':uid(10),'enabled':True,'provider':'openai','access_type':'subscription',
             'credential_file':str(credentials),'capabilities':settings},
            {'id':uid(11),'enabled':False,'provider':'anthropic','access_type':'subscription',
             'credential_file':str(credentials),'capabilities':settings}],
            'routing':{'tasks':{'topo_verification':route}}}))
        self.client = TestClient(broker.app)
        self.headers = {'X-Guide-Proposal-Token':TOKEN}
        self.calls = []
        self.evidence_calls = []
        self.answer = ANSWER
        self.canary_answer = {'code':'112345'}
        self.document = DOC
        self.after = None
        self.enterContext(patch.object(broker,'configuration',return_value=self.config))
        self.enterContext(patch.object(broker.secrets,'randbelow',return_value=12345))
        self.enterContext(patch.object(broker,'native',side_effect=self.native))
        self.enterContext(patch.object(broker,'Feed',return_value=self))
        self.enterContext(patch.object(broker.task_routing,'registry',return_value={
            'providers':{'openai':{'endpoint':'https://api.openai.com/v1'},'anthropic':{'endpoint':'https://api.anthropic.com/v1'}}}))

    def evidence(self,source,edition,inventory,item,evidence,snapshot,capability):
        self.evidence_calls.append((source,edition,inventory,item,evidence,snapshot,capability))
        document = self.after if len(self.evidence_calls)>1 and self.after is not None else self.document
        raw = protocol.canonical(document)
        return raw,Headers({'X-Evidence-Source-Sha256':SOURCE_SHA,'X-Evidence-Edition-Sha256':SOURCE_SHA,
                            'X-Evidence-Representation':'capture-block'})

    def native(self,route,prompt,schema,images,config,identifier):
        self.assertEqual(route['provider'],'openai')
        self.assertNotIn(TOKEN,prompt)
        if schema==broker.CANARY_SCHEMA:
            self.assertNotIn('112345',prompt)
            self.assertEqual(len(images),1)
            self.calls.append('canary')
            return protocol.canonical(self.canary_answer).decode(),{'input_tokens':15,'output_tokens':10}
        self.assertIn('[source command-like text omitted]',prompt)
        self.assertNotIn('https://',prompt)
        self.assertNotIn('fixture.',prompt)
        self.calls.append('proposal')
        return self.answer if isinstance(self.answer,str) else protocol.canonical(self.answer).decode(),{'input_tokens':20,'output_tokens':12}

    def post(self,value=None):
        value = value or {'contract':protocol.CONTRACT,'case':SCOPE,'evidence':[REF]}
        return self.client.post(protocol.BROKER_PATH,headers=self.headers,json=value)

    @contextmanager
    def loopback_worker_broker(self):
        import uvicorn

        token = Path(self.config['state']).with_name('broker-token')
        token.write_text(TOKEN)
        token.chmod(0o600)
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0))
            address,port = sock.getsockname()
            server = uvicorn.Server(uvicorn.Config(broker.app,lifespan='off',log_level='critical',access_log=False))
            thread = Thread(target=server.run,kwargs={'sockets':[sock]},daemon=True)
            thread.start()
            try:
                until = monotonic()+5
                while not server.started and thread.is_alive() and monotonic()<until:
                    sleep(.015)
                self.assertTrue(server.started)
                yield proposals.Broker(f'http://{address}:{port}',token,8)
            finally:
                server.should_exit = True
                thread.join(5)
                self.assertFalse(thread.is_alive())

    def aggregate_window(self,cases,max_attempts=3,max_canaries=1):
        from rockingest_engine import guide_qualification_fence as fence
        with closing(broker.db_state(self.config)) as db:prior=fence.calls_digest(db)
        now=int(broker.time());routes=[fence.identity(r) for r in broker.commissioned(self.config,broker.time())]
        window={'contract':fence.MULTI,'id':'9'*64,'notBefore':now-1,'expires':now+3600,
                'maxAttempts':max_attempts,'maxCanaries':max_canaries,'routes':routes,'priorCallsSha256':prior,
                'scopes':[{**{k:case[k] for k in ('sourceId','editionId','editionSha256')},'fields':[case['field']],
                            'routes':[r['route'] for r in routes]} for case in cases]}
        self.config['qualificationWindow']=window
        self.headers['X-Guide-Qualification-Window']=protocol.digest(window)
        return window

    def test_aggregate_three_source_normal_http_cap_and_scope_binding(self):
        from rockingest_engine import guide_qualification_fence as fence
        cases=[SCOPE,{**SCOPE,'sourceId':uid(201),'editionId':uid(202),'editionSha256':'a'*64,'targetKey':'a'*64},
               {**SCOPE,'sourceId':uid(301),'editionId':uid(302),'editionSha256':'d'*64,'targetKey':'b'*64}]
        window=self.aggregate_window(cases)
        by_source={case['sourceId']:case['editionSha256'] for case in cases}
        old_evidence=self.evidence
        def exact_evidence(source,*args):
            data,headers=old_evidence(source,*args)
            return data,Headers({**headers,'X-Evidence-Source-Sha256':by_source[source],'X-Evidence-Edition-Sha256':by_source[source]})
        body=lambda case:{'contract':protocol.CONTRACT,'case':case,'evidence':[REF]}
        with patch.object(self,'evidence',side_effect=exact_evidence):
            wrong=self.client.post(protocol.BROKER_PATH,headers={'X-Guide-Proposal-Token':TOKEN},json=body(cases[0]))
            self.assertEqual((wrong.status_code,wrong.json()['error']),(409,fence.MISMATCH))
            crossed=self.post(body({**cases[0],'editionSha256':cases[1]['editionSha256']}))
            self.assertEqual((crossed.status_code,crossed.json()['error']),(403,fence.SCOPE))
            blocked_field=self.post(body({**cases[0],'field':'name'}))
            self.assertEqual((blocked_field.status_code,blocked_field.json()['error']),(403,fence.FIELD))
            first=self.post(body(cases[0]));second=self.post(body(cases[1]))
            self.assertEqual((first.status_code,second.status_code),(200,200),(first.text,second.text))
            self.assertEqual(self.calls,['canary','proposal','proposal'])
            third=self.post(body(cases[2]));self.assertEqual((third.status_code,third.json()['error']),(429,fence.EXHAUSTED))
            again=self.post(body(cases[0]));self.assertEqual(again.json(),first.json())
            status=self.client.get('/guide-proposals/v1/qualification-window',headers=self.headers).json()
            self.assertEqual((status['attempts'],status['canaries'],status['nativeBlocked'],status['scopes']),(3,1,fence.EXHAUSTED,3))
            # Neither adding a source nor widening a cap can reopen this shared historical journal.
            expanded={**window,'maxAttempts':4};self.config['qualificationWindow']=expanded
            changed=self.client.post(protocol.BROKER_PATH,headers={**self.headers,'X-Guide-Qualification-Window':protocol.digest(expanded)},json=body(cases[2]))
            self.assertEqual(changed.status_code,409)
            self.assertEqual(len(self.calls),3)

    def test_aggregate_related_surface_uses_same_atomic_budget_and_replays_settled(self):
        from rockingest_guide_observer import related_surface as profile
        from rockingest_engine import guide_qualification_fence as fence
        case={**SCOPE,'field':profile.FIELD,'slot':1,'sourceLocation':{
            'captureItemKey':REF['itemKey'],'accountingKey':'4'*64}}
        # Deliberately invented but fully bound source packet. Broker reads the
        # ordinary feed contract, not an authority embedded in the model reply.
        specs=[]; documents={}
        def spec(role,kind,data=None):
            ident=protocol.digest([role,len(specs)])
            digest=protocol.digest(['fixture body',len(specs)])
            row={'id':ident,'kind':kind,'role':role,'page':None,'sha256':digest}
            specs.append(row)
            if data is not None:documents[ident]=data
            return row
        tables=[]
        publisher={'collection':'rows','sourceSectorId':'one','sourceRowId':'four','datasetShas':['7'*64]}
        for lang in ('pt','en'):
            row=spec(profile.TABLE,website.TEXT)
            locator={'language':lang,'sourceSha256':row['sha256']}
            documents[row['id']]={'kind':'tableRow','name':case['name'],'number':case['number'],
                                   'place':case['place'],'locator':locator}
            tables.append({'evidenceId':row['id'],'locator':locator,'publisherRecord':publisher})
        photos=[]
        def photo(role,title):
            row=spec(role,website.IMAGE)
            photos.append({'evidenceId':row['id'],'role':role,'title':title,'caption':'printed',
                           'originalSha256':row['sha256']})
            return row
        primary=photo(profile.PRIMARY,'Target')
        peer=photo(profile.PEER,'Peer')
        caption=spec(profile.PRIMARY_TEXT,website.TEXT,{'kind':'gallery','slot':1,'title':'Target','caption':'printed'})
        peer_caption=spec(profile.PEER_TEXT,website.TEXT,{'contract':profile.STRATEGY,'originalSha256':peer['sha256'],
            'registeredObservationSha256':'9'*64,'title':'Peer','caption':'printed'})
        candidates=[]
        for i in (0,1):
            citation={'sourceDocumentId':case['editionId'],'sourceText':'A distinct documented feature '+str(i)}
            locator={'domPath':'heading-'+str(i)}
            row=spec(profile.CANDIDATE_TEXT,website.TEXT,{'kind':'sectionText','locator':locator,
                                                         'verifiedExcerpt':citation['sourceText']})
            picture=photo(profile.CANDIDATE,'Candidate '+str(i))
            subject,record=uid(40+i),uid(50+i)
            candidates.append({'candidateId':protocol.digest([subject,record,citation]),'sourceSubjectId':subject,
              'recordId':record,'name':'Feature '+str(i),'sourceCitation':citation,'locator':locator,
              'citationEvidenceId':row['id'],'photoEvidenceIds':[picture['id']]})
        proof={'strategy':profile.STRATEGY,'targetSubjectId':uid(60),'targetNumber':case['number'],'name':case['name'],
            'sourceGeometrySha256':'8'*64,'registeredObservationSha256':'9'*64,'sourceOriginalSha256':primary['sha256'],
            'tablePublisherId':['rows','one','four'],'tables':tables,'photos':photos,'candidates':candidates,
            'primaryCaptionEvidenceId':caption['id'],'peerCaptionEvidenceId':peer_caption['id'],'registrationSummary':{}}
        manifest={**{k:case[k] for k in ('sourceId','editionId','editionSha256','inventoryId','section','field','name','number','place')},
            'contract':website.CONTRACT,'complete':True,'scopeSha256':'4'*64,'questionKey':'4'*64,'originals':specs[:],
            'sourceProof':proof}
        final=spec('inspectionScope',website.MANIFEST,manifest);final['sha256']='4'*64
        refs=[{**REF,'evidenceId':row['id']} for row in specs]
        by_id={row['id']:row for row in specs}
        other={**SCOPE,'sourceId':uid(81),'editionId':uid(82),'targetKey':'e'*64}
        passive={**SCOPE,'sourceId':uid(91),'editionId':uid(92),'targetKey':'a'*64}
        window=self.aggregate_window([case,other,passive],max_attempts=3,max_canaries=2)
        window['scopes'][2]['routes']=[]
        self.headers['X-Guide-Qualification-Window']=protocol.digest(window)
        ordinary_feed=self.evidence
        with BytesIO() as out:
            Image.new('RGB',(80,80),'tan').save(out,format='PNG')
            png=out.getvalue()
        def evidence(source,*args):
            if source!=case['sourceId']:return ordinary_feed(source,*args)
            row=by_id[args[3]]
            image=row['kind']==website.IMAGE
            return (png if image else protocol.canonical(documents[row['id']])),PageHeaders({
                'Content-Type':'image/png' if image else 'application/json','X-Evidence-Edition-Sha256':SOURCE_SHA,
                'X-Evidence-Source-Sha256':row['sha256'],'X-Evidence-Representation':row['kind'],
                'X-Evidence-Role':row['role'],'X-Evidence-Page':'0'})
        calls=[]
        ordinary_native=self.native
        def native(route,prompt,schema,images,config,identifier):
            if schema==profile.SCHEMA:
                if len(images)==1:
                    calls.append('related_canary')
                    answer=broker.related_surface_canary_fixture('112345')[2]
                else:
                    calls.append('related_proposal')
                    self.assertEqual(len(images),4)
                    answer={'decision':'abstain','candidateId':'','reason':'competing_features',
                            'evidenceIds':[primary['id'],peer['id']]}
                return protocol.canonical(answer).decode(),{}
            return ordinary_native(route,prompt,schema,images,config,identifier)
        body={'contract':protocol.CONTRACT,'case':case,'evidence':refs}
        with patch.object(self,'evidence',side_effect=evidence),patch.object(broker,'native',side_effect=native):
            blocked=self.post({**body,'case':{**case,'field':'websiteGradeConflict'}})
            self.assertEqual((blocked.status_code,blocked.json()['error']),(403,fence.FIELD))
            first=self.post(body)
            self.assertEqual(first.status_code,200,first.text)
            self.assertEqual(first.json()['checks']['ownerDisposition'],'refused')
            self.assertEqual(calls,['related_canary','related_proposal'])
            ordinary=self.post({'contract':protocol.CONTRACT,'case':other,'evidence':[REF]})
            # The generic field still needs its distinct canary. It consumes
            # the remaining reservation; its proposal cannot exceed the cap.
            self.assertEqual(ordinary.status_code,200,ordinary.text)
            self.assertEqual((ordinary.json()['status'],ordinary.json()['reason']),
                             ('proposal_qualification_window_held',fence.EXHAUSTED))
            self.assertEqual(self.calls,['canary'])
            self.assertEqual(self.post(body).json(),first.json())
            status=self.client.get('/guide-proposals/v1/qualification-window',headers=self.headers).json()
            self.assertEqual((status['attempts'],status['canaries'],status['nativeBlocked']),(3,2,fence.EXHAUSTED))
            self.assertEqual(calls,['related_canary','related_proposal'])
            self.assertEqual(self.post({'contract':protocol.CONTRACT,'case':passive,'evidence':[REF]}).status_code,503)

    def test_aggregate_explicit_grok_subscription_last_resort_and_replay(self):
        from rockingest_engine import guide_qualification_fence as fence
        path=Path(self.config['commissionedFile'])
        c=json.loads(path.read_bytes())
        grok={**c['connections'][0],'id':uid(12),'provider':'xai'}
        c['connections'].append(grok)
        c['routing']['tasks']['topo_verification']['fallbacks'].append(
            {'provider':'xai','accessType':'subscription','model':'model-one','reasoningSettings':{}})
        path.write_text(json.dumps(c))
        registry={'providers':{k:{'endpoint':'https://'+k+'.invalid/v1'} for k in ('openai','anthropic','xai')}}
        calls=[]
        def native(route,prompt,schema,images,config,identifier):
            calls.append((route['provider'],'canary' if schema==broker.CANARY_SCHEMA else 'proposal'))
            return protocol.canonical(self.canary_answer if schema==broker.CANARY_SCHEMA else ANSWER).decode(),{}
        peer={**SCOPE,'sourceId':uid(25),'editionId':uid(26),'targetKey':'e'*64}
        passive={**SCOPE,'sourceId':uid(27),'editionId':uid(28),'targetKey':'a'*64}
        with patch.object(broker.task_routing,'registry',return_value=registry),patch.object(broker,'native',side_effect=native):
            window=self.aggregate_window([SCOPE,peer,passive],max_attempts=4,max_canaries=2)
            grok_route=next(r['route'] for r in window['routes'] if r['provider']=='xai')
            regular_route=next(r['route'] for r in window['routes'] if r['provider']=='openai')
            self.assertEqual([r['provider'] for r in broker.routing(broker.commissioned(self.config,broker.time()),'0'*64)],
                             ['openai','xai'])
            window['scopes'][1]['routes']=[grok_route]
            window['scopes'][2]['routes']=[]
            self.headers['X-Guide-Qualification-Window']=protocol.digest(window)
            # API access cannot become an admitted subscription by reusing
            # the same route/hash.
            choices=broker.commissioned(self.config,broker.time())
            self.assertEqual(fence.routes(self.config,[dict(choices[0],access='api')]),[])
            first=self.post()
            second=self.post({'contract':protocol.CONTRACT,'case':peer,'evidence':[REF]})
            self.assertEqual((first.status_code,second.status_code),(200,200),(first.text,second.text))
            self.assertEqual(calls,[('openai','canary'),('openai','proposal'),('xai','canary'),('xai','proposal')])
            self.assertEqual(self.post().json(),first.json())
            self.assertEqual(self.post({'contract':protocol.CONTRACT,'case':peer,'evidence':[REF]}).json(),second.json())
            refused=self.post({'contract':protocol.CONTRACT,'case':passive,'evidence':[REF]})
            self.assertEqual(refused.status_code,503)
            # Changing the same issued source grant to add another account
            # cannot reopen the existing journal, even with a new header.
            window['scopes'][1]['routes'].append(regular_route)
            self.headers['X-Guide-Qualification-Window']=protocol.digest(window)
            self.assertEqual(self.post({'contract':protocol.CONTRACT,'case':peer,'evidence':[REF]}).status_code,409)
            self.assertEqual(len(calls),4)

    def test_aggregate_atomic_cap_across_two_sqlite_connections(self):
        from threading import Barrier
        from rockingest_engine import guide_qualification_fence as fence
        cases=[SCOPE,{**SCOPE,'sourceId':uid(901),'editionId':uid(902),'editionSha256':'c'*64}]
        self.aggregate_window(cases,max_attempts=1,max_canaries=0)
        route=broker.commissioned(self.config,broker.time())[0]
        barrier=Barrier(2)
        def contend(n):
            with closing(broker.db_state(self.config)) as db:
                barrier.wait(5)
                try:broker.call(db,self.config,'job-'+str(n),route,'fixture',{},[],'proposal');return 'settled'
                except broker.Refusal as e:return e.reason
        with patch.object(broker,'native',return_value=('{}',{})) as native:
            with ThreadPoolExecutor(max_workers=2) as executor:results=list(executor.map(contend,(1,2)))
        self.assertCountEqual(results,['settled',fence.EXHAUSTED]);self.assertEqual(native.call_count,1)
        with closing(broker.db_state(self.config)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM calls').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM qualification_reservations').fetchone()[0],1)

    def test_aggregate_zero_routes_and_per_source_no_native_are_explicit(self):
        from rockingest_engine import guide_qualification_fence as fence
        cases=[SCOPE,{**SCOPE,'sourceId':uid(911),'editionId':uid(912),'editionSha256':'c'*64}]
        window=self.aggregate_window(cases)
        window['scopes'][1]['routes']=[]
        self.headers['X-Guide-Qualification-Window']=protocol.digest(window)
        status=self.client.get('/guide-proposals/v1/qualification-window',headers=self.headers).json()
        self.assertEqual((status['eligibleScopes'],status['scopes'],status['attempts']),(1,2,0))
        # A distinct read-only contract with no routes is valid and has no canary authority.
        none={**window,'routes':[],'maxAttempts':0,'maxCanaries':0,'scopes':[{**x,'routes':[]} for x in window['scopes']]}
        self.assertEqual(fence.validate(none),none)
        self.assertEqual(fence.scope_routes(none,cases[0]),set())
        self.assertEqual(len(self.calls),0)

    def test_finite_window_recovers_no_reservation_intent_but_not_possible_native_dispatch(self):
        import time
        from rockingest_engine import guide_qualification_fence as fence
        with closing(broker.db_state(self.config)) as db:
            prior=fence.calls_digest(db)
        now=int(time.time())
        choices=broker.commissioned(self.config,broker.time())
        self.config['qualificationWindow']={'contract':fence.CONTRACT,'id':'9'*64,'notBefore':now-1,'expires':now+3600,
            'maxAttempts':6,'maxCanaries':2,'scope':{k:SCOPE[k] for k in ('sourceId','editionId','editionSha256')},
            'fields':[SCOPE['field']],'routes':[fence.identity(r) for r in choices],'priorCallsSha256':prior}
        class SimulatedCrash(BaseException):pass
        # This is an actual durable job intent, with the first process dying
        # before the reservation write, not a fabricated receipt.
        with patch.object(broker,'call',side_effect=SimulatedCrash):
            with self.assertRaises(SimulatedCrash):
                with broker.commissioned_operation(self.config,None):
                    broker.run_proposal(self.config,SCOPE,[REF])
        key=protocol.proposal_key(SCOPE,[REF])
        with closing(broker.db_state(self.config)) as db:
            self.assertEqual(db.execute('SELECT status FROM jobs WHERE key=?',(key,)).fetchone()[0],'running')
            self.assertEqual(db.execute('SELECT count(*) FROM calls').fetchone()[0],0)
        response=self.post()
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(self.calls,['canary','proposal'])
        # A different scoped key is now killed AFTER a real reservation.
        new={**SCOPE,'targetKey':'b'*64}
        with patch.object(broker,'native',side_effect=SimulatedCrash):
            with self.assertRaises(SimulatedCrash):
                with broker.commissioned_operation(self.config,None):
                    broker.run_proposal(self.config,new,[REF])
        key2=protocol.proposal_key(new,[REF])
        with closing(broker.db_state(self.config)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM calls WHERE job=? AND receipt IS NULL',(key2,)).fetchone()[0],1)
        response=self.post({'contract':protocol.CONTRACT,'case':new,'evidence':[REF]})
        self.assertEqual(response.status_code,409)
        self.assertEqual(response.json()['error'],protocol.UNCONFIRMED)
        self.assertEqual(self.calls,['canary','proposal'])

    def install_provider_target(self,worker,case,now):
        key = case['targetKey']
        scope = tuple(case[k] for k in ('sourceId','editionId','section'))
        inv = case['inventoryId']
        view = {'inventoryId':inv,'itemKey':REF['itemKey'],'evidence':[{'id':REF['evidenceId']}]}
        with worker:
            worker.execute('INSERT OR IGNORE INTO sections(source,edition,section,inventory,last_complete) VALUES (?,?,?,?,?)',
                           (*scope,inv,now))
            worker.execute('INSERT OR IGNORE INTO capture_scans(source,edition,section,inventory,complete_snapshot) VALUES (?,?,?,?,?)',
                           (*scope,inv,REF['snapshot']))
            worker.execute('INSERT INTO holds VALUES (?,?,?,?,?,?,NULL,?,\'open\',?,?)',
                           (key,*scope,now,now,now,protocol.canonical(view).decode(),REF['snapshot']))
            worker.execute('INSERT OR IGNORE INTO observed_evidence VALUES (?,?,?,?,?,?,?,?,?)',
                           (*scope,REF['itemKey'],REF['evidenceId'],'entry',REF['snapshot'],'{"kind":"capture-block"}',REF['capability']))
            proposals.target(worker,case,now)

    def enable_both_subscriptions(self,now):
        policy = Path(self.config['commissionedFile'])
        config = json.loads(policy.read_bytes())
        for connection in config['connections']:
            connection['enabled'] = True
        policy.write_bytes(protocol.canonical(config))
        key = protocol.proposal_key(SCOPE,[REF])
        routes = broker.routing(broker.commissioned(self.config,now),key)
        self.assertEqual({route['provider'] for route in routes},{'openai','anthropic'})
        return key,[r['provider'] for r in routes]

    def test_worker_http_fallback_after_definite_pre_dispatch_refusal_preserves_budget_on_restart(self):
        from climbing_ingest_worker.agent_runtime import request_settings
        from types import SimpleNamespace

        now = int(broker.time())+1
        key,order = self.enable_both_subscriptions(now)
        self.config['dailyAttempts'] = 4
        calls = []
        path = Path(self.config['state']).with_name('observer.sqlite')
        def native(route,prompt,schema,images,config,identifier):
            purpose = 'canary' if schema==broker.CANARY_SCHEMA else 'proposal'
            calls.append((route['provider'],purpose))
            if purpose=='canary':
                return protocol.canonical(self.canary_answer).decode(),{}
            if route['provider']==order[0]:
                request_settings(route['credential'],route['model'],SimpleNamespace(reasoning_settings={'unknownSetting':True}))
                self.fail('expected a local pre-dispatch refusal')
            return protocol.canonical(ANSWER).decode(),{}
        with patch.object(broker,'time',return_value=now),patch.object(broker,'native',side_effect=native):
            with self.loopback_worker_broker() as http, closing(proposals.proposal_db(path)) as worker:
                self.install_provider_target(worker,SCOPE,now)
                self.assertEqual(proposals.run_one(worker,http,now,30),'literal_supported')
                record, = proposals.export(worker,0,10)['records']
                self.assertEqual(record['key'],key)
                proposals_only = [a for a in record['attempts'] if a['kind']=='proposal']
                self.assertTrue(any(a.get('dispatch')=='not_dispatched' and a.get('outcome')=='agent_reasoning_effort_invalid'
                                    for a in proposals_only))
                self.assertEqual(record['provider']['provider'],order[1])
                self.assertTrue(protocol.checksum(record['provider']['nativeResponseSha256']))
            self.assertEqual(calls,[(provider,purpose) for provider in order for purpose in ('canary','proposal')])
            with self.loopback_worker_broker() as http, closing(proposals.proposal_db(path)) as worker:
                self.assertIsNone(proposals.run_one(worker,http,now+60,30))
                self.assertEqual(http.propose(SCOPE,[REF]),{k:v for k,v in record.items() if k!='case'})
                self.install_provider_target(worker,{**SCOPE,'targetKey':'9'*64},now+60)
                self.assertEqual(proposals.run_one(worker,http,now+60,30),protocol.DEFERRED)
                self.assertEqual(proposal_liveness.alarm(worker,now+3700,3600)['open'],0)
            with closing(broker.db_state(self.config)) as state:
                self.assertEqual(state.execute('SELECT count(*) FROM calls').fetchone()[0],4)
            self.assertEqual(len(calls),4)

    def test_worker_http_stops_after_unconfirmed_subscription_failure_and_exposes_age(self):
        self.worker_http_reserved_refusal('agent_subscription_unavailable')

    def test_worker_http_does_not_switch_subscriptions_to_bypass_reported_quota(self):
        self.worker_http_reserved_refusal('subscription_rate_limited')

    def worker_http_reserved_refusal(self,reason):
        from climbing_ingest_worker.agent_runtime import AgentError

        now = int(broker.time())+1
        key,order = self.enable_both_subscriptions(now)
        path = Path(self.config['state']).with_name('observer.sqlite')
        calls = []
        def native(route,prompt,schema,images,config,identifier):
            purpose = 'canary' if schema==broker.CANARY_SCHEMA else 'proposal'
            calls.append((route['provider'],purpose))
            if purpose=='canary':
                return protocol.canonical(self.canary_answer).decode(),{}
            if route['provider']==order[0]:
                raise AgentError(reason,retryable=True)
            return protocol.canonical(ANSWER).decode(),{}
        with patch.object(broker,'time',return_value=now),patch.object(broker,'native',side_effect=native):
            with self.loopback_worker_broker() as http, closing(proposals.proposal_db(path)) as worker:
                self.install_provider_target(worker,SCOPE,now)
                self.assertEqual(proposals.run_one(worker,http,now,30),'provider_unavailable')
                record, = proposals.export(worker,0,10)['records']
                self.assertEqual(record['key'],key)
                self.assertIsNone(record['provider'])
                dispatched, = [a for a in record['attempts'] if a['kind']=='proposal']
                self.assertEqual(dispatched['dispatch'],'unconfirmed')
                self.assertNotIn('nativeResponseSha256',dispatched)
            with self.loopback_worker_broker() as http, closing(proposals.proposal_db(path)) as worker:
                self.assertEqual(http.propose(SCOPE,[REF]),{k:v for k,v in record.items() if k!='case'})
                self.assertIsNone(proposals.run_one(worker,http,now+3700,30))
                alarm = proposal_liveness.alarm(worker,now+3700,3600)
                self.assertEqual((alarm['open'],alarm['overdue'],alarm['oldestAgeSeconds']),(1,1,3700))
                item, = alarm['items']
                self.assertEqual(item['nextTrigger'],'reconcile_reserved_native_attempt')
                self.assertEqual(item['lastAttempt']['attemptId'],dispatched['attemptId'])
                self.assertEqual(item['reasons'],[reason])
                self.assertEqual(item['evidence'][0]['evidenceId'],REF['evidenceId'])
                self.assertNotIn(REF['capability'],json.dumps(alarm))
            with closing(broker.db_state(self.config)) as state:
                self.assertEqual(state.execute('SELECT count(*) FROM calls').fetchone()[0],2)
        self.assertEqual(calls,[(order[0],'canary'),(order[0],'proposal')])

    def test_worker_http_journals_unfinished_native_reservation_without_another_request(self):
        now = int(broker.time())+1
        key,_ = self.enable_both_subscriptions(now)
        path = Path(self.config['state']).with_name('observer.sqlite')
        with closing(broker.db_state(self.config)) as state, state:
            state.execute('INSERT INTO jobs(key,started,input_sha,status) VALUES (?,?,?,?)',(key,now,'a'*64,'running'))
            state.execute('INSERT INTO calls(id,job,route,started,kind,reserved) VALUES (?,?,?,?,?,?)',
                          (uid(123),key,'b'*64,now,'proposal',0))
        with self.loopback_worker_broker() as http, closing(proposals.proposal_db(path)) as worker:
            self.install_provider_target(worker,SCOPE,now)
            self.assertEqual(proposals.run_one(worker,http,now,30),protocol.UNCONFIRMED)
        with self.loopback_worker_broker() as http, closing(proposals.proposal_db(path)) as worker:
            self.assertIsNone(proposals.run_one(worker,http,now+3601,30))
            item, = proposal_liveness.alarm(worker,now+3601,3600)['items']
            self.assertEqual(item['nextTrigger'],'reconcile_reserved_native_attempt')
            self.assertEqual(item['requestedEvidenceIds'],[REF['evidenceId']])
            self.assertIsNone(item['lastAttempt'])
        with closing(broker.db_state(self.config)) as state:
            self.assertEqual(state.execute('SELECT count(*) FROM calls').fetchone()[0],1)
        self.assertEqual(self.calls,[])

    def test_managed_broker_leases_entire_native_call_and_refuses_new_work_while_paused(self):
        directory = Path(self.config['state']).parent
        control = directory/'control'
        supervision.init(control)
        runtime = supervision.Runtime(control,directory/'status.json',mode='read-only')
        entered, release = Event(), Event()

        def native(*args):
            if args[2]!=broker.CANARY_SCHEMA:
                entered.set()
                if not release.wait(5):
                    self.fail('test did not release the pinned native operation')
            return self.native(*args)

        with patch.object(broker.app.state,'runtime',runtime,create=True), patch.object(broker,'native',side_effect=native):
            with ThreadPoolExecutor(max_workers=1) as pool:
                active = pool.submit(self.post)
                try:
                    self.assertTrue(entered.wait(5))
                    (control/supervision.PAUSE).touch()
                    self.assertEqual(supervision.boundary(control),'draining')
                    rejected = self.post()
                    self.assertEqual((rejected.status_code,rejected.json()),
                                     (503,{'error':'proposal_broker_paused'}))
                    self.assertEqual(self.calls,['canary'])
                finally:
                    release.set()
                accepted = active.result(5)
            self.assertEqual(accepted.json()['status'],'literal_supported')
            self.assertEqual(supervision.boundary(control),'drained')
            (control/supervision.PAUSE).unlink()
            self.assertEqual(self.post().json(),accepted.json())
            self.assertEqual(self.calls,['canary','proposal'])

    @unittest.skipUnless(find_spec('uvicorn'),'requires the engine HTTP server dependency')
    def test_managed_broker_entrypoint_binds_scoped_http(self):
        state = Path(self.config['state'])
        directory = state.parent
        control = directory/'control'
        supervision.init(control)
        (control/supervision.PAUSE).touch()
        config = directory/'config.json'
        config.write_bytes(protocol.canonical(self.config))
        Path(self.config['feedTokenFile']).write_text('loopback-reader-is-not-an-admin-token')
        Path(self.config['commissionedFile']).write_bytes(protocol.canonical({'connections':[],
            'routing':{'tasks':{'topo_verification':{'primary':{'provider':'openai','accessType':'subscription',
                                                               'model':'model-one','reasoningSettings':{}}}}}}))
        with socket.socket() as reserve:
            reserve.bind(('127.0.0.1',0))
            port = reserve.getsockname()[1]
        child = subprocess.Popen([sys.executable,'-B','-m','rockingest_engine.guide_proposal_broker',
                                  'serve','--host','127.0.0.1','--port',str(port)],
            env={**os.environ,broker.CONFIG:str(config),'GUIDE_BROKER_CONTROL_DIR':str(control)},
            stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,text=True)
        url = f'http://127.0.0.1:{port}'+protocol.BROKER_PATH
        raw = protocol.canonical({'contract':protocol.CONTRACT,'case':SCOPE,'evidence':[REF]})

        local = build_opener(ProxyHandler({}))

        def request(token):
            req = Request(url,data=raw,headers={'X-Guide-Proposal-Token':token,'Content-Type':'application/json'})
            try:
                with local.open(req,timeout=1) as response:
                    return response.status,json.load(response)
            except HTTPError as error:
                with error:
                    return error.code,json.load(error)

        try:
            deadline = monotonic()+8
            while monotonic()<deadline and child.poll() is None:
                try:
                    denied = request('unrelated-token')
                except URLError:
                    sleep(.05)
                    continue
                break
            else:
                self.fail('managed broker did not start')
            self.assertEqual(denied,(403,{'error':'proposal_broker_credential_required'}))
            self.assertEqual(request(TOKEN),(503,{'error':'proposal_broker_paused'}))
            health = supervision.role_status(state.with_name(state.name+'.broker.json'),
                                             state.with_name(state.name+'.broker.lock'))
            self.assertTrue(health['running'])
            self.assertEqual(health['last']['commissioning']['result'],'proposal_commissioned_route_unavailable')
            self.assertFalse(state.exists())  # A paused authenticated caller did not spend or open the journal.
        finally:
            child.terminate()
            try:
                _,errors = child.communicate(timeout=6)
            except subprocess.TimeoutExpired:
                child.kill()
                child.communicate()
                raise
            self.assertIn(child.returncode,(0,-15),errors)

    def historical_request(self,field='panelHeadingForNumber',number='7'):
        original='5'*64
        case={**SCOPE,'field':field,'slot':2,'number':number,'name':'withheld subject',
              'sourceLocation':{'captureItemKey':REF['itemKey'],'accountingKey':'7'*64,'originalSha256':original}}
        scope={'kind':'numbered-visual-scope','field':field,'number':number,'slot':2,'originalSha256':original,
               'accountingKey':'7'*64,'basis':'held_printed_row','numbering':'printed',
               'candidateAreas':[[0,0,.5,1],[.5,0,1,1]]}
        refs=[REF,{**REF,'evidenceId':'2'*64}]
        with Image.new('RGB',(90,60),'orange') as im, BytesIO() as raw:
            im.save(raw,format='PNG')
            frame=raw.getvalue()
        return {'contract':protocol.CONTRACT,'case':case,'evidence':refs},frame,scope

    def historical_feed(self,request,frame,scope):
        case=request['case']
        refs=request['evidence']
        def evidence(source,edition,inventory,item,evidence,snapshot,capability):
            assert (source,edition,inventory)==(case['sourceId'],case['editionId'],case['inventoryId'])
            supplied=next(ref for ref in refs if ref['evidenceId']==evidence)
            self.assertEqual((item,snapshot,capability),(supplied['itemKey'],supplied['snapshot'],supplied['capability']))
            read=({'Content-Type':'application/json','X-Evidence-Representation':'numbered-visual-scope'} if evidence==refs[0]['evidenceId']
                  else {'Content-Type':'image/png','X-Evidence-Representation':'source-preview'})
            return (protocol.canonical(scope) if evidence==refs[0]['evidenceId'] else frame,
                    PageHeaders({**read,'X-Evidence-Edition-Sha256':case['editionSha256'],
                      'X-Evidence-Source-Sha256':case['sourceLocation']['originalSha256'],'X-Evidence-Slot':str(case['slot'])}))
        return evidence

    def historical_answer(self,context,decision,value,boxes):
        return {'decision':decision,'value':value,'reason':'Read from the attached frame.',
                **{k:context[k] for k in ('frameEvidenceId','questionEvidenceId','number')},
                'locations':[{'role':role,**dict(zip(historical_native.BOX_FIELDS,box))} for role,box in boxes.items()]}

    def historical_native_peer(self,answer,*,canary_failure=False):
        def native(route,prompt,schema,images,config,identifier):
            self.assertEqual(schema,historical_native.SCHEMA)
            self.assertEqual(len(images),1)
            self.assertNotIn(TOKEN,prompt)
            self.assertNotIn('withheld subject',prompt)
            self.assertNotIn('fixture.',prompt)
            context=json.loads(prompt.splitlines()[-1])['visualQuestion']
            if 'slot' not in context:
                self.calls.append('historical_canary')
                _,_,(expected,heading,reference)=broker.historical_canary_prompt('112345')
                self.assertEqual(context,expected)
                self.assertNotIn('112345',prompt)
                result=self.historical_answer(context,'propose',heading,reference)
                if canary_failure:
                    result['locations'][0]['role']='legendRow'
            else:
                self.calls.append('proposal')
                result=answer(context)
            return protocol.canonical(result).decode(),{}
        return native

    def test_historical_wire_uses_exact_frame_and_two_locations_with_old_checker(self):
        request,frame,scope=self.historical_request()
        boxes={'heading':[.05,.05,.22,.13],'number':[.12,.2,.17,.3]}
        answer=lambda ctx: self.historical_answer(ctx,'propose','Ledge',boxes)
        with patch.object(self,'evidence',side_effect=self.historical_feed(request,frame,scope)), patch.object(
                broker,'native',side_effect=self.historical_native_peer(answer)):
            response=self.post(request)
            self.assertEqual(response.status_code,200)
            result=response.json()
            self.assertEqual(result['status'],'partial_requires_independent_review')
            self.assertEqual(result['historicalStrategy'],historical_native.CONTRACT)
            self.assertEqual(result['output']['citations'],[{'evidenceId':request['evidence'][1]['evidenceId'],
                                                             'quote':None,'box':boxes['heading']}])
            self.assertEqual(result['checks']['historicalLocations'],
                             [{'role':role,'box':box} for role,box in boxes.items()])
            self.assertTrue(result['checks']['physicalParentPending'])
            self.assertTrue(result['checks']['linePending'])
            self.assertTrue(result['checks']['visualMembershipPending'])
            self.assertNotIn('markedOffer',result)
            self.assertEqual(result,self.post(request).json())
        self.assertEqual(self.calls,['historical_canary','proposal'])
        with closing(broker.db_state(self.config)) as state:
            self.assertEqual(state.execute('SELECT count(*) FROM canaries').fetchone()[0],1)
            base=broker.commissioned(self.config,broker.time())[0]
            key=state.execute('SELECT route FROM canaries').fetchone()['route']
        self.assertNotIn(key,(base['route'],broker.profile_route(base,True)['route']))

    def test_historical_bad_citations_are_precise_and_never_queued_again(self):
        arms=[('wrong_id','proposal_historical_evidence_identity_mismatch','failed_deterministic_check'),
              ('cross_box','proposal_historical_heading_number_scope_unverified','failed_deterministic_check'),
              ('invalid','proposal_historical_box_invalid','provider_structured_output_invalid'),
              ('text_only','proposal_historical_location_roles_invalid','provider_structured_output_invalid')]
        for pos,(case,error,status) in enumerate(arms):
            with self.subTest(case=case):
                request,frame,scope=self.historical_request(number=str(20+pos))
                def answer(ctx):
                    boxes={'heading':[.05,.05,.22,.13],'number':[.12,.2,.17,.3]}
                    if case=='cross_box':
                        boxes['number']=[.62,.2,.67,.3]
                    if case=='invalid':
                        boxes['number']=[.66,.2,.64,.3]
                    value=self.historical_answer(ctx,'propose','Ledge',boxes)
                    if case=='wrong_id':
                        value['frameEvidenceId']='8'*64
                    if case=='text_only':
                        value['locations']=[]
                    return value
                with patch.object(self,'evidence',side_effect=self.historical_feed(request,frame,scope)), patch.object(
                        broker,'native',side_effect=self.historical_native_peer(answer)):
                    result=self.post(request).json()
                    self.assertEqual(result['status'],status)
                    self.assertIsNone(result['output'])
                    self.assertTrue(result['checks']['physicalParentPending'])
                    if status=='provider_structured_output_invalid':
                        self.assertEqual(result['checks']['validationReason'],error)
                        self.assertFalse(result['checks']['retryable'])
                    else:
                        self.assertEqual(result['checks']['citations'][0]['check'],error)
                    self.assertEqual(self.post(request).json(),result)
        self.assertEqual(self.calls,['historical_canary']+['proposal']*4)

    def test_historical_heading_partial_requires_a_location_and_leaves_membership_pending(self):
        request,frame,scope=self.historical_request()
        rendition=request['evidence'][1]['evidenceId']
        old={'decision':'propose','value':'Ledge','reason':'Printed on the image.',
             'citations':[{'evidenceId':rendition,'quote':'Ledge','box':[.08,.14,.22,.21]}]}
        with self.assertRaisesRegex(ValueError,historical_native.LEGACY_ERROR):
            protocol.parsed(old)
        def answer(ctx):
            return self.historical_answer(ctx,'partial','Ledge',{'heading':[.08,.14,.22,.21]})
        with patch.object(self,'evidence',side_effect=self.historical_feed(request,frame,scope)), patch.object(
                broker,'native',side_effect=self.historical_native_peer(answer)):
            response=self.post(request)
            self.assertEqual(response.status_code,200)
            result=response.json()
            self.assertEqual(result['output']['decision'],'partial')
            self.assertEqual([x['role'] for x in result['checks']['historicalLocations']],['heading'])
            self.assertTrue(result['checks']['historicalReadingPending'])
            self.assertTrue(result['checks']['visualMembershipPending'])

    def test_historical_read_requires_one_exact_scope_and_one_photo(self):
        request,frame,scope=self.historical_request()
        first,second=request['evidence']
        self.assertEqual(self.post({**request,'evidence':[first,second,{**second,'evidenceId':'9'*64}]}).status_code,400)
        self.assertEqual(self.post({**request,'evidence':[first,{**second,'itemKey':'9'*64}]}).status_code,400)
        for changed in ({**scope,'slot':3},{**scope,'candidateAreas':[[0,0,True,1]]},
                        {**scope,'number':'different subject'}):
            with patch.object(self,'evidence',side_effect=self.historical_feed(request,frame,changed)):
                response=self.post(request)
                self.assertEqual(response.status_code,200)
                self.assertEqual(response.json()['status'],'numbered_visual_original_or_scope_unavailable')
        self.assertFalse(self.calls)

    def test_historical_upgrade_requires_legacy_digest_fresh_canary_and_one_new_attempt(self):
        request,frame,scope=self.historical_request('legendRowForNumber')
        case,refs=request['case'],request['evidence']
        old_key=protocol.proposal_key(case,refs,legacy_historical=True)
        old_id=uid(89)
        provenance={'key':old_key,'status':'provider_structured_output_invalid','inputSha256':'6'*64,
                    'provider':{'attemptId':old_id,'nativeResponseSha256':'4'*64},
                    'checks':{'validationReason':historical_native.LEGACY_ERROR},
                    'evidence':[{'evidenceId':ref['evidenceId'],'readSha256':sha256(raw).hexdigest(),
                                 'sourceSha256':scope['originalSha256']}
                                for ref,raw in zip(refs,(protocol.canonical(scope),frame))]}
        saved=protocol.canonical(provenance).decode()
        with closing(broker.db_state(self.config)) as state, state:
            state.execute('INSERT INTO jobs VALUES(?,?,?,?,?)',(old_key,1,'6'*64,provenance['status'],saved))
        propose=lambda ctx:self.historical_answer(ctx,'propose','7 - Slab 5B',{'legendRow':[.1,.2,.45,.25]})
        with patch.object(self,'evidence',side_effect=self.historical_feed(request,frame,scope)), patch.object(
                broker,'native',side_effect=self.historical_native_peer(propose,canary_failure=True)):
            self.assertEqual(self.post(request).status_code,409)
            self.assertEqual(self.post({**request,'retryOf':uid(90)}).status_code,409)
            paused=self.post({**request,'retryOf':old_id})
            self.assertEqual(paused.json(),{'error':'proposal_historical_canary_unavailable'})
        new_key=protocol.proposal_key(case,refs)
        self.assertNotEqual(new_key,old_key)
        with closing(broker.db_state(self.config)) as state, state:
            self.assertIsNone(state.execute('SELECT status FROM jobs WHERE key=?',(new_key,)).fetchone())
            route=broker.profile_route(broker.commissioned(self.config,broker.time())[0],historical=True)
            state.execute('DELETE FROM route_wait WHERE route=?',(route['route'],))
        with patch.object(self,'evidence',side_effect=self.historical_feed(request,frame+b'changed',scope)), patch.object(
                broker,'native',side_effect=self.historical_native_peer(propose)):
            rejected=self.post({**request,'retryOf':old_id})
            self.assertEqual(rejected.json(),{'error':'proposal_historical_legacy_evidence_changed'})
        with patch.object(self,'evidence',side_effect=self.historical_feed(request,frame,scope)), patch.object(
                broker,'native',side_effect=self.historical_native_peer(propose)):
            first=self.post({**request,'retryOf':old_id}).json()
            self.assertEqual(first['status'],'partial_requires_independent_review')
            self.assertEqual(first['historicalUpgrade'],{'previousJobKey':old_key,'previousAttemptId':old_id,
                                                         'previousReceiptSha256':protocol.digest(provenance)})
            self.assertEqual(self.post({**request,'retryOf':old_id}).json(),first)
        with closing(broker.db_state(self.config)) as state:
            self.assertEqual(state.execute('SELECT receipt FROM jobs WHERE key=?',(old_key,)).fetchone()[0],saved)
            self.assertEqual(state.execute("SELECT count(*) FROM calls WHERE job=? AND kind='proposal'",(new_key,)).fetchone()[0],1)
        self.assertEqual(self.calls,['historical_canary','historical_canary','proposal'])

    @unittest.skipUnless(os.environ.get('GUIDE_HISTORICAL_SOURCE_CONTEXT') and os.environ.get('GUIDE_HISTORICAL_SOURCE_ARCHIVE'),
                         'requires the ordinary sanitized historical capture')
    def test_historical_actual_source_into_native_schema_without_reference_values(self):
        cases=json.loads(Path(os.environ['GUIDE_HISTORICAL_SOURCE_CONTEXT']).read_bytes())
        with ZipFile(os.environ['GUIDE_HISTORICAL_SOURCE_ARCHIVE']) as archive:
            for spec in cases:
                case=spec['case']
                original=case['sourceLocation']['originalSha256']
                data=archive.read('sha256/'+original)
                self.assertEqual(sha256(data).hexdigest(),original)
                frame=guide_observer_evidence.preview(data,original)
                sources=spec['scopedSourceReads']
                first,second=sources
                self.assertEqual(sha256(frame).hexdigest(),second['sha256'])
                scope=first['body']
                self.assertEqual(sha256(protocol.canonical(scope)).hexdigest(),first['sha256'])
                refs=[{**REF,'itemKey':ref['key'],'evidenceId':ref['evidence']} for ref in sources]
                request={'contract':protocol.CONTRACT,'case':case,'evidence':refs}
                answer=lambda ctx:self.historical_answer(ctx,'abstain',None,{})
                with patch.object(self,'evidence',side_effect=self.historical_feed(request,frame,scope)), patch.object(
                        broker,'native',side_effect=self.historical_native_peer(answer)):
                    response=self.post(request)
                    self.assertEqual(response.status_code,200)
                    result=response.json()
                    self.assertEqual(result['status'],'abstained')
                    self.assertEqual(result['checks']['visualQuestion']['candidateAreas'],scope['candidateAreas'])
                    self.assertEqual(result['checks']['visualQuestion']['number'],case['number'])
                    self.assertTrue(result['checks']['linePending'])

    def paragraph(self,raw=None):
        raw=raw or b'Boulder R\r\n3. Corner - 6a\r\nFollow the left \r\nedge of the slab.\r\n4. Top - 6b'
        lines,_=broker.guide_proposal_semantics.native_pdf_lines(raw)
        observation=next(r for r in broker.guide_proposal_semantics.pdf_fields(lines) if r['field']=='pdfDescription')
        location={k:observation[k] for k in ('line','entryLine','endLine','byteSpan')}
        accounting=guide_capture_accounting.disposition({'key':REF['itemKey']},'pdfDescription','coverage_hold',
            'native_pdf_entry_reading_unchecked',**location,subject=observation['subject'])
        case={**SCOPE,'field':'pdfDescription','number':'3','name':None,'place':'R','section':'numbered PDF',
              'page':3,'holdCode':'native_pdf_entry_reading_unchecked',
              'sourceLocation':{**location,'accountingKey':accounting['key'],'captureItemKey':REF['itemKey']}}
        image_ref={**REF,'evidenceId':'d'*64}
        refs=[REF,image_ref]
        quote=raw[slice(*location['byteSpan'])].decode()
        answer={'decision':'propose','value':'\n'.join(line.rstrip(' ') for line in quote.split('\r\n')),
                'reason':'The complete printed paragraph.', 'citations':[{'evidenceId':EVIDENCE,'box':None,'quote':quote}]}
        png=BytesIO()
        Image.new('RGB',(84,119),'#ece9e1').save(png,format='PNG')
        image=png.getvalue()
        return case,refs,answer,raw,image

    def paragraph_feed(self,case,refs,answer,raw,image):
        native_calls=[]
        evidence_calls=[]
        current={'text':raw,'image':image,'page':str(case['page'])}

        def native(route,prompt,schema,images,config,identifier):
            native_calls.append('canary' if schema==broker.CANARY_SCHEMA else 'proposal')
            value=self.canary_answer if schema==broker.CANARY_SCHEMA else answer
            return protocol.canonical(value).decode(),{'input_tokens':22}

        def evidence(source,edition,inventory,item,evidence,snapshot,capability):
            is_text=evidence==refs[0]['evidenceId']
            body=current['text' if is_text else 'image']
            evidence_calls.append(evidence)
            return body,PageHeaders({'Content-Type':'text/plain' if is_text else 'image/png',
                'X-Evidence-Source-Sha256':sha256(body).hexdigest(),'X-Evidence-Edition-Sha256':case['editionSha256'],
                'X-Evidence-Representation':'page-text' if is_text else 'page-image','X-Evidence-Page':current['page']})
        self.enterContext(patch.object(broker,'native',side_effect=native))
        self.enterContext(patch.object(self,'evidence',side_effect=evidence))
        self.enterContext(patch.dict(os.environ,GUIDE_MARKED_BROKER_SIGNING_KEY_FILE='fixture-key'))
        self.enterContext(patch.object(guide_literal_offer,'key_file',return_value=b'a'*32))
        return native_calls,evidence_calls,current

    def paragraph_request(self,case,refs,**extra):
        return {'contract':protocol.CONTRACT,'case':case,'evidence':refs,**extra}

    def test_native_paragraph_derives_exact_source_and_retains_failed_original(self):
        case,refs,answer,raw,image=self.paragraph()
        native_calls,_,_=self.paragraph_feed(case,refs,answer,raw,image)
        request=self.paragraph_request(case,refs)
        response=self.post(request)
        self.assertEqual(response.status_code,200,response.text)
        result=response.json()
        self.assertEqual(result['output'],answer)
        self.assertEqual(result['status'],'failed_deterministic_check')
        self.assertEqual(result['checks']['citations'][0]['check'],'field_binding_mismatch')
        derived=result['sourceDerivation']
        self.assertEqual(derived['output']['value'],answer['citations'][0]['quote'])
        self.assertEqual(derived['checks']['status'],'literal_supported')
        offer,_=guide_literal_offer.unwrap(result['markedOffer'],b'a'*32)
        self.assertEqual(offer['quote'],derived['output']['value'])
        self.assertEqual(offer['native']['attemptId'],result['provider']['attemptId'])
        self.assertEqual(offer['native']['nativeResponseSha256'],result['provider']['nativeResponseSha256'])
        self.assertEqual(self.post(request).json(),result)
        with closing(broker.db_state(self.config)) as db:
            row=db.execute('SELECT status,receipt FROM jobs').fetchone()
            stored=json.loads(row['receipt'])
            self.assertEqual(row['status'],'failed_deterministic_check')
            self.assertEqual(stored,{k:v for k,v in result.items() if k not in ('markedOffer','sourceDerivation')})
            self.assertEqual(derived['originalReceiptSha256'],protocol.digest(stored))
            self.assertEqual(json.loads(db.execute('SELECT reading FROM source_derivations').fetchone()[0]),derived)
        self.assertEqual(native_calls,['canary','proposal'])

    def test_legacy_recheck_has_no_native_fallback_on_missing_wrong_scope_or_stale_evidence(self):
        case,refs,answer,raw,image=self.paragraph()
        native_calls,_,content=self.paragraph_feed(case,refs,answer,raw,image)
        request=self.paragraph_request(case,refs)
        self.assertEqual(self.post({**request,'recheckOf':uid(100)}).json()['error'],'proposal_retained_attempt_unavailable')
        self.assertEqual(native_calls,[])
        with patch.object(broker.guide_pdf_description_derivation,'derive',return_value=None):
            old=self.post(request).json()
        attempt=old['provider']['attemptId']
        repeat={**request,'recheckOf':attempt}
        self.assertNotIn('sourceDerivation',old)
        self.assertNotIn('markedOffer',old)
        for wrong in ({'number':'4'},{'page':4},{'place':'Another'},{'sourceId':uid(500)},{'editionId':uid(501)},
                      {'holdCode':'grade_unresolved'}):
            with self.subTest(wrong=wrong):
                rejected=self.post({**repeat,'case':{**case,**wrong}})
                self.assertEqual(rejected.status_code,409)
        content['page']='4'
        self.assertEqual(self.post(repeat).json()['error'],'proposal_retained_evidence_changed')
        content['page']='3'
        content['text']=raw.replace(b'left',b'right')
        self.assertEqual(self.post(repeat).json()['error'],'proposal_retained_evidence_changed')
        content['text']=raw
        outcome=self.post(repeat).json()
        self.assertEqual(outcome['sourceDerivation']['nativeAttemptId'],attempt)
        self.assertEqual({k:v for k,v in outcome.items() if k not in ('sourceDerivation','markedOffer')},old)
        self.assertEqual(self.post(repeat).json(),outcome)
        self.assertEqual(native_calls,['canary','proposal'])

    def test_only_exact_uniquely_bound_whole_paragraph_can_be_derived(self):
        case,refs,answer,raw,image=self.paragraph()
        self.paragraph_feed(case,refs,answer,raw,image)
        with patch.object(broker.guide_pdf_description_derivation,'derive',return_value=None):
            old=self.post(self.paragraph_request(case,refs)).json()
        records,_,skips=broker.acquire_evidence(self.config,case,refs)
        derive=broker.guide_pdf_description_derivation.derive
        self.assertIsNotNone(derive(case,old,refs,records,skips))
        for changed in ('Follow the edge of the slab.',answer['value'].replace('the left','the LEFT'),
                        answer['value'].replace('the left','the  left'),answer['value'].replace('slab.','slab'),
                        answer['value'].replace('\n','\n\n'),''):
            with self.subTest(value=changed):
                altered={**old,'output':{**old['output'],'value':changed}}
                self.assertIsNone(derive(case,altered,refs,records,[]))
        for quote in ('edge of the slab.',answer['value'],answer['citations'][0]['quote']+'\r\n'):
            with self.subTest(quote=quote):
                altered={**old,'output':{**old['output'],'citations':[{**old['output']['citations'][0],'quote':quote}]}}
                self.assertIsNone(derive(case,altered,refs,records,[]))
        self.assertFalse(pdf_recheck.only_line_padding('Slab','Slab'))
        self.assertIsNone(derive(case,{**old,'checks':{**old['checks'],'conflictingValues':['different']}},refs,records,[]))
        self.assertIsNone(derive(case,old,refs,records[:1],[]))
        self.assertIsNone(derive(case,old,refs,records,[{'reason':'inventory_superseded'}]))
        for source in (raw.split(b'4. Top')[0],raw+b'\r\n'+raw,
                       raw+b'\r\nFollow the left \r\nedge of the slab.\r\n5. End - 6b'):
            changed=[{**r,'readSha256':sha256(source).hexdigest(),'sourceSha256':sha256(source).hexdigest(),
                      'nativePageText':source} if r['kind']=='pdfText' else r for r in records]
            witnessed={**old,'evidence':list(map(broker.guide_pdf_description_derivation.evidence_projection,changed))}
            self.assertIsNone(derive(case,witnessed,refs,changed,[]))

    @unittest.skipUnless(os.environ.get('ROCKINGEST_RETAINED_PDF_RECHECK'),'requires the retained native PDF field receipt')
    def test_retained_native_paragraph_rechecks_against_original_pdf_without_inference(self):
        from rockingest_engine import blobs, capture, guide_observer_evidence

        location=Path(os.environ['ROCKINGEST_RETAINED_PDF_RECHECK'])
        fixture=json.loads((location/'standard-fixed-1-cases.json').read_bytes())[-1]
        case=fixture['case']
        saved={k:v for k,v in fixture['receipt'].items() if k!='case'}
        self.assertEqual(pdf_recheck.predecessor(saved),saved['provider']['attemptId'])
        source=(location/'source.pdf').read_bytes()
        self.assertEqual(sha256(source).hexdigest(),case['editionSha256'])
        with TemporaryDirectory(prefix='guide-native-pdf-') as scratch,patch.dict(os.environ,ENGINE_EVIDENCE_DIR=scratch):
            page=capture.render_page(blobs.put(source),'application/pdf',case['page'],recognize_text=False)
            image=guide_observer_evidence.preview(blobs.read(page['image_blob']))
        retained={e['evidenceId']:e for e in saved['evidence']}
        refs=[{'itemKey':e['itemKey'],'evidenceId':e['evidenceId'],'snapshot':'d'*64,'capability':'fixture.'+'1'*64}
              for e in saved['evidence']]
        raw=page['text'].encode()

        def reopen(source_id,edition,inventory,item,evidence,snapshot,capability):
            witness=retained[evidence]
            is_text=witness['representation']=='page-text'
            body=raw if is_text else image
            self.assertEqual(sha256(body).hexdigest(),witness['readSha256'])
            self.assertEqual((source_id,edition,inventory),(case['sourceId'],case['editionId'],case['inventoryId']))
            self.assertEqual(item,witness['itemKey'])
            return body,PageHeaders({'Content-Type':'text/plain' if is_text else 'image/jpeg',
                'X-Evidence-Source-Sha256':witness['sourceSha256'],'X-Evidence-Edition-Sha256':case['editionSha256'],
                'X-Evidence-Representation':witness['representation'],'X-Evidence-Page':str(case['page'])})

        provider=saved['provider']
        self.assertEqual(protocol.proposal_key(case,refs),saved['key'])
        with closing(broker.db_state(self.config)) as db,db:
            db.execute('INSERT INTO jobs VALUES(?,?,?,?,?)',(saved['key'],provider['startedAt'],
                       saved['inputSha256'],saved['status'],protocol.canonical(saved).decode()))
            db.execute('INSERT INTO calls(id,job,route,started,kind,reserved,receipt) VALUES(?,?,?,?,?,0,?)',
                       (provider['attemptId'],saved['key'],provider['route'],provider['startedAt'],'proposal',
                        protocol.canonical({k:v for k,v in provider.items() if k!='canaryId'}).decode()))
        with (patch.object(self,'evidence',side_effect=reopen),
              patch.dict(os.environ,GUIDE_MARKED_BROKER_SIGNING_KEY_FILE='fixture-key'),
              patch.object(guide_literal_offer,'key_file',return_value=b'a'*32),
              patch.object(guide_literal_offer,'time',return_value=provider['startedAt']+1)):
            response=self.post(self.paragraph_request(case,refs,recheckOf=provider['attemptId']))
        self.assertEqual(response.status_code,200,response.text)
        result=response.json()
        self.assertEqual(result['output'],saved['output'])
        self.assertEqual(result['checks'],saved['checks'])
        self.assertEqual(result['provider'],provider)
        self.assertEqual(result['attempts'],saved['attempts'])
        self.assertEqual(result['sourceDerivation']['output']['value'],saved['output']['citations'][0]['quote'])
        self.assertEqual(result['markedOffer']['offer']['quote'],saved['output']['citations'][0]['quote'])
        self.assertEqual(self.calls,[])

    def test_auth_and_no_generic_prompt_controls(self):
        for headers in ({},{'X-Guide-Observer-Token':TOKEN}):
            self.assertEqual(self.client.post(protocol.BROKER_PATH,headers=headers,json={}).status_code,403)
        self.assertEqual(self.client.post('/connection/status',headers=self.headers,json={}).status_code,404)
        self.assertEqual(self.post({'contract':protocol.CONTRACT,'case':SCOPE,'evidence':[REF],'prompt':'arbitrary'}).status_code,400)
        self.assertEqual(self.calls,[])

    def test_real_fixed_endpoint_canary_native_request_and_idempotent_audit(self):
        response = self.post()
        self.assertEqual(response.status_code,200,response.text)
        result = response.json()
        self.assertEqual(result['status'],'literal_supported')
        self.assertEqual(result['checks']['citations'][0]['byteSpan'],[0,2])
        self.assertEqual(result['checks']['citations'][0]['part'],'column:4')
        self.assertEqual(result['provider']['model'],'model-one')
        self.assertEqual(len(result['attempts']),2)
        self.assertEqual(self.post().json(),result)
        self.assertEqual(self.calls,['canary','proposal'])
        self.assertEqual(len(self.evidence_calls),3)
        self.assertNotIn('fixture.',response.text)
        with open(self.config['state'],'rb') as raw:
            self.assertNotIn(b'fixture.',raw.read())

    def test_daily_cap_defers_exact_job_even_when_its_canary_consumes_last_slot(self):
        now = int(broker.time())+1
        self.config['dailyAttempts'] = 1
        with patch.object(broker,'time',return_value=now) as clock:
            refused = self.post().json()
            deadline = (now//86400+1)*86400
            self.assertEqual((refused['status'],refused['reason'],refused['nextEligibleAt']),
                             ('proposal_deferred','proposal_provider_attempt_budget',deadline))
            self.assertEqual(self.calls,['canary'])
            self.assertEqual(self.post().json(),refused)
            self.assertEqual(len(refused['attempts']),1)
            self.assertNotIn('markedOffer',refused)
            self.document = {**DOC,'changed': True}
            self.assertEqual(self.post().json()['status'],'evidence_changed_before_replay')
            self.assertEqual(self.calls,['canary'])
            self.document = DOC
            clock.return_value = deadline
            # Commission enough budget for a new canary too if the earlier one
            # expired while the operation waited for the UTC day to roll over.
            self.config['dailyAttempts'] = 2
            result = self.post().json()
            self.assertEqual((result['key'],result['status']),(refused['key'],'literal_supported'))
            self.assertEqual(self.post().json(),result)
        self.assertEqual(self.calls.count('proposal'),1)
        with closing(broker.db_state(self.config)) as state:
            self.assertEqual(state.execute('SELECT count(*) FROM jobs').fetchone()[0],1)
            self.assertEqual(state.execute('SELECT count(*) FROM proposal_deferrals').fetchone()[0],1)

    def test_existing_budget_only_receipt_reopens_only_under_identical_evidence_and_no_calls(self):
        now = int(broker.time())+1
        key = protocol.proposal_key(SCOPE,[REF])
        self.config['dailyAttempts'] = 1
        stored = {'key':key,'status':'provider_unavailable','provider':None,'attempts':[],
                  'routeFailures':[{'route':'old-route','reason':'proposal_provider_attempt_budget'}]}
        with closing(broker.db_state(self.config)) as state, state:
            state.execute('INSERT INTO calls(id,job,route,started,kind,reserved) VALUES (?,?,?,?,?,?)',
                          ('other-call','other-job','old-route',now,'proposal',0))
        with patch.object(broker,'time',return_value=now) as clock:
            self.assertEqual(self.post().json().get('attempts'),[])
            with closing(broker.db_state(self.config)) as state, state:
                state.execute('UPDATE jobs SET status=?,receipt=? WHERE key=?',
                              (stored['status'],protocol.canonical(stored).decode(),key))
                state.execute('DELETE FROM proposal_deferrals WHERE job=?',(key,))
                state.execute('INSERT INTO calls(id,job,route,started,kind,reserved) VALUES (?,?,?,?,?,?)',
                              ('unconfirmed',key,'old-route',now,'proposal',0))
            clock.return_value = (now//86400+1)*86400
            self.config['dailyAttempts'] = 2
            self.assertEqual(self.post().json(),stored)
            with closing(broker.db_state(self.config)) as state, state:
                state.execute('DELETE FROM calls WHERE id=?',('unconfirmed',))
            self.document = {**DOC,'changed':True}
            self.assertEqual(self.post().json(),{'error':'proposal_deferred_evidence_changed'})
            self.assertEqual(self.calls,[])
            self.document = DOC
            self.assertEqual(self.post().json()['status'],'literal_supported')
        self.assertEqual(self.calls,['canary','proposal'])
        with closing(broker.db_state(self.config)) as state:
            self.assertEqual(json.loads(state.execute('SELECT receipt FROM proposal_deferrals WHERE job=?',
                                                      (key,)).fetchone()[0]),stored)

    def test_commissioned_route_wait_defers_until_its_actual_deadline(self):
        now = int(broker.time())+1
        route = broker.commissioned(self.config,now)[0]['route']
        with closing(broker.db_state(self.config)) as state, state:
            state.execute('INSERT INTO route_wait VALUES(?,?)',(route,now+420))
        with patch.object(broker,'time',return_value=now) as clock:
            first = self.post().json()
            self.assertEqual((first['status'],first['reason'],first['nextEligibleAt']),
                             ('proposal_deferred','proposal_routes_temporarily_throttled',now+420))
            clock.return_value = now+419
            self.assertEqual(self.post().json(),first)
            self.assertEqual(self.calls,[])
            clock.return_value += 1
            self.assertEqual(self.post().json()['status'],'literal_supported')
        self.assertEqual(self.calls,['canary','proposal'])

    def test_worker_restarts_and_resumes_budget_deferred_http_job(self):
        now = int(broker.time())+1
        self.config['dailyAttempts'] = 1
        path = Path(self.config['state']).with_name('observer.sqlite')
        scope = tuple(SCOPE[k] for k in ('sourceId','editionId','section'))
        inventory, target = SCOPE['inventoryId'], SCOPE['targetKey']
        snapshot, item, evidence = (REF[k] for k in ('snapshot','itemKey','evidenceId'))
        observation = {'inventoryId':inventory,'itemKey':item,'evidence':[{'id':evidence}]}
        with closing(proposals.proposal_db(path)) as worker, worker:
            worker.execute('INSERT INTO sections(source,edition,section,inventory,last_complete) VALUES (?,?,?,?,?)',
                           (*scope,inventory,now))
            worker.execute('INSERT INTO capture_scans(source,edition,section,inventory,complete_snapshot) VALUES (?,?,?,?,?)',
                           (*scope,inventory,snapshot))
            worker.execute('INSERT INTO holds VALUES (?,?,?,?,?,?,NULL,?,\'open\',?,?)',
                           (target,*scope,now,now,now,protocol.canonical(observation).decode(),snapshot))
            worker.execute('INSERT INTO observed_evidence VALUES (?,?,?,?,?,?,?,?,?)',
                           (*scope,item,evidence,'entry',snapshot,'{"kind":"capture-block"}',REF['capability']))
            proposals.target(worker,SCOPE,now)
        with closing(broker.db_state(self.config)) as state, state:
            state.execute('INSERT INTO calls(id,job,route,started,kind,reserved) VALUES (?,?,?,?,?,?)',
                          ('other-call','other-job','test-route',now,'proposal',0))

        posts=[]
        class HttpBroker:
            def propose(peer,case,refs):
                posts.append(protocol.proposal_key(case,refs))
                response = self.post({'contract':protocol.CONTRACT,'case':case,'evidence':refs})
                self.assertEqual(response.status_code,200,response.text)
                return response.json()

        http = HttpBroker()
        deadline = (now//86400+1)*86400
        with patch.object(broker,'time',return_value=now) as clock:
            with closing(proposals.proposal_db(path)) as worker:
                self.assertEqual(proposals.run_one(worker,http,now,30),'proposal_deferred')
            self.assertEqual(self.calls,[])
            with closing(proposals.proposal_db(path)) as worker:
                self.assertIsNone(proposals.run_one(worker,http,deadline-1,30))
                self.assertEqual(len(posts),1)
                clock.return_value=deadline
                self.config['dailyAttempts']=2
                self.assertEqual(proposals.run_one(worker,http,deadline,30),'literal_supported')
                self.assertEqual([r['status'] for r in proposals.export(worker,0,10)['records']],
                                 ['proposal_deferred','literal_supported'])
                self.assertEqual(worker.execute('SELECT first_seen,runs FROM proposal_targets').fetchone()[:],(now,1))
                self.assertIsNone(proposals.run_one(worker,http,deadline+60,30))
            self.assertEqual(self.post().json()['key'],posts[0])
        self.assertEqual(posts,[posts[0],posts[0]])
        self.assertEqual(self.calls,['canary','proposal'])

    def test_website_packet_requires_every_attested_role_and_never_issues_mark(self):
        case={**SCOPE,'name':None,'number':None,'field':'websiteGuideMapImage',
              'sourceLocation':{'captureItemKey':REF['itemKey'],'accountingKey':'4'*64}}
        specs=[{'id':'1'*64,'kind':website.TEXT,'sha256':'5'*64,'page':1,'role':'publisherPage'},
               {'id':'2'*64,'kind':website.MAP,'sha256':'6'*64,'page':None,'role':'linkedMap'},
               {'id':'3'*64,'kind':website.IMAGE,'sha256':'7'*64,'page':1,'role':'publisherImage'}]
        identity={key:case[key] for key in ('sourceId','editionId','editionSha256','inventoryId','section','field','name','number','place')}
        manifest={**identity,'contract':website.CONTRACT,'complete':True,'scopeSha256':'8'*64,'originals':specs,'questionKey':'4'*64}
        scope_id='9'*64
        selectors={s['id']:s for s in [*specs,{'id':scope_id,'kind':website.MANIFEST,'sha256':'8'*64,
                                             'page':None,'role':'inspectionScope'}]}
        refs=[{**REF,'evidenceId':key} for key in selectors]
        with BytesIO() as raw:
            Image.new('RGB',(16,12),'green').save(raw,format='PNG')
            photo=raw.getvalue()
        calls=[]
        changed=False
        malformed=False
        location_detail=None
        def reopen(source,edition,inventory,item,evidence,snapshot,capability):
            spec=selectors[evidence]
            role='differentRole' if changed and spec['kind']==website.IMAGE else spec['role']
            content=photo if spec['kind']==website.IMAGE else protocol.canonical(manifest if evidence==scope_id else {'notes':'publisher source'})
            return content,PageHeaders({'Content-Type':'image/png' if spec['kind']==website.IMAGE else 'application/json',
                'X-Evidence-Source-Sha256':spec['sha256'],'X-Evidence-Edition-Sha256':SOURCE_SHA,
                'X-Evidence-Representation':spec['kind'],'X-Evidence-Role':role,'X-Evidence-Page':str(spec['page'] or 0)})
        def native(route,prompt,schema,images,config,identifier):
            self.assertEqual(schema,website.schema(case['field']))
            self.assertEqual(len(images),2 if case['field']=='websiteLocation' and 'commissioning image' not in prompt else 1)
            if 'commissioning image' in prompt:
                calls.append('canary')
                answer={'observations':[{'evidenceId':'a'*64,'reading':'unresolved','detail':'112345'}]}
            else:
                calls.append('proposal')
                if malformed:
                    return '{"observations":[],"observations":["private response marker"]}',{'input_tokens':20,'output_tokens':12}
                image_reading = 'unresolved' if case['field']=='websiteLocation' else 'other_source_image'
                answer={'observations':[{'evidenceId':s['id'],'reading':image_reading if s['kind']==website.IMAGE
                                         else 'context_only','detail':'Publisher evidence reviewed.'} for s in specs]}
                if location_detail:
                    answer['observations'][-1].update(reading='individual_position_evidence',detail=location_detail)
            return protocol.canonical(answer).decode(),{'input_tokens':20,'output_tokens':12}
        with (patch.object(self,'evidence',side_effect=reopen),patch.object(broker,'native',side_effect=native),
              patch.object(guide_literal_offer,'from_receipt',side_effect=AssertionError('mark path entered'))):
            result = self.post({'contract':protocol.CONTRACT,'case':case,'evidence':refs[:-1]}).json()
            self.assertEqual(result['status'],'website_assessment_scope_unavailable')
            self.assertEqual(calls,[])
            request={'contract':protocol.CONTRACT,'case':case,'evidence':refs}
            result=self.post(request).json()
            self.assertEqual(result['status'],'website_assessment_observed')
            self.assertNotIn('rejection',result['checks'])
            self.assertEqual(result['checks']['ownerRefusal'],'ai_absence_cannot_authorize_owner_mark')
            self.assertNotIn('markedOffer',result)
            self.assertEqual(self.post(request).json(),result)
            changed=True
            stale=self.post(request).json()
            self.assertEqual(stale['status'],'evidence_changed_before_replay')
            self.assertIsNone(stale['output'])
            self.assertEqual(calls,['canary','proposal'])
            changed=False
            malformed=True
            request['case']['targetKey']='a'*64
            invalid=self.post(request)
            self.assertEqual(invalid.json()['status'],'website_assessment_invalid_reading')
            diagnosis=invalid.json()['checks']['rejection']
            self.assertEqual(diagnosis['reason'],'native_json_duplicate_key')
            self.assertEqual(diagnosis['counts'],{'expectedObservations':3,'validatedObservations':0})
            self.assertNotIn('sourceProofSha256',diagnosis['inputScope'])
            self.assertNotIn('private response marker',invalid.text)
            self.assertEqual(calls,['canary','proposal','proposal'])

            case.update(field='websiteLocation',name='Moon',number='4',targetKey='b'*64)
            malformed=False
            location_detail='Position 38.794778, -9.490703'
            specs[:]=[{**specs[0],'sha256':'5'*64},{**specs[0],'id':'4'*64,'sha256':'a'*64,'page':2},
                      specs[1],{**specs[2],'role':'numberedCliffPhoto'},
                      {**specs[2],'id':'5'*64,'sha256':'b'*64,'role':'titledCliffSheet'}]
            manifest.update(field=case['field'],name=case['name'],number=case['number'],sourceProof={
                'proofSha256':'6'*64,'routeName':'Moon','rockName':'Arches','pt':'5'*64,'en':'a'*64,
                'map':'6'*64,'photo':'7'*64,'sheet':'b'*64})
            selectors.update({s['id']:s for s in specs})
            refs[:]=[{**REF,'evidenceId':key} for key in selectors]
            location=self.post(request)
            self.assertEqual(location.json()['status'],'website_assessment_invalid_reading')
            self.assertEqual(location.json()['checks']['rejection']['reason'],'coordinate_detail')
            self.assertEqual(location.json()['checks']['rejection']['inputScope']['sourceProofSha256'],
                             protocol.digest(manifest['sourceProof']))
            self.assertNotIn('38.794778',location.text)
            location_detail=None
            case['targetKey']='c'*64
            valid=self.post(request).json()
            self.assertEqual(valid['status'],'website_assessment_observed')
            self.assertNotIn('rejection',valid['checks'])
            self.assertEqual(calls,['canary','proposal','proposal','canary','proposal','proposal'])

    def test_anonymous_face_native_requires_own_canary_and_never_issues_mark(self):
        from rockingest_guide_observer import anonymous_face as face
        case={**SCOPE,'field':face.FIELD,'slot':1,'holdCode':'physical_rock_unresolved',
              'sourceLocation':{'captureItemKey':REF['itemKey'],'accountingKey':'4'*64}}
        rows=[{'subjectId':uid(40),'number':'4','name':'Moon','itemKey':'1'*64,
               'locator':{'domPath':'native row four'},'publisherRecord':{
                   'collection':'climbs','sourceSectorId':'one','sourceRowId':'four','datasetShas':['7'*64]}},
              {'subjectId':uid(50),'number':'5','name':'Sun','itemKey':'2'*64,
               'locator':{'domPath':'native row five'},'publisherRecord':{
                   'collection':'climbs','sourceSectorId':'one','sourceRowId':'five','datasetShas':['7'*64]}}]
        photos=[{'itemKey':'3'*64,'originalSha256':'8'*64,'slot':1,'role':face.PRIMARY,
                 'object':['exact','publisher-one'],'directSubjects':[uid(40),uid(50)]}]
        parts=[{'archiveItemKey':r['itemKey'],'kind':website.TEXT,'role':face.ROW,'page':None,'sha256':'5'*64}
               for r in rows]+[{'archiveItemKey':'3'*64,'kind':website.IMAGE,'role':face.PRIMARY,'page':None,'sha256':'8'*64}]
        parts=[{**r,'anonymousFaceItem':REF['itemKey'],'targetSubjectId':uid(40)} for r in parts]
        specs=[{**r,'id':protocol.digest([REF['itemKey'],r])} for r in parts]
        identity={k:case[k] for k in ('sourceId','editionId','editionSha256','inventoryId','section','field','name','number','place')}
        manifest={**identity,'contract':website.CONTRACT,'complete':True,'scopeSha256':'4'*64,'questionKey':'4'*64,
                  'originals':specs,'originalsSha256':protocol.digest(parts),'sourceProof':{
                      'strategy':face.STRATEGY,'targetSubjectId':uid(40),'rows':rows,'photos':photos}}
        selector={r['id']:r for r in [*specs,{'id':'9'*64,'kind':website.MANIFEST,'role':'inspectionScope',
                                               'page':None,'sha256':'4'*64}]}
        refs=[{**REF,'evidenceId':key} for key in selector]
        request={'contract':protocol.CONTRACT,'case':case,'evidence':refs}
        with BytesIO() as raw:
            Image.new('RGB',(400,300),'tan').save(raw,format='PNG')
            jpg=raw.getvalue()
        calls=[]
        changed=False
        def reopen(source,edition,inventory,item,evidence,snapshot,capability):
            spec=selector[evidence]
            if spec['kind']==website.IMAGE:
                content=jpg
            elif spec['kind']==website.TEXT:
                row=next(r for r in rows if r['itemKey']==spec['archiveItemKey'])
                content=protocol.canonical({**{k:row[k] for k in ('number','name','locator')},
                                            'kind':'tableRow','place':case['place']})
            else:
                content=protocol.canonical(manifest)
            return content,PageHeaders({'Content-Type':'image/png' if spec['kind']==website.IMAGE else 'application/json',
                'X-Evidence-Edition-Sha256':SOURCE_SHA,'X-Evidence-Source-Sha256':spec['sha256'],
                'X-Evidence-Representation':spec['kind'],'X-Evidence-Role':'wrong' if changed and spec['kind']==website.IMAGE else spec['role'],
                'X-Evidence-Page':'0'})
        def native(route,prompt,schema,images,config,identifier):
            self.assertEqual(schema,face.SCHEMA)
            self.assertEqual(len(images),1)
            if 'six-digit numeral' in prompt:
                calls.append('canary')
                key='a'*64
                labels=('112345','2')
            else:
                calls.append('proposal')
                key=specs[-1]['id']
                labels=('4','5')
            answer={'decision':'propose','views':[{'evidenceId':key,'region':[50,65,665,930],'members':[
                {'number':labels[0],'numeralBox':[85,125,215,180],'stroke':[[150,250],[150,800]]},
                {'number':labels[1],'numeralBox':[365,125,415,180],'stroke':[[425,250],[425,800]]}]}]}
            return protocol.canonical(answer).decode(),{'input_tokens':20,'output_tokens':12}
        with (patch.object(self,'evidence',side_effect=reopen),patch.object(broker,'native',side_effect=native),
              patch.object(guide_literal_offer,'from_receipt',side_effect=AssertionError('owner mark path entered'))):
            # An explicitly retained audit on a missing journal must
            # never fall through to a new native charge.
            self.assertEqual(self.post({**request,'recheckOf':uid(999)}).status_code,409)
            refusal=self.post(request)
            self.assertEqual(refusal.status_code,503)
            self.assertEqual(calls,[])
            with closing(broker.db_state(self.config)) as db:
                route=broker.routing(broker.commissioned(self.config,broker.time()),'0'*64)[0]
                broker.canary(db,self.config,'commissioning',route,website_field=face.FIELD)
            result=self.post(request)
            self.assertEqual(result.status_code,200,result.text)
            receipt=result.json()
            self.assertEqual(receipt['status'],'website_assessment_observed')
            self.assertEqual(receipt['checks']['ownerRefusal'],face.REASON)
            self.assertNotIn('markedOffer',receipt)
            self.assertIn('opticalReview',receipt['checks'])
            self.assertTrue(receipt['checks']['opticalReview']['physicalParentPending'])
            self.assertEqual(self.post(request).json(),receipt)
            # Model the exact pre-optical software journal. This is a private
            # test migration fixture, not a modification of a real receipt.
            legacy={**receipt,'checks':{k:v for k,v in receipt['checks'].items() if k!='opticalReview'}}
            legacy['checks']['opticalValidation']='not_performed'
            with closing(broker.db_state(self.config)) as db,db:
                db.execute('UPDATE jobs SET receipt=? WHERE key=?',(protocol.canonical(legacy).decode(),legacy['key']))
            with patch.object(broker.anonymous_face_optical,'review',return_value=broker.anonymous_face_optical.unavailable('optical_test_control')) as checked:
                self.assertEqual(self.post({**request,'recheckOf':uid(999)}).status_code,409)
                first=self.post({**request,'recheckOf':legacy['provider']['attemptId']}).json()
                self.assertEqual(first['checks'],legacy['checks'])
                self.assertEqual(first['output'],legacy['output'])
                self.assertEqual(first['anonymousFaceOpticalRecheck']['priorReceiptSha256'],protocol.digest(legacy))
                self.assertEqual(first['anonymousFaceOpticalRecheck']['nativeAttemptId'],legacy['provider']['attemptId'])
                self.assertNotIn('markedOffer',first)
                self.assertEqual(self.post(request).json(),first)
                self.assertEqual(checked.call_count,1)
                with closing(broker.db_state(self.config)) as db:
                    self.assertEqual(json.loads(db.execute('SELECT receipt FROM jobs WHERE key=?',(legacy['key'],)).fetchone()['receipt']),legacy)
            changed=True
            self.assertEqual(self.post({**request,'recheckOf':legacy['provider']['attemptId']}).status_code,409)
            self.assertEqual(self.post(request).json()['status'],'evidence_changed_before_replay')
            self.assertEqual(calls,['canary','proposal'])

    def test_generic_website_physical_read_reopens_separate_row_and_original_before_proposing(self):
        case = {**SCOPE,'field':'physicalRock','holdCode':'physical_rock_unresolved'}
        photo_ref = {**REF,'evidenceId':'9'*64}
        with BytesIO() as raw:
            Image.new('RGB',(16,12),'green').save(raw,format='PNG')
            photo = raw.getvalue()
        representation = 'source-crop'
        row_digest = '5'*64
        image_digest = '6'*64
        self.answer = {'decision':'partial','value':None,'reason':'This photo shows a numbered rock surface.',
                       'citations':[{'evidenceId':photo_ref['evidenceId'],'quote':None,'box':[.1,.2,.3,.4]}]}

        def reopen(source,edition,inventory,item,evidence,snapshot,capability):
            image = evidence==photo_ref['evidenceId']
            return (photo if image else protocol.canonical(DOC)),PageHeaders({
                'Content-Type':'image/png' if image else 'application/json',
                'X-Evidence-Source-Sha256':image_digest if image else row_digest,
                'X-Evidence-Edition-Sha256':SOURCE_SHA,'X-Evidence-Representation':representation if image else 'capture-block'})

        request = {'contract':protocol.CONTRACT,'case':case,'evidence':[photo_ref,REF]}
        with (patch.object(self,'evidence',side_effect=reopen),
              patch.object(guide_literal_offer,'from_receipt',side_effect=AssertionError('mark path entered'))):
            self.assertEqual(self.post(request).json()['status'],'physical_rock_evidence_not_current')
            self.assertEqual(self.calls,[])
            representation = 'source-preview'
            row_digest = image_digest
            self.assertEqual(self.post(request).json()['status'],'physical_rock_evidence_not_current')
            self.assertEqual(self.calls,[])
            row_digest = '5'*64
            supported = self.post(request).json()
            self.assertEqual(supported['status'],'partial_requires_independent_review')
            self.assertTrue(supported['checks']['physicalParentPending'])
            self.assertNotIn('markedOffer',supported)
            self.assertEqual(self.post(request).json(),supported)
            self.assertEqual(self.calls,['canary','proposal'])
            representation = 'source-crop'
            stale = self.post(request).json()
            self.assertEqual(stale['status'],'evidence_changed_before_replay')
            self.assertIsNone(stale['output'])

    def test_physical_rock_proposal_preserves_scope_crossing_abstention_and_replay(self):
        from rockingest_guide_observer import physical_rock

        case = {**SCOPE,'field':physical_rock.FIELD,'slot':2,'panelId':'a'*64,
                'sourceLocation':{'captureItemKey':REF['itemKey'],'accountingKey':'4'*64}}
        archive_item = '8'*64
        parts = [
            {'kind':website.TEXT,'sha256':'5'*64,'page':None,'role':physical_rock.ROW,'archiveItemKey':archive_item},
            {'kind':website.IMAGE,'sha256':'6'*64,'page':None,'role':physical_rock.SHEET,'archiveItemKey':'9'*64},
            {'kind':website.TEXT,'sha256':'2'*64,'page':None,'role':physical_rock.ROW,'archiveItemKey':'3'*64},
        ]
        for spec in parts:
            spec['physicalRockItem'] = REF['itemKey']
        specs = [{**spec,'id':protocol.digest([REF['itemKey'],spec])} for spec in parts]
        row_fixture = {**DOC,'status':'captured','locator':{'domPath':'table > row','sourceSha256':'5'*64},
                       'cells':[*DOC['cells'],{'column':1,'label':'#','text':'4','status':'captured'}]}
        other_row = {**row_fixture,'locator':{'domPath':'table > row','sourceSha256':'2'*64}}
        publisher = {'collection':'climbs','sourceSectorId':'arch','sourceRowId':'no-model-row-id','datasetShas':['7'*64]}
        publisher_rows = [{'itemKey':archive_item,'locator':row_fixture['locator'],'publisherRecord':publisher},
                          {'itemKey':'3'*64,'locator':other_row['locator'],'publisherRecord':dict(publisher)}]
        panel = {'slot':2,'panelId':'a'*64,'pixels':[32,32],'panelBox':[0,9,24,32],
                 'heading':{'text':'Moon wall','box':[0,0,9,3]},'number':{'label':'4','box':[9,23,10,26]},
                 'legend':{'name':'Moon','box':[0,6,12,8]},'originalSha256':'6'*64,
                 'trace':{'state':'confined_to_panel','requirementId':'00000000-0000-4000-8000-000000000022',
                          'geometrySha256':'7'*64,'points':[[9,26],[8,11]],
                          'sharedLower':{'peerNumber':'3','point':[9,23]}}}
        verified_trace=deepcopy(panel['trace'])
        identity = {key:case[key] for key in ('sourceId','editionId','editionSha256','inventoryId','section','field','name','number','place')}
        scope = {'id':'1'*64,'kind':website.MANIFEST,'sha256':'8'*64,'page':None,'role':'inspectionScope'}
        manifest = {**identity,'contract':website.CONTRACT,'complete':True,'scopeSha256':scope['sha256'],
                    'originals':specs,'originalsSha256':protocol.digest(parts),'questionKey':'4'*64,
                    'sourceProof':{'sourceSubjectId':'00000000-0000-4000-8000-000000000023',
                                   'panel':panel,'publisherRows':publisher_rows}}
        selectors = {spec['id']:spec for spec in [*specs,scope]}
        refs = [{**REF,'evidenceId':key} for key in selectors]
        with BytesIO() as raw:
            Image.new('RGB',(32,32),'green').save(raw,format='PNG')
            photo = raw.getvalue()
        calls = []
        reading = 'rock_surface_along_trace'
        invalid=False
        change_after_attempt=False
        role_changed=False
        faulty_canary=True
        def reopen(source,edition,inventory,item,evidence,snapshot,capability):
            spec = selectors[evidence]
            content = (photo if spec['kind']==website.IMAGE else
                       protocol.canonical(manifest if spec['kind']==website.MANIFEST else other_row
                                          if spec['archiveItemKey']=='3'*64 else row_fixture))
            return content,PageHeaders({'Content-Type':'image/png' if spec['kind']==website.IMAGE else 'application/json',
                'X-Evidence-Source-Sha256':spec['sha256'],'X-Evidence-Edition-Sha256':SOURCE_SHA,
                'X-Evidence-Representation':spec['kind'],
                'X-Evidence-Role':'wrong role' if role_changed and spec['kind']==website.IMAGE else spec['role'],
                'X-Evidence-Page':'0'})
        def native(route,prompt,schema,images,config,identifier):
            nonlocal role_changed
            self.assertEqual(schema,website.schema(case['field']))
            self.assertEqual(len(images),1)
            if prompt==physical_rock.CANARY_PROMPT:
                calls.append('canary')
                answer={'attachmentRole':physical_rock.ROW if faulty_canary else physical_rock.SHEET,
                        'reading':'cross_face_or_gap','detail':'112345'}
            else:
                calls.append('proposal')
                self.assertIn('numberedTraceScope',prompt)
                self.assertIn('sharedLower',prompt)
                self.assertNotIn('no-model-row-id',prompt)
                self.assertNotIn('outside.invalid',prompt)
                self.assertNotIn(specs[1]['id'],prompt)
                answer={'attachmentRole':physical_rock.SHEET,'reading':reading,'detail':'Scoped publisher observation.'}
                if invalid:
                    answer.update(attachmentRole='0'*64,detail='https://private.example/token 38.794778, -9.490703')
                role_changed = change_after_attempt
            return protocol.canonical(answer).decode(),{'input_tokens':20,'output_tokens':12}

        request = {'contract':protocol.CONTRACT,'case':case,'evidence':refs}
        with (patch.object(self,'evidence',side_effect=reopen),patch.object(broker,'native',side_effect=native),
              patch.object(guide_literal_offer,'from_receipt',side_effect=AssertionError('mark path entered'))):
            row_fixture['number'] = '5'
            self.assertEqual(self.post(request).json()['status'],'website_assessment_scope_unavailable')
            self.assertEqual(calls,[])
            row_fixture['number'] = '4'
            other_row['cells'][-1]['text'] = '8'
            self.assertEqual(self.post(request).json()['status'],'website_assessment_scope_unavailable')
            self.assertEqual(calls,[])
            other_row['cells'][-1]['text'] = '4'
            self.assertEqual(self.post(request).json()['status'],'provider_unavailable')
            self.assertEqual(calls,['canary'])
            faulty_canary=False
            with closing(broker.db_state(self.config)) as state, state:
                state.execute('DELETE FROM route_wait')
            case['targetKey']='7'*64
            result = self.post(request).json()
            self.assertEqual(result['checks']['photographedSurfaceReading'],'rock_surface_along_trace')
            self.assertTrue(result['checks']['physicalParentPending'])
            self.assertEqual(result['checks']['locationDisposition'],'outside_scope')
            self.assertNotIn('markedOffer',result)
            self.assertEqual(result['physicalStrategy'],physical_rock.STRATEGY)
            self.assertEqual([o['reading'] for o in result['output']['observations']],
                             ['rock_surface_along_trace','context_only','context_only'])
            self.assertEqual({r['sourceRowId'] for r in result['checks']['publisherRowBindings']},{publisher['sourceRowId']})
            self.assertEqual(self.post(request).json(),result)
            self.assertEqual(calls,['canary','canary','proposal'])

            from rockingest_engine import reader_cliff_offer, reader_delivery_capabilities
            permit = Path(self.config['state']).with_name('cliff-signing-test')
            permit.write_text('a'*64)
            with patch.dict('os.environ',{'GUIDE_MARKED_BROKER_SIGNING_KEY_FILE':str(permit),
                                          reader_delivery_capabilities.OPT_IN:'1'}):
                replay = {**request,'recheckOf':result['provider']['attemptId']}
                ready = self.post(replay).json()
                signed = ready.pop('markedOffer')
                self.assertEqual(ready,result)
                self.assertEqual(reader_cliff_offer.checked_envelope(signed,bytes.fromhex('a'*64))[0]['receipt'],result)
                missing = {**replay,'case':{**case,'targetKey':'0'*64}}
                self.assertEqual(self.post(missing).json(),{'error':'proposal_retained_attempt_unavailable'})
            self.assertEqual(calls,['canary','canary','proposal'])

            case['targetKey'] = '2'*64
            specs.pop()
            parts.pop()
            publisher_rows.pop()
            manifest['originalsSha256']=protocol.digest(parts)
            refs.pop(2)
            reading = 'cross_face_or_gap'
            crossed = self.post(request).json()
            self.assertEqual(crossed['checks']['photographedSurfaceReading'],'cross_face_or_gap')
            self.assertTrue(crossed['checks']['physicalParentPending'])
            self.assertEqual([o['reading'] for o in crossed['output']['observations']],['cross_face_or_gap','context_only'])
            self.assertEqual(calls,['canary','canary','proposal','proposal'])

            for target,state in [('3','trace_unavailable'),('4','leaves_panel')]:
                case['targetKey'] = target*64
                panel['trace'] = {'state':state,'geometrySha256':'7'*64,'points':[[9,26],[26,11]]}
                result = self.post(request).json()
                self.assertEqual(result['status'],'physical_rock_scope_partial')
                self.assertIsNone(result['output'])
                self.assertEqual(result['checks']['ownerRefusal'],state)
                self.assertTrue(result['checks']['physicalParentPending'])
                self.assertEqual(self.post(request).json(),result)
            self.assertEqual(calls,['canary','canary','proposal','proposal'])

            panel['trace'] = {'state':'trace_unavailable'}
            stale = self.post(request).json()
            self.assertEqual(stale['status'],'evidence_changed_before_replay')
            self.assertIsNone(stale['output'])

            case['targetKey'] = '5'*64
            panel['trace'] = verified_trace
            invalid = True
            response = self.post(request)
            rejected = response.json()
            self.assertEqual(rejected['status'],'website_assessment_invalid_reading')
            self.assertIsNone(rejected['output'])
            self.assertTrue(rejected['checks']['physicalParentPending'])
            attempt_id = rejected['provider']['attemptId']
            self.assertEqual(rejected['checks']['rejection'],{
                'attemptId':attempt_id,'reason':'physical_sheet_attachment_role',
                'counts':{'expectedObservations':1,'validatedObservations':0},
                'inputScope':{'scopeSha256':manifest['scopeSha256'],'questionKey':manifest['questionKey'],
                              'sourceProofSha256':protocol.digest(manifest['sourceProof']),'captureSnapshot':REF['snapshot'],
                              'manifestEvidence':{'itemKey':REF['itemKey'],'evidenceId':scope['id'],
                                                  'readSha256':protocol.digest(manifest)}}})
            for value in ('0'*64,'https://private.example','38.794778','-9.490703','Moon wall','fixture.'):
                self.assertNotIn(value,response.text)
            with closing(broker.db_state(self.config)) as state:
                durable = state.execute('SELECT receipt FROM calls WHERE id=?',(attempt_id,)).fetchone()
                self.assertEqual(json.loads(durable['receipt'])['validationReason'],'physical_sheet_attachment_role')
            self.assertEqual(self.post(request).json(),rejected)
            role_changed = True
            replay = self.post(request).json()
            self.assertEqual(replay['status'],'evidence_changed_before_replay')
            self.assertNotIn('rejection',replay['checks'])

            role_changed = False
            change_after_attempt = True
            case['targetKey'] = '6'*64
            after = self.post(request).json()
            self.assertEqual(after['status'],'evidence_changed_before_audit')
            self.assertNotIn('rejection',after['checks'])
            self.assertIsNone(after['output'])
            self.assertEqual(calls,['canary','canary','proposal','proposal','proposal','proposal'])

            section_scope=tuple(case[k] for k in ('sourceId','editionId','section'))
            case['targetKey']=protocol.digest([website.CONTRACT,*section_scope,REF['itemKey']])
            case['holdCode']='website_'+website.FIELDS[physical_rock.FIELD]+'_review_pending'
            change_after_attempt=role_changed=invalid=False
            legacy={key:value for key,value in crossed.items() if key!='physicalStrategy'}
            legacy.update(key=protocol.proposal_key(case,refs,legacy_physical=True),output=None,
                          status='website_assessment_invalid_reading',checks={'status':'website_assessment_invalid_reading'})
            with closing(broker.db_state(self.config)) as state, state:
                state.execute('INSERT INTO jobs(key,started,input_sha,status,receipt) VALUES(?,?,?,?,?)',
                              (legacy['key'],1,legacy['inputSha256'],legacy['status'],protocol.canonical(legacy).decode()))
                state.execute('DELETE FROM canaries')
            self.assertEqual(self.post(request).json(),legacy)
            upgrade={**request,'physicalUpgradeOf':legacy['provider']['attemptId']}
            self.assertEqual(self.post(upgrade).json()['error'],'proposal_physical_strategy_uncommissioned')
            self.assertEqual(calls,['canary','canary','proposal','proposal','proposal','proposal'])
            started = int(broker.time())+1
            deadline = (started//86400+1)*86400
            resume_at = max(started+30,deadline)
            observer_path = Path(self.config['state']).with_name('upgrade-observer.sqlite')
            inventory,snapshot = case['inventoryId'],REF['snapshot']
            capture = {'kind':website.KIND,'key':REF['itemKey'],'field':physical_rock.FIELD,'targeted':True,
                       'questionKey':manifest['questionKey'],'slot':case['slot'],'panelId':case['panelId'],
                       'place':case['place'],'name':case['name'],'number':case['number'],
                       'evidence':[{'id':r['evidenceId'],'kind':selectors[r['evidenceId']]['kind'],
                                    'capability':r['capability']} for r in refs]}
            with closing(proposals.proposal_db(observer_path)) as worker, worker:
                worker.execute('INSERT INTO sections(source,edition,section,inventory,last_complete) VALUES (?,?,?,?,?)',
                               (*section_scope,inventory,started))
                proposals.install_pending_scans(worker)
                scan = worker.execute('SELECT * FROM capture_scans').fetchone()
                proposals.store_capture_page(worker,scan,{'sourceId':case['sourceId'],'editionId':case['editionId'],
                    'section':case['section'],'inventoryId':inventory,'snapshot':snapshot,
                    'originalSha256':case['editionSha256'],'items':[capture],'nextOffset':None,'total':1},started,30)
                proposals.choose_targets(worker,started,'stable',2)
                worker.execute('INSERT INTO proposal_results VALUES(?,?,?,?)',
                               (legacy['key'],case['targetKey'],started,proposals.packed({**legacy,'case':case})))
                worker.execute('UPDATE proposal_targets SET result_key=?,evidence_state=? WHERE key=?',
                               (legacy['key'],legacy['status'],case['targetKey']))

            posts = []
            class HttpBroker:
                def propose(peer,selected,evidence,physical_upgrade_of):
                    submitted = {'contract':protocol.CONTRACT,'case':selected,'evidence':evidence,
                                 'physicalUpgradeOf':physical_upgrade_of}
                    posts.append(submitted)
                    result = self.post(submitted)
                    self.assertEqual(result.status_code,200,result.text)
                    return result.json()

            with patch.object(broker,'time',return_value=started) as clock:
                with closing(broker.db_state(self.config)) as state:
                    prior_calls = state.execute('SELECT count(*) FROM calls WHERE started>=?',(deadline-86400,)).fetchone()[0]
                    self.config['dailyAttempts'] = prior_calls+1
                    route, = broker.commissioned(self.config,started)
                    canary_id = broker.canary(state,self.config,'operator-commissioning',route,
                                             website_field=physical_rock.FIELD)
                    checked_canary=tuple(state.execute('SELECT * FROM canaries WHERE id=?',(canary_id,)).fetchone())
                with closing(proposals.proposal_db(observer_path)) as worker:
                    self.assertEqual(proposals.run_one(worker,HttpBroker(),started,30),'proposal_deferred')
                    self.assertEqual(worker.execute('SELECT result_key FROM proposal_targets').fetchone()[0],legacy['key'])
                    self.assertEqual(tuple(worker.execute(
                        'SELECT attempts,next_at FROM proposal_source_rechecks').fetchone()),(0,resume_at))
                self.assertEqual(self.post(request).status_code,409)
                changed_scope = {**upgrade,'evidence':[{**ref,'snapshot':'2'*64} for ref in refs]}
                self.assertEqual(self.post(changed_scope).json(),{'error':'proposal_physical_upgrade_evidence_changed'})
                role_changed = True
                self.assertEqual(self.post(upgrade).json()['status'],'evidence_changed_before_replay')
                role_changed = False
                clock.return_value=resume_at
                with closing(broker.db_state(self.config)) as state, state:
                    state.execute('DELETE FROM canaries WHERE id=?',(canary_id,))
                self.assertEqual(self.post(upgrade).json(),{'error':'proposal_physical_strategy_uncommissioned'})
                with closing(broker.db_state(self.config)) as state, state:
                    state.execute('INSERT INTO canaries VALUES (?,?,?,?)',checked_canary)
                with closing(proposals.proposal_db(observer_path)) as worker:
                    self.assertIsNone(proposals.run_one(worker,HttpBroker(),resume_at-1,30))
                    self.assertEqual(len(posts),1)
                    self.assertEqual(proposals.run_one(worker,HttpBroker(),resume_at,30),'website_assessment_observed')
                    self.assertIsNone(proposals.run_one(worker,HttpBroker(),resume_at+60,30))
                    self.assertEqual(worker.execute('SELECT first_seen FROM proposal_targets').fetchone()[0],started)
                    outcomes = proposals.export(worker,0,10)['records']
                    self.assertEqual([r['status'] for r in outcomes],[
                        'website_assessment_invalid_reading','proposal_deferred','website_assessment_observed'])
                self.assertEqual(posts,[upgrade,upgrade])
                upgraded=self.post(upgrade).json()
            self.assertEqual(upgraded['provider']['canaryId'],canary_id)
            self.assertEqual(upgraded['status'],'website_assessment_observed')
            self.assertEqual(upgraded['physicalUpgrade']['previousReceiptSha256'],protocol.digest(legacy))
            self.assertEqual(upgraded['physicalUpgrade']['previousAttemptId'],legacy['provider']['attemptId'])
            self.assertEqual(upgraded['key'],protocol.proposal_key(case,refs))
            self.assertEqual(self.post(upgrade).json(),upgraded)
            self.assertEqual(self.post(request).json(),upgraded)
            self.assertEqual(self.post({**upgrade,'physicalUpgradeOf':uid(76)}).status_code,409)
            self.assertEqual(calls,['canary','canary','proposal','proposal','proposal','proposal','canary','proposal'])
            with closing(broker.db_state(self.config)) as state:
                old=state.execute('SELECT receipt FROM jobs WHERE key=?',(legacy['key'],)).fetchone()
                self.assertEqual(json.loads(old['receipt']),legacy)

            other_case={**case,'targetKey':'e'*64}
            new_legacy={**legacy,'key':protocol.proposal_key(other_case,refs,legacy_physical=True)}
            with closing(broker.db_state(self.config)) as state, state:
                state.execute('INSERT INTO jobs VALUES (?,?,?,?,?)',(new_legacy['key'],1,new_legacy['inputSha256'],
                    new_legacy['status'],protocol.canonical(new_legacy).decode()))
            invalid=True
            bad_upgrade={**upgrade,'case':other_case}
            self.config['dailyAttempts']=max(2,self.config['dailyAttempts'])
            with patch.object(broker,'time',return_value=resume_at):
                result=self.post(bad_upgrade).json()
                self.assertEqual(result['status'],'website_assessment_invalid_reading')
                self.assertEqual(result['physicalStrategy'],physical_rock.STRATEGY)
                self.assertIsNone(physical_rock.predecessor(result))
                self.assertEqual(self.post(bad_upgrade).json(),result)
                self.assertEqual(self.post({**request,'case':other_case}).json(),result)
            self.assertEqual(calls[-3:],['canary','proposal','proposal'])
            self.assertEqual(calls.count('proposal'),6)

    def test_website_inspection_rejects_coordinate_and_wrong_media_claims(self):
        manifest={'originals':[{'id':EVIDENCE,'kind':website.MAP}],'scopeSha256':'1'*64,'questionKey':'2'*64}
        observation={'observations':[{'evidenceId':EVIDENCE,'reading':'applicable_map_image','detail':'A linked map.'}]}
        result,checks=website.audit({'field':'websiteGuideMapImage'},observation,manifest)
        self.assertIsNone(result)
        self.assertEqual(checks['status'],'website_assessment_invalid_reading')
        self.assertEqual(checks['rejection']['reason'],'reading_not_allowed_for_evidence_role')
        observation['observations'][0].update(reading='individual_position_evidence',detail='Position 38.794778, -9.490703')
        result,checks=website.audit({'field':'websiteLocation'},observation,manifest)
        self.assertIsNone(result)
        self.assertEqual(checks['rejection']['reason'],'coordinate_detail')
        self.assertNotIn('38.794778',json.dumps(checks))
        observation['observations'][0]['detail']='https://private.example/ref'
        _,checks=website.audit({'field':'websiteLocation'},observation,manifest)
        self.assertEqual(checks['rejection']['reason'],'protected_detail')
        self.assertNotIn('private.example',json.dumps(checks))
        overflow={'observations':observation['observations']*(website.MAX_REFS+17)}
        _,checks=website.audit({'field':'websiteLocation'},overflow,manifest)
        self.assertEqual(checks['status'],'website_assessment_incomplete_citations')
        self.assertEqual(checks['rejection']['counts'],{
            'expectedObservations':1,'validatedObservations':0,'submittedObservations':website.MAX_REFS,
            'submittedCountCapped':True})

    def test_independent_canary_must_pass_and_vision_is_required(self):
        self.canary_answer={'code':'000000'}
        result = self.post().json()
        self.assertEqual(result['status'],'provider_unavailable')
        self.assertEqual(result['routeFailures'][0]['reason'],'proposal_vision_canary_failed')
        self.assertEqual(self.calls,['canary'])

    def test_changed_evidence_after_provider_never_supports(self):
        self.after = deepcopy(self.document)
        self.after['cells'][1]['text']='V6'
        result=self.post().json()
        self.assertEqual(result['status'],'evidence_changed_before_audit')
        self.assertEqual(self.calls,['canary','proposal'])

    def test_conflicting_letter_or_wrong_column_fail_closed(self):
        self.answer = {**ANSWER,'value':'Traditional','citations':[{'evidenceId':EVIDENCE,'quote':'Traditional','box':None}]}
        result = self.post().json()
        self.assertEqual(result['status'],'failed_deterministic_check')
        self.assertEqual(result['checks']['citations'][0]['check'],'field_binding_mismatch')

    def test_routing_equal_top_precedence_and_unreserved_api(self):
        routes = [{'provider':name,'access':kind,'order':0,'connectionId':uid(i)} for i,(name,kind) in enumerate((
            ('openai','api'),('anthropic','api'),('xai','subscription'),('anthropic','subscription'),
            ('openai','subscription')),1)]
        for n in ('0','1'):
            order = broker.routing(routes,n*64)
            self.assertEqual([x['access'] for x in order[:2]],['subscription','subscription'])
            self.assertEqual(order[-1]['provider'],'xai')
        self.assertNotEqual(broker.routing(routes,'0'*64)[0]['provider'],broker.routing(routes,'1'*64)[0]['provider'])
        with self.assertRaisesRegex(broker.Refusal,'proposal_shared_api_budget_unavailable'):
            with broker.closing(broker.db_state(self.config)) as state:
                broker.call(state,self.config,'test',routes[0],'fixed',protocol.SCHEMA,[],'proposal')
        self.assertEqual(self.calls,[])

    def test_invalid_native_shape_retains_safe_excerpt_digest_and_linked_retry_once(self):
        capability='handle_encoded_private_example.'+'d'*64
        self.answer={**ANSWER,'reason':f'Credential output {capability}',
                     'citations':[{'evidenceId':EVIDENCE,'quote':'V5','box':[.1,.2,.3,.4]}]}
        raw=protocol.canonical(self.answer)
        initial=self.post().json()
        self.assertEqual(initial['status'],'provider_structured_output_invalid')
        self.assertEqual(initial['provider']['nativeResponseSha256'],sha256(raw).hexdigest())
        self.assertEqual(initial['checks']['validationReason'],'proposal_citation_needs_exactly_one_location')
        self.assertTrue(initial['checks']['retryable'])
        self.assertEqual(initial['checks']['submitted']['citations'][0]['quote']['text'],'V5')
        self.assertEqual(initial['checks']['submitted']['citations'][0]['box'],[.1,.2,.3,.4])
        self.assertNotIn(capability,json.dumps(initial))
        self.assertNotIn('Credential output',json.dumps(initial))
        self.assertEqual(self.post().json(),initial)
        denied={'contract':protocol.CONTRACT,'case':SCOPE,'evidence':[REF],'retryOf':uid(77)}
        self.assertEqual(self.post(denied).json(),initial)
        self.answer=ANSWER
        requested={**denied,'retryOf':initial['provider']['attemptId']}
        result=self.post(requested).json()
        self.assertEqual(result['status'],'literal_supported')
        self.assertEqual(result['structuredAttempt'],2)
        self.assertEqual(self.post(requested).json(),result)
        self.assertEqual(self.calls,['canary','proposal','proposal'])
        rejected=next(a for a in result['attempts'] if a.get('outcome')=='provider_structured_output_invalid')
        self.assertEqual(rejected['attemptId'],initial['provider']['attemptId'])
        self.assertEqual(rejected['nativeResponseSha256'],sha256(raw).hexdigest())

    def test_invalid_json_retry_exhausts_and_does_not_export_unparseable_text(self):
        self.answer='{"decision":"partial","decision":"contains-private-stuff"}'
        first=self.post().json()
        self.assertEqual(first['checks']['validationReason'],'agent_duplicate_json_key')
        self.assertNotIn('contains-private-stuff',json.dumps(first))
        request={'contract':protocol.CONTRACT,'case':SCOPE,'evidence':[REF],'retryOf':first['provider']['attemptId']}
        second=self.post(request).json()
        self.assertEqual(second['status'],'provider_structured_output_invalid')
        self.assertFalse(second['checks']['retryable'])
        self.assertEqual(self.post({**request,'retryOf':second['provider']['attemptId']}).json(),second)
        self.assertEqual(self.calls,['canary','proposal','proposal'])

    def test_retry_refuses_different_reopened_evidence_without_native_read(self):
        self.answer={**ANSWER,'citations':[{'evidenceId':EVIDENCE,'quote':'V5','box':[.1,.2,.3,.4]}]}
        first=self.post().json()
        self.after=deepcopy(self.document)
        self.after['cells'][1]['text']='V6'
        request={'contract':protocol.CONTRACT,'case':SCOPE,'evidence':[REF],'retryOf':first['provider']['attemptId']}
        changed=self.post(request).json()
        self.assertEqual(changed['status'],'evidence_changed_before_replay')
        self.assertEqual(self.calls,['canary','proposal'])
