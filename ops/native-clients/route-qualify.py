#!/usr/bin/env python3
"""Actual assigned native route canaries on isolated candidate images.

Production DB is read once by the trusted host, never mounted to the peer.
The peer sees only exact enabled account scopes, performs metadata reads and
subscription calls in sequence, and retains durable per-call intents/results.
Paid API model calls and production state updates are not authorized here.
"""
import argparse
from datetime import datetime,timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import time
from uuid import UUID,uuid4

import freeze as f

ACCOUNT_ROOT=Path('/etc/topomare/rockingest/secrets/agent-connections')
SCHEMA={'type':'object','additionalProperties':False,'properties':{'code':{'type':'string'}},'required':['code']}
CONTRACT='rockingest.native-client-route-qualification.v1'
REGISTRY_SQL="""BEGIN READ ONLY; SET LOCAL statement_timeout='2500ms';
SELECT jsonb_build_object('revision',settings.revision,'routing',settings.configuration->'routing',
 'connections',settings.configuration->'connections','health',
 (SELECT coalesce(jsonb_agg(jsonb_build_object('id',connection_id,'state',state,'credentialGeneration',credential_generation)),'[]')
 FROM connection_health)) FROM settings WHERE id=1; ROLLBACK;"""

def need(ok,code):
    if not ok:raise ValueError(code)

def save(path,value,mode=0o400):
    raw=f.canonical(value)+b'\n';path=Path(path)
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,mode)
    with os.fdopen(fd,'wb') as stream:stream.write(raw);stream.flush();os.fsync(stream.fileno())
    return sha256(raw).hexdigest()

def read(path,cap=512*1024):
    path=Path(path);st=path.lstat()
    need(path.resolve()==path and stat.S_ISREG(st.st_mode) and 0<st.st_size<=cap and st.st_mode&0o022==0,
         'native_client_route_input_untrusted')
    raw=path.read_bytes();return json.loads(raw),sha256(raw).hexdigest()

def registry():
    process=subprocess.run(['docker','exec','-i',f.DATABASE_CONTAINER,'psql','-XAtq','-v','ON_ERROR_STOP=1',
        '-U','climbing','-d',f.DATABASE],input=REGISTRY_SQL.encode(),capture_output=True,timeout=12)
    need(process.returncode==0 and 0<len(process.stdout)<=512*1024,'native_client_route_registry_unavailable')
    return json.loads(process.stdout)

def aref(account):
    return f.digest([account['id']])[:12]

def generation(account):
    cap=account.get('capabilities',{})
    return cap.get('credentialGeneration') or 'legacy:'+str(cap.get('credentialFingerprintSuffix') or account.get('credential_file') or 'uncommissioned')

