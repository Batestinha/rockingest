"""Trusted stock cold provisioning, reader-free intake and frozen runtime inputs."""
from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sys
import tarfile
import time
import types

import engineering_replay_physical as physical
import engineering_gate as gate
import engineering_full_replay as replay

need=physical.need
run=physical.run
digest=physical.digest
hashfile=physical.hashfile
ROLES=physical.ROLES
MAX_RUNTIME=48*1024**2
MAX_GEOGRAPHY=512*1024**2
SOURCE_PATHS=('engine/rockingest_engine','workers/ingestion/src','workers/web_capture/src',
              'workers/guide_observer/src','scripts/qualification')
STOCK_TEMPLATE_SHA='020050dfbe7dbfce47025f7986970d68905166f36cf678410b8cf1baaca23748'
CREDENTIAL_TEMPLATE_SHA='3067976742a4db01a2ff14ad2d7e19fe69db779a1e67a873b42786948a364469'


def replace_once(raw,old,new):
    need(raw.count(old)==1,'cold_stock_patch_point_changed')
    return raw.replace(old,new)


def scoped_file(item,limit=32*1024**2):
    path=Path(item['path'])
    need(path.is_absolute() and path.resolve()==path and path.is_file() and 0<path.stat().st_size<=limit and
         path.stat().st_size==item['bytes'] and hashfile(path)==item['sha256'],'cold_frozen_file_pin_changed')
    return path


def emit_runtime(repo,commit,tree,assembler,receipt,target):
    # Trusted immutable Git object lookup, no checkout/history/.git or gold
    # mounted into the reader. Bundle was compiled separately on the trusted
    # normal SDK toolchain; bind exact compiler receipt and package version.
    need(re.fullmatch(r'[0-9a-f]{40}',commit) and re.fullmatch(r'[0-9a-f]{40}',tree),'cold_git_pin_invalid')
    need(run('git','-C',repo,'rev-parse',commit+'^{tree}').decode().strip()==tree,'cold_git_tree_mismatch')
    compiled=scoped_file(assembler)
    proof=physical.pinned(scoped_file(receipt),receipt['sha256'])
    need(proof['commit']==commit and proof['tree']==tree and proof['assemblerSha256']==assembler['sha256'],
         'cold_assembler_compiler_binding_differs')
    data=run('git','-C',repo,'archive','--format=tar',commit,*SOURCE_PATHS,timeout=45)
    need(0<len(data)<=MAX_RUNTIME,'cold_runtime_archive_bound')
    entries={}
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        for member in archive:
            rel=PurePosixPath(member.name)
            if not member.isfile() or set(rel.parts)&{'gold','baselines','__pycache__','.git','tests','references'}:continue
            name=str(rel)
            if name.startswith('scripts/qualification/'):
                tail=name.removeprefix('scripts/qualification/')
                if '/' in tail or not name.endswith('.py'):continue
            elif not name.endswith(('.py','.yaml','.sql','.json','.pem')):continue
            need(name not in entries and not rel.is_absolute() and '..' not in rel.parts,'cold_runtime_member_invalid')
            content=archive.extractfile(member).read()
            entries[name]=content
    entries['engine/rockingest_engine/assembly/assembler.mjs']=compiled.read_bytes()
    need(sum(map(len,entries.values()))<=MAX_RUNTIME and len(entries)<5000,'cold_runtime_budget')
    need(not target.exists(),'cold_runtime_target_already_exists')
    target.mkdir(mode=0o755)
    for name,body in sorted(entries.items()):
        p=target/name;p.parent.mkdir(parents=True,exist_ok=True,mode=0o755)
        with p.open('xb') as stream:stream.write(body)
        p.chmod(0o444)
    manifest=physical.manifest(target,[Path(p) for p in sorted({Path(n).parts[0] for n in entries})])
    return {'contract':'rockingest.independent-reader-runtime.v1','commit':commit,'tree':tree,
            'assembler':assembler,'compilerReceipt':receipt,'runtime':manifest}


def verify_runtime(target,proof,commit,tree):
    need(proof.get('contract')=='rockingest.independent-reader-runtime.v1' and proof['commit']==commit and proof['tree']==tree and
         not (target/'.git').exists(),'cold_runtime_proof_identity_differs')
    children=sorted(p.name for p in target.iterdir())
    need(children==sorted({Path(x).parts[0] for x in SOURCE_PATHS}),'cold_runtime_unexpected_root')
    need(physical.manifest(target,[Path(x) for x in children])==proof['runtime'],'cold_runtime_bytes_changed')
    return True


