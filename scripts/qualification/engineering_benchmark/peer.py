"""Bounded actual benchmark source/broker Unix peers; no current DB or owner mount."""
import argparse,json,os,socket,socketserver,threading,inspect,sys,time
from pathlib import Path
import replay
class Relay(socketserver.BaseRequestHandler):
    def handle(self):
        with socket.socket(socket.AF_UNIX if isinstance(self.server.upstream,str) else socket.AF_INET) as peer:
            def pump(a,b):
                try:
                    while value:=a.recv(32768):b.sendall(value)
                except OSError:pass
                finally:
                    try:b.shutdown(socket.SHUT_WR)
                    except OSError:pass
            try:
                self.request.settimeout(1250);peer.settimeout(1250);peer.connect(self.server.upstream)
                thread=threading.Thread(target=pump,args=(peer,self.request),daemon=True);thread.start()
                pump(self.request,peer);thread.join(2)
            except OSError:pass
class Unix(socketserver.ThreadingUnixStreamServer):daemon_threads=True
class TCP(socketserver.ThreadingTCPServer):daemon_threads=True
def relay(address,target):
    server=(Unix if isinstance(address,str) else TCP)(address,Relay);server.upstream=target
    if isinstance(address,str):os.chmod(address,0o660)
    return server
def source():
    args=argparse.Namespace(source=Path('/case/source'),token=Path('/case/feed-token'),host='127.0.0.1',port=4117)
    thread=threading.Thread(target=replay.serve,args=(args,),daemon=True);thread.start()
    with relay('/feed/feed.sock',('127.0.0.1',4117)) as u:u.serve_forever(.5)
def broker():
    import uvicorn
    from starlette.responses import JSONResponse
    from rockingest_engine import guide_engineering_broker as stock,guide_proposal_broker as runtime
    from rockingest_guide_observer import engineering_native_protocol as wire
    cfg,token=stock.configuration()
    shared_sha=os.environ.get('GUIDE_HISTORICAL_SHARED_CAMPAIGN_SHA')
    shared=None
    if shared_sha:
        import shared_meter as meter
        shared=meter.campaign(Path('/journal'),shared_sha)
        replay.need(cfg['policySha256']==shared['policySha256'] and cfg['dailyAttempts']==shared['maxCumulativeAttempts'],'historical_shared_meter_scope')
    replay.need(cfg['feedOrigin']=='http://127.0.0.1:4117' and cfg['state']=='/journal/history.sqlite' and 1<=cfg['dailyAttempts']<=(200 if shared else 5),'historical_broker_config_scope')
    gate=wire.gate_module(cfg['gateFile'],cfg['gateSha256'])
    permit=Path('/permit/approved-request.json' if shared else '/journal/approved-request.json')
    original=runtime.call
    sig=inspect.signature(original)
    def limited(*args,**kwargs):
        d=sig.bind(*args,**kwargs).arguments
        p=replay.json_read(permit)
        db=d['db'];kind=d['kind']
        rows=db.execute('SELECT job,kind FROM calls').fetchall()
        limit=p['maxNativeAttempts']
        if shared:
            if not meter.reservation_admitted(db,shared,shared_sha,p,d['job'],kind,time.time()):
                raise runtime.Refusal(429,'historical_native_attempt_budget_closed')
        else:
            if len(rows)>=limit:raise runtime.Refusal(429,'historical_native_attempt_budget_closed')
        # Honest independent cumulative experiment fence. Every actual
        # canary/engineering/diagnostic reservation consumes this allowance.
        if (p['expiresAt']<=time.time() or
                kind not in ('engineering_canary','reader_engineering') and not kind.startswith('reader_engineering')):
            raise runtime.Refusal(429,'historical_native_attempt_budget_closed')
        return original(*args,**kwargs)
    runtime.call=limited
    app=stock.application(cfg,token,runtime,gate)
    async def admitted(scope,receive,send):
        if scope.get('type')=='http' and scope.get('method')=='GET' and scope.get('path')==wire.ROUTING_PATH:
            return await app(scope,receive,send)
        if scope.get('type')!='http' or scope.get('method')!='POST' or scope.get('path')!=wire.PATH or not permit.is_file():
            return await JSONResponse({'error':'historical_native_not_approved'},403)(scope,receive,send)
        body=bytearray()
        while True:
            event=await receive();body.extend(event.get('body',b''))
            if len(body)>wire.MAX_BODY:return await JSONResponse({'error':'historical_native_bound'},413)(scope,receive,send)
            if not event.get('more_body',False):break
        try:
            p=replay.json_read(permit);request=wire.strict_json(bytes(body));wire.parse_request(gate,request)
            replay.need(p['requestKey']==request['key'] and p['expiresAt']>time.time()+cfg['callSeconds'] and ((shared is not None and p.get('campaignSha256')==shared_sha and 1<=p['maxNativeAttempts']<=5) or (shared is None and p['maxNativeAttempts']==cfg['dailyAttempts'])),'historical_native_permit_mismatch')
        except (ValueError,TypeError,KeyError,gate.GateError):
            return await JSONResponse({'error':'historical_native_not_approved'},403)(scope,receive,send)
        pending=True
        async def once():
            nonlocal pending
            if pending:
                pending=False;return {'type':'http.request','body':bytes(body),'more_body':False}
            return await receive()
        return await app(scope,once,send)
    with relay(('127.0.0.1',4117),'/feed/feed.sock') as r:
        threading.Thread(target=r.serve_forever,daemon=True).start()
        path='/broker/broker.sock';sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM);sock.bind(path);os.chmod(path,0o660);sock.listen(8)
        uvicorn.Server(uvicorn.Config(admitted,log_level='critical',access_log=False,workers=1,timeout_graceful_shutdown=8)).run(sockets=[sock])
def client():
    with relay(('127.0.0.1',4118),'/broker/broker.sock') as r:r.serve_forever(.5)
if __name__=='__main__':{'source':source,'broker':broker,'client':client}[sys.argv[1]]()