def assigned(snapshot):
    need(type(snapshot['revision']) is int and isinstance(snapshot['routing'],dict) and
         isinstance(snapshot['connections'],list) and len(snapshot['connections'])<=32,'native_client_route_registry_invalid')
    health={x['id']:x for x in snapshot['health']}
    accounts=[];active={};registered=[]
    for row in snapshot['connections']:
        if row.get('archived') is True or row.get('capabilities',{}).get('archivedAt'):continue
        if not row.get('credential_file'):
            if row.get('enabled') is True:raise ValueError('native_client_enabled_account_invalid')
            continue
        need(str(UUID(row['id']))==row['id'] and row['provider'] in ('openai','anthropic','google','xai','deepseek','zai','cohere','qwen','compatible')
             and row['access_type'] in ('subscription','api') and row.get('credential_file'),
             'native_client_enabled_account_invalid')
        account={k:row[k] for k in ('id','provider','access_type','credential_file','endpoint','capabilities','enabled') if k in row}
        ref=aref(account)
        need(not any(x['accountRef']==ref for x in registered),'native_client_account_identity_collision')
        registered.append({'accountRef':ref,**account})
        if row.get('enabled') is not True:continue
        need(ref not in active,'native_client_account_identity_collision')
        state=health.get(row['id'])
        active[ref]={'account':account,'available':not state or state.get('state')=='available' and state.get('credentialGeneration')==generation(account)}
        accounts.append({'accountRef':ref,'provider':row['provider'],'accessType':row['access_type'],
                         'credentialGenerationSha256':f.digest(generation(account))})
    routes={};unavailable=[]
    for task,policy in sorted(snapshot['routing'].get('tasks',{}).items()):
        for choice in [policy.get('primary'),*policy.get('fallbacks',[])]:
            if not choice or choice.get('accessType')!='subscription':continue
            matches=[]
            for ref,entry in active.items():
                a=entry['account']
                if a['provider']!=choice['provider'] or a['access_type']!='subscription':continue
                verified=any(v.get('nativeContract')=='2026-10-06.1' and v.get('model')==choice['model'] and
                    v.get('reasoningSettings',{})==choice.get('reasoningSettings',{}) and v.get('vision') is True
                    for v in a.get('capabilities',{}).get('verifiedConfigurations',[]))
                if not verified:continue
                matches.append(ref)
                route={'accountRef':ref,'provider':a['provider'],'model':choice['model'],
                       'reasoningSettings':choice.get('reasoningSettings',{}),
                       'roles':['engine'] if a['provider']=='xai' else ['engine','automation']}
                key=f.digest(route);record=routes.setdefault(key,{**route,'routeKey':key,'tasks':[]})
                if task not in record['tasks']:record['tasks'].append(task)
                if not entry['available']:
                    raise ValueError('native_client_assigned_subscription_unavailable')
            if not matches:unavailable.append({'task':task,'provider':choice['provider'],'model':choice['model'],
                                               'reason':'no_commissioned_subscription_account'})
    need(0<len(routes)<=32 and len(accounts)<=32,'native_client_assigned_roster_invalid')
    public={'settingsRevision':snapshot['revision'],'assignedRoutes':sorted(routes.values(),key=lambda a:a['routeKey']),
            'enabledAccounts':sorted(accounts,key=lambda a:a['accountRef']),'unavailableConfigured':unavailable}
    public['assignmentSha256']=f.digest(public)
    private={**public,'accounts':[{'accountRef':ref,**entry['account']} for ref,entry in sorted(active.items())],
             'registeredAccounts':sorted(registered,key=lambda a:a['accountRef'])}
    return public,private

def credential_scope(account):
    path=Path(account['credential_file']);st=path.lstat()
    need(path.parent.parent==ACCOUNT_ROOT and path.resolve()==path and stat.S_ISREG(st.st_mode) and
         st.st_uid==st.st_gid==0 and st.st_nlink==1 and stat.S_IMODE(st.st_mode)==0o400,
         'native_client_assigned_credential_scope_changed')
    return path.parent

def guard(peer=False):
    now=time.time()
    paths=['/run/topomare/workload-summary/background-throttle.json']
    if not peer:paths.insert(0,'/run/topomare/pressure-state.json')
    if peer:need(not Path('/out/pause').exists(),'native_client_guard_deferred')
    for path in paths:
        raw=json.loads(Path(path).read_bytes())
        try:at=datetime.fromisoformat(raw['observedAt'].replace('Z','+00:00')).timestamp()
        except (ValueError,TypeError,KeyError):raise ValueError('native_client_guard_unavailable') from None
        need(0<=now-at<=120,'native_client_guard_unavailable')
        if 'ioFullAvg10' in raw:
            need(raw['ioFullAvg10']<5 and not raw['consecutiveIoSamples'] and not raw['emergencyMode'] and
                 not raw['containerEngine']['stalled'],'native_client_guard_deferred')
        else:need(not raw['starving'] and not raw['throttled'],'native_client_guard_deferred')

