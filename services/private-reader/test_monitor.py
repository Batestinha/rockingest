import base64
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import uuid
import serve


class Monitor(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        for folder in ('control','incoming','switch','library','uploads','inbox','views'):
            (self.root/folder).mkdir()
        serve.save(self.root/'library/documents.json',[])
        self.enterContext(patch.object(serve,'ROOT',self.root))

    def test_platform_only(self):
        app=serve.application('secret')
        for token,path in [('secret','/'),('wrong','/internal/rockdb')]:
            statuses=[]
            app(dict(REQUEST_METHOD='POST',PATH_INFO=path,HTTP_AUTHORIZATION='Bearer '+token),
                lambda s,h:statuses.append(s))
            self.assertEqual(statuses,['403 Forbidden'])
        with self.assertRaises(ValueError):serve.perform('u','approve',{})
        with self.assertRaises(ValueError):serve.perform('u','original',dict(id='../token',offset=0))

    def test_switch(self):
        for action in ('pause','resume'):
            body=json.dumps(dict(userId='u',op='control',params=dict(action=action))).encode()
            env=dict(REQUEST_METHOD='POST',PATH_INFO='/internal/rockdb',HTTP_AUTHORIZATION='Bearer '+'secret',
                     CONTENT_LENGTH=str(len(body)))
            env['wsgi.input']=io.BytesIO(body)
            reply=serve.application('secret')(env,lambda s,h:self.assertEqual(s,'200 OK'))
            self.assertEqual(json.loads(reply[0])['paused'],action=='pause')
            self.assertEqual((self.root/'switch/pause').exists(),action=='pause')

    def test_history_and_current(self):
        with serve.sqlite3.connect(self.root/'control/events.sqlite') as db:
            db.execute('create table event(id integer primary key,at integer,kind text,detail text)')
            db.executemany("insert into event values(?,1,'receipt','{}')",[(i,) for i in range(-32,2)])
            db.execute("""insert into event values(2,2,'report','"A report"')""")
        page=serve.events('receipt',2**63-1)
        self.assertEqual(len(page['items']),30)
        self.assertGreater(page['before'],0)
        self.assertEqual(len(serve.events('receipt',page['before'])['items']),4)

    def test_resume_immutable(self):
        args=dict(id=str(uuid.uuid4()),name='document.pdf',size=6,offset=0,data='YWJj')
        self.assertEqual(serve.upload('u',args),dict(offset=3))
        self.assertEqual(serve.library(),[])
        with self.assertRaises(ValueError):serve.upload('someone else',args)
        self.assertEqual(serve.upload('u',args),dict(offset=3))
        args.update(data='ZGVm',offset=3)
        expected=hashlib.sha256(b'abcdef').hexdigest()
        self.assertEqual(serve.upload('u',args)['id'],expected)
        self.assertEqual(serve.upload('u',args)['id'],expected)
        self.assertFalse(serve.library()[0]['authorized'])
        result=serve.perform('u','original',dict(id=expected,offset=2))
        self.assertEqual(base64.b64decode(result['data']),b'cdef')
