from contextlib import closing
from copy import deepcopy
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from uuid import UUID

from rockingest_guide_observer import __main__ as observer
from rockingest_guide_observer import engineering


def uid(n):
    return str(UUID(int=n))


SOURCE, EDITION, NEXT_EDITION, A, B, NEXT_A = [uid(n) for n in range(1,7)]
ORIGINAL = 'a'*64
HOLD1 = '1'*64
HOLD2 = '2'*64


def catalog(edition=EDITION, *, snapshot='c'*64, following=None):
    return {'items':[{'sourceId':SOURCE,'editionId':edition,'state':'ready'}],
            'nextOffset':following,'snapshot':snapshot}


def sectors(*rows):
    return {'sourceId':SOURCE,'editionId':EDITION,'items':[{'section':name,'inventoryId':inventory}
             for name,inventory in rows],'nextOffset':None,'snapshot':'d'*64}


def entry(key, code='numbered_panel_trace_unverified', *, capability='one'):
    return {'key':key,'kind':'entry','place':'Spur','number':'7',
            'holds':[{'key':key,'code':code}],'evidence':[{'id':'e'*64,'kind':'page-text','capability':capability}]}


def page(section,inventory,items,*,snapshot='b'*64,following=None,total=None):
    return {'sourceId':SOURCE,'editionId':EDITION,'section':section,'inventoryId':inventory,'originalSha256':ORIGINAL,
            'snapshot':snapshot,'readerBasis':'a'*64,'items':items,'nextOffset':following,
            'total':len(items) if total is None else total}


class FeedQueue:
    def __init__(self,*returns):
        self.items = iter(returns)
        self.calls = []

    def page(self,base,offset,snapshot,limit):
        self.calls.append((base,offset,snapshot,limit))
        result = next(self.items)
        if isinstance(result,Exception):
            raise result
        return result


