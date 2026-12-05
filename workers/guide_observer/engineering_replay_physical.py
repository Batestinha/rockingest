"""Trusted, offline-reviewed physical custody for ordinary pre-reader replay.

This is deliberately outside the autonomous reader allowlist. It operates on
the *private* cold qualification stack, never on an importer/owner volume or
on a source already read. See ENGINEERING_REPLAY_PHYSICAL.md.
"""
from __future__ import annotations

import argparse
import contextlib
from datetime import datetime, timezone
import fcntl
import hashlib
import http.client
import socket
from copy import deepcopy
from urllib.parse import quote
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import uuid

import engineering_full_replay as replay
import engineering_gate as gate

ROLES = ('pg', 'archive', 'navigation', 'geography', 'owner', 'catalog', 'platform',
         'media-gateway', 'drawpile-server', 'drawpile-command-agent',
         'recording-provider', 'drawing-revision-producer', 'rockdev',
         'drawpile-outbox-worker', 'engine')
PRIVATE = Path('/srv/topomare-hot/staging')
MAX_FILES = 24000
MAX_BYTES = 3 * 1024**3
ZERO = {'sourceFacts': 0, 'sourceInventories': 0, 'ownerReceipts': 0, 'sourceOutbox': 0}


class PhysicalError(RuntimeError):
    pass


def need(condition, code):
    if not condition:
        raise PhysicalError(code)


def now():
    return datetime.now(timezone.utc).isoformat()


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def hashfile(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1024**2), b''):
            h.update(block)
    return h.hexdigest()


def path_under(path, base):
    need(path.is_absolute() and path.resolve() == path and path != base and path.is_relative_to(base),
         'physical_path_not_exact_private_child')
    return path


def relative(value):
    need(isinstance(value, str) and value and '\\' not in value, 'physical_path_invalid')
    p = Path(value)
    need(not p.is_absolute() and '..' not in p.parts and str(p) == value and value != '.', 'physical_path_invalid')
    return p


def private_stage(path):
    path_under(path, PRIVATE)
    need(path.parent == PRIVATE and path.name.startswith('rk-engineering-replay-'), 'physical_stage_not_new_replay_namespace')
    if path.exists():
        s = path.stat()
        need(s.st_uid == 0 and s.st_mode & 0o077 == 0 and path.is_dir(), 'physical_stage_not_private_root_owned')
    return path


def exact_child(root, rel):
    return path_under(root/relative(rel),root)


def write_once(path, value):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(path, flags, 0o400)
    with os.fdopen(fd, 'wb') as f:
        f.write(canonical(value) + b'\n'); f.flush(); os.fsync(f.fileno())
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try: os.fsync(fd)
    finally: os.close(fd)


def pinned(path, wanted=None):
    need(path.is_file() and not path.is_symlink() and path.stat().st_size <= 32*1024**2, 'physical_input_missing_or_unbounded')
    raw=path.read_bytes()
    need(wanted is None or hashlib.sha256(raw).hexdigest()==wanted, 'physical_input_digest_changed')
    return json.loads(raw)


def run(*argv, timeout=50):
    p=subprocess.run(list(map(str,argv)),capture_output=True,timeout=timeout,check=False)
    need(p.returncode==0, 'physical_command_failed:'+str(argv[0])+':'+str(argv[1]))
    return p.stdout


def get_container(cid):
    need(re.fullmatch(r'[0-9a-f]{64}',cid or ''), 'physical_container_id_invalid')
    records=json.loads(run('docker','container','inspect',cid))
    need(len(records)==1 and records[0]['Id']==cid,'physical_container_identity_changed')
    return records[0]


def get_network(nid):
    need(re.fullmatch(r'[0-9a-f]{64}',nid or ''), 'physical_network_id_invalid')
    values=json.loads(run('docker','network','inspect',nid))
    need(len(values)==1 and values[0]['Id']==nid,'physical_network_identity_changed')
    return values[0]


def guard(stage, spec=None):
    # This operator never relaxes the installed guard or a requested yield.
    need(not (stage/'yield-requested').exists(), 'physical_yield_requested')
    state=pinned(Path('/run/topomare/pressure-state.json'))
    # Existing guard runner is separately pinned by the parent operation.
    path=Path('/srv/topomare-hot/staging/esp-stations.W4mW9x3W/native/guard.py')
    need(path.is_file() and (spec is None or hashfile(path)==spec['pressureGuardSha256']), 'physical_stock_pressure_guard_missing_or_changed')
    run('python3','-B',path,timeout=10)
    need(isinstance(state,dict),'physical_pressure_state_invalid')


@contextlib.contextmanager
def host_lane():
    lock=Path('/run/topomare/heavy-work.lock')
    need(lock.is_file() and lock.resolve()==lock,'physical_stock_host_lock_missing')
    with lock.open('a') as fd:
        try: fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError: raise PhysicalError('physical_host_heavy_lane_held') from None
        yield


@contextlib.contextmanager
def serial(root):
    # All six runs use the same independent private artifact root. Hold this
    # during materialization, and refuse another launch until prior retirement.
    lock=root/'physical-replay.lock'
    fd=os.open(lock,os.O_RDWR|os.O_CREAT|getattr(os,'O_NOFOLLOW',0),0o600)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd); raise PhysicalError('physical_replay_already_active') from None
    try: yield
    finally: os.close(fd)


