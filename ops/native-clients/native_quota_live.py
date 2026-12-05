"""Stock account-scoped no-turn quota/catalogue transport.

Only called in the existing native role peer with exact admitted private
account scope and current native-client pins. No model prompt, API fallback,
resets or enrolment. Private auth and terminal bytes never enter output.
"""
from __future__ import annotations
from contextlib import contextmanager
from pathlib import Path
from datetime import datetime,timezone
import json,os,re,shutil,stat,subprocess,time
from uuid import uuid4
import native_comparison as c
from native_quota_pty import launch_in_stock_profile
from gemini_models import native_model_list_argv,oauth_profile_settings,parse_model_options

ACCOUNT_ROOT=Path('/etc/topomare/rockingest/secrets/agent-connections')
PINS=Path('/app/native-client-pins.json')
CMD={'openai':'codex','anthropic':'claude','google':'gemini','xai':'grok'}

def credential_scope(account):
    p=Path(account['credential_file']);s=p.lstat()
    c.need(p.parent.parent==ACCOUNT_ROOT and p.resolve()==p and stat.S_ISREG(s.st_mode) and s.st_uid==0 and
           s.st_nlink==1 and stat.S_IMODE(s.st_mode)==0o400,'native_quota_credential_scope_changed')
    d=p.parent.lstat();c.need(stat.S_ISDIR(d.st_mode) and d.st_uid==0 and not d.st_mode&0o077,'native_quota_credential_directory_changed')
    return p

def actual_account(account):
    from climbing_ingest_worker.agent_runtime import load_credential,credential_account
    credential_scope(account)
    credential=load_credential(account['credential_file'])
    c.need(not any(credential.get(k) for k in ('apiKey','OPENAI_API_KEY','ANTHROPIC_API_KEY','GEMINI_API_KEY','XAI_API_KEY')),
           'native_quota_api_credential_refused')
    identity=credential_account(account['provider'],credential)
    c.need(isinstance(identity,str) and bool(identity),'native_quota_credential_identity_unavailable')
    return credential,identity

def profile_hash(provider,identity):return c.digest([provider,identity])

def openai_observe(account,read,*,return_profile=False):
    """Official isolated Codex profile, stable commissioned identity on both sides."""
    _,identity=actual_account(account)
    result=read(account['credential_file'])
    _,after=actual_account(account)
    c.need(after==identity,'native_quota_credential_account_changed')
    return (result,profile_hash('openai',identity)) if return_profile else result

