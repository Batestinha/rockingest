"""Pure native-client update decisions and credential-free local observations.

The daily operator owns collection, guarded build/qualification and normal
release. This module neither installs nor launches provider model calls.
"""
import argparse
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import urllib.parse
import urllib.request
from tempfile import TemporaryDirectory
from uuid import UUID

PINS='rockingest.native-client-pins.v1'
OBS='rockingest.native-client-observations.v1'
OFFICIAL='rockingest.official-provider-cli-release-resolution.v1'
OFFICIAL_LINUX='rockingest.official-cli-linux-distributions.v1'
STATE='rockingest.native-client-drift-state.v1'
DECISION='rockingest.native-client-drift-decision.v1'
FREEZE='rockingest.native-client-release-freeze.v1'
GATE='rockingest.native-client-candidate-qualification.v1'
AUTH='rockingest.native-client-qualification-authority.v1'
COMPARISON='rockingest.native-client-fixed-benchmark.v1'
ISOLATION='rockingest.native-client-isolation.v1'
CANARY='rockingest.native-client-commissioning.v1'
PROVIDERS={'openai':('@openai/codex','codex'),'anthropic':('@anthropic-ai/claude-code','claude'),
           'google':('@google/gemini-cli','gemini'),'xai':('@xai-official/grok','grok')}
ROLES={'engine':tuple(PROVIDERS),'auto_patch':('openai','anthropic','google')}
OPTIONAL={'openai':('@openai/codex-linux-x64',),'anthropic':('@anthropic-ai/claude-code-linux-x64','@anthropic-ai/claude-code-linux-x64-musl'),
          'google':('@lydell/node-pty-linux-x64',),'xai':('@xai-official/grok-linux-x64',)}
REQUIRED_ISOLATION_CHECKS=frozenset((
    'test_child_environment_is_an_exact_runtime_allowlist','test_child_identity_must_be_positive_and_distinct',
    'test_review_argv_uses_strict_read_only_profile_with_auth_and_network_denied',
    'test_auth_validation_rejects_symlinks_ownership_modes_links_size_and_malformed_caches',
    'test_permission_profile_denies_recursive_tool_reads_of_codex_home',
    'test_distinct_child_cannot_read_controller_file_or_parent_proc_environment',
    'test_uid_reaper_stops_and_kills_every_matching_non_zombie_process',
    'test_refresh_is_atomic_account_bound_and_preserves_concurrent_refresh',
))
HEX=re.compile(r'[a-f0-9]{64}\Z');OID=re.compile(r'[a-f0-9]{40}\Z');IMAGE=re.compile(r'sha256:[a-f0-9]{64}\Z')
ACCOUNT=re.compile(r'[a-f0-9]{12,64}\Z')
VERSION=re.compile(r'(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)\Z')
SAFE_MODEL=re.compile(r'[A-Za-z0-9._:/-]{1,160}\Z')
SAFE_KEY=re.compile(r'[A-Za-z0-9._:/-]{1,160}\Z')
FRESH=timedelta(hours=30)
CANARY_FRESH=timedelta(hours=24)
MAX_JSON=12*1024**2


def need(ok,reason):
    if not ok:raise ValueError(reason)
def matches(pattern,value):return isinstance(value,str) and bool(pattern.fullmatch(value))
def fields(value,names):return isinstance(value,dict) and set(value)==set(names.split())
def stamp(value):
    need(isinstance(value,str),'observation_timestamp_invalid')
    try:t=datetime.fromisoformat(value.replace('Z','+00:00'))
    except ValueError:raise ValueError('observation_timestamp_invalid') from None
    need(t.tzinfo is not None and t.utcoffset()==timedelta(0),'observation_timestamp_not_utc')
    return t.astimezone(timezone.utc)
def iso(time):return time.isoformat().replace('+00:00','Z')
def fresh(value,now,limit=FRESH):
    t=stamp(value)
    return now-t<=limit and t<=now+timedelta(minutes=3)
def version(value):
    need(matches(VERSION,value),'native_stable_version_invalid')
    return tuple(map(int,value.split('.')))
def digest(raw):return sha256(raw).hexdigest()
def encode(value):return (json.dumps(value,sort_keys=True,indent=2)+'\n').encode()
def raw_json(path,cap=MAX_JSON):
    path=Path(path);st=path.lstat()
    need(stat.S_ISREG(st.st_mode) and 0<st.st_size<=cap and path.resolve()==path.absolute(),'native_observation_file_refused')
    raw=path.read_bytes()
    def unique(pairs):
        value=dict(pairs);need(len(value)==len(pairs),'native_observation_duplicate_key');return value
    return json.loads(raw,object_pairs_hook=unique,parse_constant=lambda _: (_ for _ in ()).throw(ValueError('native_observation_nonfinite'))),digest(raw)
def release(row,*,platform=False):
    package=row.get('package');v=row.get('version')
    need(isinstance(package,str) and re.fullmatch(r'@[a-z0-9-]+/[a-z0-9-]+',package) and
        (matches(VERSION,v) or platform and isinstance(v,str) and re.fullmatch(r'\d+\.\d+\.\d+-linux-x64',v)) and
        row.get('tarball')==f'https://registry.npmjs.org/{package}/-/{package.split("/")[-1]}-{v}.tgz' and
        isinstance(row.get('integrity'),str) and re.fullmatch(r'sha512-[A-Za-z0-9+/]{86}==',row['integrity']) and
        matches(OID,row.get('shasum')) and matches(HEX,row.get('metadataSha256')) and
        type(row.get('unpackedBytes')) is int and 0<row['unpackedBytes']<=800*1024**2,
        'native_official_release_invalid')
    return row