def quota(account):
    from climbing_ingest_worker.agent_catalog import openai_subscription_rate_limits
    raw=openai_subscription_rate_limits(account['credential_file'])
    buckets=raw.get('rateLimitsByLimitId') or {'default':raw.get('rateLimits')}
    now=int(time.time());out=[]
    for bucket in buckets.values():
        if not isinstance(bucket,dict):continue
        for k in ('primary','secondary'):
            w=bucket.get(k)
            if w is None:continue
            used=w['usedPercent'];reset=w['resetsAt']
            need(type(used) in (float,int) and 0<=used<70 and type(reset) in (float,int) and reset>now,
                 'native_client_subscription_quota_unavailable')
            out.append({'usedPercent':used,'resetsAt':reset,'windowDurationMins':w.get('windowDurationMins')})
    need(bool(out),'native_client_subscription_quota_unavailable')
    return {'observedAt':now,'windows':out,'resetRedeemed':False}

def parse_claude_initialize(raw,request):
    lines=[json.loads(line) for line in raw.splitlines() if line.strip()]
    need(not any(x.get('type') in ('assistant','user','result','tool_use','tool_result') for x in lines),
         'native_client_claude_unexpected_model_turn')
    responses=[x['response']['response'] for x in lines if x.get('type')=='control_response' and
               x.get('response',{}).get('request_id')==request and x['response'].get('subtype')=='success']
    need(len(responses)==1 and isinstance(responses[0].get('account'),dict) and bool(responses[0]['account']),
         'native_client_claude_account_unconfirmed')
    data=responses[0]['models'];need(isinstance(data,list) and 0<len(data)<=64,'native_client_claude_aliases_unavailable')
    aliases=[]
    for row in data:
        # Actual labels remain separately identified as aliases. Never
        # turn them into selectable model IDs or infer entitlements.
        alias=row.get('value') or row.get('id') or row.get('model')
        label=row.get('displayName') or row.get('label') or alias
        need(isinstance(alias,str) and re.fullmatch(r'[A-Za-z0-9._-]{1,80}',alias) and
             isinstance(label,str) and 0<len(label)<=120,'native_client_claude_alias_invalid')
        aliases.append({'alias':alias,'label':label})
    need(len({x['alias'] for x in aliases})==len(aliases),'native_client_claude_alias_duplicate')
    return aliases

def claude_alias_catalog(account):
    """Official zero-user-message initialize; aliases are not exact model IDs."""
    from climbing_ingest_worker.agent_runtime import (load_credential,credential_account,subscription_slot,
        native_client_slot,synchronize_subscription_cache,canonical)
    from climbing_ingest_worker.codex_environment import (disposable_codex_directory,codex_child_process_config,
        codex_popen_kwargs,require_child_uid_reaped)
    child=codex_child_process_config()
    with subscription_slot(account),native_client_slot(),disposable_codex_directory(prefix='claude-metadata-') as d:
        d.chmod(0o711);home=d/'home';home.mkdir(mode=0o700)
        cache=home/'.claude';cache.mkdir(mode=0o700);auth=cache/'.credentials.json'
        credential=load_credential(account['credential_file']);identity=credential_account('anthropic',credential)
        need(bool(identity),'native_client_claude_account_identity_unavailable')
        auth.write_bytes(canonical(credential));auth.chmod(0o600)
        config=home/'.claude.json';config.write_text('{"hasCompletedOnboarding":true}');config.chmod(0o600)
        for path in (auth,config,cache,home):os.chown(path,child.uid,child.gid)
        env={**child.environment,'HOME':str(home),'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC':'1','DISABLE_AUTOUPDATER':'1'}
        kwargs=codex_popen_kwargs(child);kwargs['env']=env
        request=str(uuid4())
        try:
            # Authentication status only. No prompt, user data, tool call or
            # model identifier is passed to either official client command.
            status=subprocess.run(['claude','auth','status'],capture_output=True,timeout=25,cwd=d,**kwargs)
            need(status.returncode==0 and 0<len(status.stdout)<=65536,'native_client_claude_login_unconfirmed')
            state=json.loads(status.stdout)
            need(state.get('loggedIn') is True and str(state.get('authMethod','')).lower() in ('claude.ai','oauth','claude.ai oauth'),
                 'native_client_claude_login_unconfirmed')
            process=subprocess.run(['claude','-p','--input-format','stream-json','--output-format','stream-json',
                 '--verbose','--no-session-persistence','--tools','','--strict-mcp-config','--mcp-config','{"mcpServers":{}}',
                 '--setting-sources',''],input=f.canonical({'type':'control_request','request_id':request,
                 'request':{'subtype':'initialize'}})+b'\n',capture_output=True,timeout=35,cwd=d,**kwargs)
            need(process.returncode==0 and 0<len(process.stdout)<=256*1024,'native_client_claude_metadata_unavailable')
            aliases=parse_claude_initialize(process.stdout,request)
        finally:
            require_child_uid_reaped(child)
            # Normal stock renewal keeps a rotated token only for the same
            # registered account; never redeem a quota reset or log identity.
            synchronize_subscription_cache(account,credential,auth)
        return aliases