class SidecarState(unittest.TestCase):
    def setUp(self):
        cache = self.enterContext(TemporaryDirectory(prefix='guide-observer-state-'))
        self.path = Path(cache)/'observer.sqlite'
        self.db = observer.database(self.path)
        self.addCleanup(lambda:self.db.close())
        with self.db:
            observer.discover_editions(self.db,catalog(),0)
            row = self.db.execute('SELECT * FROM discovery WHERE source=?',(SOURCE,)).fetchone()
            observer.discover_sections(self.db,row,sectors(('A',A),('B',B)))

    def section(self,name):
        return self.db.execute('SELECT * FROM sections WHERE section=?',(name,)).fetchone()

    def hold(self,key):
        return self.db.execute('SELECT * FROM holds WHERE key=?',(key,)).fetchone()

    def restart(self):
        self.db.close()
        self.db = observer.database(self.path)

    def test_optical_inventory_refresh_preserves_previous_hold_and_never_resolves(self):
        observer.section_step(self.db,FeedQueue(page('A',A,[entry(HOLD1)])),self.section('A'),100,10)
        old=self.hold(HOLD1)
        refresh={'state':'refresh_pending','current':{'inventoryId':NEXT_A,'stage':0},
                 'retainedOptical':{'inventoryId':A,'stage':1,'binding':'historical_not_current'}}
        caught=sectors(('A',NEXT_A),('B',B))
        caught['items'][0]['inventoryContinuity']=refresh
        with self.db:
            observer.discover_sections(self.db,self.db.execute('SELECT * FROM discovery WHERE source=?',(SOURCE,)).fetchone(),caught)
        self.assertEqual(self.section('A')['status'],'refresh_pending')
        preview={**page('A',NEXT_A,[],snapshot='9'*64),'stage':0,'inventoryContinuity':refresh}
        observer.section_step(self.db,FeedQueue(preview),self.section('A'),110,10)
        self.assertEqual((self.hold(HOLD1)['state'],self.hold(HOLD1)['first_seen'],self.hold(HOLD1)['last_progress'],
                          self.hold(HOLD1)['seen_snapshot']),('refresh_pending',100,100,old['seen_snapshot']))
        self.assertEqual(self.db.execute('SELECT count(*) FROM history').fetchone()[0],2)
        self.restart()
        observer.section_step(self.db,FeedQueue(preview),self.section('A'),120,10)
        self.assertEqual(self.db.execute('SELECT count(*) FROM history').fetchone()[0],2)
        final=uid(77)
        with self.db:
            observer.discover_sections(self.db,self.db.execute('SELECT * FROM discovery WHERE source=?',(SOURCE,)).fetchone(),
                                       sectors(('A',final),('B',B)))
        observer.section_step(self.db,FeedQueue(page('A',final,[entry(HOLD1)],snapshot='8'*64)),self.section('A'),130,10)
        self.assertEqual((self.hold(HOLD1)['state'],self.hold(HOLD1)['first_seen']),('open',100))
        self.assertEqual([r[0] for r in self.db.execute('SELECT disposition FROM history ORDER BY id')],
                         ['observed','inventory_refresh_pending','reopened'])

    def test_paginated_restart_and_isolated_failure_no_false_closure(self):
        a,b = self.section('A'),self.section('B')
        feed = FeedQueue(page('A',A,[entry(HOLD1)],following=1,total=2),
                         observer.FeedError(503,'feed_service_busy'),page('B',B,[entry(HOLD2)]),
                         page('A',A,[],total=2))
        observer.section_step(self.db,feed,a,100,10)
        self.assertEqual(self.hold(HOLD1)['first_seen'],100)
        self.assertEqual(self.section('A')['cursor'],1)
        self.restart()
        observer.section_step(self.db,feed,self.section('A'),105,10)
        self.assertEqual((self.section('A')['cursor'],self.section('A')['snapshot']),(1,'b'*64))
        self.assertEqual(self.hold(HOLD1)['state'],'open')
        self.assertGreater(self.section('A')['next_at'],105)
        observer.section_step(self.db,feed,b,106,10)
        self.assertEqual(self.hold(HOLD2)['first_seen'],106)
        observer.section_step(self.db,feed,self.section('A'),117,10)
        self.assertEqual(feed.calls[1][1:3],(1,'b'*64))
        self.assertEqual(self.hold(HOLD1)['state'],'open')

    def test_changed_inventory_does_not_close_until_full_and_reopened_keeps_age(self):
        observer.section_step(self.db,FeedQueue(page('A',A,[entry(HOLD1)])),self.section('A'),100,10)
        # A new capability from a later receipt elsewhere refreshes retrieval
        # details while retaining the previous last meaningful progress.
        observer.section_step(self.db,FeedQueue(page('A',A,[entry(HOLD1,capability='two')],snapshot='e'*64)),
                              self.section('A'),111,10)
        self.assertEqual(self.hold(HOLD1)['last_progress'],100)
        self.assertEqual(self.db.execute('SELECT count(*) FROM history').fetchone()[0],1)
        self.assertNotIn('capability',self.db.execute('SELECT observation FROM history').fetchone()[0])
        self.assertEqual(self.db.execute('SELECT capability FROM observed_evidence').fetchone()[0],'two')
        with self.db:
            row = self.db.execute('SELECT * FROM discovery WHERE source=?',(SOURCE,)).fetchone()
            observer.discover_sections(self.db,row,sectors(('A',NEXT_A),('B',B)))
        self.assertEqual(self.hold(HOLD1)['state'],'open')
        self.assertEqual((self.section('A')['cursor'],self.section('A')['snapshot']),(0,None))
        observer.section_step(self.db,FeedQueue(page('A',NEXT_A,[],snapshot='9'*64)),self.section('A'),140,10)
        self.assertEqual(self.hold(HOLD1)['state'],'not_reported')
        observer.section_step(self.db,FeedQueue(page('A',NEXT_A,[entry(HOLD1)],snapshot='8'*64)),self.section('A'),150,10)
        self.assertEqual(self.hold(HOLD1)['first_seen'],100)
        self.assertEqual(self.hold(HOLD1)['state'],'open')
        self.assertEqual([r[0] for r in self.db.execute('SELECT disposition FROM history ORDER BY id')],
                         ['observed','not_reported','reopened'])
        alarm = observer.report(self.db,800,60)
        self.assertEqual(alarm['overdueUnclaimed'],1)
        self.assertEqual((alarm['stalledOpen'],alarm['overdue'][0]['last_attempt']),(1,None))

    def test_edition_rollover_keeps_old_holds_and_new_scope_eligible(self):
        observer.section_step(self.db,FeedQueue(page('A',A,[entry(HOLD1)])),self.section('A'),100,10)
        with self.db:
            observer.discover_editions(self.db,catalog(NEXT_EDITION,snapshot='f'*64,following=1),120)
        self.assertEqual(self.section('A')['status'],'active')
        with self.db:
            observer.discover_editions(self.db,{**catalog(NEXT_EDITION,snapshot='f'*64),'items':[]},130)
        self.assertEqual(self.section('A')['status'],'scope_unavailable')
        self.assertEqual(self.hold(HOLD1)['state'],'open')
        self.assertEqual(self.db.execute('SELECT status FROM discovery WHERE edition=?',(NEXT_EDITION,)).fetchone()[0],'active')
        self.assertEqual(observer.report(self.db,200,60)['overdue'][0]['section_status'],'scope_unavailable')

    def test_changed_snapshot_discards_cursor_without_discarding_history(self):
        observer.section_step(self.db,FeedQueue(page('A',A,[entry(HOLD1)],following=1,total=2)),
                              self.section('A'),100,10)
        observer.section_step(self.db,FeedQueue(observer.FeedError(409,'guide_observer_snapshot_changed')),
                              self.section('A'),105,10)
        self.assertEqual((self.section('A')['cursor'],self.section('A')['snapshot']),(0,None))
        self.assertEqual(self.hold(HOLD1)['state'],'open')
        self.assertEqual(self.db.execute('SELECT count(*) FROM history').fetchone()[0],1)

    def test_edition_reader_hold_survives_retry_and_resolves_only_on_bound_progress(self):
        def digest(value):
            return sha256(observer.packed(value).encode()).hexdigest()

        item_key = digest(['edition-numbered-pdf',SOURCE,EDITION,ORIGINAL])
        key = digest([item_key,'layout'])
        evidence = {'kind':'page-image','page':1,'pageId':uid(12),'sourceSha256':'f'*64,'id':'e'*64}
        item = {'key':item_key,'kind':'readerJob','holds':[{'key':key,'kind':'readerJob',
                 'code':'unsupported_numbered_pdf_layout','locator':{'stage':'numbered_pdf','scope':'edition'}}],
                'evidence':[evidence]}

        def scan(now,state,*,job=uid(20),reader='a'*64,capability='first',invalid=False):
            status = {'itemKey':item_key,'scope':'edition','stage':'numbered_pdf','state':state,
                      'jobId':job,'readerBasis':reader}
            if state=='held':
                status['item'] = deepcopy(item)
            else:
                status['inventoryId'] = B
            status['snapshot'] = digest(status)
            if state=='held':
                status['item']['evidence'][0]['capability'] = capability
            if invalid:
                status['inventoryId'] = A
            response = {**sectors(('A',A),('B',B)),'originalSha256':ORIGINAL,'readerStatus':status}
            row = self.db.execute('SELECT * FROM discovery WHERE source=?',(SOURCE,)).fetchone()
            return observer.catalog_step(self.db,FeedQueue(response),row,now,5)

        with self.db:
            observer.discover_editions(self.db,{'items':[{'sourceId':SOURCE,'editionId':EDITION,
              'state':'partial','mediaType':'application/pdf','originalSha256':ORIGINAL}],
              'nextOffset':None,'snapshot':'c'*64},90)
        self.assertEqual(scan(100,'held'),'feed_page_observed')
        self.assertEqual(scan(105,'held',capability='rotated'),'feed_page_observed')
        self.restart()
        self.assertEqual(scan(111,'in_progress'),'feed_page_observed')
        self.assertEqual(scan(112,'unavailable'),'feed_page_observed')
        self.assertEqual(scan(116,'layout_read',invalid=True),'feed_reader_status_invalid')
        self.assertEqual(self.hold(key)['state'],'open')
        self.assertEqual(self.section('B')['status'],'active')
        self.assertEqual(scan(121,'held',job=uid(21),reader='b'*64),'feed_page_observed')
        self.assertEqual((self.hold(key)['first_seen'],self.hold(key)['last_progress']),(100,100))
        self.assertEqual(self.db.execute('SELECT count(*) FROM history').fetchone()[0],2)
        alarm, = observer.report(self.db,180,60)['editionReaderHolds']
        self.assertEqual((alarm['stage'],alarm['first_seen']),('numbered_pdf',100))
        with closing(engineering.writable(self.path.parent/'engineering.sqlite')) as work:
            self.assertEqual(engineering.intake(work,self.db,180,10),1)
            current = engineering.current(self.db,key)
            self.assertIsNone(current['section'])
            self.assertIsNone(current['inventoryId'])
            self.assertEqual(current['triage']['status'],'independent_edition_selector_required')
            self.assertTrue(all('capability' not in spec for spec in current['evidence']))
            self.assertFalse(engineering.claimable(current))
            self.assertEqual(scan(181,'represented_in_inventory'),'feed_page_observed')
            self.assertEqual(self.hold(key)['state'],'represented_in_inventory')
            self.assertEqual(engineering.intake(work,self.db,182,10),1)
            self.assertEqual(work.execute('SELECT available FROM work').fetchone()[0],0)
            self.assertEqual(scan(183,'held'),'feed_page_observed')
            self.assertEqual(self.hold(key)['first_seen'],100)
            self.assertEqual(scan(184,'layout_read'),'feed_page_observed')
            self.assertEqual(self.hold(key)['state'],'resolved')
            self.assertEqual(scan(190,'layout_read'),'feed_page_observed')
        self.assertEqual([r[0] for r in self.db.execute('SELECT disposition FROM history ORDER BY id')],
            ['observed','reobserved','reader_hold_represented_in_inventory','reopened','reader_layout_read'])