def provider_pins(value):
    need(value.get('contract')==PINS and value.get('registry')=='https://registry.npmjs.org' and value.get('platform')=='linux-x64-glibc' and
         matches(HEX,value.get('officialLatestReceiptSha256')) and matches(HEX,value.get('officialLinuxReceiptSha256')) and
         isinstance(value.get('providers'),list) and len(value['providers'])==4,'native_pins_invalid')
    result={}
    for row in value['providers']:
        p=row.get('provider');need(p in PROVIDERS and p not in result,'native_provider_roster_changed')
        package,command=PROVIDERS[p]
        need((row.get('package'),row.get('command'))==(package,command) and row.get('roles')==(['engine'] if p=='xai' else ['engine','auto_patch']) and
             isinstance(row.get('bin'),str) and bool(re.fullmatch(r'[\w./-]+',row['bin'])) and not row['bin'].startswith('/') and '..' not in row['bin'].split('/'),
             'native_provider_pin_invalid')
        release(row)
        native=row.get('linuxX64');need(isinstance(native,list) and sorted(x['alias'] for x in native)==sorted(OPTIONAL[p]),'native_platform_roster_changed')
        for x in native:release(x,platform=True)
        runtime=row.get('runtimeDependencies')
        deps=['@lydell/node-pty'] if p=='google' else ['@iarna/toml'] if p=='xai' else []
        need(isinstance(runtime,list) and [x.get('package') for x in runtime]==deps and
             matches(HEX,row.get('exactVersionMetadataSha256')) and row.get('postinstall')=={'anthropic':'node install.cjs','xai':'node bin/postinstall.js'}.get(p)
             and row.get('omittedOptional')==(['@github/keytar','node-pty'] if p=='google' else []),'native_runtime_dependency_roster_changed')
        for x in runtime:
            release(x)
            need(x['kind']==('regular' if p=='xai' else 'optional_wrapper') and isinstance(x.get('requested'),str),'native_runtime_dependency_pin_invalid')
            if x['kind']=='optional_wrapper':need(x['requested']==x['version'],'native_runtime_dependency_pin_invalid')
            else:
                need(x['requested'].startswith('^') and version(x['version'])[0]==version(x['requested'][1:])[0] and
                     version(x['version'])>=version(x['requested'][1:]),'native_runtime_dependency_pin_invalid')
        result[p]=row
    need(tuple(result)==tuple(PROVIDERS),'native_provider_roster_changed')
    return result
def official_releases(value,now):
    need(value.get('contract')==OFFICIAL and value.get('tag')=='latest' and value.get('registry')=='https://registry.npmjs.org' and
        fresh(value.get('observedAt'),now) and isinstance(value.get('releases'),list) and len(value['releases'])==4,
        'official_latest_observation_unavailable')
    result={}
    for row in value['releases']:
        release(row)
        p=next((p for p,(package,_) in PROVIDERS.items() if package==row['package']),None)
        need(p is not None and p not in result and isinstance(row.get('bin'),dict) and
             isinstance(row['bin'].get(PROVIDERS[p][1]),str) and isinstance(row.get('optionalDependencies'),dict),
             'official_latest_roster_changed')
        result[p]=row
    return result
def package_identity(row):
    return {k:row[k] for k in ('package','version','tarball','integrity','shasum')}
def immutable_provider(row):
    return {**package_identity(row),'bin':row['bin'],
            'linuxX64':sorted(({**package_identity(x),'alias':x['alias'],'libc':x['libc']} for x in row['linuxX64']),key=lambda x:x['alias']),
            'runtimeDependencies':sorted(({**package_identity(x),'kind':x['kind'],'requested':x['requested']} for x in row.get('runtimeDependencies',[])),key=lambda x:x['package']),
            'postinstall':row.get('postinstall'),'omittedOptional':row.get('omittedOptional',[])}

def propose_pins(pins,official,linux,latest_sha,linux_sha,now):
    previous=provider_pins(pins);latest=official_releases(official,now)
    need(isinstance(linux,dict) and linux.get('contract')==OFFICIAL_LINUX and fresh(linux.get('observedAt'),now) and
        isinstance(linux.get('releases'),list) and matches(HEX,linux_sha),'official_platform_metadata_missing')
    platform={}
    for row in linux['releases']:
        release(row,platform=True);key=(row['package'],row['version'])
        need(key not in platform,'official_platform_metadata_duplicate');platform[key]=row
    providers=[]
    for p,(package,command) in PROVIDERS.items():
        item=latest[p];prev=previous[p];need(version(item['version'])>=version(prev['version']),'official_release_rollback_detected')
        need(sorted(item['optionalDependencies'])==sorted(OPTIONAL[p]),'native_platform_roster_changed')
        row={'provider':p,'command':command,'roles':prev['roles'],'bin':item['bin'][command],
             **{k:item[k] for k in ('package','version','tarball','integrity','shasum','metadataSha256','metadataUrl','unpackedBytes')},'linuxX64':[]}
        for alias,wanted in item['optionalDependencies'].items():
            target,v=(wanted[4:].rsplit('@',1) if wanted.startswith('npm:') else (alias,wanted))
            exact=platform.get((target,v));need(exact is not None,'official_platform_metadata_missing')
            row['linuxX64'].append({'alias':alias,**{k:exact[k] for k in ('package','version','tarball','integrity','shasum','metadataSha256','metadataUrl','unpackedBytes','libc')}})
        for key in ('runtimeDependencies','postinstall','omittedOptional','exactVersionMetadataSha256'):
            if key in item:row[key]=item[key]
            else:
                need(row['version']==prev['version'],'official_runtime_dependency_metadata_missing')
                row[key]=prev[key]
        if row['version']==prev['version']:
            need(immutable_provider(row)==immutable_provider(prev),'official_same_version_identity_conflict')
        providers.append(row)
    result={'contract':PINS,'registry':'https://registry.npmjs.org','platform':'linux-x64-glibc',
        'officialLatestObservedAt':official['observedAt'],'officialLatestReceiptSha256':latest_sha,
        'officialLinuxReceiptSha256':linux_sha,'providers':providers}
    provider_pins(result);return result