def catalog(account,role,metadata_only=False):
    from climbing_ingest_worker.agent_catalog import openai_subscription_catalog
    if account['access_type']=='subscription' and account['provider']=='openai':
        entries=openai_subscription_catalog(account['credential_file']);source='subscription_client'
    elif account['access_type']=='subscription' and account['provider']=='anthropic' and metadata_only:
        aliases=claude_alias_catalog(account)
        return [],{'accountRef':account['accountRef'],'provider':'anthropic','accessType':'subscription',
            'source':'subscription_client_aliases','checkedAt':datetime.now(timezone.utc).isoformat(),
            'catalogSha256':f.digest(aliases),'models':[],'aliases':aliases,'complete':False,
            'accountBinding':'registered_credential_login_confirmed'}
    elif account['access_type']=='api' and role=='engine':
        # Normal read-only official model metadata call, not an inference
        # or account task that can redeem a subscription reset.
        from rockingest_engine.accounts import catalog as stock_catalog
        value=stock_catalog(account)['modelCatalog'];entries=value['entries'];source=value['source']
        need(source=='provider_api','native_client_nonofficial_api_catalog_refused')
    else:
        # Stock runtime lacks actual authenticated account model lists for
        # non-OpenAI subscriptions. Documentation suggestions are not a
        # fresh account catalogue. Refuse unproven active routes.
        raise ValueError('native_client_account_catalog_unavailable')
    need(isinstance(entries,list) and 0<len(entries)<=500,'native_client_account_catalog_unavailable')
    fields=('model','displayName','inputModalities','reasoningEfforts','defaultReasoningEffort','family','modelClass',
            'generation','releaseChannel','outputLimit','contextWindow')
    models=[{k:e[k] for k in fields if k in e} for e in entries]
    return entries,{'accountRef':account['accountRef'],'provider':account['provider'],'accessType':account['access_type'],
        'source':source,'checkedAt':datetime.now(timezone.utc).isoformat(),'catalogSha256':f.digest(models),'models':models}