def geography(spec,target,*,validate_only=False):
    # Exact released manifest + all descriptors intersecting declared source
    # scope. No external live directory mounts, no recursive storage scans.
    # Scope boxes are independently source-derived, never reference answers.
    manifest_path=scoped_file(spec['manifest'])
    manifest=json.loads(manifest_path.read_bytes())
    need(manifest.get('contract')=='topomare.rockdev.approach-network.v1' and
         manifest['releaseId']==spec['releaseId'] and hashfile(manifest_path)==spec['manifestSha256'],
         'cold_geography_published_manifest_differs')
    boxes=spec['sourceBounds']
    def bounds(v):
        # Published bounds are a Geo bbox array or named west/south/east/north.
        if isinstance(v,dict):
            v=[v[k] for k in ('west','south','east','north')]
        need(isinstance(v,list) and len(v)==4 and all(type(x) in (int,float) for x in v) and
             -180<=v[0]<=v[2]<=180 and -90<=v[1]<=v[3]<=90,'cold_geography_bounds_invalid')
        return v
    boxes=[bounds(v) for v in boxes]
    need(0<len(boxes)<=64,'cold_geography_source_scope_missing')
    def intersects(a,b):
        return a[0]<=b[2] and a[2]>=b[0] and a[1]<=b[3] and a[3]>=b[1]
    chosen={d['shardId']:d for d in manifest['shards'] if any(intersects(bounds(d['bounds']),b) for b in boxes)}
    need(set(chosen)==set(spec['shards']) and 0<len(chosen)<=512,'cold_geography_incomplete_scoped_shards')
    need(sum(d['byteSize'] for d in chosen.values())<=MAX_GEOGRAPHY,'cold_geography_scope_budget')
    if not validate_only:target.mkdir(mode=0o755)
    paths=[]
    for key,d in sorted(chosen.items()):
        item=spec['shards'][key]
        need(item['sha256']==d['sha256'] and item['bytes']==d['byteSize'] and 0<d['byteSize']<=16777216,
             'cold_geography_shard_pin_differs')
        source=scoped_file(item,16777216)
        shard=json.loads(source.read_bytes())
        need(shard['releaseId']==manifest['releaseId'] and shard['shardId']==key and shard['bounds']==d['bounds'],
             'cold_geography_shard_identity_differs')
        rel=physical.relative(d['path']); dest=target/rel
        need(str(rel) not in paths,'cold_geography_duplicate_shard_path')
        if not validate_only:
            dest.parent.mkdir(parents=True,exist_ok=True,mode=0o755)
            shutil.copyfile(source,dest);dest.chmod(0o444)
            need(hashfile(dest)==item['sha256'],'cold_geography_copy_mismatch')
        paths.append(str(rel))
    return {'releaseId':spec['releaseId'],'manifestSha256':spec['manifestSha256'],
            'sourceBounds':boxes,'shards':sorted(chosen),'bytes':sum(d['byteSize'] for d in chosen.values())}


def stock_source(template,stage,original):
    need(hashfile(template)==STOCK_TEMPLATE_SHA,'cold_stock_template_pin_differs')
    raw=template.read_text()
    raw=replace_once(raw,"NAME='rk-baia-current-cold-v2'","NAME="+repr(stage.name))
    raw=replace_once(raw,"ROOT=Path('/srv/topomare-hot/staging/rk-baia-current-cold-v2')","ROOT=Path("+repr(str(stage))+")")
    raw=replace_once(raw,"    pdf=ROOT/'baia.pdf'\n    shutil.copyfile(ARCHIVE,pdf)\n    pdf.chmod(0o444)\n","")
    raw=replace_once(raw,"(ROOT/'diag','/diag',True),(evidence,'/out',False),\n            (pdf,'/inputs/baia.pdf',True)","(ROOT/'diag','/diag',True),(evidence,'/out',False)")
    raw=replace_once(raw,"        'ROCKINGEST_DETERMINISTIC_IMPORTS':'qualification',",
                     "        'ROCKINGEST_DETERMINISTIC_IMPORTS':'qualification',\n        'PGOPTIONS':'-c rockingest.qualification=foreground',\n        'ENGINE_GUIDE_OBSERVER_GRANT_FILE':'/run/qa/observer-grant.json',")
    raw=replace_once(raw,"    VALUES(1,'{{}}','automatic',false,false) ON CONFLICT(id) DO UPDATE SET operation_mode='automatic',paused=false,proposal_review=false;",
                     "    VALUES(1,'{{}}','automatic',true,false) ON CONFLICT(id) DO UPDATE SET operation_mode='automatic',paused=true,proposal_review=false;")
    raw=replace_once(raw,"        else:\n            assert not writable and role in ('archive','geography'),(role,dest,src)",
                     "        else:\n            assert not writable and role in ('archive','geography'),(role,dest,src)\n            if role=='geography' and dest=='/geography':\n                p=ROOT/'frozen-geography'\n            else:\n                raise ValueError('external_non_geographic_mount_not_allowed')")
    raw=replace_once(raw,"            else:\n                assert not writable,(role,dest)",
                     "            else:\n                assert not writable,(role,dest)\n                if not (role in ('catalog','platform') and src.name==role+'-launch.mjs'):\n                    p=ROOT/'frozen-stock'/suffix")
    raw=replace_once(raw,"'--tmpfs','/tmp:rw,nosuid,nodev,size=160m']", 
                     "'--tmpfs','/tmp:rw,nosuid,nodev,size=160m','--tmpfs','/app/scripts/qualification/gold:ro,nosuid,nodev,size=64k']")
    return raw


