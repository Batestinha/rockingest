#!/usr/bin/env python3
"""Current live Rockingest and signed public reader invariant observation."""
import argparse,datetime,fcntl,hashlib,json,os,re,shlex,stat,subprocess as sp,time
from pathlib import Path
TREES={}
REGISTRY={}
IMAGE={}
BASE=Path('/opt/topomare/rockingest')
CONFIG=Path('/etc/topomare')
ENV=CONFIG/'rockingest/direct-releases/current.env'
SCHEMA_VERSION=None
ROLES=('database','engine','archive','api','web','gateway')
COMPOSE_ARGV=('/usr/bin/docker','compose','--project-name','rockingest','--env-file','/etc/topomare/rockingest/runtime.env',
 '--env-file','/etc/topomare/rockingest/direct-releases/current.env','--file','ops/production/compose.yaml',
 '--file','/etc/topomare/rockingest/compose.security.yaml','--file','ops/production/compose.agent-sandbox.yaml',
 '--file','ops/production/compose.activity.yaml','--file','ops/production/compose.engine.yaml',
 'up','-d','--no-build','--pull','never','--wait','--wait-timeout','120',*ROLES)
CAP_ARGV=('/usr/bin/docker','update','--memory','2560m','--memory-swap','3328m','rockingest-engine-1')
MEMORY_BYTES=2560*1024**2
MEMORY_SWAP_BYTES=3328*1024**2

UNITS=('topomare-rockingest-workers','topomare-rockingest-engine-parser','topomare-rockingest-topo-repair','topomare-rockingest-v4c-qualification')
TOOLS=Path('/usr/local/libexec/topomare-host-portability')
TOOL_FILES=('build-release-set.mjs','cli.mjs','lib/contract.mjs','release-manager.mjs')
APP_ROLES={'rockdb-api':('rockdb','ROCKDB_API_IMAGE','rockdb-api-1'),'rockdb-web':('rockdb','ROCKDB_WEB_IMAGE','rockdb-web-1'),'rockdb-operator':('rockdb','ROCKDB_OPERATOR_IMAGE',None),'rockdev-api':('rockdev','ROCKDEV_API_IMAGE','rockdev-api-1'),'rockdev-web':('rockdev','ROCKDEV_WEB_IMAGE','rockdev-web-1'),'rockdev-drawpile-revision':('rockdev','ROCKDEV_DRAWPILE_EXPORT_WORKER_IMAGE','rockdev-drawing-revision-producer-1')}
SQL="""BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL statement_timeout='5000';
SET LOCAL timezone='UTC';
SELECT json_build_object('schema',(SELECT max(version) FROM public.engine_schema),'schemaLedger',(SELECT md5(string_agg(to_jsonb(e)::text,'' ORDER BY version)) FROM public.engine_schema e),'paused',(SELECT paused FROM public.settings WHERE id=1),'settings',(SELECT md5(to_jsonb(s)::text) FROM public.settings s WHERE id=1),'indexes',(SELECT json_object_agg(n,coalesce(i.indisvalid,false)) FROM unnest(ARRAY['model_routing_trial_profile_identity','model_routing_one_canary','model_routing_evidence_profile','climb_outbox_delivered_version']) n LEFT JOIN pg_index i ON i.indexrelid=to_regclass(n)));
ROLLBACK;"""
def need(ok,why):
    if not ok:raise ValueError(why)
def sha(b):return hashlib.sha256(b).hexdigest()
def direct(p):
    p=Path(p);s=p.lstat();need(p.resolve()==p and stat.S_ISREG(s.st_mode) and s.st_uid==0 and not s.st_mode&0o022 and s.st_size<=2*1024*1024,'unsafe_local_pin')
    return p.read_bytes()
def run(*a,timeout=20,data=None):return sp.check_output(list(map(str,a)),input=data,timeout=timeout,stderr=sp.DEVNULL).decode().strip()
def doc(p,pin):
    raw=direct(p);need(sha(raw)==pin,'receipt_pin_changed');return json.loads(raw)
def event(p,v):
    raw=(json.dumps(v,sort_keys=True,separators=(',',':'))+'\n').encode()
    with p.open('xb') as f:f.write(raw);f.flush();os.fsync(f.fileno())
    return sha(raw)
def pressure(running=False):
    kernel=float(next(x for x in Path('/proc/pressure/io').read_text().splitlines() if x.startswith('full ')).split()[1].split('=')[1])
    need((kernel<=8) if running else (kernel<5),'kernel_io_pressure_refused')
    for path in ('/run/topomare/pressure-state.json','/run/topomare/workload-summary/background-throttle.json'):
        d=json.loads(Path(path).read_bytes())
        need(-4<=time.time()-datetime.datetime.fromisoformat(d['observedAt'].replace('Z','+00:00')).timestamp()<100,'pressure_witness_stale')
        if 'ioFullAvg10' in d:
            need(d['ioFullAvg10']<(8 if running else 5) and not d['consecutiveIoSamples'] and not d['emergencyMode'] and d['containerEngine']['stalled'] is False,'io_pressure_refused')
        else:need(not d['starving'] and not d['throttled'],'wabp_refused')