def _observation(value,now):
    expected='versionStatus version observedAt modelsStatus models modelsObservedAt accountRef'
    if not isinstance(value,dict) or set(value)-{'modelsSource','modelsComplete','modelsAccessType'}!=set(expected.split()):return None
    status=value['versionStatus'];v=value['version']
    if status not in ('observed','unavailable','not_installed','unsupported') or not fresh(value['observedAt'],now):return None
    if status=='observed' and not matches(VERSION,v) or status!='observed' and v is not None:return None
    ms=value['modelsStatus'];models=value['models'];ref=value['accountRef']
    if ms not in ('observed','not_requested','unavailable','unsupported'):return None
    source=value.get('modelsSource')
    access=value.get('modelsAccessType',{'subscription_client':'subscription','subscription_client_cache':'subscription','provider_api':'api'}.get(source))
    complete=(ms=='observed' and value.get('modelsComplete') is True and source in ('subscription_client','subscription_client_cache','provider_api','runtime_native','local_cache') and (source!='local_cache' or ref is None and access=='subscription') and isinstance(models,list) and len(models)<=512 and len(set(models))==len(models) and
              all(matches(SAFE_MODEL,x) for x in models) and (ref is None or matches(ACCOUNT,ref)) and value['modelsObservedAt'] is not None and fresh(value['modelsObservedAt'],now))
    return {'version':v,'versionStatus':status,'models':set(models) if complete else None,'accountRef':ref if complete else None,'modelsSource':source,'accessType':access}

def observation(value,now):
    try:return _observation(value,now)
    except (ValueError,KeyError,TypeError,AttributeError):return None


def complete_pipeline_catalogs(value,provider,access,now,runtime):
    """Return every enabled account/role's fresh actual catalogue or unknown.

    A complete roster is supplied by the independent runtime collector, never
    inferred from one configured route or from the subset of successful reads.
    """
    try:
        need(fields(value,'accounts catalogs') and isinstance(value['accounts'],list) and isinstance(value['catalogs'],list) and 0<len(value['accounts'])<=128 and len(value['catalogs'])<=256,'pipeline_catalogue_invalid')
        expected=set()
        for row in value['accounts']:
            need(fields(row,'accountRef provider accessType roles') and matches(ACCOUNT,row['accountRef']) and row['provider'] in PROVIDERS and row['accessType'] in ('subscription','api') and isinstance(row['roles'],list) and 0<len(row['roles'])<=len(ROLES) and len(set(row['roles']))==len(row['roles']) and all(r in ROLES and row['provider'] in ROLES[r] for r in row['roles']),'pipeline_catalogue_roster_invalid')
            if row['provider']==provider and row['accessType']==access:
                for role in row['roles']:
                    item=(role,row['accountRef'])
                    need(item not in expected,'pipeline_catalogue_roster_duplicate');expected.add(item)
        need(expected and all(role in runtime for role,_ in expected),'pipeline_catalogue_runtime_unknown')
        covered={}
        for row in value['catalogs']:
            if row.get('provider')!=provider or row.get('accessType')!=access:continue
            item=(row.get('role'),row.get('accountRef'))
            models=row.get('models')
            need(fields(row,'role accountRef provider accessType source checkedAt models complete') and item in expected and item not in covered and row['source'] in ('subscription_client','provider_api','runtime_native') and row['complete'] is True and fresh(row['checkedAt'],now) and isinstance(models,list) and len(models)<=512 and len(set(models))==len(models) and all(matches(SAFE_MODEL,m) for m in models),'pipeline_catalogue_incomplete')
            covered[item]=set(models)
        need(set(covered)==expected,'pipeline_catalogue_incomplete')
        return set.union(*covered.values()),{account for _,account in expected},len(expected)
    except (ValueError,KeyError,TypeError,AttributeError):return None


def freeze_status(control,record,now):
    control=Path(control)
    need(control.is_dir() and control.resolve()==control.absolute(),'native_release_control_unavailable')
    active=[]
    for name in ('pause','freeze-promotions'):
        path=control/name
        if path.exists() or path.is_symlink():active.append('operator_'+name)
    if record is not None:
        need(record.get('contract')==FREEZE and record.get('status') in ('active','completed','aborted') and
             matches(HEX,record.get('cohortSha256')) and matches(HEX,record.get('releaseSha256')) and
             matches(HEX,record.get('routingSha256')),'native_release_freeze_invalid')
        start=stamp(record.get('startedAt'));deadline=stamp(record.get('deadlineAt'))
        need(deadline-start==timedelta(hours=48) and start<=now+timedelta(minutes=3),'native_release_freeze_window_invalid')
        if record['status']=='active':
            need(record.get('closedAt') is None,'native_release_freeze_invalid')
            # The authoritative 48h clock ends by its exact deadline, not by
            # a manual reset; independent operator pause remains separate.
            if now<deadline:active.append('formal_48h_qualification_active')
        else:
            closed=stamp(record.get('closedAt'))
            need(start<=closed<=now and (record['status']=='aborted' or closed>=deadline),'native_release_freeze_closure_invalid')
    return active


def state_update(previous,signals,unknown,now):
    entries={} if previous is None else previous.get('alerts',{})
    need(previous is None or previous.get('contract')==STATE and isinstance(entries,dict) and len(entries)<=2048,'native_drift_state_invalid')
    result={}
    for key,signal in signals.items():
        prior=entries.get(key,{});first=prior.get('firstSeen') if prior.get('state') in ('open','held') else iso(now)
        result[key]={**signal,'firstSeen':first,'lastObservedAt':iso(now),'state':'open'}
    for key,old in entries.items():
        if key in result:continue
        need(isinstance(old,dict) and old.get('state') in ('open','held','resolved'),'native_drift_state_invalid')
        if old['state']=='resolved':continue
        if key in unknown or any(key.startswith(prefix) for prefix in unknown):
            result[key]={**old,'state':'held','lastCheckedAt':iso(now),'holdReason':'fresh_comparable_observation_unavailable'}
        else:result[key]={**old,'state':'resolved','resolvedAt':iso(now)}
    return {'contract':STATE,'checkedAt':iso(now),'alerts':result}