def stock_credentials(template,stage,original):
    need(hashfile(template)==CREDENTIAL_TEMPLATE_SHA,'cold_stock_credential_template_pin_differs')
    raw=template.read_text()
    raw=replace_once(raw,"ORIGINAL='e9d63ad3d4a69c7093a9d8768f4318c3627e9b556ac7e2fb7efaccb84e42dd6c'","ORIGINAL="+repr(original))
    raw=replace_once(raw,"if str(config.parent)!='/srv/topomare-hot/staging/rk-baia-current-cold-v2'","if str(config.parent)!="+repr(str(stage)))
    return raw


def stock_module(spec,stage):
    credential=types.ModuleType('private_credentials')
    raw=stock_credentials(scoped_file(spec['credentialTemplate']),stage,spec['originalSha256'])
    exec(compile(raw,'<trusted-private-cold-credentials>','exec'),credential.__dict__)
    sys.modules['private_credentials']=credential
    stack=types.ModuleType('cold_stock_stack')
    stock=stock_source(scoped_file(spec['stockTemplate']),stage,spec['originalSha256'])
    exec(compile(stock,'<trusted-stock-cold-stack>','exec'),stack.__dict__)
    return stack


def copy_named(items,target,*,prefix):
    need(isinstance(items,dict) and 1<=len(items)<=200,'cold_named_fixture_file_roster_invalid')
    for rel,item in sorted(items.items()):
        path=physical.relative(rel)
        need(path.parts[0]==prefix and not set(path.parts)&{'gold','baselines','reference','references','.git'},
             'cold_named_fixture_path_invalid')
        src=scoped_file(item,2*1024**2)
        dst=target/path;dst.parent.mkdir(parents=True,exist_ok=True,mode=0o755)
        with dst.open('xb') as f:f.write(src.read_bytes())
        s=src.stat();os.chmod(dst,s.st_mode&0o777);os.chown(dst,s.st_uid,s.st_gid)
        need(hashfile(dst)==item['sha256'],'cold_fixture_copy_digest_changed')


def empty_census(pg):
    rows={}
    for db,tables in {'engine':('sources','versions','facts','source_import_sections','climb_outbox','pages','source_import_runs'),
                      'climbing':('climbing.records','climbing.climb_deliveries'),
                      'rockdev':('rockdev.drawing_revisions','rockdev.climbing_cache')}.items():
        statement='SELECT '+','.join('(SELECT count(*) FROM '+name+')' for name in tables)
        raw=run('docker','exec',pg,'env','PGOPTIONS=-c default_transaction_read_only=on -c statement_timeout=8000',
                'psql','-XqAt','-v','ON_ERROR_STOP=1','-U','postgres','-d',db,'-c',statement,timeout=20)
        rows[db]=dict(zip(tables,map(int,raw.decode().strip().split('|')),strict=True))
        need(not any(rows[db].values()),'cold_stock_private_db_not_source_free:'+db)
    return rows


