"""Private connection commissioning; no review, IAM or submission authority."""
from __future__ import annotations

import http.server
import hashlib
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
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .agent_runtime import (AgentError, AgentRequest, NoRedirect, canonical, credential_account,
    execute_agent, is_waiting_error, load_credential, strict_json, bounded_communicate)
from . import task_routing,native_reasoning,agent_readiness
from .codex_environment import (codex_child_process_config,codex_popen_kwargs,
    disposable_codex_directory,prepare_codex_workspace,require_child_uid_reaped)
from .heavy_job import heavy_job_lease

ROOT = Path('/etc/topomare/rockingest/secrets/agent-connections')
SESSIONS: dict[str, dict[str, Any]] = {}
LOCK = threading.Lock()
CREDENTIAL_LOCK = threading.Lock()
# All official client processes share one child UID inside this broker.
CLIENT_LOCK = threading.RLock()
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


def credential_fingerprint(provider: str, value: dict[str, Any]) -> str:
    account=credential_account(provider,value)
    identity=('account:'+account).encode() if account else b'credential:'+canonical(value)
    return hashlib.sha256(provider.encode()+b'\0'+identity).hexdigest()


def reject_duplicate_identity(connection_id: str, provider: str, value: dict[str, Any]) -> str:
    fingerprint=credential_fingerprint(provider,value)
    with connect() as conn:
        rows=conn.execute("SELECT id,credential_file FROM agent_connections WHERE provider=%s AND credential_file IS NOT NULL AND id<>%s",
                          [provider,connection_id]).fetchall()
    for row in rows:
        try:existing=load_credential(row['credential_file'])
        except Exception:continue
        if credential_fingerprint(provider,existing)==fingerprint:
            raise AgentError('agent_account_duplicate')
    return fingerprint[-8:]


def store(connection_id: str, value: dict[str, Any], provider: str) -> tuple[str,str]:
    UUID(connection_id)
    if provider not in task_routing.registry()['providers']:
        raise AgentError('agent_provider_unsupported')
    with agent_readiness.account_lease(os.environ['DATABASE_URL'],connection_id) as acquired, CREDENTIAL_LOCK:
        if not acquired:raise AgentError('agent_account_busy',retryable=True)
        suffix=reject_duplicate_identity(connection_id,provider,value)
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
    return str(target),suffix


def _credential_target(connection_id: str) -> Path:
    return ROOT/str(UUID(connection_id))/'credentials.json'


def discard_credential(connection_id: str) -> None:
    target=_credential_target(connection_id)
    if target.exists():
        if target.is_symlink() or target.resolve()!=target or ROOT.resolve() not in target.parents:
            raise AgentError('agent_credential_path_rejected')
        target.unlink()
    try:target.parent.rmdir()
    except OSError:pass


def delete_credential(connection_id: str) -> None:
    UUID(connection_id)
    with connect() as conn:
        row=conn.execute('SELECT credential_file FROM agent_connections WHERE id=%s',[connection_id]).fetchone()
        if not row:raise AgentError('agent_connection_unavailable')
        path=row['credential_file']
        if not path:return
        references=conn.execute('SELECT count(*) AS count FROM agent_connections WHERE credential_file=%s AND id<>%s',[path,connection_id]).fetchone()['count']
        if references:raise AgentError('agent_credential_shared')
    target=Path(path)
    secrets=Path('/etc/topomare/rockingest/secrets')
    if not target.is_absolute() or secrets not in target.parents or target.resolve()!=target:
        raise AgentError('agent_credential_path_rejected')
    try:target.unlink()
    except FileNotFoundError:pass
    if target.parent==ROOT/connection_id:
        try:target.parent.rmdir()
        except OSError:pass