def plan(pins,pin_sha,official,official_sha,linux,linux_sha,observations,control,now,previous=None,freeze=None):
    pp=provider_pins(pins);signals={};unknown=set();blocking=[];updates=[];runtime={}
    def signal(key,kind,provider,role,detail):signals[key]={'kind':kind,'provider':provider,'role':role,'detail':detail}
    formal=freeze_status(control,freeze,now)
    target=None;target_sha=None
    try:
        releases=official_releases(official,now)
        for p,row in releases.items():
            current=pp[p]
            if version(row['version'])<version(current['version']):raise ValueError('official_release_rollback_detected')
            if row['version']==current['version'] and any(row[k]!=current[k] for k in ('tarball','integrity','shasum')):
                raise ValueError('official_same_version_identity_conflict')
            if row['version']!=current['version']:
                signal('official:'+p,'official_release_available',p,'source',{'pinned':current['version'],'latest':row['version']})
                updates.append(p)
        # Recheck optional pins and same-version provenance whenever official
        # Linux metadata was actually collected. New releases require it.
        if linux is None:raise ValueError('official_platform_metadata_missing')
        proposed=propose_pins(pins,official,linux,official_sha,linux_sha,now)
        if updates:target=proposed;target_sha=digest(encode(proposed))
    except (ValueError,KeyError,TypeError,AttributeError) as error:
        blocking.append(str(error) if re.fullmatch(r'[a-z0-9_]+',str(error)) else 'official_latest_observation_invalid')
        unknown.add('official:')
        signals={k:v for k,v in signals.items() if not k.startswith('official:')};updates=[];target=target_sha=None
    try:current_observations=isinstance(observations,dict) and observations.get('contract')==OBS and fresh(observations.get('observedAt'),now)
    except ValueError:current_observations=False
    if not current_observations:
        blocking.append('native_runtime_observations_unavailable');unknown.update({'image:','host:','visibility:','catalogue-discrepancy:'});observations={}
    host=observations.get('host',{}).get('providers',{})
    image=observations.get('images',{})
    for role,expected in ROLES.items():
        row=image.get(role)
        if not isinstance(row,dict) or not matches(IMAGE,row.get('imageId')) or not matches(OID,row.get('releaseCommit')) or row.get('pinsSha256') is not None and not matches(HEX,row['pinsSha256']) or row.get('rolePinsSha256') is not None and not matches(HEX,row['rolePinsSha256']):
            blocking.append('runtime_identity_unavailable:'+role);unknown.update({f'image:{role}:',f'visibility:{role}:'});continue
        runtime[role]={k:row.get(k) for k in ('imageId','releaseCommit','pinsSha256','rolePinsSha256')}
        for p in expected:
            h=observation(host.get(p),now);i=observation(row.get('providers',{}).get(p),now)
            key=f'image:{role}:{p}'
            if i and i['versionStatus']=='not_installed':
                signal(key,'carrying_image_client_missing',p,role,{'installed':None,'pinned':pp[p]['version']})
            elif not i or i['versionStatus']!='observed':
                signal('unavailable:'+key,'client_observation_unavailable',p,role,{'status':i['versionStatus'] if i else 'stale_or_absent'})
                blocking.append('runtime_client_unavailable:'+role+':'+p);unknown.add(key)
            elif i['version']!=pp[p]['version'] or not (row.get('pinsSha256')==pin_sha or row.get('rolePinsSha256')==role_pin_sha(pins,role)):
                signal(key,'installed_source_pin_mismatch',p,role,{'installed':i['version'],'pinned':pp[p]['version'],'manifestMatched':row.get('pinsSha256')==pin_sha or row.get('rolePinsSha256')==role_pin_sha(pins,role)})
            compare=f'visibility:{role}:{p}:'
            if not h or not i or h['versionStatus']!='observed' or i['versionStatus']!='observed' or h['models'] is None or i['models'] is None or not h['accountRef'] or h['accountRef']!=i['accountRef'] or h['modelsSource'] in ('subscription_client_cache','local_cache') or i['modelsSource'] in ('subscription_client_cache','local_cache') or h['accessType']!=i['accessType']:
                unknown.add(compare)
            else:
                for model in sorted(h['models']-i['models']):
                    signal(compare+model,'host_model_not_visible_in_image',p,role,
                           {'model':model,'accountRef':h['accountRef'],'hostVersion':h['version'],'imageVersion':i['version']})
    for p in PROVIDERS:
        h=observation(host.get(p),now);key='host:'+p
        if not h or h['versionStatus']!='observed':
            signal('unavailable:'+key,'host_client_observation_unavailable',p,'host',{'status':h['versionStatus'] if h else 'stale_or_absent'})
            unknown.add(key)
        elif h['version']!=pp[p]['version']:
            signal(key,'host_source_pin_mismatch',p,'host',{'host':h['version'],'pinned':pp[p]['version']})
        compare=f'catalogue-discrepancy:{p}:'
        if h and h['versionStatus']=='observed' and h['models'] is not None and h['accessType'] in ('subscription','api'):
            catalogues=complete_pipeline_catalogs(observations.get('pipelineCatalogs'),p,h['accessType'],now,runtime)
        else:catalogues=None
        if catalogues is None:unknown.add(compare)
        else:
            models,accounts,count=catalogues
            for model in sorted(h['models']-models):
                signal(compare+model,'host_model_catalogue_discrepancy',p,'pipeline',
                    {'model':model,'hostIdentityConfidence':'unbound' if h['accountRef'] is None else 'matched_account_among_enabled' if h['accountRef'] in accounts else 'different_account',
                    'accessType':h['accessType'],'hostCatalogueSource':h['modelsSource'],'enabledAccountCount':len(accounts),'completeAccountRoleCount':count,
                    'possibleEntitlementDifference':True,'clientPinCauseProven':False,'informational':True})
    changed=bool(updates or any(k.startswith('image:') for k in signals))
    if changed and not updates:target=pins;target_sha=pin_sha
    # A model visibility difference with equal current client pins is a
    # diagnostic, not authority to rewrite routing or rebuild identical code.
    visibility=any(k.startswith('visibility:') for k in signals)
    if formal:decision='frozen'
    elif blocking:decision='blocked'
    elif changed:decision='candidate_required'
    elif visibility:decision='blocked';blocking.append('same_account_model_visibility_needs_native_qualification')
    else:decision='no_change'
    affected=[role for role in ROLES if target and (role_pin_sha(target,role)!=role_pin_sha(pins,role) or
        any(key.startswith('image:'+role+':') for key in signals))]
    return {'contract':DECISION,'decision':decision,'pinSha256':pin_sha,'liveRuntime':runtime,'reasons':sorted(set(blocking+formal)),
            'affectedRoles':affected if decision=='candidate_required' else [],
            'candidatePins':target if decision=='candidate_required' else None,'candidatePinsSha256':target_sha if decision=='candidate_required' else None,
            'nextState':state_update(previous,signals,unknown,now)}