def input_scope(roster):
    stage=private_stage(Path(roster['stage']))
    label=stage.name
    need(set(roster['roles'])==set(ROLES),'physical_cold_role_roster_incomplete')
    ids=[roster['roles'][r]['id'] for r in ROLES]
    need(len(set(ids))==len(ids),'physical_duplicate_role_id')
    roots={}
    for name,values in roster['roots'].items():
        need(name in ('database','storage','configuration') and isinstance(values,list),'physical_unknown_state_component')
        roots[name]=[relative(x) for x in values]
    need(set(roots)=={'database','storage','configuration'} and len(roots['database'])==1 and all(roots.values()),'physical_state_roots_incomplete')
    paths=sum(roots.values(),[])
    need(len(set(paths))==len(paths) and not any(a!=b and a.is_relative_to(b) for a in paths for b in paths),
         'physical_overlapping_state_roots')
    pgdata=relative(roster['pgData'])
    need(pgdata.is_relative_to(roots['database'][0]), 'physical_pgdata_outside_database_root')
    original=relative(roster['originalBlob'])
    need(any(original.is_relative_to(r) for r in roots['storage']), 'physical_original_blob_not_in_storage')
    code_root=relative(roster['candidateCodeRoot'])
    need(all(re.fullmatch(r'sha256:[0-9a-f]{64}',roster['roles'][r]['image']) for r in ROLES),
         'physical_role_image_not_immutable')
    need(not any(code_root.is_relative_to(p) or p.is_relative_to(code_root) for p in paths),'physical_candidate_code_inside_state')
    return stage,label,roots,pgdata,code_root


def inspect_roster(spec,get=get_container,network=get_network):
    stage,label,roots,pgdata,code_root=input_scope(spec)
    n=network(spec['networkId'])
    need(n.get('Internal') is True and n.get('Driver')=='bridge' and n.get('Labels',{}).get('de.topomare.task')==label,
         'physical_network_not_private')
    peers={r:get(spec['roles'][r]['id']) for r in ROLES}
    need(set(n.get('Containers',{}))=={p['Id'] for p in peers.values()},'physical_network_extra_or_missing_peer')
    covered=set(); projection={}
    for role,obj in peers.items():
        expected=spec['roles'][role]
        config,host,state=obj['Config'],obj['HostConfig'],obj['State']
        need(obj['Image']==expected['image'] and obj['Name']=='/'+label+'-'+role and
             config.get('Labels',{}).get('de.topomare.task')==label and
             state.get('Running') and not state.get('Paused') and not state.get('OOMKilled') and
             not host.get('Privileged') and host.get('PidMode') not in ('host',) and host.get('IpcMode')!='host' and
             not host.get('Devices') and not host.get('DeviceRequests') and not host.get('PortBindings'),
             'physical_peer_not_exact_cold_isolated:'+role)
        networks=obj['NetworkSettings']['Networks']
        need(len(networks)==1 and next(iter(networks.values()))['NetworkID']==spec['networkId'],
             'physical_peer_network_changed:'+role)
        mounts=[]
        for m in obj['Mounts']:
            source=Path(m['Source']); destination=m['Destination']
            need(m['Type']=='bind' and source.is_absolute() and source.resolve()==source and destination.startswith('/'),
                 'physical_mount_not_exact_bind:'+role)
            if source.is_relative_to(stage):
                rel=source.relative_to(stage)
                memberships=[(k,p) for k,values in roots.items() for p in values if rel.is_relative_to(p)]
                if rel.is_relative_to(code_root):
                    need(not m['RW'] and role=='engine' and destination=='/candidate' and rel==code_root,'physical_candidate_mount_not_readonly')
                    component='candidate'
                elif len(memberships)==1:
                    component,root=memberships[0]; covered.add(root)
                    need(not m['RW'] or component in ('database','storage','configuration'),'physical_invalid_mutable_component')
                else: raise PhysicalError('physical_private_mount_uncovered:'+role)
            else:
                external=spec.get('externalReadonly',{})
                # Never freeze an unversioned external directory (e.g. a
                # live geography volume) by its path alone. Materialize the
                # exact relevant released data into the private checkpoint.
                item=external.get(str(source))
                need(not m['RW'] and source.is_file() and isinstance(item,dict) and
                     item.get('bytes')==source.stat().st_size and source.stat().st_size<=MAX_BYTES and
                     item.get('sha256')==hashfile(source),'physical_external_mount_not_verified_immutable_file:'+role)
                component='external-readonly'
            mounts.append({'source':str(source),'destination':destination,'writable':m['RW'],'component':component,
                           'metadata':{k:v for k,v in m.items() if k!='Source'}})
        need(len({m['destination'] for m in mounts})==len(mounts),'physical_duplicate_mount_destination')
        # Only predictable role label, automatically generated hostname and
        # private network/physical bind locations differ after a stock relaunch.
        runtime_cfg={k:v for k,v in config.items() if k not in ('Hostname','Labels')}
        runtime_cfg['Labels']={k:v for k,v in config.get('Labels',{}).items() if k!='de.topomare.task'}
        runtime_cfg['Image']=obj['Image']
        runtime_host={k:v for k,v in host.items() if k not in ('Binds','Mounts','NetworkMode')}
        if runtime_host.get('ContainerIDFile'):
            f=Path(runtime_host['ContainerIDFile'])
            need(f.is_relative_to(stage),'physical_role_cidfile_foreign')
            runtime_host['ContainerIDFile']=str(f.relative_to(stage))
        runtime_host['PrivateMountOptions']=sorted(
            [{**m,'Source':str(Path(m['Source']).relative_to(stage)) if Path(m['Source']).is_relative_to(stage) else m['Source']}
             for m in host.get('Mounts') or []],key=lambda m:m['Target'])
        runtime_host['PrivateBinds']=sorted(
            [str(Path(b.split(':',1)[0]).relative_to(stage))+':'+b.split(':',1)[1]
             if Path(b.split(':',1)[0]).is_relative_to(stage) else b for b in host.get('Binds') or []])
        projection[role]={'id':obj['Id'],'image':obj['Image'],'runtimeSha256':digest([runtime_cfg,runtime_host]),
                          'configSha256':digest(config),
                          'hostConfigSha256':digest(host),'mounts':sorted(mounts,key=lambda p:p['destination']),
                          'aliases':sorted(x for x in (next(iter(networks.values())).get('Aliases') or []) if x not in (label+'-'+role,obj['Id'][:12],obj['Id']))}
    need(covered==set(sum(roots.values(),[])),'physical_state_root_not_backing_mount')
    need(any(m['component']=='database' and m['writable'] for m in projection['pg']['mounts']) and
         all(not any(m['component']=='database' for m in v['mounts']) for r,v in projection.items() if r!='pg'),
         'physical_database_mount_not_exclusive')
    return projection


