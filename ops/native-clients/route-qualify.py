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
import native_comparison as comparison
import native_quota_live as native_quota_live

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
            if not choice:continue
            if choice.get('accessType')!='subscription':
                # The current daily scope is zero paid API model calls, not
                # permission to silently skip a configured non-subscription
                # model. Represent exact task/profile and block qualification.
                unavailable.append({'task':task,'provider':choice['provider'],'model':choice['model'],
                    'accessType':choice.get('accessType'),'reasoningSettings':choice.get('reasoningSettings',{}),
                    'reason':'assigned_api_canary_not_authorized' if choice.get('accessType')=='api' else 'assigned_access_canary_not_supported'})
                continue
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
    need((bool(routes) or bool(unavailable)) and len(routes)<=32 and len(accounts)<=32,'native_client_assigned_roster_invalid')
    # Keep the exact authoritative task order separate from account/model
    # availability. A generic/preferred-any-account choice is not authority
    # to promote a particular existing route.
    order={}
    for task,policy in sorted(snapshot['routing'].get('tasks',{}).items()):
        choices=[choice for choice in [policy.get('primary'),*policy.get('fallbacks',[])] if choice]
        if not choices:continue
        n=policy.get('primaryCount',1)
        need(type(n) is int and 1<=n<=len(choices)<=12,'native_client_task_order_invalid')
        items=[]
        for choice in choices:
            matches=[]
            for k,r in routes.items():
                a=active[r['accountRef']]['account']
                if (task in r['tasks'] and choice.get('accessType')=='subscription' and choice.get('accountPreferences')==[a['id']]
                    and choice.get('provider')==r['provider'] and choice.get('model')==r['model']
                    and choice.get('reasoningSettings',{})==r['reasoningSettings'] and choice.get('endpoint')==a.get('endpoint')):
                    matches.append(k)
            items.append({'choiceSha256':f.digest(choice),'routeKey':matches[0] if len(matches)==1 else None})
        order[task]={'policySha256':f.digest(policy),'primaryCount':n,'choices':items}
    public={'settingsRevision':snapshot['revision'],'taskOrder':order,'assignedRoutes':sorted(routes.values(),key=lambda a:a['routeKey']),
            'enabledAccounts':sorted(accounts,key=lambda a:a['accountRef']),'unavailableConfigured':unavailable}
    public['assignmentSha256']=f.digest(public)
    private={**public,'accounts':[{'accountRef':ref,**entry['account']} for ref,entry in sorted(active.items())],
             'registeredAccounts':sorted(registered,key=lambda a:a['accountRef'])}
    return public,private

def credential_scope(account):
    path=Path(account['credential_file']);st=path.lstat()
    need(path.parent.parent==ACCOUNT_ROOT and path.resolve()==path and stat.S_ISREG(st.st_mode) and
         st.st_uid==0 and st.st_nlink==1 and stat.S_IMODE(st.st_mode)==0o400,
         'native_client_assigned_credential_scope_changed')
    parent=path.parent.lstat()
    need(stat.S_ISDIR(parent.st_mode) and parent.st_uid==0 and parent.st_mode&0o077==0,
         'native_client_assigned_credential_directory_changed')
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

def quota(account,route,role,*,require_reserve=True,expected_profile=None):
    return native_quota_live.read_bound_quota(account,route,role,require_reserve=require_reserve,expected_profile=expected_profile)