def local_observe(role,pins,now,path=None):
    """Probe actual executable versions with private empty homes, never auth."""
    provider_pins(pins);expected=tuple(PROVIDERS) if role=='host' else ROLES[role]
    path=path or os.environ.get('PATH','/usr/local/bin:/usr/bin:/bin');results={}
    for p in expected:
        exe=shutil.which(PROVIDERS[p][1],path=path);value=None
        status='not_installed' if not exe else 'unavailable'
        if exe:
            with TemporaryDirectory(prefix='native-version-observation-') as home:
                env={'PATH':path,'HOME':home,'LANG':'C.UTF-8','LC_ALL':'C.UTF-8','TERM':'dumb',
                     'CODEX_HOME':home+'/codex','CLAUDE_CONFIG_DIR':home+'/claude','GROK_HOME':home+'/grok',
                     'HTTP_PROXY':'http://127.0.0.1:1','HTTPS_PROXY':'http://127.0.0.1:1',
                     'http_proxy':'http://127.0.0.1:1','https_proxy':'http://127.0.0.1:1'}
                try:
                    result=subprocess.run([exe,'--version'],env=env,capture_output=True,timeout=8,text=True,cwd=home)
                    versions=re.findall(r'\b\d+\.\d+\.\d+\b',result.stdout[:256])
                    if result.returncode==0 and len(result.stdout)<=256 and len(versions)==1 and matches(VERSION,versions[0]):
                        value=versions[0];status='observed'
                except (OSError,subprocess.TimeoutExpired,UnicodeError):pass
        results[p]={'versionStatus':status,'version':value,'observedAt':iso(now),'modelsStatus':'not_requested',
                    'models':None,'modelsObservedAt':None,'accountRef':None,'modelsSource':None,'modelsComplete':False}
    return {'providers':results}


def role_pin_sha(pins,role):
    providers=provider_pins(pins)
    rows=[]
    for p in ROLES[role]:
        value=immutable_provider(providers[p]);value['linuxX64']=[x for x in value['linuxX64'] if x['libc'] is None or 'glibc' in x['libc']]
        rows.append({'provider':p,**value})
    return digest(encode(rows))


def runtime_identity(observations,now):
    need(observations.get('contract')==OBS and fresh(observations.get('observedAt'),now),'native_runtime_observations_unavailable')
    result={}
    for role in ROLES:
        row=observations.get('images',{}).get(role)
        need(isinstance(row,dict) and matches(IMAGE,row.get('imageId')) and matches(OID,row.get('releaseCommit')) and
             (row.get('pinsSha256') is None or matches(HEX,row['pinsSha256'])) and
             (row.get('rolePinsSha256') is None or matches(HEX,row['rolePinsSha256'])),'native_runtime_identity_unavailable')
        result[role]={k:row.get(k) for k in ('imageId','releaseCommit','pinsSha256','rolePinsSha256')}
    return result



def artifact_path(root,spec,cap=32*1024**2):
    need(fields(spec,'path sha256') and matches(HEX,spec['sha256']),'native_qualification_artifact_pin_invalid')
    path=Path(spec['path'])
    if not path.is_absolute():path=root/path
    path=path.absolute();st=path.lstat()
    need(path.is_relative_to(root) and path.resolve(strict=True)==path and stat.S_ISREG(st.st_mode) and
         not st.st_mode&0o022 and 0<st.st_size<=cap,'native_qualification_artifact_untrusted')
    h=sha256()
    with path.open('rb') as src:
        while chunk:=src.read(1024**2):h.update(chunk)
    need(h.hexdigest()==spec['sha256'],'native_qualification_artifact_changed')
    return path


def pinned_artifact(root,spec):
    return raw_json(artifact_path(root,spec,MAX_JSON))[0]


def authority_plan(authority,expected_sha,actual_sha):
    need(actual_sha==expected_sha and matches(HEX,expected_sha) and authority.get('contract')==AUTH and
         matches(HEX,authority.get('generationSha256')) and matches(HEX,authority.get('policySha256')) and
         matches(HEX,authority.get('checkerSha256')) and matches(HEX,authority.get('runnerSha256')) and
         matches(HEX,authority.get('budgetSha256')),'native_qualification_authority_refused')
    root=Path(authority.get('artifactRoot','')).absolute()
    need(root.is_dir() and root.resolve()==root and not root.stat().st_mode&0o022,'native_qualification_artifact_root_refused')
    for name in ('checker','runner'):
        spec=authority.get(name+'Artifact')
        need(spec and spec.get('sha256')==authority[name+'Sha256'],'native_qualification_tool_identity_changed')
        artifact_path(root,spec)
    cases=authority.get('cases');routes=authority.get('routes');isolation=authority.get('isolationChecks')
    need(isinstance(cases,list) and 1<=len(cases)<=256 and len({x['id'] for x in cases})==len(cases) and
         isinstance(routes,list) and 1<=len(routes)<=128 and isinstance(isolation,dict) and set(isolation)==set(ROLES),'native_qualification_authority_roster_invalid')
    for case in cases:
        need(fields(case,'id inputSha256 referenceSha256 checks') and matches(SAFE_KEY,case['id']) and
             matches(HEX,case['inputSha256']) and matches(HEX,case['referenceSha256']) and
             isinstance(case['checks'],list) and 1<=len(case['checks'])<=2048 and len(set(case['checks']))==len(case['checks']) and
             all(matches(SAFE_KEY,x) for x in case['checks']),'native_qualification_case_invalid')
    for role,checks in isolation.items():
        need(isinstance(checks,list) and len(set(checks))==len(checks) and REQUIRED_ISOLATION_CHECKS<=set(checks) and
             all(matches(SAFE_KEY,x) for x in checks),'native_qualification_isolation_roster_invalid')
    route_ids=set()
    for route in routes:
        need(fields(route,'routeId role provider accountRef model reasoningSettings schemaSha256') and matches(HEX,route['routeId']) and
             route['role'] in ROLES and route['provider'] in ROLES[route['role']] and
             matches(ACCOUNT,route['accountRef']) and matches(SAFE_MODEL,route['model']) and matches(HEX,route['schemaSha256']) and
             isinstance(route['reasoningSettings'],dict) and len(route['reasoningSettings'])<=8 and
             all(matches(SAFE_KEY,k) and (isinstance(v,str) and matches(SAFE_KEY,v) or type(v) is int or type(v) is bool) for k,v in route['reasoningSettings'].items())
             and route['routeId'] not in route_ids,'native_qualification_route_invalid')
        route_ids.add(route['routeId'])
    return root