def native_canary(account,route,role,entries,path):
    from climbing_ingest_worker.agent_runtime import AgentRequest,subscription,strict_json
    from climbing_ingest_worker.codex_environment import disposable_codex_directory,prepare_codex_workspace,codex_child_process_config
    from climbing_ingest_worker.native_reasoning import settings_error
    from PIL import Image,ImageDraw
    actual=next((e for e in entries if e['model']==route['model']),None)
    need(actual and 'image' in actual.get('inputModalities',[]) and not settings_error(
        account['provider'],route['model'],'subscription',actual,route['reasoningSettings']),
        'native_client_candidate_model_or_effort_unavailable')
    # Fresh exact model metadata is used for provider-native settings validation,
    # not written back to the production settings table.
    local={**account,'capabilities':{**account.get('capabilities',{}),'modelCatalog':{'entries':entries}}}
    attempt=str(uuid4());code=str(100000+secrets.randbelow(900000))
    with disposable_codex_directory(prefix='daily-client-canary-') as directory:
        image=directory/'canary.png'
        with Image.new('RGB',(320,160),'white') as canvas:
            ImageDraw.Draw(canvas).text((48,50),code,fill='black',font_size=46);canvas.save(image)
        image_sha=sha256(image.read_bytes()).hexdigest()
        prepare_codex_workspace(directory,codex_child_process_config(),writable=False)
        request=AgentRequest(task='runtime_review',prompt='Read the six-digit code in the attached image. Return only the requested JSON.',
            job_id=attempt,cwd=directory,timeout_seconds=300,max_output_tokens=1024,images=(image,),
            reasoning_settings=route['reasoningSettings'],output_schema=SCHEMA,require_image_inspection=True)
        if role=='engine':
            from rockingest_engine.subscription_client import openai_subscription
            executor=openai_subscription
        else:
            # Actual ordinary automation image's native worker adapter.
            executor=None
        save(path/'intent.json',{'routeKey':route['routeKey'],'attemptId':attempt,'imageSha256':image_sha,
                                 'schemaSha256':f.digest(SCHEMA),'checkedAt':datetime.now(timezone.utc).isoformat()})
        answer,usage=subscription(local,route['model'],request,executor)
        passed=strict_json(answer)=={'code':code}
        result={**route,'attemptId':attempt,'nativeResponseSha256':sha256(answer.encode()).hexdigest(),
                'imageSha256':image_sha,'schemaSha256':f.digest(SCHEMA),'checkedAt':datetime.now(timezone.utc).isoformat(),
                'passed':passed}
        save(path/'receipt.json',result);need(passed,'native_client_vision_schema_canary_failed')
        return result

def peer(scope_path,out,role,metadata_only=False):
    scope,scope_sha=read(scope_path)
    expected=[route for route in scope['assignedRoutes'] if role in route['roles']];account_ids={r['accountRef'] for r in expected}
    all_accounts=[a for a in (scope['registeredAccounts'] if metadata_only else scope['accounts']) if
         role=='engine' or (metadata_only and a['access_type']=='subscription' and a['provider']!='xai') or
         (not metadata_only and a['accountRef'] in account_ids)]
    catalogs=[];entries={};routes=[];unavailable=[];catalog_unavailable=[]
    for a in all_accounts:
        guard(peer=True)
        try:
            value,receipt=(catalog(a,role,True) if metadata_only else catalog(a,role));entries[a['accountRef']]=(a,value);catalogs.append(receipt)
        except (ValueError,RuntimeError,OSError,subprocess.TimeoutExpired):
            if not metadata_only:raise
            catalog_unavailable.append({'accountRef':a['accountRef'],'provider':a['provider'],'accessType':a['access_type'],
                                        'reason':'account_catalog_unavailable'})
    if metadata_only:return {'scopeSha256':scope_sha,'routes':[],'unavailableRoutes':[],'catalogs':catalogs,'catalogsUnavailable':catalog_unavailable,'providerCalls':0}
    for route in expected:
        guard(peer=True);a,values=entries[route['accountRef']]
        if not any(e['model']==route['model'] for e in values):
            unavailable.append({**route,'reason':'model_not_offered'})
            continue
        path=out/route['routeKey']
        if path.exists():
            need((path/'intent.json').is_file() and (path/'receipt.json').is_file(),'native_client_canary_dispatch_unconfirmed')
            prior,_=read(path/'receipt.json')
            need(prior.get('passed') is True and all(prior.get(k)==v for k,v in route.items()),'native_client_canary_previous_refused')
            routes.append(prior);continue
        path.mkdir(mode=0o700)
        save(path/'quota.json',quota(a))
        routes.append(native_canary(a,route,role,values,path))
    def group(r):return (r['provider'],r['model'],f.digest(r['reasoningSettings']),tuple(r['tasks']))
    need({group(r) for r in expected}=={group(r) for r in routes},
         'native_client_assigned_model_without_candidate_canary')
    return {'scopeSha256':scope_sha,'routes':routes,'unavailableRoutes':unavailable,'catalogs':catalogs,'providerCalls':len(routes)}