def disconnect_credential(connection_id: str) -> None:
    # The API holds the account row lock until it has archived the account.
    # Retain a local marker so a login that read the old row cannot start later.
    with CLIENT_LOCK,LOCK:
        session=SESSIONS.get(connection_id,{})
        if session.get('state') in {'starting','awaiting_user','checking'}:
            raise AgentError('agent_account_busy')
        with connect() as conn:
            busy=conn.execute("""SELECT EXISTS(SELECT 1 FROM agent_connection_tests
                WHERE connection_id=%s AND state='running') AS busy""",[connection_id]).fetchone()['busy']
            if busy:raise AgentError('agent_account_busy')
            conn.execute("""UPDATE agent_connection_tests SET state='failed',error_code='agent_connection_disabled',
                finished_at=now(),lease_expires_at=NULL WHERE connection_id=%s AND state='queued'""",[connection_id])
        with CREDENTIAL_LOCK:delete_credential(connection_id)
        SESSIONS[connection_id]={'state':'disconnected','sessionId':None}


def bounded_catalog_models(provider: str, value: Any) -> list[str]:
    if not isinstance(value,dict):raise AgentError('agent_catalog_invalid')
    items=value.get('models') if provider=='google' else value.get('data')
    if not isinstance(items,list):raise AgentError('agent_catalog_invalid')
    result:list[str]=[]
    for item in items[:2000]:
        model=item.get('name') if provider=='google' and isinstance(item,dict) else item.get('id') if isinstance(item,dict) else None
        if isinstance(model,str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,159}',model) and model not in result:
            result.append(model)
            if len(result)==500:break
    return result


def _catalog_request(row: dict[str,Any]) -> tuple[str,dict[str,str],str]:
    if row['access_type']!='api':raise AgentError('agent_catalog_unavailable')
    credential=load_credential(row['credential_file']) if row.get('credential_file') else {}
    key=credential.get('apiKey','')
    if not isinstance(key,str) or not key and row['provider']!='compatible':raise AgentError('agent_auth_unavailable')
    provider=row['provider'];endpoint=row.get('endpoint') or task_routing.registry()['providers'][provider]['endpoint']
    if not endpoint:raise AgentError('agent_endpoint_invalid')
    headers={'Authorization':f'Bearer {key}'} if key else {}
    if provider=='anthropic':headers={'x-api-key':key,'anthropic-version':'2023-06-01'}
    if provider=='google':headers={'x-goog-api-key':key}
    return endpoint.rstrip('/')+('/v1/models' if provider=='cohere' else '/models'),headers,('compatible_api' if provider=='compatible' else 'provider_api')