def compare_check_states(before,after):
    need(isinstance(before,dict) and isinstance(after,dict) and set(before)==set(after) and
         all(v in ('pass','fail','held','unmeasured') for v in [*before.values(),*after.values()]),
         'native_benchmark_check_roster_changed')
    return [{'check':key,'baseline':before[key],'candidate':after[key]} for key in sorted(before)
            if after[key]!=before[key] and after[key]!='pass']


def comparison_pass(report,authority,root,baseline_runtime,candidate_runtime,pin_sha,candidate_sha):
    need(report.get('contract')==COMPARISON and report.get('generationSha256')==authority['generationSha256'] and
         all(report.get(k)==authority[k] for k in ('checkerSha256','runnerSha256','budgetSha256','policySha256')) and
         report.get('baselinePinSha256')==pin_sha and report.get('candidatePinSha256')==candidate_sha and
         report.get('baselineRuntime')==baseline_runtime and report.get('candidateRuntime')==candidate_runtime,
         'native_benchmark_generation_changed')
    expected={x['id']:x for x in authority['cases']};rows=report.get('cases')
    need(isinstance(rows,list) and len(rows)==len(expected) and {x.get('id') for x in rows}==set(expected),'native_benchmark_case_roster_changed')
    failed=[];baseline_pass=0;candidate_pass=0
    for row in rows:
        case=expected[row['id']]
        need(fields(row,'id inputSha256 referenceSha256 baseline candidate') and
             all(row[k]==case[k] for k in ('inputSha256','referenceSha256')),'native_benchmark_source_changed')
        sides=[]
        for name in ('baseline','candidate'):
            side=row[name]
            need(fields(side,'result checks') and isinstance(side['checks'],list) and len(side['checks'])==len(case['checks']) and
                 {x.get('id') for x in side['checks']}==set(case['checks']),'native_benchmark_check_roster_changed')
            actual=pinned_artifact(root,side['result']);table={};checked=[]
            for check in side['checks']:
                need(fields(check,'id status evidence') and check['status'] in ('pass','fail','held','unmeasured'),'native_benchmark_check_evidence_invalid')
                artifact_path(root,check['evidence'])
                checked.append({'id':check['id'],'status':check['status'],'evidenceSha256':check['evidence']['sha256']})
                table[check['id']]=check['status']
            binding={'contract':'rockingest.native-client-fixed-case-result.v1','caseId':row['id'],'side':name,
                     'inputSha256':row['inputSha256'],'referenceSha256':row['referenceSha256'],
                     'generationSha256':authority['generationSha256'],'checkerSha256':authority['checkerSha256'],
                     'runnerSha256':authority['runnerSha256'],'budgetSha256':authority['budgetSha256'],
                     'pinSha256':pin_sha if name=='baseline' else candidate_sha,
                     'runtime':baseline_runtime if name=='baseline' else candidate_runtime,'checks':checked}
            need(actual==binding,'native_benchmark_checker_result_changed')
            sides.append(table)
        before,after=sides
        baseline_pass+=sum(v=='pass' for v in before.values());candidate_pass+=sum(v=='pass' for v in after.values())
        failed.extend({'case':row['id'],**item} for item in compare_check_states(before,after))
    return {'passed':not failed,'baselinePasses':baseline_pass,'candidatePasses':candidate_pass,'regressions':failed}


def checked_uuid(value):
    try:return isinstance(value,str) and str(UUID(value))==value
    except ValueError:return False