def manifest(root, names):
    """Exact private tree, no symlinks/devices/hardlinks/cross-filesystem traversal."""
    result=[]; total=0
    def visit(p):
        nonlocal total
        s=p.lstat()
        need(s.st_dev==root.stat().st_dev,'physical_tree_crosses_filesystem')
        entry={'path':str(p.relative_to(root)),'mode':stat.S_IMODE(s.st_mode),'uid':s.st_uid,'gid':s.st_gid}
        if stat.S_ISDIR(s.st_mode):
            result.append({**entry,'type':'directory'})
            for child in sorted(p.iterdir()): visit(child)
        else:
            need(stat.S_ISREG(s.st_mode) and s.st_nlink==1,'physical_tree_unsupported_inode')
            total+=s.st_size
            need(total<=MAX_BYTES,'physical_tree_byte_budget_exceeded')
            sha=hashfile(p)
            after=p.lstat()
            need((s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns)==
                 (after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns,after.st_ctime_ns),'physical_file_changed_during_hash')
            result.append({**entry,'type':'file','size':s.st_size,'sha256':sha})
        need(len(result)<=MAX_FILES,'physical_tree_file_budget_exceeded')
    for name in sorted(names):
        visit(exact_child(root,str(name)))
    return {'entryCount':len(result),'bytes':total,'entries':result}


def copy_checked(source,target,roots,expected):
    need(not target.exists(),'physical_copy_target_already_exists')
    target.mkdir(mode=0o700)
    need(manifest(source,roots)==expected,'physical_snapshot_source_changed')
    for rel in roots:
        src=exact_child(source,str(rel)); dest=exact_child(target,str(rel))
        dest.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
        run('ionice','-c3','nice','-n','14','cp','-a','--reflink=auto','--sparse=always','--',src,dest,timeout=240)
    need(manifest(target,roots)==expected and manifest(source,roots)==expected,'physical_snapshot_verify_failed')


def checked_census(artifacts, path):
    desc=replay.descriptor(artifacts,path)
    v=replay.load_checked(artifacts,desc)
    need(v.get('derived')==ZERO and v.get('current') is True and v.get('census',{}).get('paused') is True and
         all(x==0 for x in v['census']['counts'].values()) and 1<=len(v['census']['jobs'])<=32 and
         all(j['state']=='ready' and j['attempts']==0 for j in v['census']['jobs']),
         'physical_pre_reader_census_invalid')
    intake=replay.load_checked(artifacts,v['admission'])
    need(intake.get('bind')==v['bind'] and intake.get('admittedState')=='queued_before_reader' and
         v['bind']['originalSha256'] in gate.FULL_ORIGINALS,'physical_pre_reader_admission_invalid')
    return desc,v


def stopped(cid, *, database=False):
    p=subprocess.run(['docker','container','inspect',cid],capture_output=True,timeout=15)
    if p.returncode==0:
        v=json.loads(p.stdout)
        return len(v)==1 and v[0]['Id']==cid and not v[0]['State']['Running'] and not v[0]['State']['OOMKilled'] and v[0]['State']['ExitCode'] in ((0,) if database else (0,130,143))
    msg=p.stderr.decode(errors='replace').strip()
    return p.returncode==1 and p.stdout.strip()==b'[]' and msg in ('Error: No such container: '+cid,'Error response from daemon: No such container: '+cid)


def pg_clean(spec,stage,pgdata):
    path=exact_child(stage,str(pgdata))
    need((path/'PG_VERSION').read_text().strip()=='17','physical_pg_version_changed')
    tool=spec['pgControlUtility']
    if tool=='private-stock-pg-image':
        image=spec['roles']['pg']['image']
        need(re.fullmatch(r'sha256:[0-9a-f]{64}',image),'physical_pg_image_identity_invalid')
        # No base transfer/build, private readonly PGDATA, no Docker network.
        # Use the exact PG image already consumed by this cold stage.
        guard(stage,spec)
        name=stage.name+'-pgcontrol'
        output=run('docker','run','--rm','--pull=never','--name',name,'--label','de.topomare.task='+stage.name,
                   '--network','none','--cgroup-parent','topomare-work-heavy.slice','--cpu-shares','112','--user','999:999','--read-only','--cap-drop','ALL',
                   '--security-opt','no-new-privileges','--cpus','.15','--memory','128m','--memory-swap','128m',
                   '--pids-limit','24','--mount',f'type=bind,src={path},dst=/checked-pgdata,readonly',
                   '--entrypoint','pg_controldata',image,'/checked-pgdata',timeout=30).decode()
    else:
        binary=Path(tool)
        need(binary==Path('/usr/lib/postgresql/17/bin/pg_controldata') and binary.is_file() and
             hashfile(binary)==spec['pgControlUtilitySha256'],'physical_pgcontrol_utility_unavailable')
        output=run('env','LC_ALL=C',binary,path,timeout=20).decode()
    fields=dict(line.split(':',1) for line in output.splitlines() if ':' in line)
    need(fields.get('Database cluster state','').strip()=='shut down','physical_pg_not_cleanly_shut_down')
    return {'state':'shut down','systemIdentifier':fields['Database system identifier'].strip(),
            'controlSha256':hashfile(path/'global/pg_control')}