def start_auxiliary(ids,stage,*,fork):
    # Stock fixture's normal local archive and app reader listeners are
    # ephemeral processes, not persistent state. Fresh parent setup starts
    # them already; restored peer restart must reestablish without any seed.
    if fork:
        entries=(('archive','node','/qa-archive-tls.mjs'),
                 ('rockdev','node','/qa-rockdev-reader/check-service.mjs'),
                 ('rockdev','node','/qa-rockdev-reader/app-projection.mjs'))
        for role,program,*argv in entries:
            run('docker','exec','-d',ids[role]['id'],program,*argv,timeout=20)
    readiness={}
    for role,marker in [('archive','/tmp/qa-archive-readback.ready'),('rockdev','/tmp/qa-native-readback.ready'),
                        ('rockdev','/tmp/qa-app-projection.ready')]:
        for _ in range(24):
            import subprocess
            result=subprocess.run(['docker','exec',ids[role]['id'],'test','-s',marker],capture_output=True,timeout=4)
            if result.returncode==0:
                readiness[role+':'+marker]=True;break
            time.sleep(.5)
        else:raise physical.PhysicalError('cold_stock_auxiliary_listener_not_ready:'+role)
    return readiness


def stock_roster(stage,spec):
    ids={role:{'id':(stage/(role+'.cid')).read_text().strip(),
               'image':None} for role in ROLES}
    components={'database':set(),'storage':set(),'configuration':set()}
    for role,entry in ids.items():
        obj=physical.get_container(entry['id']);entry['image']=obj['Image']
        for mount in obj['Mounts']:
            source=Path(mount['Source'])
            need(source.is_relative_to(stage),'cold_stock_role_retained_external_mount:'+role)
            rel=source.relative_to(stage)
            if rel.parts[0]=='src':continue
            if role=='pg' and mount['Destination']=='/var/lib/postgresql/data':component='database'
            elif rel.parts[0] in ('config','diag','frozen-stock') or rel.suffix in ('.js','.mjs'):component='configuration'
            else:component='storage'
            components[component].add(rel.parts[0])
    sha=spec['originalSha256']
    # Blobs in the engine evidence backend are content-addressed.
    # Different engine captures may use a configured directory, but this
    # ordinary stock profile is exact /out -> engine-data.
    original='engine-data/sha256/'+sha[:2]+'/'+sha
    database=next(iter(components['database']))
    pg_options=physical.get_container(ids['pg']['id'])['Config']['Env']
    pg_paths=[x.split('=',1)[1] for x in pg_options if x.startswith('PGDATA=')]
    need(len(pg_paths)==1 and Path(pg_paths[0]).is_relative_to('/var/lib/postgresql/data'),'cold_pgdata_not_stock_mount')
    pg_rel=Path(database)/Path(pg_paths[0]).relative_to('/var/lib/postgresql/data')
    return {'stage':str(stage),'roles':ids,'networkId':(stage/'network.id').read_text().strip(),
            'roots':{k:sorted(v) for k,v in components.items()},'pgData':str(pg_rel),
            'pgControlUtility':'private-stock-pg-image','candidateCodeRoot':'src','originalBlob':original,
            'pressureGuardSha256':spec['pressureGuardSha256'],'externalReadonly':{}}


