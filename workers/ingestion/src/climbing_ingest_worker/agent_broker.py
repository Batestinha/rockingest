"""Private connection commissioning; no review, IAM or submission authority."""
from __future__ import annotations

import http.server
import json
import os
import pty
import re
import select
import signal
import socket
import socketserver
import struct
import subprocess
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .agent_runtime import AgentError, AgentRequest, canonical, execute_agent, is_waiting_error
from .codex_environment import (codex_child_process_config,codex_popen_kwargs,
    disposable_codex_directory,prepare_codex_workspace,require_child_uid_reaped)
from .heavy_job import heavy_job_lease

ROOT = Path('/etc/topomare/rockingest/secrets/agent-connections')
SESSIONS: dict[str, dict[str, Any]] = {}
LOCK = threading.Lock()
ANSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')
LOGIN_HOSTS = {'openai': {'auth.openai.com'},
               'anthropic': {'claude.ai','console.anthropic.com','platform.claude.com'},
               'google': {'accounts.google.com','codeassist.google.com'}}


def connect():
    return psycopg.connect(os.environ['DATABASE_URL'], row_factory=dict_row)


def connection(connection_id: str) -> dict[str, Any]:
    UUID(connection_id)
    with connect() as conn:
        row = conn.execute('SELECT * FROM agent_connections WHERE id=%s AND enabled',[connection_id]).fetchone()
    if not row:
        raise AgentError('agent_connection_unavailable')
    return row


def store(connection_id: str, value: dict[str, Any]) -> str:
    UUID(connection_id)
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    if ROOT.resolve()!=ROOT or ROOT.stat().st_uid!=0:
        raise AgentError('agent_credential_directory_rejected')
    directory = ROOT / connection_id
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink() or directory.stat().st_uid!=0:
        raise AgentError('agent_credential_directory_rejected')
    target = directory/'credentials.json'
    temporary = directory/(str(uuid4())+'.tmp')
    descriptor = os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o400)
    try:
        with os.fdopen(descriptor,'wb') as stream:
            stream.write(canonical(value));stream.flush();os.fsync(stream.fileno())
        os.replace(temporary,target)
        directory_fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(directory_fd)
        finally:os.close(directory_fd)
    finally:
        temporary.unlink(missing_ok=True)
    return str(target)


def update_health(connection_id: str, code: str | None, capabilities: dict[str,Any] | None = None) -> None:
    with connect() as conn:
        conn.execute('''UPDATE agent_connections SET health=%s,last_error_code=%s,last_checked_at=now(),
            capabilities=capabilities||%s,updated_at=now() WHERE id=%s''',
            ['waiting' if code else 'ready',code,Jsonb(capabilities or {}),connection_id])


def _record_connection_test_failure(connection_id: str, model: str, run_id: str,
                                    error: Exception) -> None:
    code=error.error_code if isinstance(error,AgentError) else 'agent_test_failed'
    with connect() as conn:
        test=conn.execute("""SELECT 1 FROM agent_connection_tests
            WHERE id=%s AND connection_id=%s AND model=%s AND state='running' FOR UPDATE""",
            [run_id,connection_id,model]).fetchone()
        if not test:
            return
        another_model_ready=False
        if code=='agent_model_unavailable':
            another_model_ready=bool(conn.execute("""SELECT EXISTS(
                SELECT 1 FROM agent_connection_tests
                WHERE connection_id=%s AND model<>%s AND state='succeeded') AS ready""",
                [connection_id,model]).fetchone()['ready'])
        conn.execute("""UPDATE agent_connections SET health=%s,last_error_code=%s,
            last_checked_at=now(),updated_at=now() WHERE id=%s""",
            ['ready' if another_model_ready else 'waiting',None if another_model_ready else code,connection_id])
        # An unavailable model is a model-specific commissioning result. It must
        # not remain runnable forever or obscure a different commissioned model
        # which has already passed the native vision/structured-output test.
        state='failed' if code=='agent_model_unavailable' else ('queued' if is_waiting_error(error) else 'failed')
        delay=3600 if code=='agent_model_unavailable' else 60
        conn.execute("""UPDATE agent_connection_tests SET state=%s,
            next_retry_at=now()+(%s * interval '1 second'),lease_expires_at=NULL,error_code=%s
            WHERE id=%s AND state='running'""",[state,delay,code,run_id])