def database_zero(pg, bind):
    # Exact source identity and fixed table names only. No mutable application
    # state, no credentials or row content in the report.
    source=str(uuid.UUID(bind['sourceId'])); edition=str(uuid.UUID(bind['editionId']))
    sha=bind['originalSha256']
    need(sha in gate.FULL_ORIGINALS,'physical_original_outside_enrollment')
    def query(db,sql):
        raw=run('docker','exec',pg,'psql','-XqAt','-v','ON_ERROR_STOP=1','-U','postgres','-d',db,
                '-c',"BEGIN READ ONLY; SET LOCAL statement_timeout='8s'; "+sql+'; COMMIT;',timeout=15)
        return json.loads(raw)
    producer=query('engine',f"""
        SELECT json_build_object(
          'qualification',current_setting('rockingest.qualification',true),
          'paused',(SELECT paused FROM settings WHERE id=1),
          'versions',(SELECT count(*) FROM versions),
          'current',(SELECT count(*) FROM versions WHERE id='{edition}' AND source_id='{source}'
            AND current AND number=1 AND sha256='{sha}' AND original_blob='{sha}'),
          'sources',(SELECT count(*) FROM sources),
          'facts',(SELECT count(*) FROM facts),
          'inventories',(SELECT count(*) FROM units WHERE kind='source_entry_inventory'),
          'outbox',(SELECT count(*) FROM climb_outbox),
          'sections',(SELECT count(*) FROM source_import_sections),
          'assemblies',(SELECT count(*) FROM climb_assemblies),
          'pages',(SELECT count(*) FROM pages),
          'jobs',(SELECT count(*) FROM source_import_runs),
          'ready',(SELECT count(*) FROM source_import_runs WHERE version_id='{edition}' AND state='ready' AND attempts=0))
    """)
    receiver=query('climbing',"""SELECT json_build_object('records',(SELECT count(*) FROM climbing.records),
                              'receipts',(SELECT count(*) FROM climbing.climb_deliveries))""")
    need(producer['qualification']=='foreground' and producer['paused'] is True and
         producer['versions']==producer['current']==producer['sources']==1 and
         all(producer[k]==0 for k in ('facts','inventories','outbox','sections','assemblies','pages')) and
         1<=producer['jobs']==producer['ready']<=32 and receiver=={'records':0,'receipts':0},
         'physical_actual_database_no_longer_pre_reader')
    return {'producer':producer,'receiver':receiver}


def artifact_root(path):
    root=replay.review.checked_directory(path.absolute())
    need(root.stat().st_uid==0 and not root.stat().st_mode&0o077,'physical_artifact_root_not_private')
    return root


def checkpoint(args):
    artifacts=artifact_root(args.root)
    spec=pinned(args.roster,args.roster_sha)
    stage,_,roots,pgdata,_=input_scope(spec)
    need(not artifacts.is_relative_to(stage) and not stage.is_relative_to(artifacts),'physical_artifact_and_candidate_roots_overlap')
    desc,census=checked_census(artifacts,args.zero_census)
    with serial(artifacts):
        guard(stage,spec)
        projection=inspect_roster(spec)
        pre=database_zero(projection['pg']['id'],census['bind'])
        configs={}
        for role,view in projection.items():
            obj=get_container(view['id'])
            need(digest(obj['Config'])==view['configSha256'] and digest(obj['HostConfig'])==view['hostConfigSha256'],
                 'physical_stock_launch_configuration_changed:'+role)
            configs[role]={'Config':obj['Config'],'HostConfig':obj['HostConfig']}
        private_config=artifacts/('physical-stock-launch-config-'+desc['sha256']+'.json')
        write_once(private_config,configs)
        launch_config=replay.descriptor(artifacts,private_config)
        intent=artifacts/('physical-parent-intent-'+desc['sha256']+'.json')
        write_once(intent,{'at':now(),'stage':str(stage),'rosterSha256':args.roster_sha,
                           'zeroCensus':desc,'peers':projection,'databaseBefore':pre})
        # Final independent census after all non-PG processes are stopped: no
        # stale captured zero observation can authorize a later copied state.
        closures={}
        for role in reversed(ROLES[1:]):
            cid=projection[role]['id']
            run('docker','stop','--time','45',cid,timeout=65)
            need(stopped(cid,database=role=='pg'),'physical_peer_shutdown_not_verified:'+role)
            closures[role]={'id':cid,'stoppedAt':now()}
            write_once(artifacts/('physical-parent-stopped-'+desc['sha256']+'-'+role+'.json'),closures[role])
        isolated=database_zero(projection['pg']['id'],census['bind'])
        need(isolated==pre,'physical_pre_reader_database_changed_during_quiesce')
        cid=projection['pg']['id']
        run('docker','stop','--time','45',cid,timeout=65)
        need(stopped(cid,database=True),'physical_pg_shutdown_not_verified')
        closures['pg']={'id':cid,'stoppedAt':now()}
        need(not get_network(spec['networkId']).get('Containers'),'physical_network_not_quiesced')
        write_once(artifacts/('physical-parent-quiesced-'+desc['sha256']+'.json'),
                   {'at':now(),'peers':closures,'databaseAfterOtherPeersStopped':isolated})
        guard(stage,spec)
        clean=pg_clean(spec,stage,pgdata)
        allroots=sum(roots.values(),[])
        state=manifest(stage,allroots)
        original=[e for e in state['entries'] if e['path']==spec['originalBlob'] and e['type']=='file']
        need(len(original)==1 and original[0]['sha256']==census['bind']['originalSha256'],
             'physical_original_blob_bytes_changed')
        snapshot=artifacts/('physical-state-'+desc['sha256'])
        guard(stage,spec)
        copy_checked(stage,snapshot,allroots,state)
        # The manifest is separate from raw copy, and contains no config bytes.
        # All metadata is private; the gate sees only wrapper descriptors.
        state_file=artifacts/('physical-state-manifest-'+desc['sha256']+'.json')
        record={'contract':'rockingest.physical-private-state.v1','bind':census['bind'],
                'snapshotPath':snapshot.name,'roots':{k:list(map(str,v)) for k,v in roots.items()},
                'pgData':str(pgdata),'originalBlob':spec['originalBlob'],'pgShutdown':clean,'quiescedPeers':closures,
                'sourceRosterSha256':args.roster_sha,'zeroCensusSha256':desc['sha256'],'parentPeerProjection':projection,'stockLaunchConfig':launch_config,'state':state}
        write_once(state_file,record)
        sd=replay.descriptor(artifacts,state_file)
        wrappers={}
        for component in ('producer','receiver','storage'):
            # Producer and receiver are separate DBs inside the same isolated
            # PG cluster. They MUST be restored together from the same bytes.
            obj={'contract':'rockingest.independent-quiesced-snapshot.v1','component':component,
                 'bind':census['bind'],'zeroCensusSha256':desc['sha256'],'quiesced':True,
                 'snapshotId':digest([sd['sha256'],component]),'stateManifest':sd,'stateManifestSha256':sd['sha256']}
            p=artifacts/('physical-'+component+'-'+desc['sha256']+'.json')
            write_once(p,obj); wrappers[component]=str(p)
        print(canonical({'physicalState':sd,'snapshots':wrappers}).decode())