def stock_mount(src,dst,*,rw=False):
    return ['--mount',f'type=bind,src={src},dst={dst}'+('' if rw else ',readonly')]

def run_role(root,role,image,scope_path,scope,metadata_only=False):
    role=role.removesuffix('-metadata')
    label=role+('-metadata' if metadata_only else '')
    guard()
    selected={r['accountRef'] for r in scope['assignedRoutes'] if role in r['roles']}
    directories=sorted({credential_scope(a) for a in (scope['registeredAccounts'] if metadata_only else scope['accounts'])
        if role=='engine' or (metadata_only and a['access_type']=='subscription' and a['provider']!='xai') or
        (not metadata_only and a['accountRef'] in selected)})
    result=root/label;result.mkdir(mode=0o700)
    script=Path(__file__).resolve()
    py='python3' if role=='engine' else '/app/.venv/bin/python'
    args=['docker','run','--rm','--pull','never','--name',f'rockingest-client-canary-{root.name[-20:]}-{label}',
          '--label','de.topomare.task=rockingest-native-client-qualification','--network','bridge','--read-only',
          '--cap-drop','ALL',*[v for cap in ('CHOWN','DAC_OVERRIDE','SETGID','SETUID','KILL') for v in ('--cap-add',cap)],
          '--security-opt','no-new-privileges','--cgroup-parent','topomare-work-light.slice','--cpu-shares','128',
          '--memory','864m','--memory-swap','864m','--pids-limit','120','--user','0:0',
          '--tmpfs','/tmp:rw,nosuid,nodev,size=160m','--env','PYTHONDONTWRITEBYTECODE=1',
          '--env','PYTHONPATH=/app/engine:/app/adapters:/operator',
          *stock_mount(script.parent,'/operator'),*stock_mount(scope_path,'/scope.json'),*stock_mount(result,'/out',rw=True),
          *stock_mount(Path('/run/topomare/workload-summary'),'/run/topomare/workload-summary')]
    for directory in directories:args+=stock_mount(directory,str(directory),rw=True)
    args+=['--entrypoint',py,image,'-B','/operator/route-qualify.py','peer','--scope','/scope.json','--out','/out','--role',role]
    if metadata_only:args+=['--metadata-only']
    # No timed-out subprocess can be mistaken for a safely replayable canary.
    # The child stops admitting calls on a guard fault but an in-flight
    # subscription gets its ordinary bounded timeout and durable receipt.
    deadline=time.monotonic()+4*3600
    with subprocess.Popen(args,stdout=subprocess.PIPE,stderr=subprocess.PIPE) as proc:
        while True:
            try:
                stdout,_stderr=proc.communicate(timeout=10)
                break
            except subprocess.TimeoutExpired:
                try:guard()
                except (OSError,ValueError,KeyError): (result/'pause').touch(exist_ok=True)
                if time.monotonic()>deadline:(result/'pause').touch(exist_ok=True)
    need(proc.returncode==0 and 0<len(stdout)<=512*1024,'native_client_candidate_route_canary_refused')
    value=json.loads(stdout);need(value['scopeSha256']==sha256(scope_path.read_bytes()).hexdigest(),'native_client_route_scope_changed')
    return value

def qualify(root,plan_sha,qualification_sha,roles):
    public,private=assigned(registry())
    scope_path=root/'assigned-private.json';save(scope_path,private)
    result={}
    for role in ('engine','automation'):
        value=roles[role];need(f.IMAGE.fullmatch(value['imageId']) and isinstance(value['reference'],str),'native_client_candidate_image_unbound')
        readback=run_role(root,role,value['imageId'],scope_path,private)
        result[role]={'imageId':value['imageId'],'reference':value['reference'],**readback}
    # No inference after a concurrent production policy change; a new daily
    # qualification must be derived from a fresh exact registry view.
    latest,_=assigned(registry());need(latest==public,'native_client_assignment_changed_before_promotion')
    return {'contract':CONTRACT,'planSha256':plan_sha,'qualificationSha256':qualification_sha,
        **public,'roles':result,'providerCalls':sum(v['providerCalls'] for v in result.values()),
        'paidApiModelCalls':0,'productionWrites':0,'passed':True}