def qualify(pins,pin_sha,candidate,candidate_sha,observations,qualification,authority,authority_sha,actual_authority_sha,control,now,freeze=None):
    frozen=freeze_status(control,freeze,now)
    old=provider_pins(pins);new=provider_pins(candidate)
    for p in PROVIDERS:
        need(version(new[p]['version'])>=version(old[p]['version']),'native_candidate_version_regression')
        if new[p]['version']==old[p]['version']:
            need(immutable_provider(new[p])==immutable_provider(old[p]),'native_candidate_same_version_identity_changed')
    root=authority_plan(authority,authority_sha,actual_authority_sha)
    live=runtime_identity(observations,now);q=qualification
    need(q.get('contract')==GATE and q.get('baselinePinSha256')==pin_sha and q.get('candidatePinSha256')==candidate_sha and
         q.get('authoritySha256')==authority_sha and q.get('baselineRuntime')==live,'native_qualification_baseline_changed')
    admitted=pinned_artifact(root,q['plan'])
    need(admitted.get('contract')==DECISION and admitted.get('decision')=='candidate_required' and
         admitted.get('pinSha256')==pin_sha and admitted.get('candidatePinsSha256')==candidate_sha and
         admitted.get('candidatePins')==candidate and admitted.get('liveRuntime')==live,'native_qualification_candidate_plan_changed')
    candidate_obs=pinned_artifact(root,q['candidateObservations']);target=runtime_identity(candidate_obs,now)
    need(q.get('candidateRuntime')==target and matches(OID,q.get('candidateCommit')),'native_qualification_candidate_runtime_changed')
    affected=[]
    for role,providers in ROLES.items():
        actual=candidate_obs['images'][role];rt=target[role]
        required=role_pin_sha(candidate,role)
        need(rt['pinsSha256']==candidate_sha or rt.get('rolePinsSha256')==required,'native_qualification_candidate_pins_unverified')
        for p in providers:
            obs=observation(actual.get('providers',{}).get(p),now)
            need(obs is not None and obs['versionStatus']=='observed' and obs['version']==new[p]['version'],'native_qualification_candidate_cli_unverified')
        same=live[role]['imageId']==rt['imageId']
        if same:
            need(role_pin_sha(pins,role)==required and live[role]==rt,'native_qualification_changed_role_not_built')
        else:
            need(rt['releaseCommit']==q['candidateCommit'],'native_qualification_candidate_release_changed')
            affected.append(role)
    need(affected and affected==admitted.get('affectedRoles'),'native_qualification_affected_roles_changed')
    assignment=q.get('assignmentDecision','preserve_current')
    need(assignment in ('preserve_current','compare_model'),'native_qualification_assignment_scope_invalid')
    # This gate authorizes verified client artifacts only. Existing routes
    # stay exactly under independently pinned authority. Model replacement
    # has its own explicit fixed-generation comparison; a package refresh
    # never needs to spend twelve six-case arms to preserve its assignment.
    if assignment=='compare_model':
        benchmark=pinned_artifact(root,q['benchmark'])
        measured={'required':True,**comparison_pass(benchmark,authority,root,live,target,pin_sha,candidate_sha)}
    else:
        measured={'required':False,'passed':True,'reason':'model_assignment_preserved'}
    need(isinstance(q.get('isolation'),dict) and set(q['isolation'])==set(affected),'native_qualification_isolation_roster_changed')
    for role in affected:
        proof=pinned_artifact(root,q['isolation'][role])
        expected=set(authority['isolationChecks'][role]);checks=proof.get('checks')
        need(proof.get('contract')==ISOLATION and proof.get('role')==role and
             proof.get('imageId')==target[role]['imageId'] and proof.get('pinsSha256')==candidate_sha and
             proof.get('checkerSha256')==authority['checkerSha256'] and
             fresh(proof.get('observedAt'),now,CANARY_FRESH) and
             type(proof.get('controllerUid')) is int and type(proof.get('childUid')) is int and
             proof['childUid']>0 and proof['childUid']!=proof['controllerUid'] and
             isinstance(checks,list) and len(checks)==len(expected) and {x.get('id') for x in checks}==expected and
             all(fields(x,'id status evidence') and x['status']=='pass' for x in checks),
             'native_qualification_credential_isolation_failed')
        for check in checks:artifact_path(root,check['evidence'])
    routes={r['routeId']:r for r in authority['routes'] if r['role'] in affected}
    need({route['role'] for route in routes.values()}==set(affected) and isinstance(q.get('canaries'),dict) and set(q['canaries'])==set(routes),'native_qualification_canary_roster_changed')
    attempts=set()
    for route_id,route in routes.items():
        proof=pinned_artifact(root,q['canaries'][route_id]);role=route['role']
        need(proof.get('contract')==CANARY and all(proof.get(k)==v for k,v in route.items()) and
             proof.get('imageId')==target[role]['imageId'] and proof.get('pinsSha256')==candidate_sha and
             proof.get('policySha256')==authority['policySha256'] and fresh(proof.get('observedAt'),now,CANARY_FRESH) and
             proof.get('vision') is True and proof.get('structured') is True and proof.get('sourceFree') is True and proof.get('passed') is True and
             checked_uuid(proof.get('attemptId')) and checked_uuid(proof.get('jobId')) and proof['attemptId'] not in attempts and
             all(matches(HEX,proof.get(k)) for k in ('inputSha256','nativeResponseSha256','receiptSha256')),
             'native_qualification_native_canary_failed')
        native=pinned_artifact(root,proof['nativeReceipt']);request=pinned_artifact(root,proof['request'])
        need(proof['nativeReceipt']['sha256']==proof['receiptSha256'] and
             native.get('attemptId',native.get('id'))==proof['attemptId'] and
             native.get('provider')==route['provider'] and native.get('model')==route['model'] and
             native.get('accountRef')==route['accountRef'] and native.get('route',native.get('routeId'))==route_id and
             native.get('nativeResponseSha256')==proof['nativeResponseSha256'] and
             request.get('schemaSha256')==route['schemaSha256'] and request.get('inputSha256')==proof['inputSha256'],
             'native_qualification_native_receipt_binding_changed')
        attempts.add(proof['attemptId'])
    decision='frozen' if frozen else 'qualified' if measured['passed'] else 'blocked'
    reasons=frozen if frozen else [] if measured['passed'] else ['fixed_independent_benchmark_regressed']
    return {'contract':DECISION,'decision':decision,'pinSha256':pin_sha,'candidatePinsSha256':candidate_sha,
        'liveRuntime':live,'candidateRuntime':target,'affectedRoles':affected,'benchmark':measured,
        'isolationRoles':affected,'nativeCanaries':len(attempts),'reasons':reasons,
        'assignmentDecision':'preserve_current','qualificationScope':'client_refresh' if assignment=='preserve_current' else 'client_with_fixed_comparison'}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):raise ValueError('official_registry_redirect_refused')


def metadata(package,tag):
    need(re.fullmatch(r'@[a-z0-9-]+/[a-z0-9-]+',package) and isinstance(tag,str) and re.fullmatch(r'(?:latest|[0-9]+\.[0-9]+\.[0-9]+(?:-linux-x64)?)',tag),
         'official_metadata_scope_refused')
    url='https://registry.npmjs.org/'+urllib.parse.quote(package,safe='@')+'/'+tag
    opener=urllib.request.build_opener(NoRedirect())
    with opener.open(urllib.request.Request(url,headers={'Accept':'application/json','User-Agent':'Rockingest-native-client-update/1'}),timeout=12) as response:
        need(response.status==200 and response.geturl()==url,'official_registry_response_refused')
        raw=response.read(2*1024**2+1);need(0<len(raw)<=2*1024**2,'official_registry_metadata_bound')
    value=json.loads(raw);need(value.get('name')==package and (tag=='latest' or value.get('version')==tag),'official_registry_metadata_identity_changed')
    dist=value['dist'];row={'package':package,'version':value['version'],'metadataSha256':digest(raw),'metadataUrl':url,
        'tarball':dist['tarball'],'integrity':dist['integrity'],'shasum':dist['shasum'],'unpackedBytes':dist['unpackedSize']}
    release(row,platform=tag!='latest')
    return value,row