def state_for_case(artifacts,case):
    ck=replay.load_checked(artifacts,case['checkpoint'])
    need(ck['originalSha256']==case['originalSha256'] and ck['sourceId']==case['sourceId'] and
         ck['editionId']==case['editionId'] and ck['derived']==ZERO,'physical_case_checkpoint_mismatch')
    # Names derive from the immutable census. No arbitrary snapshot directory
    # supplied by an engineer or caller can match a planned case.
    census=case['zeroCensus'] if 'zeroCensus' in case else None
    if census is None:
        # Original source plan contains the checkpoint descriptor but may not
        # embed the optional zero census descriptor; wrappers are fixed to
        # an explicitly pinned digest, obtained via independent enrollment.
        raise PhysicalError('physical_case_zero_census_descriptor_missing')
    sc,_=checked_census(artifacts,artifacts/census['path'])
    need(sc==census,'physical_case_zero_census_digest_changed')
    wrappers=[]
    for component in ('producer','receiver','storage'):
        path=artifacts/('physical-'+component+'-'+sc['sha256']+'.json')
        sd=replay.descriptor(artifacts,path)
        need(sd['sha256']==ck[component+'StateSha256'],'physical_case_snapshot_wrapper_changed')
        wrapper=replay.load_checked(artifacts,sd)
        need(wrapper['component']==component and wrapper['zeroCensusSha256']==sc['sha256'],
             'physical_case_snapshot_census_mismatch')
        wrappers.append(wrapper['stateManifest'])
    need(wrappers[0]==wrappers[1]==wrappers[2],'physical_case_shared_postgres_generation_changed')
    doc=replay.load_checked(artifacts,wrappers[0])
    need(doc['zeroCensusSha256']==sc['sha256'] and doc['bind']['editionId']==case['editionId'],
         'physical_case_state_does_not_match_enrollment')
    return wrappers[0],doc


def restore(args):
    artifacts=artifact_root(args.root)
    plan=pinned(args.plan,args.plan_sha)
    matches=[c for c in plan['cases'] if c['caseId']==args.case_id]
    need(len(matches)==1,'physical_case_not_in_independent_plan')
    case=matches[0]
    # zero census isn't carried by the stable gate plan; attach only the
    # exact source admission's descriptor after independently checking it.
    need(case.get('zeroCensus')==replay.descriptor(artifacts,args.zero_census),'physical_case_zero_census_changed')
    stage=private_stage(args.stage)
    need(not artifacts.is_relative_to(stage) and not stage.is_relative_to(artifacts),'physical_artifact_and_candidate_roots_overlap')
    with serial(artifacts):
        parent_spec=pinned(args.parent_roster,args.parent_roster_sha)
        guard(stage,parent_spec)
        need(not stage.exists(),'physical_restore_stage_already_exists')
        need(not (artifacts/'physical-active.json').exists() and not (artifacts/'cold-parent-active.json').exists(),'physical_previous_fork_or_parent_not_retired')
        sd,body=state_for_case(artifacts,case)
        need(args.parent_roster_sha==body['sourceRosterSha256'],'physical_restore_parent_roster_changed')
        roots=[relative(p) for paths in body['roots'].values() for p in paths]
        source=exact_child(artifacts,body['snapshotPath'])
        marker={'caseId':case['caseId'],'sourceId':case['sourceId'],'editionId':case['editionId'],
                'originalSha256':case['originalSha256'],'commit':case['commit'],'tree':case['tree'],
                'stage':str(stage),'runId':uuid.uuid4().hex,'stateManifest':sd,'checkpoint':case['checkpoint'],
                'planSha256':args.plan_sha,'startedAt':now()}
        # A failed copy retains the active slot; no accidental additional
        # candidate starts while partial private state still exists.
        write_once(artifacts/'physical-active.json',marker)
        copy_checked(source,stage,roots,body['state'])
        write_once(artifacts/('physical-restored-'+marker['runId']+'.json'),{**marker,'restoredAt':now()})
        print(canonical(marker).decode())