def subscription_identity(row:dict[str,Any])->dict[str,Any]:
    from .agent_catalog import public_identity
    credential=load_credential(row['credential_file'])
    if row['provider']=='google':
        token=credential.get('access_token')
        if not isinstance(token,str):return public_identity({})
        request=urllib.request.Request('https://openidconnect.googleapis.com/v1/userinfo',headers={'Authorization':f'Bearer {token}'})
        with urllib.request.build_opener(NoRedirect).open(request,timeout=5) as response:
            value=strict_json(response.read(65537).decode())
        return public_identity(value)
    if row['provider']=='anthropic':
        child=codex_child_process_config()
        with CLIENT_LOCK,disposable_codex_directory(prefix='agent-identity-') as workspace:
            home=workspace/'home';cache=home/'.claude';cache.mkdir(parents=True)
            target=cache/'.credentials.json';target.write_bytes(canonical(credential));target.chmod(0o600)
            for path in (home,cache,target):os.chown(path,child.uid,child.gid)
            workspace.chmod(0o711)
            process=subprocess.Popen(['claude','auth','status','--json'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                cwd=home,start_new_session=True,**{**codex_popen_kwargs(child),'env':{**child.environment,'HOME':str(home)}})
            try:
                stdout,_=bounded_communicate(process,'\n',8)
                if process.returncode:return public_identity({})
                return public_identity(strict_json(stdout))
            finally:
                if process.poll() is None:
                    os.killpg(process.pid,signal.SIGKILL);process.wait(timeout=3)
                require_child_uid_reaped(child)
    return public_identity({})


CATALOG_LOCKS:dict[str,threading.Lock]={}

def refresh_model_catalog(connection_id: str) -> dict[str,Any]:
    with LOCK:mutex=CATALOG_LOCKS.setdefault(connection_id,threading.Lock())
    if not mutex.acquire(blocking=False):return {'state':'refreshing','modelCount':0,'errorCode':None}
    try:
        with agent_readiness.account_lease(os.environ['DATABASE_URL'],connection_id) as acquired:
            if not acquired:return {'state':'stale','modelCount':0,'errorCode':'agent_account_busy'}
            row=connection(connection_id)
            reason=agent_readiness.unavailable_reason(row)
            if reason:return {'state':'stale','modelCount':len(row.get('capabilities',{}).get('modelCatalog',{}).get('models',[])),'errorCode':reason}
            return _refresh_model_catalog(connection_id)
    finally:mutex.release()


def _refresh_model_catalog(connection_id: str) -> dict[str,Any]:
    row=connection(connection_id);prior=row.get('capabilities',{}).get('modelCatalog',{})
    identity:dict[str,Any]={};patch:dict[str,Any]={}
    if row['access_type']=='subscription' and row['provider']!='openai':
        try:identity=subscription_identity(row)
        except Exception:identity={'email':None,'source':'provider','plan':None}
    try:
        from .agent_catalog import catalog_entries,openai_agent_catalog,openai_subscription_catalog
        if row['access_type']=='subscription':
            if row['provider']=='openai':
                if not CLIENT_LOCK.acquire(timeout=1):raise AgentError('agent_catalog_busy')
                try:
                    with CREDENTIAL_LOCK:entries=openai_subscription_catalog(row['credential_file'],identity)
                finally:CLIENT_LOCK.release()
                source='subscription_client'
            else:
                entries=[{'model':model,'displayName':model,'suggested':True} for model in
                    task_routing.registry().get('suggestedModels',{}).get(row['provider'],[])]
                source='provider_documentation'
        else:
            base,headers,source=_catalog_request(row);url=base;items=[];seen=set();deadline=time.monotonic()+22
            for page in range(5):
                request=urllib.request.Request(url,headers=headers,method='GET')
                with urllib.request.build_opener(NoRedirect).open(request,timeout=max(1,deadline-time.monotonic())) as response:
                    body=response.read(1024*1024+1)
                if len(body)>1024*1024:raise AgentError('agent_catalog_too_large')
                value=strict_json(body.decode())
                batch=value.get('models') if row['provider'] in {'google','cohere'} else value.get('data')
                if not isinstance(batch,list):raise AgentError('agent_catalog_invalid')
                if row['provider']=='google':batch=[v for v in batch if not v.get('supportedGenerationMethods') or 'generateContent' in v['supportedGenerationMethods']]
                if row['provider']=='cohere':batch=[{**v,'id':v.get('name',v.get('id'))} for v in batch if not v.get('endpoints') or 'chat' in v['endpoints']]
                items.extend(batch[:500])
                token=value.get('nextPageToken') or value.get('next_page_token') or (value.get('last_id') if value.get('has_more') else None)
                if not token:break
                if not isinstance(token,str) or len(token)>2048 or token in seen or time.monotonic()>=deadline:raise AgentError('agent_catalog_invalid')
                seen.add(token);parameter='pageToken' if row['provider']=='google' else 'page_token' if row['provider']=='cohere' else 'after_id'
                url=base+'?'+urllib.parse.urlencode({parameter:token})
            if row['provider']=='openai':items=openai_agent_catalog(items)
            entries=catalog_entries(items,google=row['provider']=='google')
        models=[item['model'] for item in entries]
        if not models:raise AgentError('agent_catalog_empty')
        catalog={'models':models,'fetchedAt':time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime()),
                 'entries':entries,'stale':False,'errorCode':None,'source':source}
        patch={'models':models,'modelCatalog':catalog};state='ready';error_code=None
    except Exception as error:
        error_code=error.error_code if isinstance(error,AgentError) else 'agent_catalog_unavailable'
        catalog={'models':prior.get('models',[]),'entries':prior.get('entries',[]),'fetchedAt':prior.get('fetchedAt'),
                 'stale':True,'errorCode':error_code,'source':prior.get('source','none')}
        patch={'modelCatalog':catalog};state='stale'
    if identity:patch['accountIdentity']=identity
    with connect() as conn:
        conn.execute('UPDATE agent_connections SET capabilities=capabilities||%s,updated_at=now() WHERE id=%s AND enabled',
                     [Jsonb(patch),connection_id])
    return {'state':state,'modelCount':len(catalog['models']),'errorCode':error_code}