def image(ref):return json.loads(run('docker','image','inspect','--format','{{json .}}',ref))
def peer(name):
    p=json.loads(run('docker','inspect','--format','{{json .}}',name))
    need(p['State']['Running'] and not p['State']['Paused'] and p['State'].get('Health',{}).get('Status','healthy')=='healthy','unhealthy_role:'+name)
    return {'id':p['Id'],'imageId':p['Image']}
def current_signed_set():
    path=(CONFIG/'enabled-release-set.json').resolve(strict=True)
    pin=path.parent.name
    need(re.fullmatch('[a-f0-9]{64}',pin) and path==CONFIG/'release-sets'/pin/'release.json' and sha(direct(path))==pin,'current_signed_set_invalid')
    return pin
def reader_health(pin):
    need(re.fullmatch('[a-f0-9]{64}',pin),'exact_current_signed_release_required')
    tools={n:sha(direct(TOOLS/n)) for n in TOOL_FILES}
    path=(CONFIG/'enabled-release-set.json').resolve(strict=True)
    need(path==CONFIG/'release-sets'/pin/'release.json' and sha(direct(path))==pin,'signed_active_release_changed')
    script="""
import {readFile} from 'node:fs/promises';
import {validateHostProfile} from '/usr/local/libexec/topomare-host-portability/lib/contract.mjs';
import {verifySignedRelease} from '/usr/local/libexec/topomare-host-portability/release-manager.mjs';
const profile=validateHostProfile(JSON.parse(await readFile('/etc/topomare/host-profile.json','utf8')));
const r=await verifySignedRelease(process.argv[1],profile);
console.log(JSON.stringify({sha:r.releaseSha256,services:r.release.services}));
"""
    verified=json.loads(run('node','--input-type=module','-e',script,path,timeout=30));need(verified['sha']==pin,'signed_verification_mismatch')
    app={r['name']:r for r in verified['services'] if r['name'] in ('rockdb','rockdev','rockexplorer')}
    need({'rockdb','rockdev'}<=set(app) and all(r['enabled'] is True for r in app.values()),'signed_readers_not_enabled')
    relevant={name:sha((json.dumps(value,sort_keys=True,separators=(',',':'))+'\n').encode()) for name,value in app.items()}
    out={}
    for role,(a,key,name) in APP_ROLES.items():
        refs={v['name']:v['reference'] for v in app[a]['images']};ref=refs[key]
        need(re.fullmatch(r'[^\s]+@sha256:[a-f0-9]{64}',ref),'nonimmutable_readers')
        i=image(ref);need(ref in i['RepoDigests'],'signed_image_reference_changed')
        out[role]={'reference':ref,'imageId':i['Id']}
        if name:
            p=peer(name);need(p['imageId']==i['Id'],'signed_active_container_mismatch');out[role]['containerId']=p['id']
    for a in app:run('node',TOOLS/'cli.mjs','verify-containers','--profile',CONFIG/'host-profile.json','--service',a,timeout=60)
    need((CONFIG/'enabled-release-set.json').resolve()==path,'signed_active_release_changed_during_checks')
    return {'roles':out,'toolSha256':tools,'relevantSignedServicesSha256':relevant,'observedSignedSetSha256':pin}
def exec_commands(value):
    # systemctl show serializes each effective ExecCommand as a bounded brace
    # entry. Only execution fields matter; diagnostic PID/time/status are
    # volatile. No substring admission, duplicate fields or ignored failures.
    need(isinstance(value,str) and 0<len(value)<=8192,'effective_command_format_invalid')
    groups=[];cursor=0
    for entry in re.finditer(r'\{([^{}]*)\}',value):
        need(not value[cursor:entry.start()].strip(),'effective_command_format_invalid')
        fields={}
        for part in entry.group(1).split(';'):
            part=part.strip()
            if not part:continue
            key,sep,body=part.partition('=')
            need(bool(sep) and key not in fields and key in ('path','argv[]','ignore_errors','start_time','stop_time','pid','code','status','flags'),'effective_command_field_invalid')
            fields[key]=body.strip()
        need(set(('path','argv[]','ignore_errors'))<=fields.keys() and fields['ignore_errors']=='no' and not fields.get('flags'),'effective_command_missing_or_optional')
        try:argv=tuple(shlex.split(fields['argv[]'],posix=True))
        except ValueError:raise ValueError('effective_command_argv_invalid') from None
        need(fields['path']=='/usr/bin/docker' and argv and argv[0]==fields['path'],'effective_command_binary_changed')
        groups.append(argv);cursor=entry.end()
    need(groups and not value[cursor:].strip(),'effective_command_format_invalid')
    return tuple(groups)
def verify_effective_commands(start,reload):
    need(exec_commands(start)==(COMPOSE_ARGV,),'effective_reader_start_not_exact')
    need(exec_commands(reload)==(COMPOSE_ARGV,CAP_ARGV),'effective_reader_reload_not_exact')