def validate_parent_spec(args):
    artifacts=physical.artifact_root(args.root)
    spec=physical.pinned(args.spec,args.spec_sha)
    stage=physical.private_stage(Path(spec['stage']))
    need(spec['originalSha256'] in gate.FULL_ORIGINALS and not stage.exists() and
         not (artifacts/'cold-parent-active.json').exists() and not (artifacts/'physical-active.json').exists(),
         'cold_parent_stage_not_fresh')
    physical.guard(stage,spec)
    release=json.loads(scoped_file(spec['releasePin']).read_bytes())
    need(release['producerCommit']==spec['commit'] and release['producerTree']==spec['tree'],'cold_stock_release_reader_not_pinned')
    need(spec['original']['sha256']==spec['originalSha256'],'cold_original_source_pin_differs')
    original=scoped_file(spec['original'],512*1024**2)
    repo=Path(spec['repo'])
    need(repo.resolve()==repo and run('git','-C',repo,'rev-parse',spec['commit']+'^{tree}').decode().strip()==spec['tree'],
         'cold_git_tree_mismatch')
    proof=physical.pinned(scoped_file(spec['compilerReceipt']),spec['compilerReceipt']['sha256'])
    scoped_file(spec['assembler'])
    need(proof['commit']==spec['commit'] and proof['tree']==spec['tree'] and proof['assemblerSha256']==spec['assembler']['sha256'],
         'cold_assembler_compiler_binding_differs')
    compile(stock_source(scoped_file(spec['stockTemplate']),stage,spec['originalSha256']),'<retained-stock>','exec')
    compile(stock_credentials(scoped_file(spec['credentialTemplate']),stage,spec['originalSha256']),'<retained-credentials>','exec')
    for category,prefix in (('diagFiles','diag'),('frozenStockFiles','frozen-stock')):
        need(1<=len(spec[category])<=200,'cold_named_fixture_file_roster_invalid')
        for name,item in spec[category].items():
            rel=physical.relative(name)
            need(rel.parts[0]==prefix and not set(rel.parts)&{'gold','baselines','reference','references','.git'},
                 'cold_named_fixture_path_invalid')
            scoped_file(item,2*1024**2)
    for item in spec['legacyFiles']:scoped_file(item,2*1024**2)
    # Exact independently retained private schema seeds and role blueprint;
    # no production/canonical source DB is read.
    kit=Path('/srv/topomare-hot/staging/rk-baia-l8rxta9w-kit')
    need(hashfile(kit/'specs.json')==release['baseSpecsSha256'] and
         hashfile(kit/'seed-hashes.json')==release['seedHashesSha256'],'cold_stock_seed_or_blueprint_pin_changed')
    seeds=json.loads((kit/'seed-hashes.json').read_bytes())
    for name,expected in seeds.items():
        need(Path(name).name==name and (kit/'seeds'/name).stat().st_size<12*1024**2 and
             hashfile(kit/'seeds'/name)==expected,'cold_stock_schema_seed_changed')
    blueprint=json.loads((kit/'specs.json').read_bytes())
    need(set(blueprint)==set(ROLES)-{'engine'},'cold_stock_role_blueprint_incomplete')
    images={r:blueprint[r]['Image'] for r in blueprint}
    for role,k in (('catalog','rockdb-api'),('rockdev','rockdev-api'),('drawing-revision-producer','rockdev-drawpile-revision')):
        images[role]=release['appRoles'][k]['imageId']
    images.update(owner=release['ownerImageId'],engine=release['engineImageId'])
    for role,image in images.items():
        need(re.fullmatch(r'sha256:[a-f0-9]{64}',image),'cold_role_image_not_immutable:'+role)
        actual=run('docker','image','inspect','--format','{{.Id}}',image,timeout=10).decode().strip()
        need(actual==image,'cold_role_image_not_local_available:'+role)
    geo=geography(spec['geography'],stage/'frozen-geography',validate_only=True)
    result={'specSha256':args.spec_sha,'stage':str(stage),'sourceSha256':spec['originalSha256'],
            'sourceBytes':original.stat().st_size,'commit':spec['commit'],'tree':spec['tree'],'images':images,
            'geography':geo,'stockSeeds':len(seeds),'preReaderParent':True,'noMutation':True}
    return result


def plan_parent(args):
    value=validate_parent_spec(args);print(physical.canonical({'planSha256':digest(value),**value}).decode())