def stronger_candidate(root,base,selected):
    """Canary one NEW exact candidate route before benchmarking it."""
    public,private=assigned(registry())
    need(public['assignmentSha256']==base['assignmentSha256'],'native_client_assignment_changed_before_benchmark')
    old=next((r for r in public['assignedRoutes'] if r['routeKey']==selected['oldRouteKey']),None)
    new=selected['new'];need(old is not None and set(new)=={'accountRef','provider','model','reasoningSettings'} and
                           selected['tasks']==old['tasks'],'native_client_candidate_selection_unbound')
    account=next((x for x in public['enabledAccounts'] if x['accountRef']==new['accountRef']),None)
    need(account is not None and account['provider']==new['provider'] and account['accessType']=='subscription' and
         new['provider'] in ('openai','anthropic','google','xai'),'native_client_candidate_account_unbound')
    if new['provider']=='xai':
        need(not any(r['provider'] in ('openai','anthropic') for r in public['assignedRoutes']),
             'native_client_grok_last_resort_only')
    catalog_entry=next((x for x in base['roles']['engine']['catalogs'] if x['accountRef']==new['accountRef']),None)
    need(catalog_entry and any(x['model']==new['model'] and 'image' in x.get('inputModalities',[]) for x in catalog_entry['models']),
         'native_client_candidate_not_offered')
    route={**new,'roles':['engine'] if new['provider']=='xai' else ['engine','automation']}
    route={**route,'routeKey':f.digest(route),'tasks':old['tasks']}
    scope={**private,'assignedRoutes':[route]}
    scope_path=root/'new-route-private.json';save(scope_path,scope)
    roles={}
    for role in route['roles']:
        image=base['roles'][role]
        result=run_role(root,role,image['imageId'],scope_path,scope)
        need(len(result['routes'])==1 and result['routes'][0]['passed'] is True,
             'native_client_candidate_canary_refused')
        roles[role]={'imageId':image['imageId'],'reference':image['reference'],**result}
    value={'contract':'rockingest.native-client-stronger-route-commissioning.v1','assignmentSha256':base['assignmentSha256'],
           'oldRouteKey':old['routeKey'],'newRoute':route,'roles':roles,
           'providerCalls':sum(r['providerCalls'] for r in roles.values()),'paidApiModelCalls':0,'passed':True}
    save(root/'new-route-commissioning.json',value)
    return value


def main():
    p=argparse.ArgumentParser(description=__doc__);subs=p.add_subparsers(dest='action',required=True)
    x=subs.add_parser('peer');x.add_argument('--scope',type=Path,required=True);x.add_argument('--out',type=Path,required=True);x.add_argument('--role',choices=('engine','automation'),required=True);x.add_argument('--metadata-only',action='store_true')
    x=subs.add_parser('host');x.add_argument('--root',type=Path,required=True);x.add_argument('--plan-sha',required=True)
    x.add_argument('--qualification',type=Path,required=True);x.add_argument('--qualification-sha',required=True)
    a=p.parse_args()
    if a.action=='peer':value=peer(a.scope,a.out,a.role,a.metadata_only)
    else:
        need(os.geteuid()==0,'native_client_route_host_root_required')
        qualification,digest=read(a.qualification);need(digest==a.qualification_sha and
            qualification['planSha256']==a.plan_sha,'native_client_packaging_qualification_changed')
        value=qualify(a.root,a.plan_sha,a.qualification_sha,qualification['roles'])
        save(a.root/'route-qualification.json',value)
    print(json.dumps(value,sort_keys=True))
if __name__=='__main__':main()