def stock_create_body(role, config, view, old_stage, stage, network_name):
    cfg=deepcopy(config['Config']); host=deepcopy(config['HostConfig'])
    need(digest(cfg)==view['configSha256'] and digest(host)==view['hostConfigSha256'],
         'physical_stock_launch_config_pin_changed:'+role)
    # No arbitrary docker flags, exec or host mount from candidate. Replay
    # only exact inspected private cold role config with permitted remapping.
    need(not host.get('Privileged') and host.get('PidMode') not in ('host',) and host.get('IpcMode')!='host' and
         not host.get('Devices') and not host.get('DeviceRequests') and not host.get('Links') and
         not host.get('VolumesFrom') and not host.get('PortBindings') and not host.get('PublishAllPorts') and
         host.get('RestartPolicy',{}).get('Name','') in ('','no','none'),
         'physical_stock_launch_unisolated_host_option:'+role)
    need(re.fullmatch(r'sha256:[0-9a-f]{64}',view['image']),'physical_stock_launch_image_not_exact:'+role)
    cfg['Image']=view['image']
    expected={m['source'] for m in view['mounts']}
    def remap(source):
        need(source in expected,'physical_stock_launch_bind_not_in_inspected_roster:'+role)
        path=Path(source)
        if path.is_relative_to(old_stage):
            target=exact_child(stage,str(path.relative_to(old_stage)))
            need(target.exists(),'physical_stock_launch_restored_bind_missing:'+role)
            return str(target)
        return source
    declared=[]
    if host.get('Mounts'):
        for m in host['Mounts']:
            need(m.get('Type')=='bind','physical_stock_launch_mount_not_bind:'+role)
            declared.append(m['Source']);m['Source']=remap(m['Source'])
    if host.get('Binds'):
        new=[]
        for line in host['Binds']:
            source,sep,rest=line.partition(':')
            need(bool(sep),'physical_stock_launch_bind_invalid:'+role)
            declared.append(source);new.append(remap(source)+sep+rest)
        host['Binds']=new
    need(set(declared)==expected,'physical_stock_launch_mount_roster_incomplete:'+role)
    # CLI CID-file metadata is not a daemon concern, but implementations may
    # retain it in HostConfig. Preserve relative private custody if present.
    if host.get('ContainerIDFile'):
        original=Path(host['ContainerIDFile'])
        need(original.is_relative_to(old_stage),'physical_stock_launch_foreign_cidfile')
        host['ContainerIDFile']=str(exact_child(stage,str(original.relative_to(old_stage))))
    cfg['Hostname']=''
    cfg['Labels']={**cfg['Labels'],'de.topomare.task':stage.name}
    host['NetworkMode']=network_name
    return {**cfg,'HostConfig':host,'NetworkingConfig':{'EndpointsConfig':{network_name:{'Aliases':view['aliases']}}}}


class LocalDocker(http.client.HTTPConnection):
    """Only the already-installed local daemon, no remote socket or pull."""
    def __init__(self): super().__init__('localhost',timeout=35)
    def connect(self):
        self.sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout); self.sock.connect('/var/run/docker.sock')


def docker_create(name, body):
    with contextlib.closing(LocalDocker()) as client:
        client.request('POST','/containers/create?name='+quote(name,safe=''),body=canonical(body),
                       headers={'Content-Type':'application/json'})
        response=client.getresponse()
        raw=response.read(65537)
        # Never print daemon error bodies or inline fixture environment.
        need(response.status==201 and len(raw)<=65536,'physical_stock_daemon_create_refused')
        value=json.loads(raw)
        need(not value.get('Warnings') and re.fullmatch(r'[0-9a-f]{64}',value.get('Id','')),
             'physical_stock_daemon_create_result_invalid')
        return value['Id']


def launch_fork(args):
    artifacts=artifact_root(args.root)
    with serial(artifacts):
        active=pinned(artifacts/'physical-active.json',args.active_sha)
        restored=pinned(artifacts/('physical-restored-'+active['runId']+'.json'))
        need(all(restored[k]==v for k,v in active.items()),'physical_restored_fork_marker_changed')
        spec=pinned(args.parent_roster,args.parent_roster_sha)
        src=replay.load_checked(artifacts,active['stateManifest'])
        need(args.parent_roster_sha==src['sourceRosterSha256'],'physical_fork_parent_roster_changed')
        stage=private_stage(Path(active['stage']))
        old_stage=Path(spec['stage'])
        code=exact_child(stage,spec['candidateCodeRoot'])
        from engineering_replay_cold import verify_runtime
        proof=pinned(artifacts/('physical-runtime-'+active['runId']+'.json'))
        verify_runtime(code,proof,active['commit'],active['tree'])
        guard(stage,spec)
        roots=[relative(p) for paths in src['roots'].values() for p in paths]
        need(manifest(stage,roots)==src['state'],'physical_restored_bytes_changed_before_launch')
        for filename,item in spec.get('externalReadonly',{}).items():
            path=Path(filename)
            need(path.is_file() and path.resolve()==path and path.stat().st_size==item['bytes'] and
                 path.stat().st_size<=MAX_BYTES and hashfile(path)==item['sha256'],
                 'physical_external_immutable_file_changed')
        cfgs=replay.load_checked(artifacts,src['stockLaunchConfig'])
        views=src['parentPeerProjection']
        network_name=stage.name+'-net'
        bodies={r:stock_create_body(r,cfgs[r],views[r],old_stage,stage,network_name) for r in ROLES}
        # Durable one-use intent before creating resources: failed starts or
        # ambiguous daemon response may not create a replacement cohort.
        write_once(artifacts/('physical-launch-intent-'+active['runId']+'.json'),
                   {'at':now(),'runId':active['runId'],'networkName':network_name,'roles':list(ROLES)})
        network_id=run('docker','network','create','--internal','--label','de.topomare.task='+stage.name,
                       network_name,timeout=25).decode().strip()
        need(re.fullmatch(r'[0-9a-f]{64}',network_id),'physical_new_network_identity_invalid')
        write_once(artifacts/('physical-network-'+active['runId']+'.json'),{'networkId':network_id})
        ids={}
        for role in ROLES:
            guard(stage,spec)
            cid=docker_create(stage.name+'-'+role,bodies[role])
            ids[role]={'id':cid,'image':views[role]['image']}
            write_once(artifacts/('physical-launch-'+active['runId']+'-'+role+'.json'),ids[role])
            # Inspect immutable actual image before starting any role.
            observed=get_container(cid)
            need(observed['Image']==views[role]['image'] and observed['Name']=='/'+stage.name+'-'+role and
                 observed['Config']['Labels'].get('de.topomare.task')==stage.name,
                 'physical_new_role_not_expected:'+role)
            run('docker','start',cid,timeout=40)
            if role=='pg':
                import time
                for _ in range(12):
                    result=subprocess.run(['docker','exec',cid,'pg_isready','-h','127.0.0.1','-U','postgres'],
                                          capture_output=True,timeout=5)
                    if result.returncode==0: break
                    time.sleep(2)
                else: raise PhysicalError('physical_restored_stock_pg_not_ready')
        roster={**spec,'stage':str(stage),'networkId':network_id,'roles':ids}
        # Normal service readiness and auxiliary private HTTP listeners may
        # still need stock setup, not database seed. Emit actual new IDs.
        path=artifacts/('physical-fork-roster-'+active['runId']+'.json')
        write_once(path,roster)
        print(canonical({'roster':str(path),'rosterSha256':hashfile(path),'note':'stock peers started; private API readiness required'}).decode())