def provision(args):
    current=validate_parent_spec(args)
    need(digest(current)==args.approve_plan,'cold_parent_reviewed_plan_changed')
    artifacts=physical.artifact_root(args.root)
    spec=physical.pinned(args.spec,args.spec_sha)
    stage=physical.private_stage(Path(spec['stage']))
    need(spec['originalSha256'] in gate.FULL_ORIGINALS and not stage.exists(),'cold_parent_stage_not_fresh')
    physical.guard(stage,spec)
    need(not (artifacts/'physical-active.json').exists() and not (artifacts/'cold-parent-active.json').exists(),'cold_existing_reader_fork_or_parent_not_retired')
    # The installed, retained private stock fixture inputs are separately
    # pinned by the existing stock roster, not sourced from an active app.
    source=scoped_file(spec['releasePin'])
    release=json.loads(source.read_bytes())
    need(release['producerCommit']==spec['commit'] and release['producerTree']==spec['tree'],
         'cold_stock_release_reader_not_pinned')
    original=scoped_file(spec['original'],512*1024**2)
    need(spec['original']['sha256']==spec['originalSha256'],'cold_original_source_pin_differs')
    # Verify all known source-only helper and seed paths before any starts.
    for item in spec['legacyFiles']:
        scoped_file(item,2*1024**2)
    with physical.serial(artifacts):
        need(not (artifacts/'cold-parent-active.json').exists() and not (artifacts/'physical-active.json').exists(),
             'cold_existing_reader_fork_or_parent_not_retired')
        marker=artifacts/('cold-parent-intent-'+spec['originalSha256']+'.json')
        intent={'stage':str(stage),'specSha256':args.spec_sha,'originalSha256':spec['originalSha256'],'at':physical.now()}
        physical.write_once(artifacts/'cold-parent-active.json',intent)
        physical.write_once(marker,intent)
        stage.mkdir(mode=0o700)
        runtime=emit_runtime(Path(spec['repo']),spec['commit'],spec['tree'],spec['assembler'],spec['compilerReceipt'],stage/'src')
        physical.write_once(artifacts/('cold-parent-runtime-'+spec['originalSha256']+'.json'),runtime)
        copy_named(spec['diagFiles'],stage,prefix='diag')
        copy_named(spec['frozenStockFiles'],stage,prefix='frozen-stock')
        geo=geography(spec['geography'],stage/'frozen-geography')
        physical.write_once(artifacts/('cold-parent-geography-'+spec['originalSha256']+'.json'),geo)
        physical.write_once(stage/'source-builds.json',{'release':release})
        physical.guard(stage,spec)
        # All actual provisioning routines come from the independently
        # pinned stock cold fixture, including real PG schema/role setup.
        # It initializes an empty database and never compiles source output.
        stack=stock_module(spec,stage)
        stack.guard=lambda:physical.guard(stage,spec)
        need(spec['actor']==stack.ACTOR,'cold_actor_not_stock_private_fixture')
        stack.setup()
        roster=stock_roster(stage,spec)
        physical.inspect_roster(roster)
        pg=roster['roles']['pg']['id'];zero=empty_census(pg)
        raw=run('docker','exec',pg,'psql','-XqAt','-v','ON_ERROR_STOP=1','-U','postgres','-d','engine',
                '-c',"SELECT paused FROM settings WHERE id=1",timeout=15).decode().strip()
        need(raw=='t','cold_private_reader_not_paused')
        current=run('docker','exec',pg,'psql','-XqAt','-v','ON_ERROR_STOP=1','-U','postgres','-d','cabo_geo',
                    '-c',"""SELECT json_build_object('releaseId',r.release_id,'manifestSha256',r.manifest_sha256)
                  FROM rockexplorer.navigation_runtime_state s JOIN rockexplorer.approach_network_releases r ON r.release_id=s.network_release_id WHERE s.singleton""",timeout=15)
        need(json.loads(current)=={k:geo[k] for k in ('releaseId','manifestSha256')},'cold_pg_geographic_release_differs')
        aux=start_auxiliary(roster['roles'],stage,fork=False)
        # The normal authenticated API is deliberately available without its
        # deterministic worker thread until admission. No /health false pass.
        run('docker','exec','-d',roster['roles']['engine']['id'],'python','-B','-m','uvicorn',
            'rockingest_engine.api:app','--host','0.0.0.0','--port','4105','--no-access-log',timeout=20)
        result={'stage':str(stage),'roles':roster['roles'],'empty':zero,'paused':True,
                'geography':geo,'auxiliary':aux,'sourceReaderStarted':False,'admissionPending':True}
        path=artifacts/('cold-parent-roster-'+spec['originalSha256']+'.json');physical.write_once(path,roster)
        receipt=artifacts/('cold-parent-ready-'+spec['originalSha256']+'.json');physical.write_once(receipt,result)
        print(physical.canonical({'roster':str(path),'rosterSha256':hashfile(path),'readinessSha256':hashfile(receipt)}).decode())


def controller_base(stage,roster,image,name):
    return ['docker','run','--rm','--pull=never','--name',stage.name+'-'+name,
            '--label','de.topomare.task='+stage.name,'--network',roster['networkId'],
            '--cgroup-parent','topomare-work-heavy.slice','--cpu-shares','112','--cpus','.35',
            '--memory','512m','--memory-swap','512m','--pids-limit','60','--read-only',
            '--cap-drop','ALL','--security-opt','no-new-privileges','--user','0:0',
            '--tmpfs','/tmp:rw,nosuid,nodev,size=32m']


def mount(path,dest,readonly=True):
    return ['--mount',f'type=bind,src={path},dst={dest}'+(',readonly' if readonly else '')]


def private_credentials(stage):
    paths={'engine-db':stage/'config/runner/database','engine-token':stage/'config/runner/intake-token',
           'owner-db':stage/'config/api/database','owner-token':stage/'config/runner/producer',
           'ca':stage/'config/runner/catalog-ca','observer-token':stage/'config/runner/observer-token'}
    for p in paths.values():
        need(p.is_file() and p.resolve()==p and 0<p.stat().st_size<=65536 and not p.stat().st_mode&0o022,
             'cold_private_scoped_credential_unavailable')
    return paths