def parse_claude_initialize(raw,request,identity=None):
    lines=[json.loads(line) for line in raw.splitlines() if line.strip()]
    need(all(x.get('type')=='control_response' or x.get('type')=='system' and x.get('subtype')=='ui_invalidate' for x in lines),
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
        resolved=row.get('resolvedModel');levels=row.get('supportedEffortLevels') or []
        need(isinstance(levels,list) and len(levels)<=12 and all(isinstance(x,str) and re.fullmatch(r'[A-Za-z0-9_-]{1,40}',x) for x in levels),
             'native_client_claude_model_effort_invalid')
        concrete=isinstance(resolved,str) and bool(re.fullmatch(r'claude-[A-Za-z0-9._-]{1,120}',resolved))
        aliases.append({'alias':alias,'label':label,'resolvedModel':resolved if concrete else None,'reasoningEfforts':levels})
    need(len({x['alias'] for x in aliases})==len(aliases),'native_client_claude_alias_duplicate')
    account=responses[0]['account']
    bound=bool(identity and any(isinstance(identity.get(key),str) and identity[key] and identity[key]==account.get(key)
                                for key in ('email','accountUuid')))
    return {'aliases':aliases,'accountBound':bound}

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
            aliases=parse_claude_initialize(process.stdout,request,state)
        finally:
            require_child_uid_reaped(child)
            # Normal stock renewal keeps a rotated token only for the same
            # registered account; never redeem a quota reset or log identity.
            synchronize_subscription_cache(account,credential,auth)
        return aliases


def grok_profile_catalog(account):
    from climbing_ingest_worker.agent_runtime import (load_credential,credential_account,subscription_slot,
        native_client_slot,synchronize_subscription_cache,canonical)
    from climbing_ingest_worker.codex_environment import (disposable_codex_directory,codex_child_process_config,
        codex_popen_kwargs,require_child_uid_reaped)
    child=codex_child_process_config()
    with subscription_slot(account),native_client_slot(),disposable_codex_directory(prefix='grok-metadata-') as d:
        d.chmod(0o711);home=d/'home';home.mkdir(mode=0o700)
        cache=home/'.grok';cache.mkdir(mode=0o700);auth=cache/'auth.json'
        credential=load_credential(account['credential_file'])
        need(bool(credential_account('xai',credential)),'native_client_grok_account_identity_unavailable')
        auth.write_bytes(canonical(credential));auth.chmod(0o600)
        for path in (auth,cache,home):os.chown(path,child.uid,child.gid)
        env={**child.environment,'HOME':str(home),'GROK_HOME':str(cache),'GROK_DISABLE_AUTOUPDATER':'1','GROK_EXTERNAL_OTEL':'false'}
        kwargs=codex_popen_kwargs(child);kwargs['env']=env
        try:
            result=subprocess.run(['grok','models'],stdin=subprocess.DEVNULL,capture_output=True,cwd=d,timeout=25,**kwargs)
            need(result.returncode==0 and 0<len(result.stdout)<=65536,'native_client_grok_metadata_unavailable')
            # In the actual official CLI, models also lists generic defaults
            # on an empty profile. Staged credential is not proof of the
            # account's native entitlement: retain the exact list as unbound.
            ids=sorted(set(re.findall(r'(?<![A-Za-z0-9_.-])grok-[0-9][A-Za-z0-9_.-]{0,80}',result.stdout.decode('utf-8'))))
            need(0<len(ids)<=128,'native_client_grok_model_roster_unavailable')
        finally:
            require_child_uid_reaped(child);synchronize_subscription_cache(account,credential,auth)
        return ids


def fetch_api_pages(provider,fetch,*,retain_partial=False):
    """Bounded official metadata pages; distinguish actual partial evidence."""
    rows=[];hashes=[];cursor=None;seen=set();total_bytes=0;observed_count=0
    def result(complete,issue=None):
        return rows,{'complete':complete,'pageSha256s':hashes,'pageCount':len(hashes),
                     'rawItemCount':len(rows),'observedItemCount':observed_count,
                     **({'paginationIssue':issue} if issue else {})}
    def incomplete(reason):
        if retain_partial and rows:return result(False,reason)
        raise ValueError(reason)
    for _ in range(12):
        try:raw=fetch(cursor)
        except ValueError as error:
            code=str(error)
            return incomplete(code if code in ('native_client_api_catalog_unavailable','native_client_api_catalog_too_large','native_client_api_catalog_page_unavailable') else 'native_client_api_catalog_page_unavailable')
        total_bytes+=len(raw)
        if not 0<len(raw)<=1024*1024 or total_bytes>4*1024*1024:
            return incomplete('native_client_api_catalog_too_large')
        hashes.append(sha256(raw).hexdigest())
        try:value=json.loads(raw);items=value.get('data') if provider!='google' else value.get('models')
        except (ValueError,AttributeError):return incomplete('native_client_api_catalog_page_invalid')
        if not isinstance(items,list):return incomplete('native_client_api_catalog_page_invalid')
        observed_count+=len(items);remaining=2000-len(rows)
        if len(items)>remaining:
            if retain_partial:rows.extend(items[:remaining])
            return incomplete('native_client_api_catalog_incomplete')
        rows.extend(items)
        if provider=='anthropic':
            if type(value.get('has_more')) is not bool:return incomplete('native_client_api_catalog_pagination_unknown')
            next_id=value.get('last_id') if value['has_more'] else None
        elif provider=='google':next_id=value.get('nextPageToken')
        else:
            if value.get('has_more') is True or value.get('nextPageToken') or value.get('next_page_token'):
                return incomplete('native_client_api_catalog_pagination_unknown')
            next_id=None
        if next_id is None:
            if provider=='anthropic' and value['has_more'] is not False:
                return incomplete('native_client_api_catalog_cursor_missing')
            return result(True)
        if not isinstance(next_id,str) or not 0<len(next_id)<=512 or next_id in seen:
            return incomplete('native_client_api_catalog_pagination_repeated')
        seen.add(next_id);cursor=next_id
    return incomplete('native_client_api_catalog_pagination_limit')


def approved_model_id(item,provider):
    model=item.get('name' if provider=='google' else 'id') if isinstance(item,dict) else None
    return model if isinstance(model,str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,159}',model) else None


def api_roster_evidence(provider,items,eligible,entries,proof):
    """Raw account visibility is metadata only; keep routing list separate."""
    from collections import Counter
    counts=Counter(model for item in items if (model:=approved_model_id(item,provider)) is not None)
    eligible_exact={model for item in eligible if (model:=approved_model_id(item,provider)) is not None}
    returned={entry['model'] for entry in entries}
    need(returned<=eligible_exact and len(returned)==len(entries)<=500,'native_client_api_catalog_eligible_roster_invalid')
    invalid=len(items)-sum(counts.values());duplicates=sum(n-1 for n in counts.values())
    # Pagination completeness and valid unique-ID coverage are separate
    # observations. Never imply that the capped 500 eligible agent projection
    # is the whole provider's account catalogue.
    issues=[]
    if not proof['complete']:issues.append(proof.get('paginationIssue','native_client_api_catalog_incomplete'))
    if invalid:issues.append('native_client_api_catalog_invalid_model_ids')
    if duplicates:issues.append('native_client_api_catalog_duplicate_model_ids')
    if returned!=eligible_exact:issues.append('native_client_api_catalog_eligible_roster_truncated')
    return {**proof,'pagesComplete':proof['complete'],'complete':not issues,'issues':issues,
            'scope':'rockingest_eligible_text_models' if provider=='openai' else 'provider_model_ids',
            'rawScope':'provider_model_ids','rawModelIds':sorted(counts),'rawUniqueModelCount':len(counts),
            'rawInvalidItemCount':invalid,'rawDuplicateItemCount':duplicates,
            'rawDuplicateModelIds':sorted(model for model,n in counts.items() if n>1),
            'eligibleModelIds':sorted(eligible_exact),'eligibleReturnedModelIds':sorted(returned),
            'eligibleItemCount':len(entries),'eligibleUniqueModelCount':len(eligible_exact)}


def api_catalog(account):
    from climbing_ingest_worker.agent_runtime import load_credential
    from climbing_ingest_worker.agent_catalog import catalog_entries,openai_agent_catalog
    from rockingest_engine.model_roster import enrich_catalog
    import httpx
    provider=account['provider'];need(provider in ('openai','anthropic','google','xai','deepseek','zai','cohere','qwen'),
                                    'native_client_official_api_catalog_unavailable')
    registry=json.loads(Path('/app/providerRegistry.json').read_text())
    key=load_credential(account['credential_file']).get('apiKey','')
    need(bool(key),'native_client_api_catalog_credential_unavailable')
    endpoint=account.get('endpoint') or registry['providers'][provider]['endpoint']
    # Normal registered HTTPS provider endpoint, no redirects or inference.
    from urllib.parse import urlsplit
    parsed=urlsplit(endpoint)
    need(parsed.scheme=='https' and parsed.hostname and not parsed.username and not parsed.password,
         'native_client_official_api_endpoint_refused')
    headers={'Authorization':'Bearer '+key}
    if provider=='anthropic':headers={'x-api-key':key,'anthropic-version':'2023-06-01'}
    if provider=='google':headers={'x-goog-api-key':key}
    with httpx.Client(timeout=20,follow_redirects=False) as client:
        def fetch(cursor):
            params=({'after_id':cursor} if provider=='anthropic' else {'pageToken':cursor}) if cursor else {}
            try:
                with client.stream('GET',endpoint.rstrip('/')+('/v1/models' if provider=='cohere' else '/models'),
                                   headers=headers,params=params) as response:
                    need(response.status_code==200,'native_client_api_catalog_unavailable')
                    raw=bytearray()
                    for chunk in response.iter_bytes():
                        raw.extend(chunk);need(len(raw)<=1024*1024,'native_client_api_catalog_too_large')
                    return bytes(raw)
            except httpx.HTTPError:
                raise ValueError('native_client_api_catalog_page_unavailable') from None
        items,proof=fetch_api_pages(provider,fetch,retain_partial=True)
    eligible=openai_agent_catalog(items) if provider=='openai' else items
    entries=catalog_entries(eligible,google=provider=='google')
    # Preserve all safe raw provider IDs regardless of agent eligibility.
    # Existing runtime enrichment and recommendations use only the returned
    # eligible rows, never the raw metadata roster.
    proof=api_roster_evidence(provider,items,eligible,entries,proof)
    enrich_catalog(provider,{'entries':entries},(account.get('capabilities') or {}).get('modelCatalog'))
    return entries,proof


def catalog(account,role,metadata_only=False):
    from climbing_ingest_worker.agent_catalog import openai_subscription_catalog
    metadata_evidence=None
    if account['access_type']=='subscription' and account['provider']=='openai':
        entries,read_mode,profile_sha=native_quota_live.openai_catalogue(account);source='subscription_client'
    elif account['access_type']=='subscription' and account['provider']=='anthropic':
        concrete,aliases,bound,complete,profile_sha=native_quota_live.claude_catalogue(account)
        if not metadata_only:need(bound and bool(concrete),'native_client_claude_account_unconfirmed')
        return concrete,{'accountRef':account['accountRef'],'provider':'anthropic','accessType':'subscription',
            'source':'claude_control_initialize','checkedAt':datetime.now(timezone.utc).isoformat(),
            'credentialGenerationSha256':f.digest(generation(account)),'profileAccountSha256':profile_sha,
            'catalogSha256':f.digest(concrete),'aliasesSha256':f.digest(aliases),'models':concrete,'aliases':aliases,
            'complete':bound and complete,'concreteIdsAccountBound':bound,
            'accountBinding':'registered_credential_login_confirmed' if bound else 'registered_login_native_control_unmatched'}
    elif account['access_type']=='subscription' and account['provider']=='google' and metadata_only:
        observed=native_quota_live.gemini_catalogue(account);models=observed['models']
        return models,{'accountRef':account['accountRef'],'provider':'google','accessType':'subscription',
                       'source':'gemini_models_list','checkedAt':datetime.now(timezone.utc).isoformat(),
                       'credentialGenerationSha256':f.digest(generation(account)),
                       'catalogSha256':f.digest(models),'models':models,'aliases':observed['aliases'],
                       'metadataEvidence':observed,'complete':False,'accountBinding':observed['accountBinding']}
    elif account['access_type']=='subscription' and account['provider']=='xai' and metadata_only and role=='engine':
        ids=grok_profile_catalog(account);models=[{'model':x} for x in ids]
        return models,{'accountRef':account['accountRef'],'provider':'xai','accessType':'subscription','models':models,
            'source':'grok_models_profile','checkedAt':datetime.now(timezone.utc).isoformat(),'catalogSha256':f.digest(models),
            'complete':False,'accountBinding':'registered_profile_credentials_staged_not_verified'}
    elif account['access_type']=='api' and role=='engine':
        entries,metadata_evidence=api_catalog(account);source='provider_api'
    else:
        # Stock runtime lacks actual authenticated account model lists for
        # non-OpenAI subscriptions. Documentation suggestions are not a
        # fresh account catalogue. Refuse unproven active routes.
        raise ValueError('native_client_account_catalog_unavailable')
    need(isinstance(entries,list) and (0<=len(entries)<=500 if metadata_evidence is not None else 0<len(entries)<=500),'native_client_account_catalog_unavailable')
    fields=('model','displayName','inputModalities','reasoningEfforts','defaultReasoningEffort','family','modelClass',
            'generation','releaseChannel','releasedAt','outputLimit','contextWindow')
    models=[{k:e[k] for k in fields if k in e} for e in entries]
    return entries,{'accountRef':account['accountRef'],'provider':account['provider'],'accessType':account['access_type'],
        'source':source,'checkedAt':datetime.now(timezone.utc).isoformat(),'catalogSha256':f.digest(models),'models':models,
        **({'accountBinding':'registered_credential_login_confirmed','credentialGenerationSha256':f.digest(generation(account)),
            'complete':True,'catalogReadMode':read_mode,'profileAccountSha256':profile_sha} if source=='subscription_client' else {}),
        **({'metadataEvidence':metadata_evidence,'complete':metadata_evidence['complete']} if metadata_evidence else {})}

def native_canary(account,route,role,entries,path,quota_before,default_proof=None):
    from climbing_ingest_worker.agent_runtime import AgentRequest,subscription,strict_json
    from climbing_ingest_worker.codex_environment import disposable_codex_directory,prepare_codex_workspace,codex_child_process_config
    from climbing_ingest_worker.native_reasoning import settings_error
    from PIL import Image,ImageDraw
    actual=next((e for e in entries if e['model']==route['model']),None)
    modalities=actual.get('inputModalities') if actual else None
    # A real resolved Claude ID plus actual supported effort may be probed
    # by the source-free vision canary; no positive modality is fabricated.
    need(actual and ('image' in (modalities or []) or modalities is None and account['provider']=='anthropic') and not settings_error(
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
        metadata=[]
        request=AgentRequest(task='runtime_review',prompt='Read the six-digit code in the attached image. Return only the requested JSON.',
            job_id=attempt,cwd=directory,timeout_seconds=300,max_output_tokens=1024,images=(image,),
            reasoning_settings=route['reasoningSettings'],output_schema=SCHEMA,require_image_inspection=True,client_metadata_observer=metadata.append)
        if role=='engine':
            from rockingest_engine.subscription_client import openai_subscription
            executor=openai_subscription
        else:
            # Actual ordinary automation image's native worker adapter.
            executor=None
        binding=comparison.route_binding(account,route,role,quota_before['profileAccountSha256'])
        _,private_identity=native_quota_live.actual_account(account)
        need(native_quota_live.profile_hash(account['provider'],private_identity)==binding['profileAccountSha256'],
             'native_quota_profile_identity_changed')
        comparison.verify_quota(quota_before,binding,int(time.time()))
        started=datetime.now(timezone.utc).isoformat();quota_sha=f.digest(quota_before)
        save(path/'intent.json',{'routeKey':route['routeKey'],'attemptId':attempt,'imageSha256':image_sha,
                                 'schemaSha256':f.digest(SCHEMA),'checkedAt':started,'quotaBeforeSha256':quota_sha,
                                 **({'defaultEffortObservationSha256':f.digest(default_proof)} if default_proof else {})})
        answer,usage=subscription(local,route['model'],request,executor)
        # The native answer returned to the controller is a settled call
        # even if structured/schema matching rejects its contents.
        try:passed=strict_json(answer)=={'code':code};reason=None if passed else 'vision_code_mismatch'
        except Exception:passed=False;reason='invalid_structured_response'
        try:
            _,after_identity=native_quota_live.actual_account(account)
            need(native_quota_live.profile_hash(account['provider'],after_identity)==binding['profileAccountSha256'],
                 'native_quota_profile_identity_changed')
        except (ValueError,RuntimeError,OSError):
            passed=False;reason='native_profile_identity_unconfirmed_after_response'
        model_echo='not_reported_by_stock_exec'
        if account['provider']!='openai':
            actual_models=set(metadata[0].get('modelUsage',{})) if len(metadata)==1 else set()
            if actual_models=={route['model']}:model_echo='exact_model_reported'
            else:passed=False;reason='native_model_identity_unconfirmed'
        result={**route,'attemptId':attempt,'attemptStartedAt':started,'quotaBefore':quota_before,'quotaBeforeSha256':quota_sha,
                'nativeRequestBinding':{
                'provider':account['provider'],'accessType':'subscription','accountRef':route['accountRef'],
                'model':route['model'],'reasoningSettings':route['reasoningSettings'],'fallbacks':[],
                'stockAdapter':role,'providerModelEcho':model_echo},
                'nativeResponseSha256':sha256(answer.encode()).hexdigest(),
                'imageSha256':image_sha,'schemaSha256':f.digest(SCHEMA),'checkedAt':datetime.now(timezone.utc).isoformat(),
                'passed':passed,'reason':reason}
        if default_proof:
            result.update(defaultEffortObservation=default_proof,defaultEffortObservationSha256=f.digest(default_proof))
        save(path/'receipt.json',result);need(passed,'native_client_vision_schema_canary_failed')
        return result

def canary_observation(account,route,role,entries,path,catalogue,*,require_default=False,expected_default=None):
    from climbing_ingest_worker.agent_runtime import credential_lock
    # The separate qualification lock covers quota+native reservation in
    # this role; the ordinary stock renewal/native locks still apply.
    account_ref=comparison.account_binding(account)
    comparison.shortlist_catalogue(catalogue,account_ref,int(time.time()),model=route['model'])
    expected=catalogue['profileAccountSha256']
    with credential_lock(account['credential_file'],'native-qualification-quota',timeout=5):
        proof=None
        if route['provider']=='openai' and route['reasoningSettings']=={}:
            try:
                proof=native_quota_live.openai_default_effort(account,route,role,catalogue)
                need(expected_default is None or proof['effectiveEffort']==expected_default,'native_client_candidate_default_effort_changed')
                save(path/'default-effort.json',proof)
            except (ValueError,RuntimeError,OSError,subprocess.TimeoutExpired):
                proof=None
                save(path/'default-effort-unavailable.json',{'reason':'native_default_response_unavailable','modelPromptSubmitted':False})
                need(not require_default,'native_client_candidate_default_effort_unavailable')
        before=quota(account,route,role,require_reserve=False,expected_profile=expected);save(path/'quota.json',before)
        comparison.verify_quota(before,comparison.route_binding(account,route,role,expected),int(time.time()))
        if proof:comparison.verify_default_effort(proof,account_ref,route,role,catalogue,int(time.time()),max_age=90)
        result=native_canary(account,route,role,entries,path,before,default_proof=proof)
        # Retain post-call measured evidence independently; depletion is a
        # future deferral, never a second call or erased result.
        try:
            after=quota(account,route,role,require_reserve=False,expected_profile=expected);save(path/'quota-after.json',after)
        except (ValueError,RuntimeError,OSError,subprocess.TimeoutExpired):
            save(path/'quota-after-unavailable.json',{'reason':'native_quota_post_response_unavailable','attemptId':result['attemptId']})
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
            value,receipt=(catalog(a,role,True) if metadata_only else catalog(a,role));entries[a['accountRef']]=(a,value,receipt);catalogs.append(receipt)
        except (ValueError,RuntimeError,OSError,subprocess.TimeoutExpired) as error:
            if not metadata_only:raise
            reason=str(error) if isinstance(error,ValueError) and str(error) in ('native_client_api_catalog_too_large','native_client_api_catalog_incomplete','native_client_api_catalog_page_unavailable','native_client_api_catalog_page_invalid','native_client_api_catalog_pagination_unknown','native_client_api_catalog_cursor_missing','native_client_api_catalog_pagination_repeated','native_client_api_catalog_pagination_limit') else None
            catalog_unavailable.append({'accountRef':a['accountRef'],'provider':a['provider'],'accessType':a['access_type'],
                                        'reason':'account_catalog_unavailable',**({'diagnostic':reason} if reason else {})})
    if metadata_only:
        result={'scopeSha256':scope_sha,'routes':[],'unavailableRoutes':[],'catalogs':catalogs,'catalogsUnavailable':catalog_unavailable,'providerCalls':0}
        if scope.get('quotaPreflight') is True:
            need(role=='engine' and bool(expected) and not catalog_unavailable and set(entries)==account_ids and
                 all(a['access_type']=='subscription' and a['enabled'] is True for a,_,_ in entries.values()),
                 'native_client_quota_preflight_scope_unavailable')
            readings=[]
            for route in expected:
                guard(peer=True);a,_,cat=entries[route['accountRef']]
                profile=cat.get('profileAccountSha256')
                q=quota(a,route,role,require_reserve=False,expected_profile=profile)
                comparison.verify_quota(q,comparison.route_binding(a,route,role,q['profileAccountSha256']),int(time.time()),reserve=False)
                readings.append({'routeKey':route['routeKey'],'quota':q})
            result['quotaReadings']=readings
        return result
    for route in expected:
        guard(peer=True);a,values,cat=entries[route['accountRef']]
        if not any(e['model']==route['model'] for e in values):
            need(cat.get('complete',True) is True,'native_client_incomplete_catalogue_cannot_prove_model_absence')
            unavailable.append({**route,'reason':'model_not_offered'})
            continue
        path=out/route['routeKey']
        if path.exists():
            need((path/'intent.json').is_file() and (path/'receipt.json').is_file(),'native_client_canary_dispatch_unconfirmed')
            prior,_=read(path/'receipt.json')
            need(prior.get('passed') is True and all(prior.get(k)==v for k,v in route.items()),'native_client_canary_previous_refused')
            if 'quotaBefore' in prior:
                q,_=read(path/'quota.json');intent,_=read(path/'intent.json')
                need(q==prior['quotaBefore'] and f.digest(q)==prior['quotaBeforeSha256']==intent['quotaBeforeSha256'],
                     'native_client_previous_quota_receipt_changed')
            if 'defaultEffortObservation' in prior:
                d,_=read(path/'default-effort.json');intent,_=read(path/'intent.json')
                need(d==prior['defaultEffortObservation'] and f.digest(d)==prior['defaultEffortObservationSha256']==intent.get('defaultEffortObservationSha256'),
                     'native_client_previous_default_effort_receipt_changed')
            if scope.get('comparisonDefaultRequired') is True:need('defaultEffortObservation' in prior,'native_client_candidate_default_effort_unavailable')
            routes.append(prior);continue
        path.mkdir(mode=0o700)
        routes.append(canary_observation(a,route,role,values,path,cat,require_default=True,expected_default=scope.get('comparisonDefaultExpected')) if scope.get('comparisonDefaultRequired') is True else canary_observation(a,route,role,values,path,cat))
    def group(r):return (r['provider'],r['model'],f.digest(r['reasoningSettings']),tuple(r['tasks']))
    need({group(r) for r in expected}=={group(r) for r in routes},
         'native_client_assigned_model_without_candidate_canary')
    return {'scopeSha256':scope_sha,'routes':routes,'unavailableRoutes':unavailable,'catalogs':catalogs,'providerCalls':len(routes)}

def provider_network(*,env_path=Path('/etc/topomare/rockingest/direct-releases/current.env'),
                     installed=Path('/usr/local/libexec/topomare-rockingest-restricted-egress'),
                     reviewed=Path('/opt/topomare/rockingest/direct-current/ops/production/restricted-egress-firewall'),
                     execute=subprocess.run,owner_uid=0):
    # Exact current direct-release declaration, reviewed stock controller,
    # and live read-only validation. The agent-class label contract is
    # deliberately different from narrow Codex-only networks.
    env={}
    for line in env_path.read_text().splitlines():
        if not line or line.startswith('#'):continue
        key,sep,value=line.partition('=')
        if sep:env[key]=value
    name=env.get('ROCKINGEST_AGENT_EGRESS_NETWORK')
    need(name=='topomare-rockingest-agent-egress-v1','native_client_reviewed_egress_unavailable')
    st=installed.lstat()
    need(stat.S_ISREG(st.st_mode) and st.st_uid==owner_uid and st.st_mode&0o022==0 and installed.resolve()==installed and
         sha256(installed.read_bytes()).digest()==sha256(reviewed.read_bytes()).digest(),
         'native_client_reviewed_egress_controller_changed')
    validation=execute([str(installed),'validate'],capture_output=True,timeout=40)
    need(validation.returncode==0 and validation.stdout.strip()==b'Rockingest restricted-egress firewall and networks validated.',
         'native_client_reviewed_live_firewall_unvalidated')
    result=execute(['docker','network','inspect','--format','{{json .}}',name],
                          capture_output=True,timeout=12)
    need(result.returncode==0 and 0<len(result.stdout)<=256*1024,'native_client_reviewed_egress_unavailable')
    value=json.loads(result.stdout);labels=value.get('Labels',{})
    need(value['Name']==name and value['Driver']=='bridge' and labels=={
         'topomare.owner':'rockingest','topomare.network-policy':'restricted-egress-v1','topomare.egress-class':'agent'},
         'native_client_reviewed_egress_policy_changed')
    return name


def verify_removed(name):
    deadline=time.monotonic()+15
    while True:
        result=subprocess.run(['docker','container','inspect','--format','{{.Id}}',name],
                              capture_output=True,timeout=5)
        if result.returncode and (b'No such container' in result.stderr or b'No such object' in result.stderr):return
        need(result.returncode==0 and time.monotonic()<deadline,'native_client_canary_peer_cleanup_unconfirmed')
        time.sleep(1)

def isolation_evidence(root,plan_sha,qualification_sha,roles):
    path=root/'isolation-qualification.json';proof,raw=read(path)
    need(proof['contract']=='rockingest.native-client-isolation-qualification.v1' and
         proof['planSha256']==plan_sha and proof['qualificationSha256']==qualification_sha and
         proof['network']=='none' and proof['productionCredentialsMounted'] is False and proof['providerCalls']==0 and
         proof['passed'] is True and set(proof['roles'])==set(roles),
         'native_client_candidate_isolation_unproven')
    for role,value in proof['roles'].items():
        need(value['imageId']==roles[role]['imageId'] and value['reference']==roles[role]['reference'] and
             value['passed'] is True and len(value['checks'])>=10 and all(x['passed'] is True for x in value['checks'].values()),
             'native_client_candidate_isolation_unproven')
    return proof,raw


def stock_mount(src,dst,*,rw=False):
    return ['--mount',f'type=bind,src={src},dst={dst}'+('' if rw else ',readonly')]

def run_role(root,role,image,scope_path,scope,metadata_only=False):
    # Actual host boundary, not merely a child admission preflight. Hold the
    # board and kernel heavy slot until the exact role settles; heartbeat
    # requests a safe pause on new turns when WABP or pressure needs the lane.
    # Never interrupt a paid turn or admit another one after a refused check.
    import update
    import work_lane
    identity=f.digest({'root':str(root),'role':role,'metadata':metadata_only,
                       'scopeSha256':sha256(scope_path.read_bytes()).hexdigest()})
    with update.board(identity,4*3600+300),work_lane.heavy_slot():
        guard()
        last=time.monotonic()
        def heartbeat():
            nonlocal last
            if time.monotonic()-last>=60:
                update.board_heartbeat(identity)
                last=time.monotonic()
        return _run_role(root,role,image,scope_path,scope,metadata_only,heartbeat=heartbeat)

def _run_role(root,role,image,scope_path,scope,metadata_only=False,*,heartbeat=lambda:None):
    role=role.removesuffix('-metadata')
    label=role+('-metadata' if metadata_only else '')
    guard()
    selected={r['accountRef'] for r in scope['assignedRoutes'] if role in r['roles']}
    accounts=[a for a in (scope['registeredAccounts'] if metadata_only else scope['accounts'])
        if role=='engine' or (metadata_only and a['access_type']=='subscription' and a['provider']!='xai') or
        (not metadata_only and a['accountRef'] in selected)]
    if not metadata_only:
        need(all(a['enabled'] and a['access_type']=='subscription' and a['accountRef'] in selected for a in accounts),
             'native_client_inference_credential_scope_changed')
    directories={credential_scope(a):a['access_type']=='subscription' for a in accounts}
    result=root/label;result.mkdir(mode=0o700)
    script=Path(__file__).resolve()
    py='python3' if role=='engine' else '/app/.venv/bin/python'
    name=f'rockingest-client-canary-{root.name[-20:]}-{label}'
    args=['docker','run','--rm','--pull','never','--name',name,
          '--label','de.topomare.task=rockingest-native-client-qualification','--network',provider_network(),'--read-only',
          '--cap-drop','ALL',*[v for cap in ('CHOWN','DAC_OVERRIDE','DAC_READ_SEARCH','SETGID','SETUID','KILL') for v in ('--cap-add',cap)],
          '--security-opt','no-new-privileges','--security-opt','apparmor=unconfined','--security-opt','seccomp=unconfined','--security-opt','systempaths=unconfined','--cgroup-parent','topomare-work-light.slice','--cpu-shares','128',
          '--memory','864m','--memory-swap','864m','--pids-limit','120','--user','0:0',
          '--tmpfs','/tmp:rw,noexec,nosuid,nodev,size=160m,mode=1777','--env','HOME=/tmp/controller','--env','CODEX_CHILD_UID=62010','--env','CODEX_CHILD_GID=62010','--env','PYTHONDONTWRITEBYTECODE=1',
          '--env','PYTHONPATH=/app/engine:/app/adapters:/operator',
          *stock_mount(script,'/operator/route-qualify.py'),*stock_mount(Path(f.__file__).resolve(),'/operator/freeze.py'),
          *[v for helper in ('native_comparison.py','native_quota.py','native_quota_pty.py','native_quota_live.py','gemini_models.py') for v in stock_mount(script.with_name(helper),'/operator/'+helper)],*stock_mount(scope_path,'/scope.json'),*stock_mount(result,'/out',rw=True),
          *stock_mount(Path('/run/topomare/workload-summary'),'/run/topomare/workload-summary')]
    for directory,writable in sorted(directories.items()):args+=stock_mount(directory,str(directory),rw=writable)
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
                try:
                    guard()
                    if not (result/'pause').exists():heartbeat()
                except (OSError,ValueError,KeyError,subprocess.TimeoutExpired):
                    (result/'pause').touch(exist_ok=True)
                if time.monotonic()>deadline:(result/'pause').touch(exist_ok=True)
    verify_removed(name)
    need(proc.returncode==0 and 0<len(stdout)<=512*1024,'native_client_candidate_route_canary_refused')
    value=json.loads(stdout);need(value['scopeSha256']==sha256(scope_path.read_bytes()).hexdigest(),'native_client_route_scope_changed')
    return value

def qualify(root,plan_sha,qualification_sha,roles):
    isolation,isolation_sha=isolation_evidence(root,plan_sha,qualification_sha,roles)
    public,private=assigned(registry())
    need(not public['unavailableConfigured'],'native_client_assigned_profile_uncommissioned_or_unmetered')
    metadata_path=root/'metadata-private.json';save(metadata_path,private)
    result={};metadata={}
    for role in ('engine','automation'):
        value=roles[role];need(f.IMAGE.fullmatch(value['imageId']) and isinstance(value['reference'],str),'native_client_candidate_image_unbound')
        metadata_result=run_role(root,role,value['imageId'],metadata_path,private,metadata_only=True)
        metadata[role]=metadata_result
        selected={r['accountRef'] for r in public['assignedRoutes'] if role in r['roles']}
        # A model-bearing peer never receives API or disabled accounts, even
        # as paths/config records. Their catalog results come from the
        # separately scoped zero-turn metadata peer.
        inference={**public,'assignedRoutes':[r for r in public['assignedRoutes'] if role in r['roles']],
                   'accounts':[a for a in private['accounts'] if a['accountRef'] in selected],
                   'registeredAccounts':[]}
        scoped=root/(role+'-inference-private.json');save(scoped,inference)
        readback=run_role(root,role,value['imageId'],scoped,inference)
        enabled={a['accountRef'] for a in public['enabledAccounts'] if role=='engine' or a['accountRef'] in selected}
        merged={r['accountRef']:r for r in metadata_result['catalogs'] if r['accountRef'] in enabled}
        merged.update({r['accountRef']:r for r in readback['catalogs']})
        need(selected<=set(merged)<=enabled,'native_client_candidate_assigned_account_catalog_incomplete')
        missing=[r for r in metadata_result.get('catalogsUnavailable',[]) if r['accountRef'] in enabled-set(merged)]
        need({r['accountRef'] for r in missing}==enabled-set(merged),'native_client_candidate_metadata_scope_changed')
        result[role]={'imageId':value['imageId'],'reference':value['reference'],**readback,
                      'catalogs':sorted(merged.values(),key=lambda r:r['accountRef']),'catalogsUnavailable':missing}
    save(root/'candidate-registered-metadata.json',metadata)
    latest,_=assigned(registry());need(latest==public,'native_client_assignment_changed_before_promotion')
    return {'contract':CONTRACT,'planSha256':plan_sha,'qualificationSha256':qualification_sha,
        **public,'isolationSha256':isolation_sha,'isolation':isolation,
        'roles':result,'providerCalls':sum(v['providerCalls'] for v in result.values()),
        'paidApiModelCalls':0,'productionWrites':0,'passed':True}


def stronger_candidate(root,base,selected):
    """Canary one NEW exact candidate route before benchmarking it."""
    public,private=assigned(registry())
    need(public['assignmentSha256']==base['assignmentSha256'],'native_client_assignment_changed_before_benchmark')
    old,account=comparison.validate_selection(base,selected,int(time.time()))
    need(old in public['assignedRoutes'] and account in public['enabledAccounts'],'native_client_candidate_selection_unbound')
    new=selected['new']
    route={**new,'roles':old['roles']}
    route={**route,'routeKey':f.digest(route),'tasks':old['tasks']}
    if selected.get('comparisonKind')=='cross_provider_existing_routes':
        need(route['routeKey']==selected['candidateRouteKey'] and route in public['assignedRoutes'],'native_comparison_cross_route_changed')
    need(base.get('isolation',{}).get('passed') is True,'native_client_candidate_isolation_unproven')
    scope={**public,'assignedRoutes':[route],'accounts':[a for a in private['accounts'] if a['accountRef']==new['accountRef']],
           'registeredAccounts':[]}
    if selected.get('comparisonKind')=='cross_provider_existing_routes':
        witness={**scope,'accounts':[a for a in private['accounts'] if a['accountRef'] in (old['accountRef'],new['accountRef'])]}
        need(len(witness['accounts'])==2,'native_comparison_cross_private_roster_changed')
        save(root/'cross-route-private.json',witness)
    if 'defaultEffortBasis' in selected:scope.update(comparisonDefaultRequired=True,comparisonDefaultExpected=selected['defaultEffortBasis']['new'])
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


def settled_refusal(root,plan_sha,qualification_sha):
    # Only exact task-owned output directories, not a broad search. A
    # nonexistent intent means no provider dispatch was admitted by that
    # role. Every admitted call must have its exact returned native digest.
    receipts=[];unknown=[]
    for role in ('engine','automation'):
        directory=root/role
        if directory.is_dir():
            for item in directory.iterdir():
                if not item.is_dir() or not f.SHA.fullmatch(item.name):continue
                intent=item/'intent.json';result=item/'receipt.json'
                if not intent.exists():continue
                if not result.exists():unknown.append({'role':role,'routeKey':item.name});continue
                expected,_=read(intent);actual,raw=read(result)
                if actual.get('attemptId')!=expected.get('attemptId') or actual.get('routeKey')!=item.name or not f.SHA.fullmatch(actual.get('nativeResponseSha256','')):
                    unknown.append({'role':role,'routeKey':item.name});continue
                receipts.append({'role':role,'routeKey':item.name,'attemptId':actual['attemptId'],
                                 'receiptSha256':raw,'passed':actual.get('passed') is True})
        for suffix in (role,role+'-metadata'):
            verify_removed(f'rockingest-client-canary-{root.name[-20:]}-{suffix}')
    if unknown:return None
    value={'contract':'rockingest.native-client-route-refusal.v1','planSha256':plan_sha,'qualificationSha256':qualification_sha,
           'allNativeDispatchSettled':True,'providerCalls':len(receipts),'receipts':receipts,'passed':False}
    save(root/'route-refusal.json',value);return value


def quota_preflight(root,image,expected_assignment):
    # No candidate roles or API credentials mounted; use exactly the live
    # commissioned engine already identified by the ordinary observation.
    live=subprocess.run(['docker','inspect','--format','{{.Image}}','rockingest-engine-1'],capture_output=True,timeout=12)
    need(live.returncode==0 and live.stdout.decode().strip()==image and f.IMAGE.fullmatch(image),
         'native_client_quota_preflight_live_role_changed')
    pub,private=assigned(registry())
    need(pub['assignmentSha256']==expected_assignment and not pub['unavailableConfigured'],
         'native_client_quota_preflight_assignment_changed')
    selected={r['accountRef'] for r in pub['assignedRoutes']}
    roster=[a for a in private['registeredAccounts'] if a['accountRef'] in selected]
    need(len(roster)==len(selected) and all(a['enabled'] and a['access_type']=='subscription' for a in roster),
         'native_client_quota_preflight_scope_unavailable')
    scope={**pub,'accounts':[],'registeredAccounts':roster,'quotaPreflight':True}
    path=root/'quota-preflight-private.json';save(path,scope)
    result=run_role(root,'engine',image,path,scope,metadata_only=True)
    readings=result['quotaReadings'];need(result['providerCalls']==0 and not result['routes'] and
          {r['routeKey'] for r in readings}=={r['routeKey'] for r in pub['assignedRoutes']}
          and len(readings)==len(pub['assignedRoutes']),'native_client_quota_preflight_incomplete')
    for item in readings:
        route=next(r for r in pub['assignedRoutes'] if r['routeKey']==item['routeKey'])
        account=next(a for a in roster if a['accountRef']==route['accountRef']);q=item['quota']
        comparison.verify_quota(q,comparison.route_binding(account,route,'engine',q['profileAccountSha256']),int(time.time()),reserve=False)
    latest,_=assigned(registry());need(latest==pub,'native_client_quota_preflight_assignment_changed')
    value={'contract':'rockingest.native-client-quota-preflight.v1','assignmentSha256':expected_assignment,'imageId':image,
           'providerCalls':0,'paidApiModelCalls':0,'readings':readings,
           'reserveSatisfied':all(r['quota']['reserveSatisfied'] and all(w['resetsAt']>time.time() for w in r['quota']['windows']) for r in readings)}
    save(root/'quota-preflight.json',value);return value

def early_metadata(root,role,plan_sha,role_receipt,role_sha,isolation_path,isolation_sha,source,account_ref):
    # An early per-role metadata probe is zero-turn, not a canary. It uses
    # the same exact isolated role proof later bound by full qualification.
    import isolate
    need(role_receipt==root/(role+'-qualified.json') and isolation_path==root/(role+'-isolation.json'),
         'native_client_early_metadata_scope_changed')
    q=f.read_pin(role_receipt,role_sha,cap=4*1024*1024)
    proof=f.read_pin(isolation_path,isolation_sha,cap=4*1024*1024)
    source,_,versions,source_sha=isolate.source_basis(source)
    need(proof['contract']=='rockingest.native-client-isolation-single-role.v1' and proof['planSha256']==plan_sha and
         proof['roleReceiptSha256']==role_sha and proof['role']==role and proof['productionCredentialsMounted'] is False and
         proof['providerCalls']==0 and proof['passed'] is True,'native_client_early_metadata_isolation_unbound')
    isolate.validate_role_proof(proof['proof'],role,q,source,versions,source_sha)
    public,private=assigned(registry())
    account=next((a for a in private['accounts'] if a['accountRef']==account_ref),None)
    need(account and account['enabled'] and account['access_type']=='subscription','native_client_early_metadata_account_unavailable')
    need(role=='engine' or account['provider']!='xai','native_client_early_metadata_role_mismatch')
    target=root/('early-metadata-'+role+'-'+account_ref);target.mkdir(mode=0o700)
    scope={**public,'accounts':[],'registeredAccounts':[account],'assignedRoutes':[]}
    scope_path=target/'scope-private.json';save(scope_path,scope)
    observed=run_role(target,role,q['imageId'],scope_path,scope,metadata_only=True)
    need(observed['providerCalls']==0 and len(observed['catalogs'])==1 and observed['catalogs'][0]['accountRef']==account_ref,
         'native_client_early_metadata_incomplete')
    value={'contract':'rockingest.native-client-early-role-metadata.v1','planSha256':plan_sha,
           'role':role,'roleReceiptSha256':role_sha,'isolationSha256':isolation_sha,'imageId':q['imageId'],
           'accountRef':account_ref,'catalog':observed['catalogs'][0],'providerCalls':0,'paidApiModelCalls':0}
    save(target/'receipt.json',value);return value


def main():
    p=argparse.ArgumentParser(description=__doc__);subs=p.add_subparsers(dest='action',required=True)
    x=subs.add_parser('peer');x.add_argument('--scope',type=Path,required=True);x.add_argument('--out',type=Path,required=True);x.add_argument('--role',choices=('engine','automation'),required=True);x.add_argument('--metadata-only',action='store_true')
    x=subs.add_parser('host');x.add_argument('--root',type=Path,required=True);x.add_argument('--plan-sha',required=True)
    x.add_argument('--qualification',type=Path,required=True);x.add_argument('--qualification-sha',required=True)
    x=subs.add_parser('early-metadata');x.add_argument('--root',type=Path,required=True);x.add_argument('--role',choices=('engine','automation'),required=True)
    x.add_argument('--plan-sha',required=True);x.add_argument('--role-receipt',type=Path,required=True);x.add_argument('--role-receipt-sha',required=True)
    x.add_argument('--isolation',type=Path,required=True);x.add_argument('--isolation-sha',required=True);x.add_argument('--source',type=Path,required=True);x.add_argument('--account-ref',required=True)
    x=subs.add_parser('quota-preflight');x.add_argument('--root',type=Path,required=True);x.add_argument('--image',required=True);x.add_argument('--assignment-sha',required=True)
    a=p.parse_args()
    if a.action=='quota-preflight':
        need(os.geteuid()==0,'native_client_route_host_root_required')
        value=quota_preflight(a.root,a.image,a.assignment_sha)
    elif a.action=='early-metadata':
        need(os.geteuid()==0,'native_client_route_host_root_required')
        value=early_metadata(a.root,a.role,a.plan_sha,a.role_receipt,a.role_receipt_sha,a.isolation,a.isolation_sha,a.source,a.account_ref)
    elif a.action=='peer':value=peer(a.scope,a.out,a.role,a.metadata_only)
    else:
        need(os.geteuid()==0,'native_client_route_host_root_required')
        qualification,digest=read(a.qualification);need(digest==a.qualification_sha and
            qualification['planSha256']==a.plan_sha,'native_client_packaging_qualification_changed')
        try:value=qualify(a.root,a.plan_sha,a.qualification_sha,qualification['roles'])
        except Exception:
            try:settled_refusal(a.root,a.plan_sha,a.qualification_sha)
            except Exception:pass
            raise
        save(a.root/'route-qualification.json',value)
    print(json.dumps(value,sort_keys=True))
if __name__=='__main__':main()