def verify_fork(args):
    artifacts=artifact_root(args.root)
    with serial(artifacts):
        active=pinned(artifacts/'physical-active.json')
        marker=pinned(artifacts/('physical-restored-'+active['runId']+'.json'))
        spec=pinned(args.roster,args.roster_sha)
        stage,_,roots,pgdata,code=input_scope(spec)
        need(str(stage)==active['stage'] and all(marker[k]==v for k,v in active.items()),'physical_restored_fork_identity_changed')
        guard(stage,spec)
        source=replay.load_checked(artifacts,active['stateManifest'])
        old_peers={x['id'] for x in source['quiescedPeers'].values()}
        actual=inspect_roster(spec)
        need(not old_peers&{x['id'] for x in actual.values()},'physical_fork_reused_parent_process')
        expected=pinned(args.parent_roster,args.parent_roster_sha)
        need(args.parent_roster_sha==source['sourceRosterSha256'],'physical_fork_parent_roster_changed')
        need(all(expected['roles'][r]['image']==actual[r]['image'] for r in ROLES),'physical_fork_image_changed')
        original_peers=source.get('parentPeerProjection')
        need(isinstance(original_peers,dict),'physical_parent_peer_projection_missing')
        parent_stage=Path(expected['stage'])
        for role in ROLES:
            def normalized(ms,base):
                return [{**m,'source':str(Path(m['source']).relative_to(base)) if Path(m['source']).is_relative_to(base) else m['source']} for m in ms]
            need(normalized(original_peers[role]['mounts'],parent_stage)==normalized(actual[role]['mounts'],stage) and
                 original_peers[role]['aliases']==actual[role]['aliases'] and
                 original_peers[role]['runtimeSha256']==actual[role]['runtimeSha256'],
                 'physical_fork_peer_runtime_or_mounts_changed:'+role)
        need(spec['roots']==source['roots'] and str(pgdata)==source['pgData'] and spec['originalBlob']==source['originalBlob'],'physical_fork_state_mounts_changed')
        # Recheck the paused actual DB from the restored stock peers; no
        # source worker may enter before the independent runner starts.
        bind={k:active[k] for k in ('sourceId','editionId','originalSha256')}
        before=database_zero(actual['pg']['id'],bind)
        identifier=run('docker','exec',actual['pg']['id'],'psql','-XqAt','-v','ON_ERROR_STOP=1','-U','postgres',
                       '-d','postgres','-c','SELECT system_identifier::text FROM pg_control_system()',timeout=15).decode().strip()
        need(identifier==source['pgShutdown']['systemIdentifier'],'physical_fork_postgres_generation_changed')
        need(hashfile(exact_child(stage,spec['originalBlob']))==active['originalSha256'],'physical_fork_original_blob_changed')
        tree=exact_child(stage,str(code))
        from engineering_replay_cold import verify_runtime
        proof=pinned(artifacts/('physical-runtime-'+active['runId']+'.json'))
        verify_runtime(tree,proof,active['commit'],active['tree'])
        ck=replay.load_checked(artifacts,active['checkpoint'])
        fork={'contract':'rockingest.independent-reader-fork.v1','runId':active['runId'],**bind,
              'commit':active['commit'],'tree':active['tree'],'admissionCheckpointSha256':active['checkpoint']['sha256'],
              **{k:ck[k] for k in ('producerStateSha256','receiverStateSha256','storageStateSha256')},
              'processId':actual['engine']['id'],'receiverId':actual['owner']['id'],'beforeReader':ZERO,
              'mode':'isolated_pre_reader_checkpoint','startedFromVerifiedCheckpoint':True}
        # Readiness does not itself run a worker or claim its output.
        write_once(artifacts/('physical-fork-readiness-'+active['runId']+'.json'),
                   {'at':now(),'rosterSha256':args.roster_sha,'peers':actual,'before':before})
        print(canonical({'fork':replay.put(artifacts,'physical-fork-'+active['runId'],fork)}).decode())