def test_connection(connection_id: str, model: str, run_id: str) -> None:
    try:
        from PIL import Image,ImageDraw,ImageFont
        with heavy_job_lease(os.environ['DATABASE_URL'],workload='runtime_review',run_id=run_id) as acquired:
            if not acquired:
                raise AgentError('agent_test_waiting',retryable=True)
            with disposable_codex_directory(prefix='agent-test-') as workspace:
                image=Image.new('RGB',(160,160),'white')
                draw=ImageDraw.Draw(image)
                font=ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',100)
                draw.text((45,15),'7',font=font,fill='black')
                path=workspace/'evidence.png';image.save(path)
                prepare_codex_workspace(workspace,codex_child_process_config(),writable=False)
                result=execute_agent(os.environ['DATABASE_URL'],AgentRequest(task='connection_test',job_id=run_id,
                    cwd=workspace,prompt='Inspect the attached original image. Return its printed digit as JSON.',
                    timeout_seconds=120,images=(path,),max_output_tokens=1024,
                    output_schema={'type':'object','properties':{'digit':{'type':'integer'}},
                                   'required':['digit'],'additionalProperties':False}),
                    assignment_override={'connectionId':connection_id,'model':model})
                if json.loads(result.text)!={'digit':7}:
                    raise AgentError('agent_vision_test_failed')
        row=connection(connection_id)
        tested=list(dict.fromkeys(row['capabilities'].get('testedModels',[])+[model]))
        update_health(connection_id,None,{'vision':True,'structuredOutput':True,'testedModels':tested})
        with connect() as conn:
            conn.execute("UPDATE agent_connection_tests SET state='succeeded',error_code=NULL WHERE id=%s AND state='running'",[run_id])
    except Exception as error:
        _record_connection_test_failure(connection_id,model,run_id,error)


def test_loop() -> None:
    while True:
        try:
            with connect() as conn:
                conn.execute("UPDATE agent_connection_tests SET state='queued' WHERE state='running' AND lease_expires_at<now()")
                row=conn.execute("""UPDATE agent_connection_tests SET state='running',lease_expires_at=now()+interval '5 minutes'
                    WHERE id=(SELECT id FROM agent_connection_tests WHERE state='queued' AND next_retry_at<=now()
                    ORDER BY next_retry_at,created_at FOR UPDATE SKIP LOCKED LIMIT 1) RETURNING *""").fetchone()
            if row:test_connection(str(row['connection_id']),row['model'],str(row['id']))
        except Exception:
            # No SDK output or credential material is logged. Leases recover after restart.
            pass
        time.sleep(5)


def session_status(connection_id: str) -> dict[str,Any]:
    with LOCK:
        session=SESSIONS.get(connection_id)
        if not session:
            return {'state':'idle','verificationUri':None,'userCode':None,'needsCode':False,'errorCode':None}
        return {key:session.get(key) for key in ['state','verificationUri','userCode','needsCode','errorCode']}


def login(connection_id: str) -> None:
    process=None;master=None
    child=codex_child_process_config()
    try:
        row=connection(connection_id);provider=row['provider']
        with heavy_job_lease(os.environ['DATABASE_URL'],workload='runtime_review',run_id=str(uuid4())) as acquired:
            if not acquired:
                raise AgentError('agent_login_waiting',retryable=True)
            with disposable_codex_directory(prefix='agent-login-') as workspace:
                home=workspace/'home';home.mkdir(mode=0o700)
                os.chown(home,child.uid,child.gid)
                env={**child.env,'HOME':str(home),'NO_BROWSER':'true','TERM':'xterm'}
                if provider=='openai':
                    args=['codex','login','--device-auth'];cache=home/'.codex/auth.json'
                elif provider=='anthropic':
                    args=['claude','auth','login'];cache=home/'.claude/.credentials.json'
                elif provider=='google':
                    args=['gemini'];cache=home/'.gemini/oauth_creds.json'
                else:
                    raise AgentError('agent_subscription_unsupported')
                master,slave=pty.openpty()
                process=subprocess.Popen(args,stdin=slave,stdout=slave,stderr=slave,cwd=home,
                    start_new_session=True,**{**codex_popen_kwargs(child),'env':env})
                os.close(slave)
                with LOCK:SESSIONS[connection_id]['descriptor']=master
                until=time.monotonic()+16*60
                output='';google_selected=False
                while time.monotonic()<until:
                    if select.select([master],[],[],1)[0]:
                        try:chunk=os.read(master,8192)
                        except OSError:chunk=b''
                        output=ANSI.sub('',output+chunk.decode(errors='replace'))[-32768:]
                        urls=re.findall(r'https://[^\s<>"\x1b]+',output)
                        for uri in urls:
                            uri=uri.rstrip(').,')
                            parsed=urllib.parse.urlsplit(uri)
                            if parsed.hostname in LOGIN_HOSTS[provider] and 'access_token' not in parsed.query:
                                with LOCK:
                                    SESSIONS[connection_id].update(state='awaiting_user',verificationUri=uri,
                                        needsCode=provider=='google' or 'code' in output.lower())
                        if provider=='openai':
                            code=re.search(r'\b[A-Z0-9]{4}-[A-Z0-9]{5}\b',output)
                            if code:
                                with LOCK:SESSIONS[connection_id].update(userCode=code.group(),needsCode=False)
                        if provider=='google' and not google_selected and 'Login with Google' in output:
                            os.write(master,b'\r');google_selected=True
                    if cache.exists() and cache.stat().st_size:
                        # SDK-written caches are read only inside this trusted controller.
                        value=json.loads(cache.read_text())
                        valid=isinstance(value,dict) and (
                            provider=='openai' and value.get('auth_mode')=='chatgpt' and bool(value.get('tokens',{}).get('refresh_token')) or
                            provider=='anthropic' and bool(value.get('claudeAiOauth',{}).get('refreshToken')) or
                            provider=='google' and bool(value.get('refresh_token')))
                        if valid:
                            credential_file=store(connection_id,value)
                            with connect() as conn:
                                conn.execute('UPDATE agent_connections SET credential_file=%s,health=\'untested\',last_error_code=NULL WHERE id=%s',[credential_file,connection_id])
                            with LOCK:SESSIONS[connection_id].update(state='connected',verificationUri=None,userCode=None,needsCode=False)
                            return
                    if process.poll() is not None:
                        raise AgentError('agent_login_failed')
                raise AgentError('agent_login_expired')
    except Exception as error:
        code=error.error_code if isinstance(error,AgentError) else 'agent_login_failed'
        with LOCK:SESSIONS[connection_id].update(state='failed',errorCode=code,verificationUri=None,userCode=None,needsCode=False)
        update_health(connection_id,code)
    finally:
        if process and process.poll() is None:
            try:os.killpg(process.pid,signal.SIGKILL)
            except ProcessLookupError:pass
            process.wait(timeout=10)
        if master is not None:os.close(master)
        with LOCK:SESSIONS.get(connection_id,{}).pop('descriptor',None)
        require_child_uid_reaped(child)


