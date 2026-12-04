"""Exercise durable publisher recovery against a localhost GitHub-shaped peer."""
from contextlib import closing
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import importlib.util
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Thread
from time import time
from types import SimpleNamespace
import unittest
from urllib.parse import parse_qs,urlsplit

SCRIPT = Path(__file__).resolve().parents[1]/'engineering_publish.py'
SPEC = importlib.util.spec_from_file_location('engineering_publish',SCRIPT)
publisher = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(publisher)
BASE,BRANCH,CANDIDATE = 'review-base','reader-engineering/work/commit','f'*40
REPORT = {'branch':BRANCH,'candidate':CANDIDATE,'workId':'a'*64,'baseline':'b'*40,
          'manifestSha256':'c'*64,'gateResultSha256':'d'*64}


class Peer(BaseHTTPRequestHandler):
    def log_message(self,*_):
        pass

    def reply(self,status,body):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header('Content-Length',str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path!='/repos/review/isolated/pulls' or parse_qs(url.query)!={
                'state':['all'],'base':[BASE],'head':[f'review:{BRANCH}'],'per_page':['2']}:
            self.reply(400,{})
            return
        self.server.lookups += 1
        self.reply(200,[self.server.row] if self.server.row else [])

    def do_POST(self):
        self.server.posts.append(self.rfile.read(int(self.headers['Content-Length'])))
        if self.server.mode=='busy':
            self.reply(503,{})
            return
        self.server.row = {'number':42,'state':self.server.mode,'head':{'ref':BRANCH,'sha':CANDIDATE,
                           'repo':{'full_name':'review/isolated'}},'base':{'ref':BASE,'repo':{'full_name':'review/isolated'}}}
        if self.server.mode=='closed':
            self.reply(422,{})
        else:
            self.close_connection = True


class PublisherRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory(prefix='reader-publisher-recovery-')))
        self.db = self.enterContext(closing(sqlite3.connect(self.root/'publication.sqlite')))
        self.server = self.enterContext(ThreadingHTTPServer(('127.0.0.1',0),Peer))
        self.server.mode,self.server.lookups,self.server.posts,self.server.row = 'open',0,[],None
        thread = Thread(target=self.server.serve_forever)
        thread.start()
        self.addCleanup(thread.join,3)
        self.addCleanup(self.server.shutdown)
        self.peer = publisher.PullRequests(f'http://127.0.0.1:{self.server.server_port}','review/isolated',None)
        self.args = SimpleNamespace(base_branch=BASE,review_id='checker-receipt',pause_file=self.root/'pause')

    def reconcile(self,job='job'):
        saved = self.db.execute('SELECT * FROM attempts WHERE destination=?',(job,)).fetchone()
        return publisher.create_or_reconcile(self.db,self.peer,REPORT,self.args,job,saved)

    def age(self,job='job'):
        with self.db:
            self.db.execute('UPDATE attempts SET since=0 WHERE destination=?',(job,))

    def test_existing_journal_intent_before_post_can_retry_after_settle(self):
        self.db.execute('''CREATE TABLE attempts(destination TEXT PRIMARY KEY,phase TEXT,review_id TEXT,
                                                 since INTEGER,receipt TEXT)''')
        with self.db:
            self.db.execute('INSERT INTO attempts VALUES(?,?,?,?,NULL)',('job','posting',self.args.review_id,int(time())))
        publisher.open_journal(self.db)
        before,pending = self.reconcile()
        self.assertIsNone(before)
        self.assertEqual(pending['postAttempts'],1)
        self.assertFalse(self.server.posts)
        self.age()
        after,pending = self.reconcile()
        self.assertIsNone(pending)
        self.assertEqual(after['number'],42)
        self.assertEqual(len(self.server.posts),1)
        self.assertEqual(self.server.lookups,3)
        self.server.row['state'] = 'closed'
        self.assertEqual(self.reconcile()[0]['state'],'closed')
        self.assertEqual(len(self.server.posts),1)

    def test_closed_pull_conflict_reconciles_exact_head_and_does_not_post_again(self):
        publisher.open_journal(self.db)
        self.server.mode = 'closed'
        self.assertEqual(self.reconcile()[0]['state'],'closed')
        self.age()
        self.assertEqual(self.reconcile()[0]['state'],'closed')
        self.assertEqual(len(self.server.posts),1)

    def test_retry_uses_the_same_body_and_stops_at_attempt_limit(self):
        publisher.open_journal(self.db)
        self.server.mode = 'busy'
        for number in range(1,publisher.MAX_POST_ATTEMPTS+1):
            _,pending = self.reconcile()
            self.assertEqual(pending['postAttempts'],number)
            self.age()
        self.assertEqual(self.reconcile()[1]['status'],'pull_request_creation_needs_review')
        self.assertEqual(len(self.server.posts),publisher.MAX_POST_ATTEMPTS)
        self.assertEqual(len(set(self.server.posts)),1)
        self.args.review_id = 'different-receipt'
        with self.assertRaisesRegex(publisher.PublishError,'publisher_retry_identity_differs'):
            self.reconcile()