def retire_stopped_roles(roster,stage):
    # Exact inspected retained containers only; AutoRemove normally removes
    # eleven roles itself. A missing object is accepted only with the daemon
    # exact full-ID not-found response.
    for role,entry in roster['roles'].items():
        cid=entry['id']
        need(stopped(cid,database=role=='pg'),'physical_retire_peer_not_stopped:'+role)
        p=subprocess.run(['docker','container','inspect',cid],capture_output=True,timeout=15)
        if p.returncode==0:
            rows=json.loads(p.stdout)
            need(len(rows)==1 and rows[0]['Id']==cid and rows[0]['Config']['Labels'].get('de.topomare.task')==stage.name and
                 rows[0]['Image']==entry['image'],'physical_retire_stopped_peer_identity_changed')
            run('docker','rm','-v',cid,timeout=35)
        need(stopped(cid,database=role=='pg'),'physical_retire_stopped_peer_removal_unverified')


def retire(args):
    artifacts=artifact_root(args.root)
    with serial(artifacts):
        active_path=artifacts/'physical-active.json'
        active=pinned(active_path,args.active_sha)
        readiness=pinned(artifacts/('physical-fork-readiness-'+active['runId']+'.json'))
        spec=pinned(args.roster,args.roster_sha)
        stage,_,_,_,_=input_scope(spec)
        need(str(stage)==active['stage'] and args.roster_sha==readiness['rosterSha256'],
             'physical_retire_roster_mismatch')
        need(args.result_sha and args.result is not None,'physical_retire_requires_independent_result')
        result=pinned(args.result,args.result_sha)
        need(result.get('caseId')==active['caseId'] and result.get('contract') in
             ('rockingest.independent-three-source-run.v1','rockingest.independent-physical-held-run.v1'),
             'physical_retire_result_mismatch')
        from engineering_replay_run import work_status
        status=work_status(spec['roles']['pg']['id'],active['editionId'])
        need(status['paused'] is True and not status['runs'].get('running',0),
             'physical_retire_source_still_running')
        n=get_network(spec['networkId'])
        known={readiness['peers'][r]['id'] for r in ROLES}
        need(n.get('Internal') and n.get('Labels',{}).get('de.topomare.task')==stage.name and
             set(n.get('Containers',{}))<=known,'physical_retire_network_not_exact')
        closures={}
        for role in reversed(ROLES):
            cid=spec['roles'][role]['id']
            need(cid==readiness['peers'][role]['id'],'physical_retire_role_changed')
            if cid in n.get('Containers',{}):
                obj=get_container(cid)
                need(obj['Config']['Labels'].get('de.topomare.task')==stage.name,'physical_retire_role_not_owned')
                if obj['State']['Paused']:
                    run('docker','unpause',cid,timeout=15)
                run('docker','stop','--time','45',cid,timeout=65)
            need(stopped(cid,database=role=='pg'),'physical_retire_peer_stop_unverified:'+role)
            closures[role]=cid
        need(not get_network(spec['networkId']).get('Containers'),'physical_retire_network_not_empty')
        retire_stopped_roles(spec,stage)
        run('docker','network','rm',spec['networkId'],timeout=20)
        if args.remove_stage:shutil.rmtree(stage)
        receipt={'contract':'rockingest.independent-physical-retirement.v1','caseId':active['caseId'],
                 'runId':active['runId'],'stage':str(stage),'closedAt':now(),'peerIds':closures,
                 'resultSha256':args.result_sha,'networkId':spec['networkId'],'retainedStage':not args.remove_stage}
        write_once(artifacts/('physical-retired-'+active['runId']+'.json'),receipt)
        # Keep original active marker as an immutable prior intent. No code
        # removes another case's data or purges independent evidence.
        archived=artifacts/('physical-intent-'+active['runId']+'.json')
        need(not archived.exists(),'physical_retirement_already_archived')
        active_path.rename(archived)
        print(canonical(receipt).decode())


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='phase',required=True)
    p=sub.add_parser('checkpoint')
    for name in ('root','roster','zero-census'): p.add_argument('--'+name,type=Path,required=True)
    p.add_argument('--roster-sha',required=True)
    p=sub.add_parser('restore')
    for name in ('root','plan','stage','zero-census','parent-roster'): p.add_argument('--'+name,type=Path,required=True)
    for name in ('plan-sha','case-id','parent-roster-sha'): p.add_argument('--'+name,required=True)
    p=sub.add_parser('launch-fork')
    for name in ('root','parent-roster'): p.add_argument('--'+name,type=Path,required=True)
    for name in ('parent-roster-sha','active-sha'): p.add_argument('--'+name,required=True)
    p=sub.add_parser('verify-fork')
    for name in ('root','roster','parent-roster'): p.add_argument('--'+name,type=Path,required=True)
    for name in ('roster-sha','parent-roster-sha'): p.add_argument('--'+name,required=True)
    p=sub.add_parser('retire')
    for name in ('root','roster','result'): p.add_argument('--'+name,type=Path,required=True)
    for name in ('roster-sha','active-sha','result-sha'): p.add_argument('--'+name,required=True)
    p.add_argument('--remove-stage',action='store_true')
    args=parser.parse_args(argv)
    try:
        need(os.geteuid()==0,'physical_operator_requires_private_root')
        with host_lane():
            {'checkpoint':checkpoint,'restore':restore,'launch-fork':launch_fork,'verify-fork':verify_fork,'retire':retire}[args.phase](args)
        return 0
    except PhysicalError as exc:
        print(canonical({'error':str(exc)}).decode(),file=sys.stderr)
    except Exception:
        print(canonical({'error':'physical_private_operation_unavailable'}).decode(),file=sys.stderr)
    return 2


if __name__=='__main__':
    raise SystemExit(main())