def resolve_official(pins,now,fetch=metadata):
    previous=provider_pins(pins);latest=[];linux=[]
    for provider,(package,command) in PROVIDERS.items():
        tagged,row=fetch(package,'latest');exact,exact_row=fetch(package,row['version'])
        need(package_identity(row)==package_identity(exact_row) and tagged.get('bin')==exact.get('bin') and
             tagged.get('dependencies',{})==exact.get('dependencies',{}) and tagged.get('optionalDependencies',{})==exact.get('optionalDependencies',{}),
             'official_latest_version_metadata_disagree')
        optional=exact.get('optionalDependencies',{});wanted={alias:optional.get(alias) for alias in OPTIONAL[provider]}
        need(all(isinstance(v,str) for v in wanted.values()),'official_platform_roster_changed')
        for alias,value in wanted.items():
            target,v=value[4:].rsplit('@',1) if value.startswith('npm:') else (alias,value)
            platform,pin=fetch(target,v)
            need(platform.get('os')==['linux'] and platform.get('cpu')==['x64'],'official_platform_metadata_changed')
            linux.append({**pin,'libc':platform.get('libc'),'os':platform['os'],'cpu':platform['cpu']})
        required=exact.get('dependencies',{})
        expected_regular={'@iarna/toml'} if provider=='xai' else set()
        need(set(required)==expected_regular,'official_regular_dependency_roster_changed')
        deps=[]
        if provider=='xai':
            requested=required['@iarna/toml'];need(isinstance(requested,str) and requested.startswith('^') and matches(VERSION,requested[1:]),'official_regular_dependency_range_changed')
            old=previous[provider]['runtimeDependencies'][0]
            base=version(requested[1:]);carry=old['version'] if version(old['version'])[0]==base[0] and version(old['version'])>=base else requested[1:]
            md,pin=fetch('@iarna/toml',carry);need(not md.get('dependencies'),'official_transitive_dependency_roster_changed')
            deps.append({**pin,'kind':'regular','requested':requested})
        if provider=='google':
            requested=optional.get('@lydell/node-pty');need(matches(VERSION,requested),'official_optional_wrapper_changed')
            md,pin=fetch('@lydell/node-pty',requested)
            need(not md.get('dependencies') and md.get('optionalDependencies',{}).get('@lydell/node-pty-linux-x64')==wanted['@lydell/node-pty-linux-x64'],
                 'official_transitive_dependency_roster_changed')
            deps.append({**pin,'kind':'optional_wrapper','requested':requested})
        postinstall=exact.get('scripts',{}).get('postinstall')
        need(postinstall=={'anthropic':'node install.cjs','xai':'node bin/postinstall.js'}.get(provider),'official_postinstall_contract_changed')
        latest.append({**row,'bin':exact.get('bin'),'engines':exact.get('engines',{}),'optionalDependencies':wanted,
            'exactVersionMetadataSha256':exact_row['metadataSha256'],'runtimeDependencies':deps,
            'postinstall':postinstall,'omittedOptional':['@github/keytar','node-pty'] if provider=='google' else []})
    return ({'contract':OFFICIAL,'observedAt':iso(now),'registry':'https://registry.npmjs.org','tag':'latest','releases':latest},
            {'contract':OFFICIAL_LINUX,'observedAt':iso(now),'releases':linux})


def write_new(path,value):
    with os.fdopen(os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600),'wb') as out:out.write(encode(value))


def main():
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='action',required=True)
    def arg(s,k,required=True):s.add_argument('--'+k,type=Path,required=required)
    plan_cli=sub.add_parser('plan')
    for k in ('pins','observations','official-latest','official-linux','control-dir'):arg(plan_cli,k)
    for k in ('previous-state','freeze'):arg(plan_cli,k,False)
    plan_cli.add_argument('--now',required=True)
    q=sub.add_parser('qualify')
    for k in ('pins','candidate-pins','observations','qualification','authority','control-dir'):arg(q,k)
    arg(q,'freeze',False);q.add_argument('--authority-sha',required=True);q.add_argument('--now',required=True)
    resolver=sub.add_parser('resolve');arg(resolver,'pins');arg(resolver,'latest-out');arg(resolver,'linux-out');resolver.add_argument('--now',required=True)
    obs=sub.add_parser('observe');arg(obs,'pins');obs.add_argument('--role',choices=('host',*ROLES),required=True);obs.add_argument('--now',required=True)
    args=p.parse_args();now=stamp(args.now)
    try:
        pins,pin_sha=raw_json(args.pins)
        if args.action=='observe':result=local_observe(args.role,pins,now)
        elif args.action=='resolve':
            need(not args.latest_out.exists() and not args.linux_out.exists(),'official_resolution_output_present')
            latest,linux=resolve_official(pins,now)
            write_new(args.latest_out,latest);write_new(args.linux_out,linux)
            result={'contract':'rockingest.native-client-official-resolution.v1','latestSha256':digest(encode(latest)),'linuxSha256':digest(encode(linux))}
        else:
            observations,_=raw_json(args.observations);freeze=raw_json(args.freeze)[0] if args.freeze else None
            if args.action=='plan':
                official,official_sha=raw_json(args.official_latest);linux,linux_sha=raw_json(args.official_linux)
                previous=raw_json(args.previous_state)[0] if args.previous_state else None
                result=plan(pins,pin_sha,official,official_sha,linux,linux_sha,observations,args.control_dir,now,previous,freeze)
            else:
                candidate,candidate_sha=raw_json(args.candidate_pins);qualification,_=raw_json(args.qualification);authority,actual=raw_json(args.authority)
                result=qualify(pins,pin_sha,candidate,candidate_sha,observations,qualification,authority,args.authority_sha,actual,args.control_dir,now,freeze)
        print(json.dumps(result,sort_keys=True))
    except (ValueError,KeyError,TypeError,AttributeError,OSError) as error:
        reason=str(error)
        print(json.dumps({'contract':DECISION,'decision':'blocked','reasons':[reason if re.fullmatch(r'[a-z0-9_:]+',reason) else 'native_control_input_unavailable']},sort_keys=True))
        return 1
    return 0

if __name__=='__main__':raise SystemExit(main())