def pinned_version(provider):
    raw=PINS.read_bytes();m=json.loads(raw)
    c.need(m.get('contract')=='rockingest.native-client-pins.v1' and len(raw)<=128*1024,'native_quota_installed_pins_unavailable')
    rows=[p for p in m['providers'] if p['provider']==provider and p['command']==CMD.get(provider)]
    c.need(len(rows)==1 and re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+',rows[0]['version']),'native_quota_installed_client_pin_unavailable')
    return rows[0]['version']

def metadata_process(profile,args,*,input=None,timeout=35,maxbytes=256*1024):
    """Fixed native metadata command in admitted child profile."""
    # output is consumed in memory only; malformed/oversized result holds.
    from climbing_ingest_worker.codex_environment import require_child_uid_reaped
    from climbing_ingest_worker.agent_runtime import bounded_communicate
    process=None
    try:
        process=subprocess.Popen([profile['executable'],*args],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
            start_new_session=True,cwd=profile['workspace'],**{**profile['kwargs'],'env':profile['environment']})
        out,err=bounded_communicate(process,(input or b'').decode('utf-8'),timeout)
        raw=out.encode('utf-8')
        c.need(process.returncode==0 and 0<len(raw)<=maxbytes and len(err.encode('utf-8'))<=maxbytes,
               'native_quota_metadata_unavailable')
        return raw
    finally:
        if process is not None and process.poll() is None:
            import signal
            try:os.killpg(process.pid,signal.SIGKILL)
            except ProcessLookupError:pass
            process.wait(timeout=5)
        require_child_uid_reaped(profile['child'])

@contextmanager
def stock_profile(account):
    """Reuse ordinary stock credential locks, child UID and renewal boundary."""
    from climbing_ingest_worker.agent_runtime import subscription_slot,native_client_slot,synchronize_subscription_cache,canonical
    from climbing_ingest_worker.codex_environment import disposable_codex_directory,codex_child_process_config,codex_popen_kwargs,require_child_uid_reaped
    provider=account['provider'];c.need(provider in CMD and account['access_type']=='subscription','native_quota_profile_unsupported')
    source=credential_scope(account);child=codex_child_process_config()
    with subscription_slot(account),native_client_slot(),disposable_codex_directory(prefix='native-quota-') as d:
        credential,identity=actual_account(account)
        d.chmod(0o711);home=d/'home';home.mkdir(mode=0o700)
        workspace=d/'workspace';workspace.mkdir(mode=0o555)
        temp=d/'temp';temp.mkdir(mode=0o700);os.chown(temp,child.uid,child.gid)
        env={**child.environment,'HOME':str(home),'TMPDIR':str(temp),'TMP':str(temp),'TEMP':str(temp),
             'NO_BROWSER':'true','CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC':'1','DISABLE_AUTOUPDATER':'1',
             'GEMINI_TELEMETRY_ENABLED':'false','GEMINI_TELEMETRY_LOG_PROMPTS':'false',
             'TERM':'xterm-256color','TZ':'UTC','LANG':'C.UTF-8','LC_ALL':'C.UTF-8'}
        # Never inherit provider API keys, config overrides or an unrelated login.
        for k in ('OPENAI_API_KEY','ANTHROPIC_API_KEY','ANTHROPIC_AUTH_TOKEN','GEMINI_API_KEY','GOOGLE_API_KEY','XAI_API_KEY',
                  'GOOGLE_APPLICATION_CREDENTIALS','GOOGLE_CLOUD_PROJECT','GOOGLE_CLOUD_PROJECT_ID','CODEX_HOME',
                  'CLAUDE_CONFIG_DIR','GEMINI_CLI_HOME','XDG_CONFIG_HOME','XDG_CACHE_HOME','XDG_DATA_HOME',
                  'LD_PRELOAD','LD_LIBRARY_PATH','NODE_OPTIONS'):
            env.pop(k,None)
        if provider=='anthropic':
            cache=home/'.claude';auth=cache/'.credentials.json';cache.mkdir(mode=0o700)
            config=home/'.claude.json';config.write_text('{"hasCompletedOnboarding":true}');config.chmod(0o600)
            os.chown(config,child.uid,child.gid)
        elif provider=='google':
            cache=home/'.gemini';auth=cache/'oauth_creds.json';cache.mkdir(mode=0o700)
            config=cache/'settings.json';config.write_bytes(canonical(oauth_profile_settings()));config.chmod(0o600)
            policies=cache/'policies';policies.mkdir(mode=0o700)
            policy=policies/'native-quota.toml';policy.write_text('[[rule]]\ntoolName="*"\ndecision="deny"\npriority=999\n');policy.chmod(0o400)
            for path in (config,policies,policy):os.chown(path,child.uid,child.gid)
        else:
            cache=home/'.grok';auth=cache/'auth.json';cache.mkdir(mode=0o700)
            config=cache/'config.toml';config.write_text('[cli]\nauto_update = false\n[features]\ntelemetry = "off"\n[permission]\ndeny = ["Read","Bash","Write","Edit","search_tool","use_tool"]\n')
            config.chmod(0o600);os.chown(config,child.uid,child.gid);env.update(GROK_HOME=str(cache),GROK_DISABLE_AUTOUPDATER='1',GROK_EXTERNAL_OTEL='false')
        auth.write_bytes(canonical(credential));auth.chmod(0o600)
        for f in (auth,cache,home):os.chown(f,child.uid,child.gid)
        path=shutil.which(CMD[provider],path=env.get('PATH'))
        c.need(path and Path(path).is_absolute() and Path(path).name==CMD[provider],'native_quota_installed_client_unavailable')
        profile={'provider':provider,'child':child,'kwargs':codex_popen_kwargs(child),'environment':env,
                 'workspace':workspace,'executable':path,'version':pinned_version(provider)}
        try:
            version=metadata_process(profile,['--version'],timeout=15,maxbytes=4096).decode('utf-8').strip()
            c.need(re.search(r'(?<![\d.])'+re.escape(profile['version'])+r'(?![\d.])',version),'native_quota_installed_client_version_changed')
            # The private identity is in-memory only and cannot enter a receipt.
            yield profile,credential,identity
        finally:
            require_child_uid_reaped(child)
            synchronize_subscription_cache(account,credential,auth)
            _,after=actual_account(account)
            c.need(after==identity,'native_quota_credential_account_changed')

def claude_control(profile,credential,stable):
    """Native OAuth auth status + initialize, same private disposable profile."""
    status=json.loads(metadata_process(profile,['auth','status'],timeout=25,maxbytes=65536))
    c.need(status.get('loggedIn') is True and str(status.get('authMethod','')).lower() in ('claude.ai','oauth','claude.ai oauth'),
           'native_client_claude_login_unconfirmed')
    request=str(uuid4())
    raw=metadata_process(profile,['-p','--input-format','stream-json','--output-format','stream-json',
        '--verbose','--no-session-persistence','--tools','','--strict-mcp-config','--mcp-config','{"mcpServers":{}}',
        '--setting-sources',''],input=c.canonical({'type':'control_request','request_id':request,'request':{'subtype':'initialize'}})+b'\n')
    rows=[json.loads(line) for line in raw.splitlines() if line.strip()]
    c.need(all(x.get('type')=='control_response' or x.get('type')=='system' and x.get('subtype')=='ui_invalidate' for x in rows),
           'native_client_claude_unexpected_model_turn')
    responses=[x['response']['response'] for x in rows if x.get('type')=='control_response' and
               x.get('response',{}).get('request_id')==request and x['response'].get('subtype')=='success']
    c.need(len(responses)==1 and isinstance(responses[0].get('account'),dict),'native_client_claude_account_unconfirmed')
    observed=responses[0]['account']
    common={k:status.get(k) for k in ('accountUuid','email') if isinstance(status.get(k),str) and status[k] and status[k]==observed.get(k)}
    # Only the same commissioned credential identity/profile is admitted.
    # Native account echoes from another provider profile do not authorize.
    credentials={stable}
    oauth=credential.get('claudeAiOauth') or {}
    for key in ('accountUuid','email'):
        for source in (credential,oauth):
            if isinstance(source.get(key),str) and source[key]:credentials.add(source[key])
    exact=bool(common and any(v in credentials for v in common.values()))
    # Some native status responses expose email while credential stores only
    # stable UUID; the initialize account may expose the same UUID directly.
    if common and stable==observed.get('accountUuid'):exact=True
    return responses[0]['models'],exact

def claude_concrete(models):
    c.need(isinstance(models,list) and 0<len(models)<=64,'native_client_claude_aliases_unavailable')
    aliases=[];concrete={};conflicts=set()
    for row in models:
        alias=row.get('value') or row.get('id') or row.get('model')
        label=row.get('displayName') or row.get('label') or alias
        c.need(isinstance(alias,str) and re.fullmatch(r'[A-Za-z0-9._-]{1,80}',alias) and isinstance(label,str) and 0<len(label)<=120,
               'native_client_claude_alias_invalid')
        resolved=row.get('resolvedModel');efforts=row.get('supportedEffortLevels') or []
        c.need(isinstance(efforts,list) and len(efforts)<=12 and len(set(efforts))==len(efforts) and all(isinstance(x,str) and re.fullmatch(r'[A-Za-z0-9_-]{1,40}',x) for x in efforts),
               'native_client_claude_model_effort_invalid')
        model=resolved if isinstance(resolved,str) and re.fullmatch(r'claude-[A-Za-z0-9._-]{1,120}',resolved) else None
        aliases.append({'alias':alias,'label':label,'resolvedModel':model,'reasoningEfforts':efforts})
        if not model:continue
        entry={'model':model,'reasoningEfforts':efforts}
        modalities=row.get('inputModalities')
        if isinstance(modalities,list) and len(set(modalities))==len(modalities) and all(x in ('text','image','audio','video') for x in modalities):
            entry['inputModalities']=modalities
        if model in concrete and concrete[model]!=entry:conflicts.add(model)
        else:concrete[model]=entry
    c.need(len({v['alias'] for v in aliases})==len(aliases),'native_client_claude_alias_duplicate')
    return [v for k,v in sorted(concrete.items()) if k not in conflicts],aliases,conflicts

def claude_catalogue(account):
    with stock_profile(account) as (profile,credential,identity):
        rows,bound=claude_control(profile,credential,identity)
        models,aliases,conflicts=claude_concrete(rows)
    return models,aliases,bound,not conflicts and all(v['resolvedModel'] for v in aliases),profile_hash('anthropic',identity)

def gemini_catalogue(account):
    with stock_profile(account) as (profile,_,__):
        data=metadata_process(profile,native_model_list_argv(profile['executable'])[1:])
        return parse_model_options(data)

def read_bound_quota(account,route,role,*,require_reserve=True,expected_profile=None,now=time.time):
    provider=c.account_binding(account)['provider']
    expected_profile=expected_profile or account.get('capabilities',{}).get('nativeComparisonProfileSha256')
    if provider=='openai':
        from climbing_ingest_worker.agent_catalog import openai_subscription_rate_limits
        raw,profile=openai_observe(account,openai_subscription_rate_limits,return_profile=True);at=int(now())
        c.need(expected_profile is None or expected_profile==profile,'native_quota_profile_identity_changed')
        bind=c.route_binding(account,route,role,profile)
        receipt=c.normalized_receipt(bind,'official-account-rateLimits-read',c.normalize_openai(raw,at),at)
    elif provider=='anthropic':
        with stock_profile(account) as (profile,credential,identity):
            actual_profile=profile_hash(provider,identity)
            c.need(expected_profile is None or actual_profile==expected_profile,'native_quota_profile_identity_changed')
            bind=c.route_binding(account,route,role,actual_profile)
            _,bound=claude_control(profile,credential,identity)
            c.need(bound,'native_client_claude_account_unconfirmed')
            result=launch_in_stock_profile(provider,executable=profile['executable'],version=profile['version'],workspace=profile['workspace'],
                environment=profile['environment'],child_kwargs=profile['kwargs'],complete_claude=True)
            # The actual no-user-turn complete native Usage tab must present
            # both plan windows and all visible model-specific windows; a
            # glimpse, loading screen or partial tab is not a reserve proof.
            c.need(result['modelPromptSubmitted'] is False and result.get('completeVisibleUsageTab') is True,
                   'native_client_claude_usage_coverage_unproven')
            at=result['observedAt']
            windows=[{'bucket':'claude-plan','window':v['window'],'usedPercent':v['usedPercentUpperBound'],
                      'resetsAt':v['resetsAtLowerBound'],'windowDurationMins':None} for v in result['windows']]
        receipt=c.normalized_receipt(bind,'native-claude-usage',windows,at)
    else:
        # Gemini's current native UI collapses underlying windows by tier;
        # xAI's model-options/account identity is not independently bound.
        # Keep observations visible, never authorize a call from them.
        raise ValueError('native_client_'+provider+'_quota_or_account_binding_unqualified')
    c.verify_quota(receipt,bind,int(now()),reserve=require_reserve)
    return receipt

def isolated_openai_rpc(account,visitor):
    """Bounded stock metadata-only app-server in the exact staged account."""
    import selectors,signal
    from climbing_ingest_worker.agent_runtime import openai_renewal_lease,native_client_slot
    from climbing_ingest_worker.codex_environment import (codex_child_process_config,codex_popen_kwargs,
        disposable_codex_directory,stage_codex_home,synchronize_refreshed_codex_auth,require_child_uid_reaped)
    credential_scope(account);_,identity=actual_account(account)
    with openai_renewal_lease(account['credential_file']),native_client_slot(),disposable_codex_directory(prefix='strict-native-catalog-') as root:
        root.chmod(0o711);child=codex_child_process_config()
        env=stage_codex_home(child,root/'runtime',canonical_auth_path=Path(account['credential_file']))
        p=subprocess.Popen(['codex','app-server','--listen','stdio://'],cwd=root,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,start_new_session=True,**{**codex_popen_kwargs(child),'env':env})
        s=selectors.DefaultSelector();s.register(p.stdout,selectors.EVENT_READ);s.register(p.stderr,selectors.EVENT_READ)
        pending=b'';total=0;deadline=time.monotonic()+35
        def send(message):
            p.stdin.write(c.canonical(message)+b'\n');p.stdin.flush()
        def rpc(id,method,params=None):
            nonlocal pending,total
            c.need(method in ('initialize','model/list','thread/start'),'native_client_metadata_rpc_not_allowed')
            send({'id':id,'method':method,**({'params':params} if params is not None else {})})
            while time.monotonic()<deadline:
                while b'\n' in pending:
                    line,pending=pending.split(b'\n',1)
                    value=json.loads(line)
                    c.need(value.get('method') not in ('turn/started','turn/completed','item/started','item/completed'),
                           'native_client_metadata_unexpected_model_turn')
                    if value.get('id')!=id:continue
                    c.need('error' not in value and isinstance(value.get('result'),dict),'native_client_openai_catalogue_rpc_refused')
                    return value['result']
                for selector,_ in s.select(max(0,min(.5,deadline-time.monotonic()))):
                    chunk=os.read(selector.fileobj.fileno(),65536)
                    if not chunk:
                        s.unregister(selector.fileobj)
                        c.need(selector.fileobj is not p.stdout,'native_client_openai_catalogue_rpc_closed')
                        continue
                    total+=len(chunk);c.need(total<=2*1024*1024,'native_client_openai_catalogue_rpc_bound')
                    if selector.fileobj is p.stdout:pending+=chunk
            raise ValueError('native_client_openai_catalogue_rpc_timeout')
        try:
            rpc(1,'initialize',{'clientInfo':{'name':'rockingest','title':'Rockingest','version':'1.0'}})
            send({'method':'initialized','params':{}})
            result=visitor(rpc,root)
        finally:
            try:
                if p.poll() is None:
                    os.killpg(p.pid,signal.SIGTERM)
                    try:p.wait(timeout=3)
                    except subprocess.TimeoutExpired:os.killpg(p.pid,signal.SIGKILL);p.wait(timeout=3)
                require_child_uid_reaped(child);synchronize_refreshed_codex_auth(env,child)
            finally:
                s.close()
                for stream in (p.stdin,p.stdout,p.stderr):stream.close()
    _,after=actual_account(account);c.need(after==identity,'native_quota_credential_account_changed')
    return result,profile_hash('openai',identity)


def old_runtime_openai_catalogue(account):
    """Complete actual native model/list on older stock runtime."""
    from climbing_ingest_worker.agent_catalog import catalog_entries
    def visit(rpc,root):
        items=[];cursor=None;seen=set()
        for page in range(5):
            value=rpc(page+2,'model/list',{'limit':100,'includeHidden':False,'cursor':cursor})
            data=value.get('data');c.need(isinstance(data,list) and len(items)+len(data)<=500,'native_client_openai_catalogue_page_bound')
            items.extend(data);cursor=value.get('nextCursor')
            if cursor is None:break
            c.need(isinstance(cursor,str) and 0<len(cursor)<=2048 and cursor not in seen,'native_client_openai_catalogue_cursor_invalid');seen.add(cursor)
        entries=catalog_entries(items,codex=True)
        c.need(cursor is None and 0<len(entries)==len(items)<=500,'native_client_openai_catalogue_incomplete')
        return entries
    return isolated_openai_rpc(account,visit)


def default_response_projection(result,model,version):
    # Pinned official v0.174 ThreadStartResponse carries *configured
    # session*, not per-turn telemetry. A null result is not a fallback.
    thread=result.get('thread',{})
    effective=result.get('reasoningEffort')
    c.need(result.get('model')==model and result.get('modelProvider')=='openai' and
           isinstance(effective,str) and bool(effective) and result.get('approvalPolicy')=='never' and
           thread.get('ephemeral') is True and thread.get('turns')==[] and thread.get('cliVersion')==version and
           thread.get('path') is None and thread.get('forkedFromId') is None and thread.get('parentThreadId') is None and
           thread.get('model') in (None,model) and thread.get('modelProvider')=='openai' and
           thread.get('reasoningEffort') in (None,effective),'native_client_default_effort_response_unavailable')
    return {'model':model,'modelProvider':'openai','reasoningEffort':effective,'ephemeral':True,
            'turnCount':0,'approvalPolicy':'never','cliVersion':version}


def openai_default_effort(account,route,role,catalogue):
    c.need(route['provider']=='openai' and route['reasoningSettings']=={},'native_client_default_effort_route_unbound')
    public=c.account_binding(account)
    entry=c.shortlist_catalogue(catalogue,public,int(time.time()),model=route['model'])
    effective=c.model_effort(entry,'openai',{},explicit=True)
    version=pinned_version('openai')
    def visit(rpc,root):
        # Same staged auth, no user config or requested effort override;
        # open an ephemeral read-only thread and NEVER send turn/start.
        result=rpc(2,'thread/start',{'model':route['model'],'modelProvider':'openai','cwd':str(root),
            'ephemeral':True,'approvalPolicy':'never','sandbox':'read-only','config':{
                'forced_login_method':'chatgpt','allow_login_shell':False,'features.shell_snapshot':False}})
        return default_response_projection(result,route['model'],version)
    response,profile=isolated_openai_rpc(account,visit)
    c.need(profile==catalogue['profileAccountSha256'] and response['reasoningEffort']==effective,
           'native_client_default_effort_catalogue_response_mismatch')
    now=int(time.time())
    proof={'contract':'rockingest.native-default-effort-observation.v1',**c.route_binding(account,route,role,profile),
        'source':'official-ephemeral-thread-start','catalogSha256':catalogue['catalogSha256'],'effectiveEffort':effective,
        'request':c.default_request(route),
        'response':response,'responseSha256':c.digest(response),'observedAt':now,'configuredSessionOnly':True,
        'modelPromptSubmitted':False,'providerCalls':0}
    c.verify_default_effort(proof,public,route,role,catalogue,now)
    return proof


def openai_catalogue(account):
    """Capability detection avoids claiming newer runtime code on old roles."""
    import inspect
    from climbing_ingest_worker.agent_catalog import openai_subscription_catalog
    if 'require_complete' in inspect.signature(openai_subscription_catalog).parameters:
        entries,profile=openai_observe(account,lambda path:openai_subscription_catalog(path,require_complete=True),return_profile=True)
        return entries,'stock_complete_catalogue',profile
    entries,profile=old_runtime_openai_catalogue(account)
    return entries,'isolated_native_complete_model_list',profile
