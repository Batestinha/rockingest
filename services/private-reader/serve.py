"""Private RockDB monitoring, source storage and operator switches. Unix socket only."""
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sqlite3
import time
from contextlib import closing
from uuid import UUID
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer

ROOT=Path('/state')
CHUNK=393216
# Imported historical receipts use negative row IDs. Preserve the journal and positive web cursors.
CURSOR_ORIGIN=10**9


def load(file):
    return json.loads(file.read_bytes())


def save(file,value):
    tmp=file.with_name(file.name+'.next')
    tmp.write_text(json.dumps(value,ensure_ascii=False))
    tmp.replace(file)


def digest(value):
    if not re.fullmatch('[a-f0-9]{64}',value):raise ValueError()
    return value


def events(kind,before):
    types={'receipt':['receipt'],'activity':['report','receipt','interruption','deployment'],
           'evidence':['evidence','view'],'history':['service','deployment','report','interruption','receipt','evidence','view']}[kind]
    query='select id,at,kind,detail from event where id<? and kind in ('+','.join('?'*len(types))+') order by id desc limit 31'
    with closing(sqlite3.connect('file:'+str(ROOT/'control/events.sqlite')+'?mode=ro',uri=True)) as db:
        data=db.execute(query,[int(before)-CURSOR_ORIGIN,*types]).fetchall()
    return dict(items=[dict(id=i+CURSOR_ORIGIN,at=at,kind=k,detail=json.loads(d)) for i,at,k,d in data[:30]],
                before=data[29][0]+CURSOR_ORIGIN if len(data)>30 else None)


def library():
    files={x['id']:x for x in load(ROOT/'library/documents.json')}
    for meta in (ROOT/'uploads').glob('*.json'):
        info=load(meta)
        files.setdefault(info['id'],info)
    log=ROOT/'control/events.sqlite'
    if log.exists():
        with closing(sqlite3.connect('file:'+str(log)+'?mode=ro',uri=True)) as db:
            for detail,at in db.execute("select detail,at from event where kind='note' order by id"):
                note=json.loads(detail)
                if note['source'] in files:files[note['source']].update(summary=note['summary'],updated=at)
    return list(files.values())


def chunk(file,offset):
    start=int(offset)
    if start<0 or not file.is_file() or file.is_symlink():raise ValueError()
    with file.open('rb') as stream:
        stream.seek(start)
        data=stream.read(CHUNK)
        if not data:raise ValueError()
        return dict(data=base64.b64encode(data).decode(),offset=stream.tell(),size=os.fstat(stream.fileno()).st_size)


def upload(user,args):
    key=str(UUID(args['id']))
    work=ROOT/'uploads'/('.'+key+'.part')
    name=args['name']
    size=int(args['size'])
    if not (0<size<=2**31 and 0<len(name)<=255) or re.search(r'[\\/\x00-\x1f]',name):raise ValueError()
    meta=dict(user=user,size=size,name=name)
    ticket=ROOT/'incoming'/(key+'.json')
    if ticket.exists():
        previous=load(ticket)
        if previous.get('meta')!=meta:raise ValueError()
        if 'result' in previous:return previous['result']
    else:
        if int(args['offset']) or shutil.disk_usage(work.parent).free<size+2**30:raise ValueError()
        save(ticket,dict(meta=meta))
    data=base64.b64decode(args['data'],validate=True)
    if len(data)>CHUNK:raise ValueError()
    with work.open('ab' if not work.exists() or work.stat().st_size<size else 'rb+') as stream:
        stream.seek(0,2)
        if stream.tell()==size:data=b''
        elif stream.tell()!=int(args['offset']):return dict(offset=stream.tell())
        if stream.tell()+len(data)>size:raise ValueError()
        stream.write(data)
        if stream.tell()<size:return dict(offset=stream.tell())
        stream.flush()
        os.fsync(stream.fileno())
    with work.open('rb') as stream:
        sha=hashlib.file_digest(stream,'sha256').hexdigest()
    dest=ROOT/'uploads'/sha
    info=dict(id=sha,size=size,name=name,at=int(time.time()),authorized=False)
    if not dest.exists():
        os.link(work,dest)
    if dest.is_symlink() or dest.stat().st_size!=size:raise ValueError()
    if not dest.with_suffix('.json').exists():save(dest.with_suffix('.json'),info)
    result=dict(offset=size,id=sha)
    save(ticket,dict(meta=meta,result=result))
    work.unlink()
    dest.chmod(0o444)
    return result


def perform(user,op,args):
    pause=ROOT/'switch/pause'
    if op=='status':
        status=load(ROOT/'control/activity.json')
        return dict(**status,paused=pause.exists())
    if op=='events':return events(args.get('kind','activity'),args.get('before',2**63-1))
    if op=='library':return library()
    if op=='original':
        key=digest(args['id'])
        if not any(x['id']==key for x in library()):raise ValueError()
        pdf=ROOT/'inbox'/(key+'.pdf')
        return chunk(pdf if pdf.is_file() else ROOT/'uploads'/key,args['offset'])
    if op=='image':
        run=str(UUID(args['id']))
        index=int(args['index'])
        return chunk(ROOT/'views'/run/(str(index)+'.png'),args['offset'])
    if op=='control':
        action=args['action']
        if action not in ('pause','resume'):raise ValueError()
        audit=dict(actor=user,action=action,at=time.time_ns())
        save(ROOT/'incoming'/('control-'+str(audit['at'])+'.json'),audit)
        if action=='pause':pause.touch()
        else:
            pause.unlink(missing_ok=True)
            (ROOT/'switch/wake').touch()
        return dict(paused=pause.exists())
    if op=='upload':return upload(user,args)
    raise ValueError()


def application(token):
    def handle(env,start):
        status,body='403 Forbidden',dict(error='denied')
        if (env['REQUEST_METHOD']=='POST' and env['PATH_INFO']=='/internal/rockdb' and
            hmac.compare_digest(env.get('HTTP_AUTHORIZATION','').encode(),('Bearer '+token).encode())):
            try:
                size=int(env['CONTENT_LENGTH'])
                if not 0<size<=560000:raise ValueError()
                request=json.loads(env['wsgi.input'].read(size))
                user=request['userId']
                if not isinstance(user,str) or not user:raise ValueError()
                body=perform(user,request['op'],request['params'])
                status='200 OK'
            except (ValueError,TypeError,KeyError,OverflowError):
                status,body='400 Bad Request',dict(error='invalid_request')
            except (sqlite3.Error,OSError):
                status,body='503 Service Unavailable',dict(error='unavailable')
        raw=json.dumps(body).encode()
        start(status,[('Content-Type','application/json'),('Content-Length',str(len(raw))),('Cache-Control','no-store')])
        return [raw]
    return handle


class LocalServer(WSGIServer):
    address_family=socket.AF_UNIX

    def server_bind(self):
        self.socket.bind(self.server_address)
        self.server_name='rockingest-reader'
        self.server_port=0
        self.setup_environ()

    def get_request(self):
        connection,_=self.socket.accept()
        connection.settimeout(8)
        return connection,('localhost',0)


class PrivateHandler(WSGIRequestHandler):
    def log_message(self,*args):pass


if __name__=='__main__':
    os.umask(0o077)
    channel=Path('/channel')
    token=(channel/'token').read_text().strip()
    if len(token)<32:raise ValueError('Missing Platform credential')
    path=channel/'review.sock'
    if path.is_socket():path.unlink()
    with LocalServer(str(path),PrivateHandler) as server:
        server.set_app(application(token))
        path.chmod(0o660)
        server.serve_forever(poll_interval=8)