def admission(args):
    artifacts=physical.artifact_root(args.root)
    spec=physical.pinned(args.spec,args.spec_sha)
    stage=physical.private_stage(Path(spec['stage']))
    roster=physical.pinned(args.roster,args.roster_sha)
    need(roster['stage']==str(stage),'cold_admission_roster_mismatch')
    original=scoped_file(spec['original'],512*1024**2)
    sha=spec['originalSha256'];need(sha==spec['original']['sha256'],'cold_original_source_pin_differs')
    creds=private_credentials(stage)
    tools=Path(__file__).resolve().parent
    with physical.serial(artifacts):
        current=physical.pinned(artifacts/'cold-parent-active.json')
        need(current['stage']==str(stage) and current['originalSha256']==sha and current['specSha256']==args.spec_sha,
             'cold_admission_active_parent_mismatch')
        physical.guard(stage,spec);physical.inspect_roster(roster)
        empty_census(roster['roles']['pg']['id'])
        # Independent controller, not candidate/engine: one bounded source
        # upload and owner read, only explicit private grant files mounted.
        intent=artifacts/('cold-admission-intent-'+sha+'.json')
        physical.write_once(intent,{'sourceSha256':sha,'specSha256':args.spec_sha,'rosterSha256':args.roster_sha,'at':physical.now()})
        image=roster['roles']['engine']['image'];cmd=controller_base(stage,roster,image,'admit')
        cmd+=mount(tools,'/checker')+mount(artifacts,'/artifacts',False)+mount(original,'/input/'+original.name)
        for name in ('engine-db','engine-token','owner-db','owner-token','ca'):
            cmd+=mount(creds[name],'/credentials/'+name)
        cmd+=['-e','ENGINE_DATABASE_URL_FILE=/credentials/engine-db','-e','PYTHONPATH=/app/engine:/app/adapters',
              '--entrypoint','python',image,'-B','/checker/engineering_replay_admission.py','capture-upload',
              '--root','/artifacts','--original','/input/'+original.name,'--original-sha256',sha,
              '--actor',spec['actor'],'--engine-origin','http://intake-client:4105',
              '--engine-token-file','/credentials/engine-token','--owner-origin','https://owner:8443',
              '--owner-token-file','/credentials/owner-token','--owner-database-url-file','/credentials/owner-db',
              '--tls-ca-file','/credentials/ca','--confirm-private-qualification','workers-stopped-and-paused']
        import subprocess
        p=subprocess.run(cmd,capture_output=True,timeout=600)
        if p.returncode:
            # Checker admission outputs typed nonsecret JSON on failure.
            try: why=json.loads(p.stderr)
            except (ValueError,TypeError):why={}
            safe=why.get('error')
            physical.write_once(artifacts/('cold-admission-held-'+sha+'.json'),
                                {'exit':p.returncode,'diagnostic':safe if isinstance(safe,str) and re.fullmatch(r'[a-z_]{1,120}',safe) else 'ordinary_controller_refused'})
            raise physical.PhysicalError('cold_ordinary_admission_not_verified')
        out=json.loads(p.stdout)
        need(out['source']['originalSha256']==sha,'cold_admission_returned_wrong_source')
        physical.inspect_roster(roster) # the independent transient is gone
        physical.database_zero(roster['roles']['pg']['id'],out['source'])
        physical.write_once(artifacts/('cold-admission-receipt-'+sha+'.json'),out)
        print(physical.canonical(out).decode())


def materialize_fork(args):
    artifacts=physical.artifact_root(args.root)
    spec=physical.pinned(args.runtime_spec,args.runtime_spec_sha)
    with physical.serial(artifacts):
        active=physical.pinned(artifacts/'physical-active.json',args.active_sha)
        stage=physical.private_stage(Path(active['stage']))
        need((spec['commit'],spec['tree'])==(active['commit'],active['tree']),'cold_fork_runtime_not_planned_git')
        proof=emit_runtime(Path(spec['repo']),spec['commit'],spec['tree'],spec['assembler'],spec['compilerReceipt'],stage/'src')
        marker=artifacts/('physical-runtime-'+active['runId']+'.json');physical.write_once(marker,proof)
        print(physical.canonical({'runtime':str(marker),'sha256':hashfile(marker)}).decode())