class WireClient(unittest.TestCase):
    def test_real_http_does_not_follow_redirect_or_accept_wrong_evidence_bytes(self):
        sent = []
        raw = b'fixed text'
        evidence_id = 'e'*64

        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):
                pass

            def do_GET(self):
                sent.append((self.path,self.headers.get('X-Guide-Observer-Token'),self.headers.get('X-Guide-Evidence-Capability')))
                if self.path.startswith(observer.PREFIX+'/redirect?'):
                    self.send_response(302)
                    self.send_header('Location','/forbidden')
                    self.end_headers()
                else:
                    self.send_response(200)
                    self.send_header('Content-Type','text/plain')
                    self.send_header('X-Evidence-Id',evidence_id)
                    self.send_header('X-Evidence-Sha256',sha256(raw).hexdigest())
                    self.send_header('X-Evidence-Source-Sha256',ORIGINAL)
                    self.end_headers()
                    self.wfile.write(raw if self.headers.get('X-Guide-Evidence-Capability')=='valid' else raw+b'!')

        with TemporaryDirectory(prefix='guide-observer-wire-') as name, ThreadingHTTPServer(('127.0.0.1',0),Handler) as server:
            token = Path(name)/'token'
            token.write_text('read-only-credential-fixture-1234567')
            task = Thread(target=server.serve_forever)
            task.start()
            try:
                feed = observer.Feed(f'http://127.0.0.1:{server.server_port}',token,2)
                with self.assertRaises(observer.FeedError) as rejected:
                    feed.request('/redirect',{},4096)
                self.assertEqual(rejected.exception.status,302)
                observed,_ = feed.evidence(SOURCE,EDITION,A,HOLD1,evidence_id,'b'*64,'valid')
                self.assertEqual(observed,raw)
                with self.assertRaisesRegex(observer.FeedError,'feed_evidence_digest_mismatch'):
                    feed.evidence(SOURCE,EDITION,A,HOLD1,evidence_id,'b'*64,'wrong')
            finally:
                server.shutdown()
                task.join(timeout=3)
        self.assertEqual(len(sent),3)
        self.assertTrue(all(path.startswith(observer.PREFIX) for path,_,_ in sent))