def dispatch(data:dict[str,Any]) -> dict[str,Any]:
    operation=data['operation'];connection_id=str(UUID(data['connectionId']))
    if operation=='store_credential':
        key=data.get('apiKey')
        if not isinstance(key,str) or not 1<=len(key)<=16384:
            raise AgentError('agent_credential_invalid')
        return {'credentialFile':store(connection_id,{'apiKey':key})}
    row=connection(connection_id)
    if operation=='test_connection':
        model=data.get('model')
        if not isinstance(model,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,159}',model):
            raise AgentError('agent_model_invalid')
        update_health(connection_id,'agent_test_queued')
        with connect() as conn:
            conn.execute("INSERT INTO agent_connection_tests(connection_id,model) VALUES(%s,%s) ON CONFLICT(connection_id,model) WHERE state IN('queued','running') DO NOTHING",[connection_id,model])
        return {'state':'queued'}
    if row['access_type']!='subscription':
        raise AgentError('agent_subscription_required')
    if operation=='start_login':
        with LOCK:
            if SESSIONS.get(connection_id,{}).get('state') in {'starting','awaiting_user'}:
                return {'state':'awaiting_user'}
            SESSIONS[connection_id]={'state':'starting','verificationUri':None,'userCode':None,'needsCode':False,'errorCode':None}
        threading.Thread(target=login,args=(connection_id,),daemon=True).start()
        return {'state':'starting'}
    if operation=='login_status':return session_status(connection_id)
    if operation=='login_code':
        code=data.get('code')
        if not isinstance(code,str) or not 1<=len(code)<=8192 or '\n' in code or '\r' in code:
            raise AgentError('agent_login_code_invalid')
        with LOCK:
            session=SESSIONS.get(connection_id,{})
            if not session.get('needsCode') or not session.get('descriptor'):
                raise AgentError('agent_login_not_waiting')
            os.write(session['descriptor'],(code+'\n').encode())
            session['needsCode']=False
        return {'state':'checking'}
    raise AgentError('agent_broker_operation_invalid')


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self,*args:Any) -> None:pass
    def do_POST(self) -> None:
        try:
            _,uid,_=struct.unpack('3i',self.connection.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))
            if uid not in {0,62005}:raise AgentError('agent_broker_peer_rejected')
            size=int(self.headers.get('Content-Length','0'))
            if not 0<size<=65536:raise AgentError('agent_broker_input_rejected')
            result=dispatch(json.loads(self.rfile.read(size)));status_code=200
        except Exception as error:
            result={'errorCode':error.error_code if isinstance(error,AgentError) else 'agent_broker_failed'};status_code=503
        encoded=canonical(result)
        self.send_response(status_code);self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(encoded)));self.end_headers();self.wfile.write(encoded)


class Server(socketserver.ThreadingMixIn,socketserver.UnixStreamServer):
    daemon_threads=True


def main() -> None:
    path=Path(os.environ.get('AGENT_BROKER_SOCKET','/run/agent-broker/broker.sock'))
    path.parent.mkdir(parents=True,mode=0o755,exist_ok=True)
    path.unlink(missing_ok=True)
    threading.Thread(target=test_loop,daemon=True).start()
    with Server(str(path),Handler) as server:
        os.chown(path,0,62005);path.chmod(0o660)
        server.serve_forever()


if __name__=='__main__':main()