def retire_parent(args):
    artifacts=physical.artifact_root(args.root)
    with physical.serial(artifacts):
        active_path=artifacts/'cold-parent-active.json'
        active=physical.pinned(active_path,args.active_sha)
        roster=physical.pinned(args.roster,args.roster_sha)
        stage=physical.private_stage(Path(active['stage']))
        need(roster['stage']==str(stage),'cold_retire_parent_roster_mismatch')
        state=replay.load_checked(artifacts,replay.descriptor(artifacts,args.state_manifest))
        need(hashfile(args.state_manifest)==args.state_sha and state['sourceRosterSha256']==args.roster_sha and
             state['bind']['originalSha256']==active['originalSha256'],'cold_retire_parent_snapshot_changed')
        checkpoint=replay.load_checked(artifacts,replay.descriptor(artifacts,args.checkpoint))
        need(hashfile(args.checkpoint)==args.checkpoint_sha and checkpoint['originalSha256']==active['originalSha256'] and
             checkpoint['derived']==physical.ZERO,'cold_retire_parent_checkpoint_changed')
        census=state['zeroCensusSha256']
        for component in ('producer','receiver','storage'):
            wrap=artifacts/('physical-'+component+'-'+census+'.json')
            desc=replay.descriptor(artifacts,wrap)
            need(checkpoint[component+'StateSha256']==desc['sha256'] and
                 replay.load_checked(artifacts,desc)['stateManifestSha256']==args.state_sha,
                 'cold_retire_parent_checkpoint_wrapper_differs')
        roots=[Path(p) for values in state['roots'].values() for p in values]
        need(physical.manifest(artifacts/state['snapshotPath'],roots)==state['state'],'cold_retire_parent_snapshot_bytes_changed')
        network=physical.get_network(roster['networkId'])
        need(not network.get('Containers') and network.get('Labels',{}).get('de.topomare.task')==stage.name,
             'cold_retire_parent_network_not_quiesced')
        physical.retire_stopped_roles(roster,stage)
        run('docker','network','rm',roster['networkId'],timeout=20)
        # The immutable separately copied pre-reader checkpoint and its
        # census/HTTP receipts are retained. This exact original private
        # stage is disposable after the copied bytes are independently verified.
        if args.remove_stage:shutil.rmtree(stage)
        receipt={'stage':str(stage),'originalSha256':active['originalSha256'],'checkpointSha256':args.checkpoint_sha,
                 'stateSha256':args.state_sha,'retiredAt':physical.now(),'originalStageRemoved':bool(args.remove_stage)}
        physical.write_once(artifacts/('cold-parent-retired-'+active['originalSha256']+'.json'),receipt)
        active_path.rename(artifacts/('cold-parent-active-retired-'+active['originalSha256']+'.json'))
        print(physical.canonical(receipt).decode())


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__);sub=parser.add_subparsers(dest='phase',required=True)
    for phase in ('plan-parent','provision','admission'):
        p=sub.add_parser(phase)
        for arg in ('root','spec'):p.add_argument('--'+arg,type=Path,required=True)
        p.add_argument('--spec-sha',required=True)
        if phase=='provision':p.add_argument('--approve-plan',required=True)
        if phase=='admission':
            p.add_argument('--roster',type=Path,required=True);p.add_argument('--roster-sha',required=True)
    p=sub.add_parser('materialize-fork')
    for arg in ('root','runtime-spec'):p.add_argument('--'+arg,type=Path,required=True)
    for arg in ('runtime-spec-sha','active-sha'):p.add_argument('--'+arg,required=True)
    p=sub.add_parser('retire-parent')
    for arg in ('root','roster','state-manifest','checkpoint'):p.add_argument('--'+arg,type=Path,required=True)
    for arg in ('roster-sha','state-sha','checkpoint-sha','active-sha'):p.add_argument('--'+arg,required=True)
    p.add_argument('--remove-stage',action='store_true')
    args=parser.parse_args(argv)
    try:
        need(os.geteuid()==0,'cold_root_operator_required')
        with physical.host_lane():
            {'plan-parent':plan_parent,'provision':provision,'admission':admission,'materialize-fork':materialize_fork,'retire-parent':retire_parent}[args.phase](args)
        return 0
    except physical.PhysicalError as exc:
        print(physical.canonical({'error':str(exc)}).decode(),file=sys.stderr)
    except Exception:
        print(physical.canonical({'error':'cold_ordinary_operation_unavailable'}).decode(),file=sys.stderr)
    return 2


if __name__=='__main__':
    raise SystemExit(main())