def memory_values(pid,declared_memory,declared_total,cgroup_root=Path('/sys/fs/cgroup'),proc_root=Path('/proc')):
    result={'memoryBytes':declared_memory,'memoryPlusSwapBytes':declared_total,'kernelVerified':False}
    need(type(pid) is int and pid>1 and type(declared_memory) is int and type(declared_total) is int,'engine_memory_inspection_invalid')
    path=proc_root/str(pid)/'cgroup'
    try:rows=path.read_text().splitlines()
    except FileNotFoundError:return {**result,'kernelUnavailable':'engine_cgroup_membership_unavailable'}
    matches=[x[3:] for x in rows if x.startswith('0::')]
    if not matches:return {**result,'kernelUnavailable':'cgroup_v2_not_observed'}
    need(len(matches)==1 and matches[0].startswith('/') and '..' not in Path(matches[0]).parts,'engine_cgroup_membership_invalid')
    root=cgroup_root.resolve(strict=True);group=(root/matches[0].lstrip('/')).resolve(strict=True)
    need(group.is_relative_to(root),'engine_cgroup_outside_expected_root')
    try:memory=(group/'memory.max').read_text().strip();swap=(group/'memory.swap.max').read_text().strip()
    except FileNotFoundError:return {**result,'kernelUnavailable':'cgroup_memory_controller_unavailable'}
    def number(s):
        need(s=='max' or re.fullmatch(r'[0-9]+',s),'engine_cgroup_memory_value_invalid')
        return None if s=='max' else int(s)
    return {**result,'kernelVerified':True,'kernelMemoryBytes':number(memory),'kernelSwapBytes':number(swap)}
def effective_memory(identity,verify=False):
    raw=run('docker','inspect','--format','{{.State.Pid}} {{.HostConfig.Memory}} {{.HostConfig.MemorySwap}}',identity)
    parts=raw.split();need(len(parts)==3 and all(re.fullmatch(r'[0-9]+',v) for v in parts),'engine_memory_inspection_invalid')
    result=memory_values(*map(int,parts))
    need(run('docker','inspect','--format','{{.State.Pid}} {{.HostConfig.Memory}} {{.HostConfig.MemorySwap}}',identity)==raw,'engine_memory_process_changed')
    if verify:verify_memory(result)
    return result
def verify_memory(result):
    need(result['memoryBytes']==MEMORY_BYTES and result['memoryPlusSwapBytes']==MEMORY_SWAP_BYTES,'effective_engine_memory_cap_changed')
    if result['kernelVerified']:
        need(result['kernelMemoryBytes']==MEMORY_BYTES and result['kernelSwapBytes']==MEMORY_SWAP_BYTES-MEMORY_BYTES,'effective_engine_kernel_memory_cap_changed')
def paused():
    d=json.loads(run('docker','exec','-i','rockingest-database-1','psql','-XAtq','-v','ON_ERROR_STOP=1','-U','climbing','-d','rockingest_engine_v1',timeout=10,data=SQL.encode()))
    need(d['schema']==SCHEMA_VERSION and d['paused'] is True and len(d['indexes'])==4 and all(d['indexes'].values()),'native_schema_or_paused_or_required_indexes_changed')
    conf=Path('/etc/systemd/system')
    for n in UNITS:
        unit=n+'.service';f=conf/(unit+'.d')/'90-retired-processing.conf'
        need(b'ExecCondition=/usr/bin/false' in direct(f).splitlines(),'retired_guard_missing')
        need(run('systemctl','show',unit,'--property=ActiveState','--value') in ('inactive','failed'),'retired_unit_active')
    unit='topomare-rockingest.service'
    commands={prop:run('systemctl','show',unit,'--property='+prop,'--value') for prop in ('ExecStart','ExecReload')}
    verify_effective_commands(commands['ExecStart'],commands['ExecReload'])
    return d
def snapshot(commit,verify_caps=False):
    d=paused();src=(BASE/'direct-current').resolve()
    need(src==BASE/'releases'/commit and json.loads(direct(src/'.direct-source.json'))=={'commit':commit,'tree':TREES[commit]},'direct_source_changed')
    need((BASE/'source.bundle').resolve()==BASE/'source-bundles'/commit/'source.bundle','source_bundle_pointer_changed')
    env=dict(line.split('=',1) for line in direct(ENV).decode().splitlines() if '=' in line)
    need(env['ROCKINGEST_ENGINE_IMAGE']==REGISTRY[commit] and env['ROCKINGEST_RELEASE_COMMIT']==commit and env['ROCKINGEST_RELEASE_TREE']==TREES[commit],'effective_engine_pin_changed')
    values={r:peer('rockingest-'+r+'-1') for r in ROLES};need(values['engine']['imageId']==IMAGE[commit],'running_engine_not_expected')
    actual=set(run('docker','ps','--no-trunc','--filter','label=com.docker.compose.project=rockingest','--format','{{.ID}}').splitlines())
    need(actual=={v['id'] for v in values.values()},'extra_automatic_compose_role')
    memory=effective_memory(values['engine']['id'],verify_caps)
    return {'commit':commit,'schema':d,'services':values,'engineMemory':memory,'envSha256':sha(direct(ENV)),'retired':list(UNITS)}
