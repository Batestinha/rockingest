"""Exercise the shipped continuous sidecar commands over the scoped HTTP wire."""
from contextlib import closing
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from rockingest_guide_observer import __main__ as observer, marked_delivery, proposal_protocol as protocol, proposals, supervision
from test_observer import A, EDITION, HOLD1, SOURCE, catalog, entry, page, sectors, uid
from test_proposals import capture_row, coverage
from test_review import published_output, published_row

READ_TOKEN = 'local-loopback-qualification-reader-token'
BROKER_TOKEN = 'local-loopback-qualification-broker-token'
MARKED_TOKEN = 'local-loopback-qualification-marked-token'


class SupervisedWorker(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory(prefix='guide-supervision-')))
        self.state = self.home/'observer.sqlite'
        self.control = self.home/'control'
        self.read_token = self.token('reader',READ_TOKEN)
        self.broker_token = self.token('broker',BROKER_TOKEN)
        self.marked_token = self.token('marked',MARKED_TOKEN)
        self.child_env = {**os.environ,'GUIDE_MARKED_DELIVERY_ORIGIN':'','GUIDE_MARKED_DELIVERY_TOKEN_FILE':''}
        self.control_command('init')

    def token(self,name,value):
        path = self.home/name
        path.write_text(value,encoding='ascii')
        return str(path)

    def cli(self,module,*args,**kwargs):
        return subprocess.run([sys.executable,'-B','-m',module,*map(str,args)],
                              text=True,capture_output=True,timeout=10,env=self.child_env,**kwargs)

    def control_command(self,action,*args):
        return self.cli('rockingest_guide_observer.supervision',action,'--control',self.control,
                        '--observer-state',self.state,*args)

    def start(self,module,*args,env=None):
        process = subprocess.Popen([sys.executable,'-B','-m',module,'--state',str(self.state),
                                    '--control',str(self.control),*args],env=env or self.child_env,
                                   stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,text=True)
        self.addCleanup(self.stop,process)
        return process

    def stop(self,process):
        if process.poll() is None:
            process.terminate()
        try:
            _,errors = process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            raise
        self.assertEqual(process.returncode,0,errors)

    def wait(self,predicate):
        deadline = time.monotonic()+15
        while time.monotonic()<deadline:
            if result:=predicate():
                return result
            time.sleep(.05)
        self.fail('supervised process did not reach expected state')

    def test_unreadable_pause_marker_cannot_admit_work(self):
        gate = supervision.Gate(self.control)
        original = Path.stat

        def stat(path,*args,**kwargs):
            if path==self.control/supervision.PAUSE:
                raise PermissionError('operator marker cannot be checked')
            return original(path,*args,**kwargs)

        with patch.object(Path,'stat',stat), self.assertRaises(PermissionError):
            with gate.permit():
                self.fail('unreadable pause marker admitted an operation')

    def test_review_only_reconciles_cached_output_only_after_admission(self):
        source = published_row()
        output = published_output(source,pitchCount=1)
        with closing(proposals.proposal_db(self.state)) as db, db:
            observer.discover_editions(db,catalog(),0)
            discovery = db.execute('SELECT * FROM discovery WHERE source=?',(SOURCE,)).fetchone()
            observer.discover_sections(db,discovery,sectors(('A',A)))
            section = db.execute("SELECT * FROM sections WHERE section='A'").fetchone()
            observer.section_updates(db,section,{**page('A',A,[output]),'stage':3},100)
            proposals.install_pending_scans(db)
            scan = db.execute("SELECT * FROM capture_scans WHERE section='A'").fetchone()
            proposals.store_capture_page(db,scan,coverage([source]),int(time.time()),3600)
        options = ('--state',self.state,'--control',self.control,'--review-only','--once',
                   '--feed-origin','http://127.0.0.1:1','--feed-token-file',self.read_token)
        self.control_command('pause').check_returncode()
        self.cli('rockingest_guide_observer.proposals',*options,check=True)
        with closing(proposals.proposal_db(self.state)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM review_plans').fetchone()[0],0)
        self.control_command('resume').check_returncode()
        self.cli('rockingest_guide_observer.proposals',*options,check=True)
        with closing(proposals.proposal_db(self.state)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM proposal_targets').fetchone()[0],0)
            held = json.loads(db.execute('SELECT observation FROM holds').fetchone()[0])
            self.assertEqual(held['hold']['detail']['field'],'pitchCount')

    def test_continuous_observer_and_proposals_drain_restart_and_resume(self):
        entered,release = Event(),Event()
        calls = []
        get_paths = []
        marked = []
        retained_offer = {'offer':{'jobKey':'4'*64},'signature':'5'*64}
        offer_key = protocol.digest(retained_offer['offer'])
        receipt = {'deliveryId':uid(21),'revisionId':uid(22),'factRevisionId':uid(23),
                   'receiptId':uid(24),'payloadSha256':'6'*64}
        held = entry(HOLD1,'grade_unresolved')
        held['name'] = 'Moon'
        base = f'/guide-observer/v1/editions/{SOURCE}/{EDITION}/sections'
        responses = {'/guide-observer/v1/editions': {**catalog(),'total':1},
                     base: {**sectors(('A',A)),'total':1},
                     base+f'/{A}/items':page('A',A,[held]),
                     base+f'/{A}/coverage':coverage([capture_row('a','7')])}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*_):
                pass

            def answer(self,status,reply):
                raw = protocol.canonical(reply)
                self.send_response(status)
                self.send_header('Content-Type','application/json')
                self.send_header('Content-Length',str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                path = urlsplit(self.path).path
                if self.headers.get('X-Guide-Observer-Token')!=READ_TOKEN:
                    self.answer(403,{'error':'fixture_wrong_reader_identity'})
                elif path in responses:
                    get_paths.append(path)
                    self.answer(200,responses[path])
                else:
                    self.answer(404,{'error':'fixture_unknown_path'})

            def do_POST(self):
                submitted = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                if self.path==protocol.BROKER_PATH and self.headers.get('X-Guide-Proposal-Token')==BROKER_TOKEN:
                    case = submitted['case']
                    calls.append(case)
                    entered.set()
                    release.wait(7)
                    self.answer(200,{'key':protocol.proposal_key(case,submitted['evidence']),
                                     'status':'abstained','provider':None})
                elif self.path==marked_delivery.PATH and self.headers.get('X-Guide-Delivery-Token')==MARKED_TOKEN:
                    marked.append(submitted)
                    self.answer(200,{'offerKey':offer_key,'state':'queued','jobId':uid(20),'jobState':'completed',
                                     'jobReason':'guide_marked_owner_acknowledged','receipt':receipt,
                                     'ownerPublication':{'state':'pending_human_review','effectiveDescription':'empty',
                                         'currentOwnerRevisionId':receipt['revisionId'],'pendingRequestId':uid(25)}})
                else:
                    self.answer(403,{'error':'fixture_wrong_identity'})

        server = ThreadingHTTPServer(('127.0.0.1',0),Handler)
        work = Thread(target=server.serve_forever,daemon=True)
        work.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        origin = f'http://127.0.0.1:{server.server_port}'
        engine = self.start('rockingest_guide_observer','--origin',origin,'--token-file',self.read_token,
                            '--poll-seconds','5')
        options = ('--feed-origin',origin,'--feed-token-file',self.read_token,
                   '--broker-origin',origin,'--broker-token-file',self.broker_token,
                   '--samples-per-section','0','--poll-seconds','10')
        runner = self.start('rockingest_guide_observer.proposals',*options)
        try:
            self.assertTrue(entered.wait(15))
            self.assertIn(base+f'/{A}/coverage',get_paths)
            attempted_pause = self.control_command('pause','--deadline-seconds','1')
            self.assertEqual(attempted_pause.returncode,1,attempted_pause.stderr)
            waiting = json.loads(attempted_pause.stdout)
            self.assertEqual(waiting['boundary'],'draining')
            self.assertTrue(waiting['roles']['proposals']['active'])
            self.assertIsNone(engine.poll())
            self.assertIsNone(runner.poll())
        finally:
            release.set()
        paused = self.control_command('pause','--deadline-seconds','3')
        self.assertEqual(paused.returncode,0,paused.stderr)
        self.assertEqual(json.loads(paused.stdout)['boundary'],'drained')
        saved = self.cli('rockingest_guide_observer.proposals','--state',self.state,'--export',check=True)
        records = json.loads(saved.stdout)['records']
        self.assertEqual(len(records),1)
        self.assertEqual(records[0]['case']['targetKey'],HOLD1)
        self.assertNotIn('capability',saved.stdout)
        self.assertNotIn(BROKER_TOKEN,saved.stdout)
        previous_requests = len(get_paths)
        self.stop(runner)
        self.stop(engine)
        # Reopen an existing private outbox item. A loopback producer supplies
        # only its acknowledgement; independent tests cover signing/admission.
        retained_at = int(time.time())-3
        with closing(proposals.proposal_db(self.state)) as db, db:
            first_seen = db.execute('SELECT first_seen FROM holds WHERE key=?',(HOLD1,)).fetchone()[0]
            db.execute('INSERT INTO marked_offers(key,body,next_at) VALUES(?,?,?)',
                       (offer_key,protocol.canonical(retained_offer).decode(),retained_at))
            marked_delivery.start(db,offer_key,HOLD1,retained_at,None)
        engine = self.start('rockingest_guide_observer','--origin',origin,'--token-file',self.read_token,
                            '--poll-seconds','5')
        env = {**self.child_env,'GUIDE_MARKED_DELIVERY_ORIGIN':origin,
               'GUIDE_MARKED_DELIVERY_TOKEN_FILE':self.marked_token}
        runner = self.start('rockingest_guide_observer.proposals',*options,env=env)

        def marked_paused():
            result = json.loads(self.control_command('status').stdout)
            roles = result['roles']
            return (roles['observer']['phase']==roles['proposals']['phase']=='paused' and
                    roles['proposals']['mode']=='marked')

        self.wait(marked_paused)
        self.assertEqual(len(get_paths),previous_requests)
        self.assertEqual(len(calls),1)
        self.assertFalse(marked)  # Paused startup never submits the persisted offer.
        self.control_command('resume').check_returncode()
        self.wait(lambda:len(get_paths)>previous_requests)
        def acknowledged():
            exported = self.cli('rockingest_guide_observer.proposals','--state',self.state,'--export',check=True)
            data = json.loads(exported.stdout)
            [offer] = data['markedDelivery']['offers']
            if offer['state']=='pending_human_review':
                self.assertNotIn(retained_offer['signature'],exported.stdout)
                self.assertNotIn(MARKED_TOKEN,exported.stdout)
                return data,offer
        replay,offer = self.wait(acknowledged)
        self.assertEqual(replay['records'],records)
        self.assertEqual(len(calls),1)
        self.assertEqual(marked,[retained_offer])
        self.assertEqual(offer['receipt'],receipt)
        self.assertEqual(offer['audiencePublication'],'not_observed')
        self.assertEqual(offer['firstSeen'],min(retained_at,first_seen))