def update_health(connection_id: str, code: str | None, capabilities: dict[str,Any] | None = None) -> None:
    with connect() as conn:
        conn.execute('''UPDATE agent_connections SET health=%s,last_error_code=%s,last_checked_at=now(),
            capabilities=capabilities||%s,updated_at=now() WHERE id=%s AND enabled''',
            ['waiting' if code else 'ready',code,Jsonb(capabilities or {}),connection_id])


def _record_connection_test_failure(connection_id: str, model: str, run_id: str,
                                    error: Exception) -> None:
    code=error.error_code if isinstance(error,AgentError) else 'agent_test_storage_failed' if isinstance(error,psycopg.Error) else 'agent_test_failed'
    with connect() as conn:
        test=conn.execute("""SELECT connection_revision FROM agent_connection_tests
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
        if code in agent_readiness.MODEL_ERRORS:
            conn.execute("""UPDATE agent_connections SET health=%s,last_error_code=%s,
                last_checked_at=now(),updated_at=now() WHERE id=%s AND configuration_revision=%s""",
                ['ready' if another_model_ready else 'waiting',None if another_model_ready else code,connection_id,test['connection_revision']])
        # An unavailable model is a model-specific commissioning result. It must
        # not remain runnable forever or obscure a different commissioned model
        # which has already passed the native vision/structured-output test.
        state='failed' if code=='agent_model_unavailable' else ('queued' if is_waiting_error(error) else 'failed')
        delay=3600 if code=='agent_model_unavailable' else 60
        conn.execute("""UPDATE agent_connection_tests SET state=%s,
            next_retry_at=GREATEST(now()+(%s * interval '1 second'),
              (SELECT cooldown_until FROM agent_connections WHERE id=agent_connection_tests.connection_id)),lease_expires_at=NULL,error_code=%s
            ,finished_at=CASE WHEN %s='failed' THEN now() ELSE NULL END
            WHERE id=%s AND state='running'""",[state,delay,code,state,run_id])


def test_connection(connection_id: str, model: str, run_id: str, reasoning_settings:dict[str,Any], needs_vision:bool=True, connection_revision:int|None=None, timeout_seconds:int=180) -> None:
    try:
        from PIL import Image,ImageDraw,ImageFont
        with CLIENT_LOCK,heavy_job_lease(os.environ['DATABASE_URL'],workload='runtime_review',run_id=run_id) as acquired:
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
                    cwd=workspace,prompt='Inspect the attached original image. Return its printed digit as JSON.' if needs_vision else 'Return the integer seven in the digit field as JSON.',
                    timeout_seconds=timeout_seconds,images=(path,) if needs_vision else (),max_output_tokens=16384,reasoning_settings=reasoning_settings,
                    output_schema={'type':'object','properties':{'digit':{'type':'integer'}},
                                   'required':['digit'],'additionalProperties':False}),
                    assignment_override={'connectionId':connection_id,'model':model,'reasoningSettings':reasoning_settings,
                        **({'connectionRevision':connection_revision} if connection_revision is not None else {})})
                if json.loads(result.text)!={'digit':7}:
                    raise AgentError('agent_vision_test_failed')
        with connect() as conn:
            row=conn.execute('SELECT capabilities,configuration_revision FROM agent_connections WHERE id=%s FOR UPDATE',[connection_id]).fetchone()
            if connection_revision is not None and row['configuration_revision']!=connection_revision:
                conn.execute("""UPDATE agent_connection_tests SET state='failed',error_code='agent_check_superseded',
                    finished_at=now(),lease_expires_at=NULL WHERE id=%s AND state='running'""",[run_id])
                return
            completed=conn.execute("UPDATE agent_connection_tests SET state='succeeded',error_code=NULL,finished_at=now(),lease_expires_at=NULL WHERE id=%s AND state='running' RETURNING reasoning_effort",[run_id]).fetchone()
            if not completed:return
            capabilities=dict(row['capabilities']);tested=list(dict.fromkeys(capabilities.get('testedModels',[])+([model] if needs_vision else [])))
            configurations=[item for item in capabilities.get('verifiedConfigurations',[]) if not (
                item.get('model')==model and item.get('reasoningSettings')==reasoning_settings
                and item.get('nativeContract')=='2026-10-06.1' and (needs_vision or item.get('vision') is False))]
            configurations.append({'model':model,'reasoningSettings':reasoning_settings,'nativeContract':'2026-10-06.1',
                'vision':needs_vision,'registryVersion':task_routing.registry()['version'],
                'verifiedAt':time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime())})
            capabilities.update(vision=needs_vision or capabilities.get('vision',False),structuredOutput=True,
                testedModels=tested,verifiedConfigurations=configurations[-1000:])
            conn.execute("UPDATE agent_connections SET health='ready',last_error_code=NULL,last_checked_at=now(),capabilities=%s,updated_at=now() WHERE id=%s",
                         [Jsonb(capabilities),connection_id])
    except Exception as error:
        _record_connection_test_failure(connection_id,model,run_id,error)


def run_connection_check(*, timeout_seconds:int=180) -> dict[str,Any]:
    """One scheduler-admitted canary; the broker never runs a polling loop."""
    with connect() as conn:
        conn.execute("UPDATE agent_connection_tests SET state='queued',lease_expires_at=NULL WHERE state='running' AND lease_expires_at<now()")
        conn.execute("""UPDATE agent_connection_tests t SET state='failed',finished_at=now(),error_code='agent_check_superseded'
            FROM agent_connections c WHERE c.id=t.connection_id AND t.state='queued'
            AND t.connection_revision<>c.configuration_revision""")
        routing=conn.execute('SELECT routing FROM processing_settings WHERE singleton').fetchone()['routing']
        for task in task_routing.TASK_ROLES:
            preview=task_routing.selection(conn,routing,task)
            task_routing.queue_configured_checks(conn,preview,needs_vision=task_routing.TASK_ROLES[task]!='recovery')
        account=conn.execute("""SELECT c.* FROM agent_connections c WHERE rockingest_account_ready(c)
            AND EXISTS(SELECT 1 FROM agent_connection_tests t WHERE t.connection_id=c.id
              AND t.state='queued' AND t.next_retry_at<=now() AND t.connection_revision=c.configuration_revision)
            AND NOT EXISTS(SELECT 1 FROM agent_connection_tests t WHERE t.connection_id=c.id AND t.state='running')
            AND NOT EXISTS(SELECT 1 FROM agent_calls a WHERE a.connection_id=c.id AND a.state='running' AND a.lease_expires_at>now())
            ORDER BY c.last_checked_at NULLS FIRST,c.created_at,c.id FOR UPDATE OF c SKIP LOCKED LIMIT 1""").fetchone()
        if not account:return {'outcome':'idle','reason':'no_runnable_connection_check','retryAt':None}
        row=conn.execute("""SELECT * FROM agent_connection_tests WHERE connection_id=%s
            AND state='queued' AND next_retry_at<=now() AND connection_revision=%s
            ORDER BY next_retry_at,created_at,id FOR UPDATE SKIP LOCKED LIMIT 1""",
            [account['id'],account['configuration_revision']]).fetchone()
        if not row:return {'outcome':'idle','reason':'no_runnable_connection_check','retryAt':None}
        conn.execute("UPDATE agent_connection_tests SET state='running',lease_expires_at=now()+interval '4 minutes' WHERE id=%s",[row['id']])
    test_connection(str(row['connection_id']),row['model'],str(row['id']),row['reasoning_settings'],
        row.get('needs_vision',True),row['connection_revision'],timeout_seconds)
    with connect() as conn:
        result=conn.execute('''SELECT t.state,t.error_code,
            CASE WHEN c.auth_blocked_revision=c.configuration_revision THEN NULL
              ELSE GREATEST(t.next_retry_at,c.cooldown_until) END AS next_retry_at
            FROM agent_connection_tests t JOIN agent_connections c ON c.id=t.connection_id WHERE t.id=%s''',[row['id']]).fetchone()
    return {'outcome':'completed' if result['state']=='succeeded' else 'deferred' if result['state']=='queued' else 'failed',
        'reason':result['error_code'] or 'connection_verified',
        'retryAt':result['next_retry_at'].isoformat() if result['state']=='queued' and result['next_retry_at'] else None}


def run_connection_checks() -> dict[str,Any]:
    """Drain ready canaries within one admitted quantum; never poll or sleep.

    Each claim still checks the account lease, revision and retry deadline.
    Fast checks share an admission instead of paying several foreground turns
    for every configured model. The broker service itself runs no work loop.
    """
    quantum=int(os.environ.get('TOPOMARE_WORK_QUANTUM_SECONDS','180'))
    if not 60<=quantum<=180:
        raise ValueError('Invalid connection-check quantum')
    deadline=time.monotonic()+quantum
    minimum_call_seconds=min(60,quantum//2)
    attempted=0
    completed=0
    blocked=None
    drained=False
    # A finite item bound also protects against a continuously growing queue.
    for _ in range(32):
        remaining=int(deadline-time.monotonic())-10
        if remaining<minimum_call_seconds:
            break
        result=run_connection_check(timeout_seconds=min(180,remaining))
        if result['outcome']=='idle':
            drained=True
            break
        attempted+=1
        if result['outcome'] in {'completed','progressed'}:
            completed+=1
        if result['outcome'] in {'failed','deferred'}:
            if blocked is None or result['outcome']=='failed' and blocked['outcome']!='failed':
                blocked=result
            elif result['outcome']==blocked['outcome']=='deferred':
                retry_dates=[value for value in (blocked['retryAt'],result['retryAt']) if value]
                blocked={**blocked,'retryAt':min(retry_dates) if retry_dates else None}
    # Keep failed checks and cooldowns visible even when another account passed.
    if blocked is not None:
        return {**blocked,'outcome':'progressed'} if completed and blocked['outcome']=='deferred' else blocked
    if not attempted:
        return {'outcome':'idle','reason':'no_runnable_connection_check','retryAt':None}
    return {'outcome':'completed' if drained else 'progressed',
        'reason':'connection_checks_drained' if drained else 'connection_check_quantum_yield','retryAt':None}


def queue_connection_test(connection_id:str,model:str,reasoning_settings:dict[str,Any],*,request_id:str|None=None,needs_vision:bool=True,retest:bool=False)->dict[str,Any]:
    run_id=str(uuid4());registry_version=task_routing.registry()['version'];row=connection(connection_id)
    entry=next((v for v in row['capabilities'].get('modelCatalog',{}).get('entries',[]) if v['model']==model),{})
    if native_reasoning.settings_error(row['provider'],model,row['access_type'],entry,reasoning_settings):raise AgentError('agent_reasoning_effort_invalid')
    with connect() as conn:
        account=conn.execute("SELECT configuration_revision FROM agent_connections WHERE id=%s AND enabled AND (credential_file IS NOT NULL OR endpoint='http://rockingest-local-model:8000/v1') FOR UPDATE",[connection_id]).fetchone()
        if not account:raise AgentError('agent_connection_unavailable')
        if retest:
            if conn.execute("SELECT 1 FROM agent_calls WHERE connection_id=%s AND state='running' AND lease_expires_at>now() LIMIT 1",[connection_id]).fetchone():
                raise AgentError('agent_account_busy',retryable=True)
            # Only an explicit operator test can rearm unchanged rejected credentials.
            conn.execute("""UPDATE agent_connections SET auth_blocked_revision=NULL,auth_state=CASE WHEN credential_file IS NULL THEN 'not_required' ELSE 'ready' END,
                auth_last_error_code=NULL,cooldown_until=NULL,failure_streak=0,health='untested',
                capabilities=capabilities-'verifiedConfigurations'-'testedModels' WHERE id=%s""",[connection_id])
        existing=conn.execute("""SELECT id,state,error_code FROM agent_connection_tests WHERE connection_id=%s AND model=%s
            AND reasoning_settings=%s AND connection_revision=%s AND (state IN('queued','running') OR request_id=%s)
            AND registry_version=%s AND needs_vision=%s ORDER BY (state IN('queued','running')) DESC,created_at DESC LIMIT 1""",
            [connection_id,model,Jsonb(reasoning_settings),account['configuration_revision'],request_id,registry_version,needs_vision]).fetchone()
        if existing:
            if retest and existing['state']=='queued':
                conn.execute('UPDATE agent_connection_tests SET next_retry_at=now() WHERE id=%s',[existing['id']])
            return {'state':existing['state'],'testId':str(existing['id']),'model':model,'errorCode':existing['error_code']}
        conn.execute("""INSERT INTO agent_connection_tests(id,connection_id,model,reasoning_settings,connection_revision,request_id,registry_version,needs_vision)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""",[run_id,connection_id,model,Jsonb(reasoning_settings),account['configuration_revision'],request_id,registry_version,needs_vision])
    return {'state':'queued','testId':run_id,'model':model,'errorCode':None}


def session_status(connection_id: str) -> dict[str,Any]:
    with LOCK:
        session=SESSIONS.get(connection_id)
        if not session:
            return {'state':'idle','sessionId':None,'verificationUri':None,'userCode':None,'needsCode':False,'errorCode':None}
        return {key:session.get(key) for key in ['state','sessionId','verificationUri','userCode','needsCode','errorCode']}


def login(connection_id: str) -> None:
    process=None;master=None
    child=codex_child_process_config()
    try:
        row=connection(connection_id);provider=row['provider']
        with CLIENT_LOCK,heavy_job_lease(os.environ['DATABASE_URL'],workload='runtime_review',run_id=str(uuid4())) as acquired:
            if not acquired:
                raise AgentError('agent_login_waiting',retryable=True)
            with disposable_codex_directory(prefix='agent-login-') as workspace:
                home=workspace/'home';home.mkdir(mode=0o700)
                os.chown(home,child.uid,child.gid)
                env={**child.environment,'HOME':str(home),'NO_BROWSER':'true','TERM':'xterm'}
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
                with LOCK:SESSIONS[connection_id].update(descriptor=master,processPid=process.pid)
                until=time.monotonic()+16*60
                output='';google_selected=False
                while time.monotonic()<until:
                    with LOCK:
                        if SESSIONS.get(connection_id,{}).get('state')=='cancelled':return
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
                            credential_file,fingerprint_suffix=store(connection_id,value,provider)
                            with connect() as conn:
                                conn.execute("""UPDATE agent_connections SET credential_file=%s,health='untested',last_error_code=NULL,
                                    auth_state='ready',auth_last_error_code=NULL,auth_blocked_revision=NULL,cooldown_until=NULL,
                                    failure_streak=0,configuration_revision=configuration_revision+1,authenticated_at=now(),
                                    capabilities=(capabilities-'verifiedConfigurations'-'testedModels')||%s,updated_at=now() WHERE id=%s""",
                                    [credential_file,Jsonb({'credentialFingerprintSuffix':fingerprint_suffix}),connection_id])
                            refresh_model_catalog(connection_id)
                            with LOCK:SESSIONS[connection_id].update(state='connected',verificationUri=None,userCode=None,needsCode=False)
                            return
                    if process.poll() is not None:
                        raise AgentError('agent_login_failed')
                raise AgentError('agent_login_expired')
    except Exception as error:
        code=error.error_code if isinstance(error,AgentError) else 'agent_login_failed'
        with LOCK:
            cancelled=SESSIONS.get(connection_id,{}).get('state')=='cancelled'
            if not cancelled:SESSIONS[connection_id].update(state='failed',errorCode=code,verificationUri=None,userCode=None,needsCode=False)
        if not cancelled:update_health(connection_id,code)
    finally:
        if process and process.poll() is None:
            try:os.killpg(process.pid,signal.SIGKILL)
            except ProcessLookupError:pass
            process.wait(timeout=10)
        if master is not None:os.close(master)
        with LOCK:
            SESSIONS.get(connection_id,{}).pop('descriptor',None)
            SESSIONS.get(connection_id,{}).pop('processPid',None)
        require_child_uid_reaped(child)


def dispatch(data:dict[str,Any]) -> dict[str,Any]:
    operation=data['operation']
    if operation in {'routing_preview','prepare_routing'}:
        with connect() as conn:
            routing=conn.execute('SELECT routing FROM processing_settings WHERE singleton').fetchone()['routing']
            tasks=[data['task']] if data.get('task') in task_routing.TASK_ROLES else list(task_routing.TASK_ROLES)
            previews=[task_routing.selection(conn,routing,task) for task in tasks]
            if operation=='prepare_routing':
                for preview in previews:task_routing.queue_configured_checks(conn,preview,needs_vision=task_routing.TASK_ROLES[preview['task']]!='recovery')
            return {'previews':[{**preview,'candidateCount':len(preview['candidates']),'excludedCount':len(preview['excluded']),
                'candidates':preview['candidates'][:80],'excluded':preview['excluded'][:80]} for preview in previews]}
    connection_id=str(UUID(data['connectionId']))
    if operation=='store_credential':
        key=data.get('apiKey')
        if not isinstance(key,str) or not 1<=len(key)<=16384:
            raise AgentError('agent_credential_invalid')
        provider=data.get('provider')
        if not isinstance(provider,str):raise AgentError('agent_provider_unsupported')
        credential_file,suffix=store(connection_id,{'apiKey':key},provider)
        return {'credentialFile':credential_file,'credentialFingerprintSuffix':suffix}
    if operation=='discard_credential':
        discard_credential(connection_id);return {'state':'discarded'}
    row=connection(connection_id)
    if operation in {'test_connection','verify_configuration'}:
        model=data.get('model')
        if not isinstance(model,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,159}',model):raise AgentError('agent_model_invalid')
        request_id=str(UUID(data['requestId'])) if data.get('requestId') else None
        if type(data.get('needsVision',True))!=bool:raise AgentError('agent_input_rejected')
        return queue_connection_test(connection_id,model,data.get('reasoningSettings',{}),request_id=request_id,needs_vision=data.get('needsVision',True),retest=operation=='test_connection')
    if operation=='refresh_catalog':return refresh_model_catalog(connection_id)
    if operation=='delete_credential':disconnect_credential(connection_id);return {'state':'deleted'}
    if row['access_type']!='subscription':
        raise AgentError('agent_subscription_required')
    if operation=='start_login':
        with LOCK:
            if SESSIONS.get(connection_id,{}).get('state')=='disconnected':
                raise AgentError('agent_connection_unavailable')
            if SESSIONS.get(connection_id,{}).get('state') in {'starting','awaiting_user','checking'}:
                return {'state':'awaiting_user','sessionId':SESSIONS[connection_id]['sessionId']}
            session_id=str(uuid4())
            SESSIONS[connection_id]={'state':'starting','sessionId':session_id,'verificationUri':None,'userCode':None,'needsCode':False,'errorCode':None}
        threading.Thread(target=login,args=(connection_id,),daemon=True).start()
        return {'state':'starting','sessionId':session_id}
    if operation=='login_status':return session_status(connection_id)
    if operation=='cancel_login':
        session_id=str(UUID(data.get('sessionId','')))
        with LOCK:
            session=SESSIONS.get(connection_id,{})
            if session.get('sessionId')!=session_id:raise AgentError('agent_login_session_not_found')
            pid=session.get('processPid');session.update(state='cancelled',verificationUri=None,userCode=None,needsCode=False,errorCode=None)
            if isinstance(pid,int):
                try:os.killpg(pid,signal.SIGKILL)
                except ProcessLookupError:pass
        return {'state':'cancelled'}
    if operation=='login_code':
        code=data.get('code')
        if not isinstance(code,str) or not 1<=len(code)<=8192 or '\n' in code or '\r' in code:
            raise AgentError('agent_login_code_invalid')
        with LOCK:
            session=SESSIONS.get(connection_id,{})
            if not session.get('needsCode') or not session.get('descriptor'):
                raise AgentError('agent_login_not_waiting')
            os.write(session['descriptor'],(code+'\n').encode())
            session.update(needsCode=False,state='checking')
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
    with Server(str(path),Handler) as server:
        os.chown(path,0,62005);path.chmod(0o660)
        server.serve_forever()


if __name__=='__main__':
    import sys
    if sys.argv[1:] in (['check-once'],['check-quantum']):
        from .worker_result import emit_result
        try:emit_result(**(run_connection_checks() if sys.argv[1]=='check-quantum' else run_connection_check()))
        except Exception:
            emit_result('failed','connection_check_failed')
            raise SystemExit(1)
    else:main()
