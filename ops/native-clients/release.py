#!/usr/bin/env python3
"""Guarded role packaging and normal direct-release handoff (no provider credentials)."""
import argparse,datetime,fcntl,hashlib,importlib.util,json,os,re,signal,stat,subprocess as sp,sys,tempfile,time
from pathlib import Path
OLD=OLD_TREE=BASE_REF=BASE_ID=OLD_AUTOMATION=BASE_RUNTIME_REVISION=None
REGISTRY='169.254.74.1:5055/topomare/'
ENGINE_REPO=REGISTRY+'rockingest-engine-qualified'
AUTOMATION_REPO=REGISTRY+'rockingest-automation-qualified'
HOST_ROOT=Path('/srv/topomare-hot/staging')
GUARD='/usr/local/libexec/topomare-guarded-build'
HOST_PROFILE='/etc/topomare/host-profile.json'
PINS='ops/native-clients/pins.json'
VERSIONS={}
PREFIX=None
DIGEST=re.compile(r'sha256:[a-f0-9]{64}\Z')
HEX=re.compile(r'[a-f0-9]{64}\Z')
COMMIT=re.compile(r'[a-f0-9]{40}\Z')
def require(ok,why):
    if not ok:raise ValueError(why)
def sha(data):return hashlib.sha256(data).hexdigest()
def canonical(x):return (json.dumps(x,sort_keys=True,separators=(',',':'))+'\n').encode()
HEAVY_LOCK=Path('/run/topomare/heavy-work.lock')
HEAVY_FD_ENV='ROCKINGEST_HEAVY_WORK_FD'
_PENDING_GUARDS=[] # exact child handles; never unlock or kill uncertain guard
class HeavyLaneDeferred(ValueError):pass
def inherited_heavy_fd(*,required=False,lock_path=None,expected_uid=0):
    raw=os.environ.get(HEAVY_FD_ENV)
    if raw is None:
        require(not required,'native_release_heavy_work_fd_missing')
        return None
    require(re.fullmatch(r'[1-9][0-9]{0,8}',raw) and int(raw)>2,'native_release_heavy_work_fd_invalid')
    fd=int(raw);target=lock_path or HEAVY_LOCK
    try:
        st=os.fstat(fd);pathstat=target.lstat()
        require(target.resolve(strict=True)==target and stat.S_ISREG(st.st_mode) and stat.S_ISREG(pathstat.st_mode)
                and st.st_uid==pathstat.st_uid==expected_uid and st.st_nlink==pathstat.st_nlink==1
                and (st.st_dev,st.st_ino)==(pathstat.st_dev,pathstat.st_ino),'native_release_heavy_work_fd_wrong_file')
        # fdinfo is tied to this actual inherited open file description.
        # Unlike flock(LOCK_EX), this proof cannot acquire a missing lock.
        with open('/proc/self/fdinfo/'+str(fd),'r',encoding='ascii') as f:info=f.read(8192)
        locked=[]
        for line in info.splitlines():
            q=re.fullmatch(r'lock:\s+\d+:\s+FLOCK\s+ADVISORY\s+WRITE\s+-?\d+\s+([0-9a-fA-F]+):([0-9a-fA-F]+):(\d+)\s+0\s+EOF',line)
            if q:locked.append((int(q[1],16),int(q[2],16),int(q[3])))
        require(any(ino==st.st_ino for _,_,ino in locked),'native_release_heavy_work_fd_not_exclusively_locked')
        # Kernel fdinfo may report the backing device for an overlay mount;
        # path/fd equality above uses the visible VFS device and inode. The
        # lock records here belong to that exact open file description.
    except (FileNotFoundError,OSError,UnicodeError) as e:
        raise ValueError('native_release_heavy_work_fd_unavailable') from e
    return fd
def guarded_inheritance():
    fd=inherited_heavy_fd()
    return {'pass_fds':(fd,)} if fd is not None else {}
def cmd(*args,timeout=30,body=None):
    argv=[str(v) for v in args]
    if argv[0]==GUARD:
        # The guard may still own its stock storage lease after a caller
        # timeout. Retain the same heavy-work FD in that actual process and
        # do not terminate the wrapper or close its output pipe underneath it.
        kwargs=guarded_inheritance()
        with tempfile.TemporaryFile() as out,tempfile.TemporaryFile() as err:
            child=sp.Popen(argv,stdin=sp.PIPE if body is not None else sp.DEVNULL,stdout=out,stderr=err,**kwargs)
            try:child.communicate(body,timeout=timeout)
            except sp.TimeoutExpired:
                if child.poll() is None:
                    _PENDING_GUARDS.append(child);raise RuntimeError('guarded_build_cancel_is_pending_leave_lease') from None
                raise
            out.seek(0);stdout=out.read(8*1024*1024+1)
        require(child.returncode==0,'command_failed:'+argv[0]+':'+argv[1]+':'+str(child.returncode))
    else:
        x=sp.run(argv,input=body,stdout=sp.PIPE,stderr=sp.PIPE,timeout=timeout)
        require(x.returncode==0,'command_failed:'+argv[0]+':'+str(argv[1] if len(argv)>1 else '')+':'+str(x.returncode));stdout=x.stdout
    require(len(stdout)<=8*1024*1024,'command_output_too_large')
    return stdout
def git(src,*args):return cmd('git','-C',src,*args)
def git_file(src,rev,name):return git(src,'show',rev+':'+name)
def direct(p,limit=8*1024*1024):
    p=Path(p);s=p.lstat();require(p.resolve()==p and stat.S_ISREG(s.st_mode) and s.st_uid==0 and not s.st_mode&0o022 and s.st_nlink==1 and s.st_size<=limit,'unsafe_operator_input');return p.read_bytes()
def write(p,obj):
    data=obj if isinstance(obj,bytes) else canonical(obj)
    with p.open('xb') as f:f.write(data);f.flush();os.fsync(f.fileno())
    return sha(data)
def fsync_dir(p):
    fd=os.open(p,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:os.fsync(fd)
    finally:os.close(fd)
def pinned(p,pin):
    raw=direct(p);require(HEX.fullmatch(pin) and sha(raw)==pin,'operator_receipt_pin_changed');return json.loads(raw)
def module():
    p=Path(__file__).resolve().with_name('release_runtime.py')
    direct(p)
    spec=importlib.util.spec_from_file_location('release_runtime',p)
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m
def schema_version(src,revision):
    raw=git_file(src,revision,'engine/rockingest_engine/db.py').decode()
    hit=re.findall(r'^SCHEMA_VERSION = (\d+)$',raw,re.M)
    require(len(hit)==1,'native_schema_source_invalid')
    return int(hit[0])
def set_runtime(plan):
    global OLD,OLD_TREE,BASE_REF,BASE_ID,OLD_AUTOMATION,BASE_RUNTIME_REVISION,VERSIONS,PREFIX
    old=plan['prior'];OLD=old['commit'];OLD_TREE=old['tree'];BASE_REF=old['engineReference']
    BASE_ID=old['engineImageId'];OLD_AUTOMATION=old['automationReference'];BASE_RUNTIME_REVISION=old['engineRuntimeCommit']
    VERSIONS=dict(plan['source']['versions'])
    PREFIX='/opt/rockingest-native-clients-'+plan['source']['nativePinsSha256'][:16]
SUPPORTED_INSTALLER_MIGRATION=('3cd2120c442e46e9675ca5b4f6ce9de6e6f08fe9b5337f2eefed1b39fdf4f9a2','0110c001cab515f0601141f001a83cf37ece106c81b98e20b438f2e7ec37c0be')
def installer_migration(src,actual,active):
    old=sha(git_file(src,actual,INSTALLER));new=sha(git_file(src,active,INSTALLER))
    proof=json.loads(git_file(src,active,'ops/native-clients/installer-lineage.json'))
    require((old,new)==SUPPORTED_INSTALLER_MIGRATION and proof=={'contract':'rockingest.native-client-installer-unit-lineage.v1','priorInstallerSha256':old,
                    'controllerInstallerSha256':new,'normalCLI':'unchanged','receiptContract':'rockingest.native-client-build.v1',
                    'unitContract':'rockingest.native-client-build-unit.v1','pinsChangeAllowed':False} and
            git_file(src,actual,PINS)==git_file(src,active,PINS),'engine_installer_migration_not_exact')
    return proof

def immutable_runtime_lineage(src,actual,active):
    require(COMMIT.fullmatch(actual) and git(src,'merge-base','--is-ancestor',actual,active)==b'','engine_image_not_current_ancestor')
    changed=git(src,'diff','--name-only',actual,active).decode().splitlines()
    # An operations-only source transition may keep the exact qualified role
    # image. It cannot relabel or silently admit a changed provider package.
    safe={'ops/direct-release/deploy.py'}
    if INSTALLER in changed:
        installer_migration(src,actual,active);safe.add(INSTALLER)
    require(all(f in safe or f.startswith('docs/') or (f.startswith('ops/native-clients/') and f not in (PINS,INSTALLER)) for f in changed),'engine_runtime_revision_differs_from_source')
    return changed
def current_release(m,prior_src):
    current=(m.BASE/'direct-current').resolve(strict=True);old=json.loads(direct(current/'.direct-source.json'))
    require(old.get('commit') and old.get('tree') and current==m.BASE/'releases'/old['commit'],'active_direct_source_invalid')
    source_identity(prior_src,old['commit'],old['tree'],origin=False)
    env=dict(l.split('=',1) for l in direct(m.ENV).decode().splitlines() if '=' in l)
    require(env['ROCKINGEST_RELEASE_COMMIT']==old['commit'] and env['ROCKINGEST_RELEASE_TREE']==old['tree'],'active_release_env_changed')
    ref=immutable_ref(ENGINE_REPO,env['ROCKINGEST_ENGINE_IMAGE']);i=image(ref)
    label=i['Config']['Labels']['org.opencontainers.image.revision']
    require(ref in i['RepoDigests'],'active_engine_image_source_changed')
    diff=immutable_runtime_lineage(prior_src,label,old['commit'])
    prior={'commit':old['commit'],'tree':old['tree'],'engineReference':ref,'engineImageId':i['Id'],'engineRuntimeCommit':label,'runtimeOpsOnlyDiff':diff,'automationReference':env['ROCKINGEST_AUTOMATION_IMAGE'],'schemaVersion':schema_version(prior_src,old['commit']),'stockDeploySha256':sha(git_file(prior_src,old['commit'],'ops/direct-release/deploy.py'))}
    if INSTALLER in diff:
        migration=installer_migration(prior_src,label,old['commit'])
        peer=m.peer('rockingest-engine-1');require(peer['imageId']==i['Id'],'engine_installer_migration_runtime_changed')
        raw=cmd('docker','exec',peer['id'],'sha256sum','/app/native-client-install.mjs','/app/native-client-pins.json',timeout=15).decode().strip().split()
        pin=sha(git_file(prior_src,label,PINS))
        require(raw==[migration['priorInstallerSha256'],'/app/native-client-install.mjs',pin,'/app/native-client-pins.json'] and m.peer('rockingest-engine-1')==peer,'engine_installer_migration_runtime_bytes_changed')
        prior['runtimeInstallerLineage']={**migration,'actualRuntimeInstallerSha256':raw[0],'actualRuntimePinsSha256':pin,'runtimeImageId':i['Id'],'runtimeCommit':label}
    return prior
def image(ref):
    x=json.loads(cmd('docker','image','inspect','--format','{{json .}}',ref))
    require(DIGEST.fullmatch(x['Id']) and x['Os']=='linux' and x['Architecture']=='amd64','image_architecture_or_identity');return x
def maybe_image(ref):
    x=sp.run(['docker','image','inspect','--format','{{json .}}',str(ref)],stdout=sp.PIPE,stderr=sp.PIPE,timeout=20)
    if x.returncode:
        require(x.returncode==1 and (b'No such image' in x.stderr or b'No such object' in x.stderr),'image_absence_unproven');return None
    return json.loads(x.stdout)
def engine_base(m):
    x=image(BASE_REF);require(x['Id']==BASE_ID and BASE_REF in x['RepoDigests'] and 0<len(x['RootFS']['Layers'])<=110 and x['Config']['Labels']['org.opencontainers.image.revision']==BASE_RUNTIME_REVISION,'engine_exact_base_changed')
    return x
def parse_pins(raw):
    x=json.loads(raw);require(x['contract']=='rockingest.native-client-pins.v1' and x['platform']=='linux-x64-glibc' and x['registry']=='https://registry.npmjs.org','native_manifest_contract_changed')
    ps=x['providers'];require(len(ps)==4 and {p['command'] for p in ps}=={'codex','claude','gemini','grok'} and all(re.fullmatch(r'\d+\.\d+\.\d+',p['version']) for p in ps),'approved_versions_invalid')
    require(len({p['package'] for p in ps})==4 and all(p['roles']==(['engine'] if p['command']=='grok' else ['engine','auto_patch']) for p in ps),'all_four_roles_not_bound')
    require(all(re.fullmatch(r'sha512-[A-Za-z0-9+/]{86}==',p['integrity']) and p['tarball'].startswith('https://registry.npmjs.org/') for p in ps),'manifest_integrity_invalid')
    return x
def source_identity(src,commit=None,tree=None,origin=True):
    require(src.is_absolute() and src.resolve()==src and src.stat().st_uid==0 and not src.stat().st_mode&0o022 and not git(src,'status','--porcelain').strip(),'source_not_exact_clean_main')
    actual=git(src,'rev-parse','HEAD','refs/heads/main','HEAD^{tree}').decode().splitlines()
    require(len(actual)==3 and actual[0]==actual[1] and all(COMMIT.fullmatch(i) for i in actual),'main_identity_invalid')
    if origin:
        require(git(src,'rev-parse','refs/remotes/origin/main').decode().strip()==actual[0],'source_not_local_published_main')
        remote=git(src,'ls-remote','--exit-code','origin','refs/heads/main').decode().splitlines()
        require(remote==[actual[0]+'\trefs/heads/main'],'source_not_current_authenticated_remote_main')
    require(commit is None or (actual[0],actual[2])==(commit,tree),'source_pin_changed')
    return actual[0],actual[2]
def changes(src,commit):
    raw=git(src,'diff','--name-status','--no-renames',OLD,commit).decode().splitlines()
    # Daily updater can change only the official pin roster. A changed
    # installer, Dockerfile, route policy, schema or application source
    # requires its separate normal engineering release and cannot piggyback.
    require(raw==['M\t'+PINS],'unrelated_or_unmapped_product_change')
    for file in ('engine/Dockerfile','workers/auto_patch/Dockerfile'):
        text=git_file(src,commit,file).decode()
        require(PINS in text and INSTALLER in text,'stock_client_installer_not_wired')
    require(git(src,'rev-parse',OLD+'^{tree}').decode().strip()==OLD_TREE and git(src,'merge-base','--is-ancestor',OLD,commit)==b'','wrong_production_ancestry')
    return [PINS]
def source_meta(src,commit=None,tree=None,origin=True):
    commit,tree=source_identity(src,commit,tree,origin=origin);files=changes(src,commit)
    raw=git_file(src,commit,PINS);pins=parse_pins(raw)
    return {'commit':commit,'tree':tree,'nativePinsSha256':sha(raw),'officialLatestSha256':pins['officialLatestReceiptSha256'],'changedPaths':files,'versions':{p['command']:p['version'] for p in pins['providers']},'stockDeploySha256':sha(git_file(src,commit,'ops/direct-release/deploy.py'))}
def active(m,commit,tree,engine_ref,ident,automation,readers,initial=False):
    m.SCHEMA_VERSION=schema_version(Path(ACTIVE_PRIOR_SOURCE),OLD)
    m.TREES[commit]=tree;m.REGISTRY[commit]=engine_ref;m.IMAGE[commit]=ident
    snap=m.snapshot(commit,verify_caps=True);env=dict(line.split('=',1) for line in direct(m.ENV).decode().splitlines() if '=' in line)
    require(env['ROCKINGEST_AUTOMATION_IMAGE']==automation,'configured_automation_ref_changed')
    current=m.current_signed_set()
    if initial:require(current==readers,'signed_plan_observation_changed')
    return {'live':snap,'automationReference':automation,'signedReaders':m.reader_health(current)}
def relevant_readers(value):
    x=dict(value);x.pop('observedSignedSetSha256',None)
    # Container IDs witness what was observed, not the signed semantic role.
    # reader_health already proves each current container healthy with exact
    # image and stock config; an unrelated healthy recreation is not drift.
    x['roles']={r:{k:v for k,v in role.items() if k!='containerId'} for r,role in x['roles'].items()}
    return x
def same_baseline(before,after):
    a=dict(before);b=dict(after)
    a['signedReaders']=relevant_readers(a['signedReaders']);b['signedReaders']=relevant_readers(b['signedReaders'])
    return a==b
def immutable_ref(repo,ref):
    require(ref.startswith(repo+'@') and DIGEST.fullmatch(ref.split('@')[-1]),'registry_reference_not_immutable')
    return ref
def qualify_old_auto(ref):
    # Future official releases have an actual immutable automation reference.
    # No assumption about the role's internal source revision; it may be an
    # older known image, while the committed direct env is authoritative.
    immutable_ref(AUTOMATION_REPO,ref);x=image(ref)
    require(ref in x['RepoDigests'] and COMMIT.fullmatch(x['Config']['Labels']['org.opencontainers.image.revision']),'prior_automation_provenance_changed')
    return {'mode':'immutable_prior_role','configuredReference':ref,'runnableImageProven':True,'reference':ref,'imageId':x['Id'],'sourceRevision':x['Config']['Labels']['org.opencontainers.image.revision']}
def decision_info(args):
    global ACTIVE_PRIOR_SOURCE
    x=pinned(args.plan,args.sha256)
    require(x['contract']=='rockingest.native-client-release-decision.v1' and set(x)=={'contract','source','priorSource','root','releaseCommit','releaseTree','currentSignedReleaseSha256','pinsSha256','officialLatestSha256'},'decision_contract_invalid')
    require(all(HEX.fullmatch(x[k]) for k in ('currentSignedReleaseSha256','pinsSha256','officialLatestSha256')) and all(COMMIT.fullmatch(x[k]) for k in ('releaseCommit','releaseTree')),'decision_identity_invalid')
    args.root=Path(x['root']);args.source=Path(x['source']);args.prior_source=Path(x['priorSource']);args.readers_sha=x['currentSignedReleaseSha256']
    ACTIVE_PRIOR_SOURCE=str(args.prior_source)
    return x
def plan(args):
    global OLD,OLD_TREE,BASE_REF,BASE_ID,OLD_AUTOMATION,BASE_RUNTIME_REVISION
    decision=decision_info(args);m=module();m.pressure();prior=current_release(m,args.prior_source)
    OLD=prior['commit'];OLD_TREE=prior['tree'];BASE_REF=prior['engineReference'];BASE_ID=prior['engineImageId'];OLD_AUTOMATION=prior['automationReference'];BASE_RUNTIME_REVISION=prior['engineRuntimeCommit']
    engine_base(m);s=source_meta(args.source,decision['releaseCommit'],decision['releaseTree'],origin=False)
    require(s['nativePinsSha256']==decision['pinsSha256'] and s['officialLatestSha256']==decision['officialLatestSha256'],'official_pin_decision_changed')
    require(prior['stockDeploySha256']==s['stockDeploySha256'],'stock_direct_release_changed')
    require(schema_version(args.source,s['commit'])==prior['schemaVersion'],'release_cannot_change_schema')
    prior_pins=parse_pins(git_file(args.prior_source,OLD,PINS))
    old_versions={p['command']:p['version'] for p in prior_pins['providers']}
    require(old_versions!=s['versions'] and all(tuple(map(int,s['versions'][k].split('.')))>=tuple(map(int,v.split('.'))) for k,v in old_versions.items()),'native_versions_unchanged_or_regressed')
    before=active(m,OLD,OLD_TREE,BASE_REF,BASE_ID,OLD_AUTOMATION,args.readers_sha,initial=not (args.root/'plan.json').exists())
    result={'contract':'rockingest.native-client-release-plan.v1','source':s,'sourcePath':str(args.source),'priorSourcePath':str(args.prior_source),'prior':prior,'baseReference':BASE_REF,'baseImageId':BASE_ID,'before':before,'readersSha256':args.readers_sha,'decisionSha256':args.sha256,'root':str(args.root),'oldVersions':old_versions,'rollbackAutomation':qualify_old_auto(OLD_AUTOMATION),'activationPermittedWithoutSeparateApproval':False,'builds':{'engine':{'growthGiB':6,'kind':'verified-official-package-units-and-oci-publication'},'automation':{'growthGiB':24,'kind':'compatible-registry-base-or-staged-stock-oci'}}}
    set_runtime(result)
    require(args.root.is_absolute() and args.root.parent==HOST_ROOT and args.root.name.startswith('rockingest-native-release-') and args.root.resolve()==args.root,'release_stage_bad_scope')
    args.root.mkdir(mode=0o700,exist_ok=True);require(args.root.stat().st_uid==0 and stat.S_IMODE(args.root.stat().st_mode)==0o700,'plan_stage_not_private')
    p=args.root/'plan.json'
    if p.exists():
        prior_plan=json.loads(direct(p))
        if prior_plan.get('builds',{}).get('engine',{}).get('kind')=='guarded-cacheonly-verified-rootfs-stream-and-oci-publication':
            result['builds']['engine']=prior_plan['builds']['engine']
        if prior_plan.get('builds',{}).get('automation',{}).get('kind') in ('stock-clean-main-full','compatible-registry-base-or-stock-clean-main-full'):result['builds']['automation']=prior_plan['builds']['automation']
        require(same_baseline(prior_plan['before'],result['before']) and {k:v for k,v in prior_plan.items() if k!='before'}=={k:v for k,v in result.items() if k!='before'},'prior_plan_or_live_basis_changed')
        result=prior_plan;pin=sha(direct(p))
    else:pin=write(p,result)
    print(json.dumps({'planSha256':pin,'planPath':str(args.root/'plan.json'),**result},sort_keys=True))
def plan_open(args):
    global ACTIVE_PRIOR_SOURCE
    x=pinned(args.plan,args.sha256)
    require(x['contract']=='rockingest.native-client-release-plan.v1','operator_plan_identity_changed')
    set_runtime(x);args.plan_sha=args.sha256;args.root=Path(x['root'])
    require(args.root.is_absolute() and args.root.parent==HOST_ROOT and args.root.name.startswith('rockingest-native-release-') and args.root.resolve()==args.root and args.plan==args.root/'plan.json','release_stage_bad_scope')
    require(args.root.stat().st_uid==0 and stat.S_IMODE(args.root.stat().st_mode)==0o700,'plan_stage_not_private')
    ACTIVE_PRIOR_SOURCE=x['priorSourcePath'];src=Path(x['sourcePath'])
    s=source_meta(src,x['source']['commit'],x['source']['tree'],origin=False);require(s==x['source'],'plan_source_changed')
    prior=Path(ACTIVE_PRIOR_SOURCE);source_identity(prior,OLD,OLD_TREE,origin=False)
    if 'runtimeInstallerLineage' in x['prior']:
        recorded=x['prior']['runtimeInstallerLineage'];migration=installer_migration(prior,BASE_RUNTIME_REVISION,OLD)
        require(recorded=={**migration,'actualRuntimeInstallerSha256':migration['priorInstallerSha256'],
                            'actualRuntimePinsSha256':sha(git_file(prior,BASE_RUNTIME_REVISION,PINS)),'runtimeImageId':BASE_ID,'runtimeCommit':BASE_RUNTIME_REVISION},
                'plan_installer_migration_changed')
    require(schema_version(prior,OLD)==x['prior']['schemaVersion'],'plan_prior_schema_changed')
    require(sha(git_file(prior,OLD,'ops/direct-release/deploy.py'))==x['prior']['stockDeploySha256'],'plan_prior_release_tool_changed')
    return x,src
def current_pressure():
    x=Path('/proc/pressure/io').read_text().splitlines()
    return float(next(r for r in x if r.startswith('full ')).split()[1].split('=')[1])
def descendants(pid):
    seen=set();pending=[pid]
    while pending:
        p=pending.pop()
        if p in seen:continue
        seen.add(p);require(len(seen)<256,'guard_process_tree_unbounded')
        try:pending.extend(map(int,Path(f'/proc/{p}/task/{p}/children').read_text().split()))
        except FileNotFoundError:pass
    return seen-{pid}
def verify_build_child(pid,expected):
    try:
        argv=Path(f'/proc/{pid}/cmdline').read_bytes().decode().rstrip('\0').split('\0')
        return len(argv)>2 and Path(argv[0]).name=='docker' and argv[1:3]==['buildx','build'] and expected in argv and 'topomare-guarded' in argv
    except (FileNotFoundError,ProcessLookupError,UnicodeError):return False
def guarded(args,role,expected,body,*,growth_gib=None):
    m=module();m.pressure();guard=[GUARD,'run','--profile',HOST_PROFILE,'--expected-growth-gib',str(growth_gib if growth_gib is not None else 6 if role=='engine' else 24),'--label','rockingest native clients '+role,'--',*map(str,body)]
    log=args.root/(role+'-build.log')
    require(not log.exists(),'one_build_attempt_requires_independent_reconcile')
    with log.open('xb') as f:
        child=sp.Popen(guard,stdout=f,stderr=sp.STDOUT,**guarded_inheritance());cancelled=False;cancelled_at=None;peak=0.0;started=time.monotonic()
        while child.poll() is None:
            time.sleep(1);value=current_pressure();peak=max(peak,value)
            if not cancelled:
                try:m.pressure(running=True);hold=False
                except Exception:hold=True
                if value>=8 or hold or time.monotonic()-started>(4200 if role=='automation' else 2100):
                    matches=[p for p in descendants(child.pid) if verify_build_child(p,expected)]
                    if len(matches)==1 and verify_build_child(matches[0],expected):
                        os.kill(matches[0],signal.SIGINT);cancelled=True;cancelled_at=time.monotonic()
            if cancelled and time.monotonic()-cancelled_at>300:
                _PENDING_GUARDS.append(child);raise RuntimeError('guarded_build_cancel_is_pending_leave_lease')
        f.flush();os.fsync(f.fileno())
    report={'returncode':child.returncode,'cancelledByGuard':cancelled,'maxKernelIoFullAvg10':peak}
    write(args.root/(role+'-build-exit.json'),report)
    require(child.returncode==0 and not cancelled,'guarded_build_incomplete_requires_reconcile')
INSTALLER='ops/native-clients/install.mjs'
COMPOSE_HELPERS=('native-layer.py','registry-base.py','node-base-manifest.json','node-base-config.json')
STREAM_HELPERS=COMPOSE_HELPERS+('stream-export.py','stream-publish-core.py','daily-engine-stream.py')
NODE_TOOLCHAIN='sha256:a05717adfe7289e2a0fa36a694dc430a510adab6467c7036e51551198935abef'
def engine_dockerfile(source,meta,plan_sha=None):
    start=git_file(source,meta['commit'],'engine/Dockerfile').decode().splitlines()[0]
    require(start=='FROM node@'+NODE_TOOLCHAIN+' AS clients','engine_node_toolchain_changed')
    if plan_sha is not None:require(HEX.fullmatch(plan_sha),'engine_cache_scope_invalid')
    # Each new exact plan gets its own deterministic seed key. A prior
    # unrelated cache HIT cannot stand in for this plan's stock stdout.
    scoped='' if plan_sha is None else 'ARG ROCKINGEST_NATIVE_PAYLOAD_SCOPE='+plan_sha+'\n'
    bind='' if plan_sha is None else 'test "$ROCKINGEST_NATIVE_PAYLOAD_SCOPE" = '+plan_sha+' && '
    return (start+'\n'+scoped+
      'RUN --mount=type=bind,source=ops/native-clients,target=/native-install,readonly '+bind+'mkdir -p /opt /app /usr/local/lib/node_modules && TMPDIR='+PREFIX+' NODE_OPTIONS=--max-old-space-size=1024 node /native-install/install.mjs engine '+PREFIX+' /native-install/pins.json && cp /native-install/install.mjs /app/native-client-install.mjs && cp /native-install/pins.json /app/native-client-pins.json && chmod 0644 /app/native-client-install.mjs /app/native-client-pins.json && '
      +' && '.join(['ln -s '+PREFIX+'/bin/'+v+' /usr/local/bin/'+v for v in VERSIONS]+['ln -s '+PREFIX+'/lib/node_modules/'+v+' /usr/local/lib/node_modules/'+v for v in ('@openai','@anthropic-ai','@google','@xai-official')])+'\n').encode()
def payload_tag(commit):return ENGINE_REPO+':native-run-payload-'+commit[:16]
def payload_labels(x):
    s=x['source'];return {'de.topomare.native-client.payload.commit':s['commit'],'de.topomare.native-client.payload.tree':s['tree'],'de.topomare.native-client.payload.pins-sha256':s['nativePinsSha256']}
def role_tag(role,commit):
    return (ENGINE_REPO if role=='engine' else AUTOMATION_REPO)+':native-clients-'+commit[:16]
def engine_labels(x):
    s=x['source'];return {'org.opencontainers.image.revision':s['commit'],'de.topomare.source.tree':s['tree'],'de.topomare.rockingest.native-client-pins-sha256':s['nativePinsSha256'],'de.topomare.native-client.base':BASE_REF}
def verify_engine_config(base,new,x):
    require(new['RootFS']['Layers'][:-1]==base['RootFS']['Layers'] and len(new['RootFS']['Layers'])==len(base['RootFS']['Layers'])+1,'engine_base_diffid_lineage_changed')
    a,b=(json.loads(json.dumps(i['Config'])) for i in (base,new));envkey='ROCKINGEST_ENGINE_REVISION='
    require(b.pop('Labels')==(a.pop('Labels') or {})|engine_labels(x),'engine_runtime_label_changed')
    old,newenv=(i.pop('Env') for i in (a,b))
    require([v for v in old if not v.startswith(envkey)]==[v for v in newenv if not v.startswith(envkey)] and newenv.count(envkey+x['source']['commit'])==1 and a==b,'engine_runtime_config_changed')
def registry_lookup(tag,allow_absent=False):
    # Use the installed registry's explicit CA/mTLS authority, not BuildKit's
    # unrelated default trust store. Only HEAD 404 means absence.
    def checked_module(name):
        path=Path(__file__).resolve().with_name(name)
        direct(path)
        spec=importlib.util.spec_from_file_location(name[:-3],path)
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        return module
    return checked_module('registry-lookup.py').lookup(
        checked_module('registry-base.py'),tag,
        allowed_repositories=(ENGINE_REPO,AUTOMATION_REPO),allow_absent=allow_absent)
def registry_ref(tag):
    return registry_lookup(tag)
def legacy_engine_build(args,x,src):
    # Recover only an already-published, authentic older BuildKit payload.
    # Never launch the old high-I/O image exporter for a new plan.
    m=module();base=engine_base(m);s=x['source'];tag=role_tag('engine',s['commit']);payload=payload_tag(s['commit']);context=args.root/'engine-context'
    receipt=args.root/'engine-payload-buildkit.json'
    helpers=src/'ops/native-clients'
    for name in COMPOSE_HELPERS:require(direct(helpers/name)==git_file(src,s['commit'],'ops/native-clients/'+name),'native_compose_helper_changed:'+name)
    require(receipt.exists(),'legacy_engine_payload_receipt_missing')
    # For known published payload, do not recompile. Even when compose was
    # refused later, pressure clears on a subsequent invocation and the
    # immutable payload registry reference is independently reopened.
    d=json.loads(direct(receipt));digest=d['containerimage.digest'];require(DIGEST.fullmatch(digest),'engine_payload_buildkit_digest_invalid')
    require(registry_ref(payload)==ENGINE_REPO+'@'+digest,'engine_payload_registry_tag_not_build_receipt')
    spec={'base':BASE_REF,'payload':ENGINE_REPO+'@'+digest,'target':tag,'payload_labels':payload_labels(x),'labels':engine_labels(x),'commit':s['commit'],'base_id':BASE_ID,'prefix':PREFIX,'pins':parse_pins(git_file(src,s['commit'],PINS)),'files':{'app/native-client-pins.json':s['nativePinsSha256'],'app/native-client-install.mjs':sha(git_file(src,s['commit'],INSTALLER))}}
    checkpoint=args.root/'engine-compose-input.json'
    if checkpoint.exists():require(direct(checkpoint)==canonical(spec),'engine_payload_compose_receipt_changed')
    else:write(checkpoint,spec)
    final=args.root/'engine-buildkit.json'
    if not final.exists():
        m.pressure()
        helper=helpers/'native-layer.py'
        # A single opaque registry stream and bounded manifest/config writes,
        # never a second copy/upack of payload or retained base layers.
        result=cmd(GUARD,'run','--profile',HOST_PROFILE,'--expected-growth-gib','1','--label','rockingest native one-layer registry composition','--','python3','-B',helper,checkpoint,timeout=1800)
        d2=json.loads(result);require(d2['payloadReference']==spec['payload'] and d2['baseImageId']==BASE_ID and DIGEST.fullmatch(d2['containerimage.digest']),'engine_composed_native_receipt_changed')
        write(final,d2)
    d2=json.loads(direct(final));ref=ENGINE_REPO+'@'+d2['containerimage.digest']
    require(d2['payloadReference']==spec['payload'] and registry_ref(tag)==ref,'engine_registry_composition_receipt_changed')
    return ref
class EngineCheckpointDeferred(ValueError):
    def __init__(self,receipt,checkpoint):
        self.receipt=receipt;self.checkpoint=checkpoint
        super().__init__('engine_verified_checkpoint_pressure_deferred')

def stream_tool(name,src,commit):
    helpers=src/'ops/native-clients'
    require(name in STREAM_HELPERS and direct(helpers/name)==git_file(src,commit,'ops/native-clients/'+name),'native_stream_helper_changed:'+name)
    spec=importlib.util.spec_from_file_location('native_daily_'+name.replace('-','_'),helpers/name)
    mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod);return mod

def engine_stream_pressure(args,checkpoint):
    try:module().pressure()
    except ValueError as e:
        if str(e) not in ('pressure_witness_stale','kernel_io_pressure_refused','io_pressure_refused','wabp_refused','guarded_engine_build_pressure_refused'):raise
        require(checkpoint.is_file(),'engine_verified_checkpoint_missing')
        raise EngineCheckpointDeferred(str(e),{'path':str(checkpoint),'sha256':sha(direct(checkpoint))}) from None

def engine_build(args,x,src):
    historical=any((args.root/n).exists() for n in ('engine-payload-buildkit.json','engine-stream-spec.json','engine-cache-seed.json','engine-build.log'))
    if historical:return legacy_stream_engine_build(args,x,src)
    return official_engine_build(args,x,src)

def write_package_marker(path,value):
    p=Path(__file__).resolve().with_name('resume-upload.py')
    q=importlib.util.spec_from_file_location('native_package_marker',p);m=importlib.util.module_from_spec(q);q.loader.exec_module(m)
    return m.save(path,value)

def package_spec(args,x,src):
    s=x['source'];helper_root=Path(__file__).resolve().parent
    unit_source=git_file(src,s['commit'],INSTALLER)
    require(b'rockingest.native-client-build-unit.v1' in unit_source,'daily_package_stock_unit_api_missing')
    spec={'contract':'rockingest.native-client-daily-package-spec.v1','root':str(args.root),'planSha256':args.plan_sha,
      'sourcePath':str(src),'sourceCommit':s['commit'],'sourceTree':s['tree'],'pinsSha256':s['nativePinsSha256'],
      'installerSha256':sha(git_file(src,s['commit'],INSTALLER)),'unitInstallerSha256':sha(unit_source),'prefix':PREFIX,'nodeManifestDigest':NODE_TOOLCHAIN,
      'nodeConfigDigest':'sha256:37d261af2f28c985300159907b3575517a8d9f1f2f59a64d9c35d61dab65d030'}
    p=args.root/'daily-package-spec.json'
    if p.exists():require(direct(p)==canonical(spec),'daily_package_plan_changed')
    else:write_package_marker(p,spec)
    helper=Path(__file__).resolve().parent/'daily-package.py'
    for n in ('daily-package.py','resume-upload.py','checkpoint-files.py','unit-child.py','native-layer.py','registry-base.py','stream-publish-core.py','release_runtime.py'):
        require(direct(helper.with_name(n))==git_file(src,s['commit'],'ops/native-clients/'+n),'daily_package_helper_changed:'+n)
    return spec,p,helper

def guard_result(raw,contracts):
    found=[]
    for line in raw.splitlines():
        try:v=json.loads(line)
        except (ValueError,UnicodeError):continue
        if isinstance(v,dict) and v.get('contract') in contracts:found.append(v)
    require(len(found)==1,'daily_package_guard_result_unconfirmed')
    return found[0]

def admission_pressure_refusal(raw):
    # Strict old stock guard shape: exactly one admission record, not an
    # arbitrary complaint from a child which might already have dispatched.
    lines=[l for l in raw.splitlines() if l.strip()]
    if len(lines)!=1:return False
    try:v=json.loads(lines[0])
    except (ValueError,UnicodeError):return False
    return isinstance(v,dict) and v.get('schemaVersion')=='topomare.build-admission.v1' and v.get('admitted') is False and isinstance(v.get('pressure'),dict) and v['pressure'].get('admitted') is False

def guarded_package_child(args,body,contracts,timeout,checkpoint):
    serial=str(time.time_ns());root=args.root
    stdout=root/('daily-package-guard-'+serial+'.stdout');stderr=root/('daily-package-guard-'+serial+'.stderr')
    with stdout.open('xb') as fo,stderr.open('xb') as fe:
        child=sp.Popen(list(map(str,body)),stdout=fo,stderr=fe,**guarded_inheritance())
        try:child.wait(timeout=timeout)
        except sp.TimeoutExpired:
            if child.poll() is None:
                _PENDING_GUARDS.append(child);raise RuntimeError('guarded_build_cancel_is_pending_leave_lease') from None
            raise
        fo.flush();fe.flush();os.fsync(fo.fileno());os.fsync(fe.fileno())
    a=direct(stdout);b=direct(stderr)
    write(root/('daily-package-guard-'+serial+'.exit.json'),{'returncode':child.returncode,'stdoutSha256':sha(a),'stderrSha256':sha(b)})
    if child.returncode and admission_pressure_refusal(a+b):
        if checkpoint.exists():raise EngineCheckpointDeferred('guarded_engine_build_pressure_refused',{'path':str(checkpoint),'sha256':sha(direct(checkpoint))})
        raise HeavyLaneDeferred('guarded_engine_build_pressure_refused')
    require(child.returncode==0,'daily_package_guarded_child_unconfirmed')
    return guard_result(a,contracts)

def package_phase(args,x,src,action):
    spec,descriptor,helper=package_spec(args,x,src)
    checkpoint=args.root/'daily-package-checkpoint.json'
    if checkpoint.exists():engine_stream_pressure(args,checkpoint)
    pins=parse_pins(git_file(src,x['source']['commit'],PINS))
    unpacked=sum(q['unpackedBytes'] for p in pins['providers'] for q in (p,*p['runtimeDependencies'],*(v for v in p['linuxX64'] if v['libc'] is None or 'glibc' in v['libc'])))
    growth=max(6,(4*unpacked+1024**3-1)//1024**3+2)
    require(growth<=12,'daily_package_official_storage_bound_exceeded')
    result=guarded_package_child(args,[GUARD,'run','--profile',HOST_PROFILE,'--expected-growth-gib',str(growth),
        '--label','rockingest independently retained official native units','--','python3','-B',helper,action,descriptor,'--spec-sha',sha(direct(descriptor))],
        {'rockingest.native-client-daily-package-deferred.v1','rockingest.native-client-daily-official-payload.v1','rockingest.native-client-daily-official-archives.v1'},10800,checkpoint)
    if result.get('contract')=='rockingest.native-client-daily-package-deferred.v1':
        require(result.get('checkpointSha256')==sha(direct(checkpoint)) and result['reason'] in ('pressure_witness_stale','kernel_io_pressure_refused','io_pressure_refused','wabp_refused','daily_package_pressure'),'daily_package_deferral_unbound')
        raise EngineCheckpointDeferred(result['reason'],{'path':str(checkpoint),'sha256':result['checkpointSha256']})
    require(result.get('planSha256')==args.plan_sha and result.get('pinsSha256')==spec['pinsSha256'],'daily_package_receipt_unbound')
    return result,spec

def official_engine_build(args,x,src):
    s=x['source'];root=args.root;publication=root/'engine-official-publication.json';package=root/'engine-official-payload/payload.json'
    if not package.exists():
        result,spec=package_phase(args,x,src,'engine')
        require(result['contract']=='rockingest.native-client-daily-official-payload.v1' and json.loads(direct(package))==result,'daily_package_final_receipt_changed')
    else:spec,_,_=package_spec(args,x,src)
    checkpoint=root/'daily-package-checkpoint.json';engine_stream_pressure(args,checkpoint)
    payload=json.loads(direct(package));require(payload['contract']=='rockingest.native-client-daily-official-payload.v1' and all(payload[k]==spec[k] for k in ('planSha256','sourceCommit','pinsSha256','installerSha256','unitInstallerSha256')),'daily_package_final_receipt_unbound')
    target=role_tag('engine',s['commit'])
    request={'package':str(package),'packageSha256':sha(direct(package)),'spec':spec,'base':BASE_REF,'baseId':BASE_ID,'baseLayers':len(engine_base(module())['RootFS']['Layers']),'target':target,'labels':engine_labels(x)}
    descriptor=root/'engine-official-publish-spec.json'
    if descriptor.exists():require(direct(descriptor)==canonical(request),'daily_package_publish_plan_changed')
    else:write_package_marker(descriptor,request)
    if not publication.exists():
        helper=Path(__file__).resolve().parent/'daily-package.py'
        value=guarded_package_child(args,[GUARD,'run','--profile',HOST_PROFILE,'--expected-growth-gib','2','--label','rockingest verified official native payload','--',
            'python3','-B',helper,'publish',descriptor,'--spec-sha',sha(direct(descriptor))],
            {'rockingest.native-client-official-oci-publication.v1','rockingest.native-client-daily-package-deferred.v1'},3600,checkpoint)
        if value.get('contract')=='rockingest.native-client-daily-package-deferred.v1':
            require(value.get('checkpointSha256')==sha(direct(checkpoint)) and value['reason'] in ('daily_package_upload_resume_required','pressure_witness_stale','kernel_io_pressure_refused','io_pressure_refused','wabp_refused','daily_package_pressure'),'daily_package_publication_deferral_unbound')
            raise EngineCheckpointDeferred(value['reason'],{'path':str(checkpoint),'sha256':value['checkpointSha256']})
        write_package_marker(publication,value)
    value=json.loads(direct(publication))
    require(value['contract']=='rockingest.native-client-official-oci-publication.v1' and value['provenance']=='verified_official_package_units' and
      value['packageReceiptSha256']==request['packageSha256'] and value['verificationReceiptSha256']==sha(direct(package.parent/'publication-verification.json')) and value['sourceCommit']==s['commit'] and value['baseReference']==BASE_REF and value['baseImageId']==BASE_ID and
      value['targetTag']==target and value['payloadLayerDigest']==payload['layer']['digest'] and value['payloadDiffId']==payload['diffId'] and value['verified']==payload['verifiedLayer'] and
      DIGEST.fullmatch(value['containerimage.digest']),'daily_package_publication_unbound')
    ref=ENGINE_REPO+'@'+value['containerimage.digest'];require(registry_ref(target)==ref,'official_native_registry_publication_changed')
    return ref

def legacy_stream_engine_build(args,x,src):
    # Pre-existing legacy payload is distinct immutable historical evidence.
    if (args.root/'engine-payload-buildkit.json').exists():
        require(not (args.root/'engine-cache-seed.json').exists(),'mixed_legacy_and_streamed_engine_payload')
        return legacy_engine_build(args,x,src)
    s=x['source'];root=args.root;context=root/'engine-context';seed=root/'engine-cache-seed.json'
    helpers=src/'ops/native-clients'
    for name in STREAM_HELPERS:require(direct(helpers/name)==git_file(src,s['commit'],'ops/native-clients/'+name),'native_stream_helper_changed:'+name)
    stream=stream_tool('stream-export.py',src,s['commit']);stream.N.set_prefix(PREFIX,s['nativePinsSha256'])
    daily=stream_tool('daily-engine-stream.py',src,s['commit'])
    base=engine_base(module());tag=role_tag('engine',s['commit']);payload=payload_tag(s['commit'])
    spec=daily.stream_spec(args,x,src,context,engine_dockerfile(src,s,args.plan_sha),PREFIX,payload,payload_labels(x),engine_labels(x),base)
    descriptor=root/'engine-stream-spec.json'
    if descriptor.exists():
        require(direct(descriptor)==canonical(spec),'engine_stream_plan_changed')
    else:
        require(not context.exists() and not (root/'engine-build.log').exists() and not (root/'engine-build-exit.json').exists() and registry_lookup(tag,allow_absent=True) is None,'engine_prior_payload_requires_independent_reconcile')
        write(descriptor,spec)
        context.mkdir(mode=0o700)
        for name in (INSTALLER,PINS):
            dest=context/name;dest.parent.mkdir(parents=True,exist_ok=True)
            write(dest,git_file(src,s['commit'],name));dest.chmod(0o644)
        write(context/'Dockerfile',engine_dockerfile(src,s,args.plan_sha))
    daily.validate_context(root,spec)
    # Reopen the actual completed stock seed before every stream attempt.
    # Cache-only cannot create a registry image or pretend an installer ran.
    if not seed.exists():
        seed_interrupted=False
        if not (root/'engine-build.log').exists():
            try:guarded(args,'engine',payload,stream.build_argv(context,payload,payload_labels(x),output='cacheonly'))
            except ValueError as error:
                if str(error)!='guarded_build_incomplete_requires_reconcile':raise
                seed_interrupted=True
        # A completed installer RUN with exact stdout and an independently
        # settled guard exit may be retained despite later cacheonly cancel.
        # An incomplete or ambiguous installer never receives this seed.
        stock=daily.seed_receipt(root,spec,stream)
        write(seed,stock)
        if seed_interrupted:
            raise EngineCheckpointDeferred('guarded_engine_build_pressure_refused',{'path':str(seed),'sha256':sha(direct(seed))})
    stock=daily.reopen_seed(root,spec,stream)
    checkpoint=root/'native-layer-checkpoint.json'
    if not checkpoint.exists():
        engine_stream_pressure(args,seed)
        require(not any((root/n).exists() for n in ('engine-stream-progress.jsonl','engine-stream-exit.json','native-layer.tar.gz.part','native-layer.tar.gz','engine-stream-receipt.json')),'native_previous_stream_attempt_requires_reconcile')
        got=cmd(GUARD,'run','--profile',HOST_PROFILE,'--expected-growth-gib','4','--label','rockingest bounded cached native rootfs stream','--',
                'python3','-B',helpers/'daily-engine-stream.py','stream',descriptor,'--spec-sha',sha(direct(descriptor)),timeout=2400)
        data=json.loads(got)
        deferred_stream_checkpoint(data,seed,daily)
        require(data['checkpointSha256']==sha(direct(checkpoint)),'native_stream_checkpoint_unbound')
    checked=daily.validate_checkpoint(root,spec,stock)
    engine_stream_pressure(args,checkpoint)
    publication=root/'engine-stream-publication.json'
    if not publication.exists():
        result=cmd(GUARD,'run','--profile',HOST_PROFILE,'--expected-growth-gib','1','--label','rockingest verified streamed OCI native package','--',
                   'python3','-B',helpers/'daily-engine-stream.py','publish',descriptor,'--spec-sha',sha(direct(descriptor)),timeout=2400)
        value=json.loads(result);deferred_stream_checkpoint(value,checkpoint,daily)
        daily.validate_publication(value,spec,checked)
        write(publication,value)
    value=json.loads(direct(publication));daily.validate_publication(value,spec,checked)
    ref=ENGINE_REPO+'@'+value['containerimage.digest']
    require(registry_ref(tag)==ref,'streamed_native_registry_publication_changed')
    return ref

def deferred_stream_checkpoint(value,checkpoint,daily):
    if value.get('contract')!='rockingest.native-client-engine-stream-deferred.v1':return
    require(set(value)=={'contract','reason','checkpointSha256'} and value['reason'] in daily.PRESSURE and
            value['checkpointSha256']==sha(direct(checkpoint)),'native_stream_deferral_unbound')
    raise EngineCheckpointDeferred(value['reason'],{'path':str(checkpoint),'sha256':value['checkpointSha256']})

def compatible_automation_base(args,x,src):
    old=x['rollbackAutomation'];rev=old.get('sourceRevision')
    if old.get('mode')!='immutable_prior_role' or not old.get('runnableImageProven') or not rev:return None
    try:
        # The checked-out worker imports runtime Python and TS, so only
        # actual pins and native operator/docs changes may differ. Never
        # label unrelated older compiled code as the new candidate.
        require(git(src,'merge-base','--is-ancestor',rev,x['source']['commit'])==b'','automation_base_not_ancestor')
        paths=git(src,'diff','--name-only','--no-renames',rev,x['source']['commit']).decode().splitlines()
        allowed=lambda n:n==PINS or n.startswith(('ops/native-clients/','docs/','.github/')) or n=='AGENTS.md'
        require(paths and all(allowed(n) for n in paths),'automation_base_runtime_source_changed')
        require(git_file(src,rev,'workers/auto_patch/Dockerfile')==git_file(src,x['source']['commit'],'workers/auto_patch/Dockerfile'),'automation_base_recipe_changed')
        recipe=git_file(src,rev,'workers/auto_patch/Dockerfile')
        require(b'install.mjs auto_patch /usr/local /app/native-client-pins.json' in recipe and b'git reset --hard FETCH_HEAD' in recipe,'automation_base_native_layout_unknown')
    except (ValueError,sp.SubprocessError):return None
    i=image(old['reference'])
    require(i['Id']==old['imageId'] and old['reference'] in i['RepoDigests'] and i['Config']['Labels']['org.opencontainers.image.revision']==rev and i['Config']['WorkingDir']=='/app' and i['Config'].get('User','') in ('','0','0:0','root'),'automation_base_actual_identity_changed')
    return old,i

def automation_thin_dockerfile(base,commit):
    immutable_ref(AUTOMATION_REPO,base);require(COMMIT.fullmatch(commit),'automation_candidate_commit_invalid')
    return (f'FROM {base}\n'
      'COPY --link --chmod=0644 native-client-pins.json /app/native-client-pins.json\n'
      'COPY --link --chmod=0644 native-client-install.mjs /app/native-client-install.mjs\n'
      'COPY --link source.bundle /opt/rockingest-source.bundle\n'
      'RUN --network=none git fetch --no-tags /opt/rockingest-source.bundle refs/heads/main && git reset --hard FETCH_HEAD '
      f'&& test "$(git rev-parse HEAD)" = "{commit}" && git diff --exit-code HEAD\n'
      'RUN --network=none --mount=type=bind,from=rockingest-native-tarballs,source=.,target=/native-tarballs,readonly '
      'rm -rf /usr/local/lib/node_modules/@openai /usr/local/lib/node_modules/@anthropic-ai /usr/local/lib/node_modules/@google '
      '&& rm -f /usr/local/bin/codex /usr/local/bin/claude /usr/local/bin/gemini /usr/local/share/rockingest/native-client-build.json '
      '&& ROCKINGEST_NATIVE_TARBALL_DIR=/native-tarballs NODE_OPTIONS=--max-old-space-size=1024 '
      'node /app/native-client-install.mjs auto_patch /usr/local /app/native-client-pins.json\n'
      """RUN --network=none /app/.venv/bin/python -c "import os; os.setgid(62010); os.setuid(62010); os.execv('/usr/local/bin/node',['node','/app/native-client-install.mjs','verify','auto_patch','/usr/local','/app/native-client-pins.json'])"
""").encode()

def automation_build(args,x,src):
    # Retain all historical issued stock full-build evidence. New compatible
    # candidates can use the exact qualified role as a registry base without
    # exporting/loading its unchanged Python/Docling layers.
    if any((args.root/n).exists() for n in ('automation-build.log','automation-build-exit.json','automation-publish-intent.json')):
        return automation_stock_build(args,x,src)
    compatible=None if (args.root/'automation-cold-checkpoint.json').exists() else compatible_automation_base(args,x,src)
    if compatible is None:
        s=x['source'];program=src/'ops/direct-release/deploy.py'
        require(sha(direct(program))==s['stockDeploySha256'],'stock_direct_release_changed')
        stock=json.loads(cmd('python3','-B',program,'plan','--source',src,'--role','automation','--builder','topomare-guarded'))
        require(stock=={'commit':s['commit'],'tree':s['tree'],'build':['automation'],'reuse':{},'runtimeBases':{},'migrate':False},'stock_automation_build_plan_changed')
        helper=src/'ops/native-clients/automation-cold.py'
        require(direct(helper)==git_file(src,s['commit'],'ops/native-clients/automation-cold.py'),'automation_cold_helper_changed')
        spec=importlib.util.spec_from_file_location('native_automation_cold',helper)
        cold=importlib.util.module_from_spec(spec);spec.loader.exec_module(cold)
        from types import SimpleNamespace
        return cold.build(SimpleNamespace(**globals()),args,x,src,stock)
    return automation_compatible_build(args,x,src,*compatible)

def automation_compatible_build(args,x,src,old,base):
    s=x['source'];root=args.root;target=role_tag('automation',s['commit']);publication=root/'automation-registry-publish.json'
    if publication.exists():
        p=json.loads(direct(publication));require(p['provenance']=='verified_compatible_registry_automation' and p['baseReference']==old['reference'] and p['sourceCommit']==s['commit'] and p['target']==target and registry_ref(target)==p['reference'],'automation_compatible_publication_changed')
        return p['reference']
    admission=root/'automation-compatible-admission.json'
    admitted={'contract':'rockingest.native-client-compatible-automation-admission.v1','planSha256':args.plan_sha,'sourceCommit':s['commit'],'baseReference':old['reference'],'baseImageId':base['Id']}
    if admission.exists():require(direct(admission)==canonical(admitted),'automation_compatible_admission_changed')
    else:write_package_marker(admission,admitted)
    _,spec=package_phase(args,x,src,'prepare')
    ctx=root/'automation-compatible-context';ctx.mkdir(mode=0o700,exist_ok=True)
    st=ctx.lstat();require(ctx.resolve()==ctx and stat.S_ISDIR(st.st_mode) and st.st_uid==0 and stat.S_IMODE(st.st_mode)==0o700,'automation_compatible_context_scope')
    expected={'Dockerfile':automation_thin_dockerfile(old['reference'],s['commit']),'native-client-pins.json':git_file(src,s['commit'],PINS),'native-client-install.mjs':git_file(src,s['commit'],INSTALLER)}
    for k,v in expected.items():
        p=ctx/k
        if p.exists():require(direct(p)==v,'automation_compatible_context_changed')
        else:write(p,v);p.chmod(0o644)
    bundle=ctx/'source.bundle'
    if not bundle.exists():
        tmp=ctx/'source.bundle.part';require(not tmp.exists(),'automation_compatible_bundle_uncertain')
        import resource
        module().pressure()
        def cap():
            resource.setrlimit(resource.RLIMIT_FSIZE,(512*1024**2,512*1024**2))
            resource.setrlimit(resource.RLIMIT_CORE,(0,0))
        try:
            result=sp.run(['git','-C',str(src),'bundle','create',str(tmp),'refs/heads/main'],capture_output=True,timeout=180,preexec_fn=cap)
            require(result.returncode==0 and tmp.stat().st_size<=512*1024**2,'automation_compatible_source_bundle_cap')
        except BaseException:
            if tmp.exists():tmp.unlink()
            raise
        tmp.rename(bundle);bundle.chmod(0o644);fsync_dir(ctx)
    require(cmd('git','bundle','list-heads',bundle).decode().splitlines()==[s['commit']+' refs/heads/main'],'automation_compatible_bundle_changed')
    with bundle.open('rb') as f:bundle_hash=hashlib.file_digest(f,'sha256').hexdigest()
    require({p.name for p in ctx.iterdir()}==set(expected)|{'source.bundle'},'automation_compatible_context_roster_changed')
    descriptor=root/'automation-compatible-spec.json'
    proof={'contract':'rockingest.native-client-compatible-automation-spec.v1','planSha256':args.plan_sha,'baseReference':old['reference'],'baseImageId':base['Id'],'sourceCommit':s['commit'],'sourceTree':s['tree'],'bundleSha256':bundle_hash,'dockerfileSha256':sha(expected['Dockerfile']),'archiveReceiptSha256':sha(direct(root/'archive-receipt.json')),'target':target}
    if descriptor.exists():require(direct(descriptor)==canonical(proof),'automation_compatible_context_receipt_changed')
    else:write(descriptor,proof)
    from types import SimpleNamespace
    attempts=root/'automation-compatible-attempts';attempts.mkdir(mode=0o700,exist_ok=True)
    successes=[]
    for p in sorted(attempts.iterdir()):
        require(p.is_dir() and p.name.isdecimal() and (p/'automation-build-exit.json').exists(),'automation_compatible_prior_attempt_unconfirmed')
        outcome=json.loads(direct(p/'automation-build-exit.json'))
        if outcome['returncode']==0 and not outcome['cancelledByGuard'] and (p/'metadata.json').exists():
            successes.append(p)
        else:require(outcome['returncode']!=0 and (outcome['cancelledByGuard'] is True or admission_pressure_refusal(direct(p/'automation-build.log'))) and not (p/'metadata.json').exists(),'automation_compatible_prior_attempt_not_pressure_closed')
    def settled(attempt):
        meta=json.loads(direct(attempt/'metadata.json'));digest=meta['containerimage.digest'];require(DIGEST.fullmatch(digest),'automation_compatible_manifest_digest_invalid')
        ref=AUTOMATION_REPO+'@'+digest;require(registry_ref(target)==ref,'automation_compatible_registry_result_changed')
        value={**proof,'provenance':'verified_compatible_registry_automation','reference':ref,'buildMetadataSha256':sha(direct(attempt/'metadata.json')),'guardExitSha256':sha(direct(attempt/'automation-build-exit.json'))}
        write_package_marker(publication,value);return ref
    require(len(successes)<=1,'automation_compatible_multiple_completed_attempts')
    if successes:return settled(successes[0])
    require(registry_lookup(target,allow_absent=True) is None,'automation_compatible_target_requires_reconcile')
    attempt=attempts/str(time.time_ns());attempt.mkdir(mode=0o700)
    argv=['docker','buildx','build','--builder','topomare-guarded','--platform','linux/amd64','--push','--provenance=false','--sbom=false','--tag',target,
      '--label','org.opencontainers.image.revision='+s['commit'],'--label','de.topomare.source.tree='+s['tree'],
      '--build-context','rockingest-native-tarballs='+str(root/'official-tarballs'),'--file',ctx/'Dockerfile','--metadata-file',attempt/'metadata.json',ctx]
    try:guarded(SimpleNamespace(root=attempt),'automation',target,argv)
    except ValueError:
        exitpath=attempt/'automation-build-exit.json'
        if exitpath.exists():
            result=json.loads(direct(exitpath))
            if result['returncode']!=0 and (result['cancelledByGuard'] is True or admission_pressure_refusal(direct(attempt/'automation-build.log'))) and not (attempt/'metadata.json').exists() and registry_lookup(target,allow_absent=True) is None:
                checkpoint=root/'daily-package-checkpoint.json'
                raise EngineCheckpointDeferred('guarded_engine_build_pressure_refused',{'path':str(checkpoint),'sha256':sha(direct(checkpoint))}) from None
        raise
    return settled(attempt)

def automation_stock_build(args,x,src):
    s=x['source'];local='rockingest-direct/automation:'+s['commit']
    program=src/'ops/direct-release/deploy.py';require(sha(direct(program))==s['stockDeploySha256'],'stock_direct_release_changed')
    stock=json.loads(cmd('python3','-B',program,'plan','--source',src,'--role','automation','--builder','topomare-guarded'))
    require(stock=={'commit':s['commit'],'tree':s['tree'],'build':['automation'],'reuse':{},'runtimeBases':{},'migrate':False},'stock_automation_build_plan_changed')
    if (args.root/'automation-build-exit.json').exists():
        exit=json.loads(direct(args.root/'automation-build-exit.json'))
        require(exit['returncode']==0 and not exit['cancelledByGuard'],'prior_automation_build_not_completed')
    else:
        require(not (args.root/'automation-build.log').exists() and maybe_image(local) is None,'stock_automation_prior_attempt_unconfirmed')
        guarded(args,'automation',local,['python3','-B',program,'build','--source',src,'--role','automation','--builder','topomare-guarded'])
    i=image(local);require(i['Config']['Labels']['org.opencontainers.image.revision']==s['commit'],'stock_automation_build_source_changed')
    return automation_publish(args,x,i,stock)
def automation_publish(args,x,i,stock):
    module().pressure();tag=role_tag('automation',x['source']['commit']);intent=args.root/'automation-publish-intent.json'
    if intent.exists():
        # The earlier POST/push may have left the machine. Do not overwrite an
        # unconfirmed tag or issue a second push. Only reconcile exact bytes.
        saved=json.loads(direct(intent));require(saved=={'tag':tag,'imageId':i['Id'],'stockPlan':stock},'automation_publish_intent_changed')
        ref=registry_ref(tag)
        remote=guarded_pull('automation',ref);require(remote['Id']==i['Id'] and ref in remote['RepoDigests'],'automation_unknown_publication_not_exact')
    else:
        require(registry_lookup(tag,allow_absent=True) is None,'automation_candidate_tag_already_exists_without_receipt')
        write(intent,{'tag':tag,'imageId':i['Id'],'stockPlan':stock})
        local=maybe_image(tag);require(local is None or local['Id']==i['Id'],'automation_tag_already_different')
        cmd('docker','tag',i['Id'],tag)
        out=cmd(GUARD,'run','--profile',HOST_PROFILE,'--expected-growth-gib','12','--label','rockingest immutable automation publication','--','docker','push',tag,timeout=1800)
        matches=re.findall(r'digest:\s*(sha256:[a-f0-9]{64})',out.decode())
        require(len(set(matches))==1,'automation_registry_push_digest_missing')
        ref=AUTOMATION_REPO+'@'+matches[0]
        require(registry_ref(tag)==ref,'automation_registry_digest_changed')
    write(args.root/'automation-registry-publish.json',{'reference':ref,'imageId':i['Id'],'stockPlan':stock})
    return ref
def declared_versions(role):return VERSIONS if role=='engine' else {k:v for k,v in VERSIONS.items() if k!='grok'}
PROBE=r'''
import hashlib,json,os,pathlib,re,shutil,subprocess,sys,tempfile
p=json.load(sys.stdin)
expected=p['versions'];prefix=pathlib.Path(p['prefix']);receipt=prefix/'share/rockingest/native-client-build.json'
def load(n):
 with open(n,'rb') as f:return json.load(f)
def h(n):
 with open(n,'rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
r=load(receipt)
assert r['contract']=='rockingest.native-client-build.v1' and r['role']==p['role'] and r['pinSha256']==p['pinsSha256']
assert len(r['providers'])==len(expected) and {x['command']:x['version'] for x in r['providers']}==expected
out={}
# No persisted auth or provider traffic. Docker network is disabled.
with tempfile.TemporaryDirectory(dir='/tmp') as home:
 env={'PATH':os.environ['PATH'],'HOME':home,'CODEX_HOME':home+'/.codex','GROK_HOME':home+'/.grok','LANG':'C.UTF-8','TERM':'dumb','NODE_OPTIONS':'--max-old-space-size=384'}
 for entry in r['providers']:
  name=entry['command'];path=pathlib.Path(shutil.which(name,path=env['PATH'])).resolve()
  assert path==prefix/entry['actualBin'] and path.is_relative_to(prefix/'lib/node_modules') and h(path)==entry['executableSha256']
  direct=pathlib.Path('/usr/local/bin')/name
  assert direct.exists() and direct.resolve()==path
  canonical_package=pathlib.Path('/usr/local/lib/node_modules')/entry['package']
  expected_package=prefix/'lib/node_modules'/entry['package']
  assert canonical_package.resolve()==expected_package.resolve()
  package=load(canonical_package/'package.json')
  assert package['name']==entry['package'] and package['version']==entry['version'] and package['bin'][name]==entry['declaredBin']
  assert (canonical_package/entry['declaredBin']).resolve()==path
  if p['role']=='engine':
   scope=entry['package'].split('/')[0]
   assert (pathlib.Path('/usr/local/lib/node_modules')/scope).resolve()==(prefix/'lib/node_modules'/scope).resolve()
  actual=subprocess.check_output([str(path),'--version'],env=env,text=True,stderr=subprocess.PIPE,timeout=30).strip()
  assert re.search(r'(?<![0-9.])'+re.escape(expected[name])+r'(?![0-9.])',actual),name
  out[name]={'version':expected[name],'sha256':entry['executableSha256'],'nativePackageProofCount':len(entry['platformPackages'])}
 verifier=subprocess.check_output(['node','/app/native-client-install.mjs','verify',p['role'],str(prefix),'/app/native-client-pins.json'],env=env,text=True,stderr=subprocess.PIPE,timeout=1200)
 checked=json.loads(verifier);assert checked['contract']=='rockingest.native-client-runtime.v1' and checked['pinSha256']==p['pinsSha256'] and {x['provider']:x['version'] for x in checked['providers']}=={x['provider']:x['version'] for x in r['providers']}
 if p['role']=='auto_patch':
  env['GIT_OPTIONAL_LOCKS']='0'
  assert subprocess.check_output(['git','-c','safe.directory=/app','-C','/app','rev-parse','HEAD'],env=env,text=True).strip()==p['commit']
  assert subprocess.check_output(['git','-c','safe.directory=/app','-C','/app','rev-parse','HEAD^{tree}'],env=env,text=True).strip()==p['tree']
  assert subprocess.check_output(['git','-c','safe.directory=/app','-C','/app','diff','--name-only','HEAD'],env=env,text=True).strip()==''
 if p['role']=='engine':
  import rockingest_engine.main
  from rockingest_engine.db import SCHEMA_VERSION
  assert SCHEMA_VERSION==p['schemaVersion']
print(json.dumps({'providerPackages':out,'buildReceiptSha256':h(receipt),'noNetwork':True,'role':p['role'],'pinSha256':p['pinsSha256'],'uid':os.geteuid()}))
'''
def offline_probe(role,ref,x):
    m=module();m.pressure();s=x['source'];name='rk-native-release-'+role+'-'+s['commit'][:12]
    require(not cmd('docker','ps','-aq','--filter','name=^/'+name+'$').strip(),'owned_probe_name_exists')
    p={'role':'engine' if role=='engine' else 'auto_patch','prefix':PREFIX if role=='engine' else '/usr/local','pinsSha256':s['nativePinsSha256'],'versions':declared_versions(role),'schemaVersion':x['prior']['schemaVersion'],'commit':s['commit'],'tree':s['tree']}
    args=['docker','run','--rm','--pull=never','--name',name,'--label','de.topomare.task='+name,'--network','none','--read-only','--tmpfs','/tmp:rw,nosuid,nodev,size=96m,mode=1777','--memory','512m','--memory-swap','512m','--cpus','.5','--pids-limit','64','--cgroup-parent','topomare-work-heavy.slice','--cap-drop','ALL','--security-opt','no-new-privileges','--user','62005:62005' if role=='engine' else '62010:62010','-i','--entrypoint','python' if role=='engine' else 'python3',ref,'-B','-c',PROBE]
    try:return json.loads(cmd(*args,body=canonical(p),timeout=1500))
    finally:
        # Only clean exact task-created container name, never broader filtering.
        ids=cmd('docker','ps','-aq','--filter','name=^/'+name+'$').decode().splitlines()
        if ids:
            require(len(ids)==1 and re.fullmatch('[a-f0-9]{12,64}',ids[0]),'probe_container_identity_unresolved')
            child=json.loads(cmd('docker','inspect','--format','{{json .}}',ids[0]));require(child['Config']['Labels'].get('de.topomare.task')==name and child['Image']==image(ref)['Id'] and child['Name']=='/'+name,'probe_cleanup_ownership_unproven')
            cmd('docker','rm','-f',ids[0],timeout=30)
def pull_child_identity(pid,argv):
    '''Identify only the exact immutable Docker CLI, not dockerd/buildx.'''
    try:
        root=Path('/proc')/str(pid)
        actual=(root/'cmdline').read_bytes().decode().rstrip('\0').split('\0')
        start=(root/'stat').read_text().rsplit(')',1)[1].split()[19]
        if (root/'exe').resolve(strict=True)==Path('/usr/bin/docker').resolve(strict=True) and Path(actual[0]).name=='docker' and actual[1:]==argv[1:]:
            return start
    except (OSError,UnicodeError,IndexError):pass
    return None

def interrupt_owned_pull(guard,argv):
    if guard.poll() is not None:return False
    try:
        matches=[(p,identity) for p in descendants(guard.pid) if (identity:=pull_child_identity(p,argv)) is not None]
        if len(matches)!=1:return False
        pid,started=matches[0]
        # Pin this exact PID across the final ancestry/start/argv read and
        # signal. A reused PID can never receive the cancellation.
        fd=os.pidfd_open(pid)
        try:
            if guard.poll() is not None or pid not in descendants(guard.pid) or pull_child_identity(pid,argv)!=started:return False
            signal.pidfd_send_signal(fd,signal.SIGINT)
            return True
        finally:os.close(fd)
    except (OSError,AttributeError,ValueError):return False

def monitor_guarded_pull(role,ref,*,timeout=1500,settle=300):
    immutable_ref(ENGINE_REPO if role=='engine' else AUTOMATION_REPO,ref)
    require(role in ('engine','automation'),'guarded_immutable_pull_role_invalid')
    m=module();m.pressure()
    fd=inherited_heavy_fd(required=True)
    argv=['docker','pull','--platform','linux/amd64',ref]
    guard=[GUARD,'run','--profile',HOST_PROFILE,'--expected-growth-gib',str(4 if role=='engine' else 8),'--label','rockingest immutable '+role+' image pull','--',*argv]
    with tempfile.TemporaryFile() as log:
        child=sp.Popen(guard,stdout=log,stderr=log,pass_fds=(fd,))
        started=time.monotonic();requested=None;reason=None;signalled=False
        while child.poll() is None:
            time.sleep(1)
            if child.poll() is not None:break
            if reason is None:
                try:m.pressure(running=True)
                except (ValueError,OSError,KeyError,TypeError,StopIteration) as error:
                    value=str(error)
                    reason=value if value in ('pressure_witness_stale','kernel_io_pressure_refused','io_pressure_refused','wabp_refused') else 'guarded_immutable_pull_pressure_unavailable'
                if reason is None and time.monotonic()-started>=timeout:reason='guarded_immutable_pull_wall_bound'
                if reason is not None:requested=time.monotonic()
            if reason is not None:
                if not signalled:signalled=interrupt_owned_pull(child,argv)
                if time.monotonic()-requested>=settle and child.poll() is None:
                    # The guard still owns the storage lease and inherited
                    # heavy FD. Do not kill it or permit another transfer.
                    _PENDING_GUARDS.append(child)
                    raise RuntimeError('guarded_build_cancel_is_pending_leave_lease')
        if reason is not None:
            if signalled or child.returncode==0:raise ValueError(reason)
            raise ValueError('guarded_immutable_pull_outcome_unconfirmed')
        require(child.returncode==0,'guarded_immutable_pull_failed')

def guarded_pull(role,ref):
    # A published digest may already be in the service daemon. Never pull
    # it twice; a missing immutable ref uses the stock storage admission
    # outside (not nested in) the preceding completed build/push guard.
    require(role in ('engine','automation'),'guarded_immutable_pull_role_invalid')
    immutable_ref(ENGINE_REPO if role=='engine' else AUTOMATION_REPO,ref)
    module().pressure();local=maybe_image(ref)
    if local is not None:
        require(ref in local.get('RepoDigests',[]) and DIGEST.fullmatch(local['Id']),'local_immutable_role_reference_unverified')
        return local
    monitor_guarded_pull(role,ref)
    result=image(ref);require(ref in result['RepoDigests'],'guarded_immutable_role_pull_unverified')
    return result
def qualify_role(args,x,role,ref):
    module().pressure()
    immutable_ref(ENGINE_REPO if role=='engine' else AUTOMATION_REPO,ref)
    i=guarded_pull(role,ref);require(ref in i['RepoDigests'] and i['Config']['Labels']['org.opencontainers.image.revision']==x['source']['commit'],'qualified_role_image_wrong_source')
    if role=='engine':verify_engine_config(engine_base(module()),i,x)
    elif (args.root/'automation-compatible-spec.json').exists():
        v=json.loads(direct(args.root/'automation-registry-publish.json'));prior=image(v['baseReference'])
        require(prior['Id']==v['baseImageId'] and i['RootFS']['Layers'][:len(prior['RootFS']['Layers'])]==prior['RootFS']['Layers'] and len(i['RootFS']['Layers'])>len(prior['RootFS']['Layers']),'automation_compatible_inherited_layers_changed')
        a=dict(prior['Config']);b=dict(i['Config']);la=a.pop('Labels');lb=b.pop('Labels')
        require(a==b and lb=={**la,'org.opencontainers.image.revision':x['source']['commit'],'de.topomare.source.tree':x['source']['tree']},'automation_compatible_runtime_config_changed')
    elif role=='automation' and (args.root/'automation-cold-checkpoint.json').exists():
        v=json.loads(direct(args.root/'automation-registry-publish.json'))
        require(v['contract']=='rockingest.guarded-stock-automation-publication.v1' and v['reference']==ref and v['imageId']==i['Id'] and v['sourceCommit']==x['source']['commit'] and v['sourceTree']==x['source']['tree'] and v['checkpointSha256']==sha(direct(args.root/'automation-cold-checkpoint.json')),'automation_cold_publication_identity_changed')
    test=offline_probe(role,ref,x)
    require(test['uid']==(62005 if role=='engine' else 62010) and test['noNetwork'] is True and test['pinSha256']==x['source']['nativePinsSha256'] and {k:v['version'] for k,v in test['providerPackages'].items()}==declared_versions(role),'native_role_qualification_incomplete')
    proof={'imageId':i['Id'],'reference':ref,'buildReceipt':test,'commit':x['source']['commit'],'tree':x['source']['tree'],'activated':False}
    witness=args.root/('engine-official-publication.json' if role=='engine' else 'automation-registry-publish.json')
    if witness.exists():
        v=json.loads(direct(witness))
        if v.get('provenance') in ('verified_official_package_units','verified_compatible_registry_automation','verified_guarded_stock_automation_oci','verified_guarded_stock_automation_equivalent_inputs'):
            proof['packagingProvenance']={'kind':v['provenance'],'publicationSha256':sha(direct(witness))}
    return proof
def build(args):
    x,src=plan_open(args);role=args.role;p=args.root/(role+'-qualified.json')
    m=module();m.pressure()
    require(same_baseline(active(m,OLD,OLD_TREE,BASE_REF,BASE_ID,OLD_AUTOMATION,x['readersSha256']),x['before']),'live_base_changed_before_build')
    if p.exists():
        proof=validate_role_receipt(p,role,x);pin=proof.pop('receiptSha256')
        print(json.dumps({'qualifiedSha256':pin,**proof},sort_keys=True));return
    # Streamed publication has its own honest provenance; never manufacture
    # an engine-buildkit.json for a filesystem export.
    if role=='engine' and (args.root/'engine-official-publication.json').exists():
        ref=official_engine_build(args,x,src)
        require(args.reconcile is None or args.reconcile==ref,'official_role_reconcile_mismatch')
        proof=qualify_streamed_role(args,x,role,ref);pin=write_package_marker(p,proof)
        print(json.dumps({'qualifiedSha256':pin,**proof},sort_keys=True));return
    streamed=role=='engine' and ((args.root/'engine-stream-publication.json').exists() or
        args.reconcile is not None and (args.root/'native-layer-checkpoint.json').exists())
    if streamed:
        require(not (args.root/'engine-buildkit.json').exists(),'mixed_engine_publication_receipts')
        if args.reconcile is not None:
            require(registry_ref(role_tag('engine',x['source']['commit']))==args.reconcile,'streamed_reconcile_target_not_current')
        ref=engine_build(args,x,src)
        require(args.reconcile is None or args.reconcile==ref,'published_role_reconcile_mismatch')
        proof=qualify_streamed_role(args,x,role,ref);pin=write(p,proof)
        print(json.dumps({'qualifiedSha256':pin,**proof},sort_keys=True));return
    evidence=args.root/('engine-buildkit.json' if role=='engine' else 'automation-registry-publish.json')
    if args.reconcile or evidence.exists():
        require(evidence.exists(),'published_role_receipt_missing')
        expected=registry_ref(role_tag(role,x['source']['commit']))
        d=json.loads(direct(evidence));receipt_ref=ENGINE_REPO+'@'+d['containerimage.digest'] if role=='engine' else d['reference']
        require(expected==receipt_ref and (args.reconcile is None or args.reconcile==receipt_ref),'published_role_reconcile_mismatch')
        ref=receipt_ref
    else:ref=engine_build(args,x,src) if role=='engine' else automation_build(args,x,src)
    proof=qualify_streamed_role(args,x,role,ref) if (role=='engine' and any((args.root/n).exists() for n in ('engine-stream-publication.json','engine-official-publication.json')) or role=='automation' and any((args.root/n).exists() for n in ('automation-compatible-spec.json','automation-cold-checkpoint.json'))) else qualify_role(args,x,role,ref)
    pin=write_package_marker(p,proof) if 'packagingProvenance' in proof else write(p,proof)
    print(json.dumps({'qualifiedSha256':pin,**proof},sort_keys=True))
def qualify_streamed_role(args,x,role,ref):
    try:return qualify_role(args,x,role,ref)
    except ValueError as e:
        if str(e) not in ('pressure_witness_stale','kernel_io_pressure_refused','io_pressure_refused','wabp_refused','guarded_engine_build_pressure_refused'):raise
        p=args.root/('automation-cold-checkpoint.json' if role=='automation' and (args.root/'automation-cold-checkpoint.json').exists() else 'daily-package-checkpoint.json' if (args.root/'engine-official-publication.json').exists() or role=='automation' else 'engine-stream-publication.json')
        raise EngineCheckpointDeferred(str(e),{'path':str(p),'sha256':sha(direct(p))}) from None
def stock_plan(source,meta,refs):
    p=source/'ops/direct-release/deploy.py'
    require(sha(direct(p))==meta['stockDeploySha256'],'stock_direct_release_changed')
    cmdline=['python3','-B',p,'plan','--source',source]
    for r in ('engine','automation'):
        if r in refs:cmdline+=['--reuse',r+'='+refs[r]]
    proof=json.loads(cmd(*cmdline))
    require(proof=={'commit':meta['commit'],'tree':meta['tree'],'build':[],'reuse':refs,'runtimeBases':{},'migrate':False},'stock_release_plan_changed')
    return proof
def validate_role_receipt(p,role,x):
    raw=direct(p);d=json.loads(raw)
    require(d['commit']==x['source']['commit'] and d['tree']==x['source']['tree'] and d['activated'] is False,'role_receipt_not_current')
    immutable_ref(ENGINE_REPO if role=='engine' else AUTOMATION_REPO,d['reference'])
    i=image(d['reference']);require(i['Id']==d['imageId'] and d['reference'] in i['RepoDigests'] and i['Config']['Labels']['org.opencontainers.image.revision']==d['commit'],'qualified_image_changed')
    w=d['buildReceipt'];require(w['pinSha256']==x['source']['nativePinsSha256'] and w['noNetwork'] is True and {k:v['version'] for k,v in w['providerPackages'].items()}==declared_versions(role),'qualified_role_receipt_incomplete')
    if 'packagingProvenance' in d:
        witness=p.parent/('engine-official-publication.json' if role=='engine' else 'automation-registry-publish.json')
        wv=json.loads(direct(witness));require(d['packagingProvenance']=={'kind':wv['provenance'],'publicationSha256':sha(direct(witness))},'qualified_role_packaging_provenance_changed')
    return {**d,'receiptSha256':sha(raw)}
def rollback_refs(x,qualified):
    old=x['rollbackAutomation'];refs={'engine':BASE_REF}
    if old['runnableImageProven']:
        refs['automation']=old['reference']
    # Otherwise the already-qualified candidate role remains configured and
    # dormant. No disabled role is started, and no older runnable claim.
    return refs,old['reference'] if old['runnableImageProven'] else qualified['automation']['reference']
def qualify(args):
    x,src=plan_open(args);m=module();m.pressure()
    before=active(m,OLD,OLD_TREE,BASE_REF,BASE_ID,OLD_AUTOMATION,x['readersSha256'])
    require(same_baseline(before,x['before']),'live_baseline_changed_since_build_plan')
    qualified={role:validate_role_receipt(args.root/(role+'-qualified.json'),role,x) for role in ('engine','automation')}
    refs={r:q['reference'] for r,q in qualified.items()}
    rollback,expected_auto=rollback_refs(x,qualified)
    old=Path(x['priorSourcePath']);source_identity(old,OLD,OLD_TREE,origin=False)
    oldmeta={'commit':OLD,'tree':OLD_TREE,'stockDeploySha256':x['source']['stockDeploySha256']}
    result={'contract':'rockingest.native-client-packaging-qualification.v1','planSha256':args.plan_sha,'roles':qualified,
      'stockPromotionPlan':stock_plan(src,x['source'],refs),'stockRollbackPlan':stock_plan(old,oldmeta,rollback),
      'rollbackAutomationReferenceAfterRollback':expected_auto,'rollbackAutomation':x['rollbackAutomation'],
      'actualProviderCalls':0,'actualRouteQualification':'pending_independent','retiredProcessingRemainOff':True,'before':before}
    target=args.root/'qualification.json'
    if target.exists():
        prior=json.loads(direct(target));require(same_baseline(prior['before'],result['before']) and {k:v for k,v in prior.items() if k!='before'}=={k:v for k,v in result.items() if k!='before'},'qualification_evidence_changed')
        result=prior;pin=sha(direct(target))
    else:pin=write(target,result)
    print(json.dumps({'qualificationSha256':pin,**result},sort_keys=True))
def route_key(v):
    require(all(key in v for key in ('routeKey','accountRef','provider','model','reasoningSettings','tasks')),'native_route_scope_missing')
    require(v['provider'] in ('openai','anthropic','google','xai') and all(isinstance(v[k],str) and 0<len(v[k])<=256 for k in ('routeKey','accountRef','model')),'native_route_identity_invalid')
    require(isinstance(v['reasoningSettings'],dict) and len(canonical(v['reasoningSettings']))<=8192 and isinstance(v['tasks'],list) and len(v['tasks'])>0 and len(v['tasks'])<=32 and len(set(v['tasks']))==len(v['tasks']) and all(isinstance(vv,str) and 0<len(vv)<=100 for vv in v['tasks']),'native_route_settings_or_task_invalid')
    return canonical({k:v[k] for k in ('routeKey','accountRef','provider','model','reasoningSettings','tasks')})
def evidence_time(t,now):
    stamp=datetime.datetime.fromisoformat(t.replace('Z','+00:00'))
    require(stamp.tzinfo is not None and -60<=(now-stamp).total_seconds()<=86400,'native_route_evidence_not_fresh')
def validate_route_evidence(route,plan_sha,qualify_sha,qualification,now=None):
    now=now or datetime.datetime.now(datetime.timezone.utc)
    require(route['contract']=='rockingest.native-client-route-qualification.v1' and route['planSha256']==plan_sha and route['qualificationSha256']==qualify_sha and route['passed'] is True,'route_evidence_wrong_release_or_not_passed')
    require(HEX.fullmatch(route['assignmentSha256']) and route['settingsRevision'] is not None and route['paidApiModelCalls']==route['productionWrites']==0 and type(route['providerCalls']) is int and 0<=route['providerCalls']<=128,'route_evidence_spend_or_settings_invalid')
    assigned=route['assignedRoutes'];require(isinstance(assigned,list) and 0<len(assigned)<=64 and len({v['routeKey'] for v in assigned})==len(assigned),'route_assignment_absent_or_ambiguous')
    expect={}
    for v in assigned:
        roles=v['roles'];require(isinstance(roles,list) and len(set(roles))==len(roles) and 'engine' in roles and set(roles)<={'engine','automation'} and (v['provider']!='xai' or roles==['engine']),'route_role_applicability_invalid')
        expect[v['routeKey']]=(route_key(v),set(roles))
    require(set(route['roles'])=={'engine','automation'},'native_role_route_evidence_missing')
    attempts=set(); total=0
    for role,value in route['roles'].items():
        image=qualification['roles'][role]
        require(value['imageId']==image['imageId'] and value['reference']==image['reference'],'native_route_wrong_immutable_role')
        wanted={key:keyset for key,keyset in expect.items() if role in keyset[1]}
        rows=value['routes'];unavailable=value.get('unavailableRoutes',[])
        require(len(rows)+len(unavailable)==len(wanted) and len({r['routeKey'] for r in rows+unavailable})==len(wanted) and {r['routeKey'] for r in rows+unavailable}==set(wanted),'native_route_coverage_incomplete')
        groups=lambda r:canonical({k:r[k] for k in ('provider','model','reasoningSettings','tasks')})
        require({groups(r) for r in rows}=={groups(r) for r in rows+unavailable},'assigned_route_group_has_no_eligible_canary')
        for r in rows:
            require(route_key(r)==wanted[r['routeKey']][0] and r['passed'] is True and all(HEX.fullmatch(r[k]) for k in ('nativeResponseSha256','imageSha256','schemaSha256')),'native_route_model_effort_or_canary_mismatch')
            require(isinstance(r['attemptId'],str) and len(r['attemptId'])<=128 and r['attemptId'] and r['attemptId'] not in attempts,'native_route_attempt_reused')
            evidence_time(r['checkedAt'],now);attempts.add(r['attemptId']);total+=1
        catalogs=value['catalogs'];require(isinstance(catalogs,list) and len(catalogs)<=64 and len({v['accountRef'] for v in catalogs})==len(catalogs),'native_catalog_roster_invalid')
        mapped={c['accountRef']:c for c in catalogs}
        for c in catalogs:
            require(isinstance(c['models'],list) and len(c['models'])<=512 and HEX.fullmatch(c['catalogSha256']),'native_catalog_content_invalid')
            evidence_time(c['checkedAt'],now)
        for r in rows+unavailable:
            require(r['accountRef'] in mapped,'native_assigned_account_catalog_missing')
            catalog=mapped[r['accountRef']]
            require(catalog['provider']==r['provider'],'native_catalog_provider_mismatch')
            offered=any(r['model']==(m.get('id',m.get('model')) if isinstance(m,dict) else m) for m in catalog['models'])
            if r in rows:require(offered,'assigned_model_not_in_authenticated_catalog')
            else:require(route_key(r)==wanted[r['routeKey']][0] and not offered and r.get('reason')=='model_not_offered' and not r.get('attemptId') and r.get('passed') is not True,'unavailable_route_not_proven')
    require(route['providerCalls']>=total,'native_canary_call_accounting_inconsistent')
BENCHMARK_CASES={'catalog-photo','source-number','grade-systems','approach-proof','legend-cliff','historical-sheet'}
def checked_pair(record):
    case=record['case'];expected=record['caseSha256']
    require(case in BENCHMARK_CASES and HEX.fullmatch(expected) and record['notRegressed'] is True,'stronger_case_binding_invalid')
    arms=[]
    for arm,value in enumerate((record['old'],record['new'])):
        require(value['contract']=='rockingest.native-client-independent-case-check.v1' and value['case']==case and value['caseSha256']==expected and all(value[k] is True for k in ('complete','checkPassed','independent')) and type(value['newFailures']) is int and value['newFailures']>=0 and (arm==0 or value['newFailures']==0) and all(HEX.fullmatch(value[k]) for k in ('replaySha256','checkerSha256','inputSha256','scopeSha256')) and type(value['score']) is int and type(value['maximum']) is int and 0<=value['score']<=value['maximum'] and value['maximum']>0,'stronger_independent_check_invalid')
        roster=[]
        for key in ('passedChecks','failedChecks','heldChecks'):
            v=value[key];require(isinstance(v,list) and len(set(v))==len(v) and all(isinstance(x,str) and 0<len(x)<=160 for x in v),'stronger_check_roster_invalid');roster.append(set(v))
        require(len(set.union(*roster))==sum(map(len,roster))==value['maximum'] and len(roster[0])==value['score'],'stronger_check_roster_unmatched')
        arms.append(roster)
    old,new=record['old'],record['new']
    require(all(old[k]==new[k] for k in ('inputSha256','scopeSha256','checkerSha256','maximum')) and old['replaySha256']!=new['replaySha256'] and set.union(*arms[0])==set.union(*arms[1]) and old['score']<=new['score'] and arms[0][0]<=arms[1][0] and arms[1][1]<=arms[0][1] and arms[1][2]<=arms[0][2],'stronger_benchmark_regressed_or_crossed_replay')
def same_model_route_scope(old,new):
    return all(new[k]==old[k] for k in ('accountRef','provider','reasoningSettings')) and new['model']!=old['model']

def validate_benchmark_evidence(bench,route_sha,plan_sha,qualify_sha,route):
    require(bench['contract']=='rockingest.native-client-benchmark-qualification.v1' and bench['planSha256']==plan_sha and bench['qualificationSha256']==qualify_sha and bench['routeEvidenceSha256']==route_sha and bench['passed'] is True and bench.get('paidApiModelCalls',0)==0,'native_benchmark_wrong_subject_or_not_accepted')
    require(bench['assignmentDecision'] in ('preserve_current','candidate_eligible'),'native_assignment_change_not_evidenced')
    if 'assignmentSha256' in route:
        require(bench.get('assignmentSha256')==route['assignmentSha256'] and bench.get('assignedRoutes')==route['assignedRoutes'],'native_benchmark_assigned_route_basis_changed')
    if bench['assignmentDecision']=='preserve_current':
        require(bench.get('candidateAssignment') is None,'preserve_current_contains_assignment_change');return
    checks=bench.get('independentChecks')
    require(bench.get('benchmarkStatus')=='qualified' and bench.get('independentChecksPassed') is True and isinstance(checks,list) and len(checks)==6 and {c['case'] for c in checks}==BENCHMARK_CASES,'stronger_assignment_missing_independent_paired_checks')
    for c in checks:checked_pair(c)
    expected=[{'caseId':r['case'],'passed':True,'receiptSha256':sha(json.dumps(r,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode())} for r in checks]
    require(bench['pairedCases']==expected,'stronger_paired_receipt_hashes_changed')
    commission=bench['candidateCommissioning'];selected=bench['candidateAssignment']
    require(commission['contract']=='rockingest.native-client-stronger-route-commissioning.v1' and commission['assignmentSha256']==route['assignmentSha256'] and commission['passed'] is True and commission['paidApiModelCalls']==0 and commission['oldRouteKey']==selected['oldRouteKey'] and HEX.fullmatch(bench['candidateCommissioningSha256']),'stronger_candidate_commission_missing')
    new=commission['newRoute'];old=next((r for r in route['assignedRoutes'] if r['routeKey']==selected['oldRouteKey']),None)
    require(old and new['tasks']==old['tasks']==selected['tasks'] and all(new[k]==selected['new'][k] for k in ('accountRef','provider','model','reasoningSettings')) and route_key(new)!=route_key(old),'stronger_candidate_route_binding_changed')
    cross=selected.get('comparisonKind')=='cross_provider_existing_routes'
    if cross:
        # The independent release gate reopens the exact registry order,
        # both prior role canaries, fresh candidate canaries and scope.
        # Equal scores are not proof of cross-family superiority.
        import native_comparison as comparison
        require(bench.get('crossProviderComparisonEligible') is True and bench.get('crossProviderSelection')==selected and
                ('newerReleaseBasis' in selected or any(c['new']['score']>c['old']['score'] for c in checks)),'stronger_cross_provider_improvement_unproven')
        try:comparison.validate_cross_commission(route,selected,commission,int(time.time()))
        except (ValueError,KeyError,TypeError,StopIteration):raise ValueError('stronger_cross_provider_scope_or_quota_unproven') from None
    else:
        require(selected.get('comparisonKind') is None and same_model_route_scope(old,new),'stronger_candidate_route_binding_changed')
        if not old['reasoningSettings']:
            import native_comparison as comparison
            try:comparison.validate_default_commission(route,selected,commission,int(time.time()))
            except (ValueError,KeyError,TypeError,StopIteration):raise ValueError('stronger_native_default_effort_unproven') from None
        else:require('defaultEffortBasis' not in selected,'stronger_unexpected_default_basis')
    require(set(commission['roles'])==set(new['roles']) and 'engine' in new['roles'] and (new['provider']!='xai' or new['roles']==['engine']),'stronger_candidate_roles_invalid')
    total=0;attempts=set()
    for role,x in commission['roles'].items():
        base=route['roles'][role];require(x['imageId']==base['imageId'] and x['reference']==base['reference'] and len(x['routes'])==1 and not x.get('unavailableRoutes'),'stronger_candidate_role_changed')
        r=x['routes'][0];require(route_key(r)==route_key(new) and r['passed'] is True and all(HEX.fullmatch(r[k]) for k in ('nativeResponseSha256','imageSha256','schemaSha256')) and r['attemptId'] not in attempts,'stronger_candidate_canary_invalid')
        attempts.add(r['attemptId']);total+=1;evidence_time(r['checkedAt'],datetime.datetime.now(datetime.timezone.utc))
    require(commission['providerCalls']==total,'stronger_candidate_call_count_changed')
ISOLATION_CHECKS={'stock_environment_regressions','stock_credential_loading','child_uid_canonical_denied','exact_disposable_workspace','auth_home_permissions','same_account_atomic_refresh','foreign_account_refresh_refused','ordinary_permission_profile_network_denied','provider_refresh_identity_bound','real_child_uid_reaped','installed_client_roster'}
def isolation_runtime_paths(role):
    common={'workers/ingestion/src/climbing_ingest_worker/codex_environment.py','workers/ingestion/src/climbing_ingest_worker/agent_runtime.py'}
    return common|({'engine/rockingest_engine/subscription_client.py'} if role=='engine' else {'workers/ingestion/src/climbing_ingest_worker/codex_review.py'})
def isolation_runtime_expected(source,source_meta):
    return {role:{p:sha(git_file(source,source_meta['commit'],p)) for p in isolation_runtime_paths(role)} for role in ('engine','automation')}
def validate_isolation(proof,plan_sha,qualify_sha,qualification,expected_source_sha=None,expected_runtime=None):
    require(proof['contract']=='rockingest.native-client-isolation-qualification.v1' and proof['planSha256']==plan_sha and proof['qualificationSha256']==qualify_sha and proof['network']=='none' and proof['productionCredentialsMounted'] is False and proof['providerCalls']==0 and proof['passed'] is True and set(proof['roles'])=={'engine','automation'},'candidate_isolation_not_bound')
    source_shas=set()
    for role,item in proof['roles'].items():
        q=qualification['roles'][role]
        require(item['contract']=='rockingest.native-client-isolation-role.v1' and item['imageId']==q['imageId'] and item['reference']==q['reference'] and item['passed'] is True and HEX.fullmatch(item['sourceSha256']) and HEX.fullmatch(item['runtimeSha256']),'candidate_isolation_role_changed')
        source_shas.add(item['sourceSha256'])
        runtime=item['runtimeFiles'];need_hash=sha(json.dumps(runtime,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode())
        require(set(runtime)==isolation_runtime_paths(role) and all(HEX.fullmatch(h) for h in runtime.values()) and need_hash==item['runtimeSha256'] and (expected_runtime is None or runtime==expected_runtime[role]),'candidate_isolation_installed_runtime_changed')
        checks=item['checks'];require(set(checks)==ISOLATION_CHECKS and all(x['passed'] is True for x in checks.values()),'candidate_isolation_checks_missing')
        providers=checks['provider_refresh_identity_bound']['providers'];require(set(providers)==({'anthropic','google','xai'} if role=='engine' else {'anthropic','google'}) and all(v is True for v in providers.values()),'candidate_isolation_provider_identity_check_missing')
        packaged=q['buildReceipt']['providerPackages'];clients=item['clients'];require(set(clients)==set(packaged)==set(declared_versions(role)) and all(clients[k]=={'version':v['version'],'executableSha256':v['sha256']} for k,v in packaged.items()),'candidate_isolation_native_bytes_changed')
    require(len(source_shas)==1 and (expected_source_sha is None or source_shas=={expected_source_sha}),'candidate_isolation_stock_source_changed')
def isolation_source_sha(source,source_meta):
    rev=source_meta['commit']
    payload={'pinsSha256':source_meta['nativePinsSha256'],'stockTestSha256':sha(git_file(source,rev,'workers/ingestion/tests/test_codex_environment.py')),'operatorSha256':sha(git_file(source,rev,'ops/native-clients/isolate.py'))}
    return sha(json.dumps(payload,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode())
def _approval_ref(p,a,x,q,qualification,source,source_meta):
    # Require exact independently evidenced route/model/effort and paired
    # benchmark disposition, never generic self-attestation.
    require(a['contract']=='rockingest.native-client-release-approval.v1' and a['planSha256']==x and a['qualificationSha256']==q,'independent_release_approval_wrong_subject')
    require(type(a['accepted']) is bool and a['accepted'],'independent_release_not_accepted')
    values={}
    for key in ('routeEvidence','benchmarkEvidence'):
        entry=a[key];require(set(entry)=={'path','sha256'},'independent_evidence_descriptor_invalid')
        path=Path(entry['path']);require(path.is_absolute() and path.is_relative_to(p.parent),'evidence_outside_review_scope')
        values[key]=pinned(path,entry['sha256'])
    route=values['routeEvidence']
    isolation_path=p.parent/'isolation-qualification.json'
    proof=pinned(isolation_path,route['isolationSha256'])
    require(proof==route['isolation'],'candidate_route_isolation_artifact_changed')
    validate_isolation(proof,x,q,qualification,isolation_source_sha(source,source_meta),isolation_runtime_expected(source,source_meta))
    validate_route_evidence(route,x,q,qualification)
    benchmark=values['benchmarkEvidence'];validate_benchmark_evidence(benchmark,a['routeEvidence']['sha256'],x,q,values['routeEvidence'])
    if benchmark['assignmentDecision']=='candidate_eligible':
        actual=p.parent/'six-case'/'commission'/'new-route-commissioning.json'
        require(pinned(actual,benchmark['candidateCommissioningSha256'])==benchmark['candidateCommissioning'],'stronger_candidate_commission_artifact_changed')
def approve(args,x,q):
    doc=pinned(args.approval,args.approval_sha);_approval_ref(args.approval,doc,args.plan_sha,args.qualify_sha,q,Path(x['sourcePath']),x['source'])
    return doc
def same_after(before,after):
    a,b=before['live'],after['live']
    require(a['schema']==b['schema'] and a['retired']==b['retired'] and relevant_readers(before['signedReaders'])==relevant_readers(after['signedReaders']),'release_changed_schema_settings_retirement_or_signed_readers')
    # The standard Compose lifecycle may recreate unchanged API; exact image
    # and health is authoritative, not the incidental container ID.
    require(all(a['services'][r]['imageId']==b['services'][r]['imageId'] for r in a['services'] if r!='engine'),'unrelated_live_service_image_changed')
    require(all(a['services'][r]==b['services'][r] for r in ('database','archive','web','gateway')),'unrelated_non_api_role_recreated')
def stock_active(commit,tree,refs):
    path=Path('/var/lib/topomare/rockingest/direct-release')/commit/'active.json'
    actual=json.loads(direct(path));require(actual=={'commit':commit,'tree':tree,'images':refs},'stock_active_release_receipt_mismatch')
    return sha(direct(path))
def read_intent(args,phase,required=False):
    p=args.root/(phase+'-intent.json')
    if not p.is_file():
        require(not required,'release_intent_missing');return None
    x=json.loads(direct(p));require(x['planSha256']==args.plan_sha and x['qualificationSha256']==args.qualify_sha and x['approvalSha256']==args.approval_sha,'release_activation_intent_binding_changed')
    return x
def write_transition(args,phase,old,after,stock_sha,reconciled):
    result={'contract':'rockingest.native-client-direct-release.v1','planSha256':args.plan_sha,'qualificationSha256':args.qualify_sha,'approvalSha256':args.approval_sha,'before':old,'after':after,'stockActiveReceiptSha256':stock_sha,'schemaMigration':False,'automaticImportResumed':False,'automaticUnitsRemainRetired':True,'reconciledAfterInterruptedAcknowledgment':reconciled}
    p=args.root/(phase+'.json')
    if p.exists():
        prior=json.loads(direct(p));require(prior['planSha256']==args.plan_sha and prior['qualificationSha256']==args.qualify_sha and prior['approvalSha256']==args.approval_sha and prior['stockActiveReceiptSha256']==stock_sha,'durable_release_receipt_changed')
        # The actual stock receipt and verified runtime still identify this
        # transition. Preserve independently retained bytes, not new claims.
        same_after(prior['after'],after);result=prior;pin=sha(direct(p))
    else:pin=write(p,result)
    print(json.dumps({'releaseReceiptSha256':pin,**result},sort_keys=True))
def activate(args,rollback=False):
    x,src=plan_open(args);q=pinned(args.root/'qualification.json',args.qualify_sha)
    require(q['planSha256']==args.plan_sha and q['contract']=='rockingest.native-client-packaging-qualification.v1','qualification_wrong_plan')
    require(args.approval==args.root/'approval.json','release_approval_wrong_stage')
    phase='rollback' if rollback else 'active'
    intent=read_intent(args,phase)
    if rollback or intent:
        # Already reviewed intent permits exact readback/reconciliation or
        # rollback, never a new activation or a new model turn after expiry.
        read_intent(args,'active',required=True)
        supplied=pinned(args.approval,args.approval_sha)
        require(supplied['planSha256']==args.plan_sha and supplied['qualificationSha256']==args.qualify_sha,'release_wrong_prior_approval')
    else:approve(args,x,q)
    m=module()
    require(os.environ.get(HEAVY_FD_ENV) is None,'native_release_activation_inherited_lock_refused')
    with open(HEAVY_LOCK,'a') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise HeavyLaneDeferred('heavy_work_lane_busy') from None
        m.pressure()
        new=x['source'];e=q['roles']['engine'];aut=q['roles']['automation'];reader=x['readersSha256']
        if rollback:
            dest=Path(x['priorSourcePath']);source_identity(dest,OLD,OLD_TREE,origin=False)
            info={'commit':OLD,'tree':OLD_TREE,'stockDeploySha256':new['stockDeploySha256']}
            refs,auto=rollback_refs(x,q['roles']);oldcommit=new['commit'];destref=BASE_REF;destid=BASE_ID
            expect=q['stockRollbackPlan']
        else:
            dest=src;info=new;refs={r:q['roles'][r]['reference'] for r in q['roles']};auto=aut['reference'];oldcommit=OLD
            destref=e['reference'];destid=e['imageId'];expect=q['stockPromotionPlan']
        actual=(m.BASE/'direct-current').resolve().name
        if actual==info['commit']:
            require(intent is not None and intent['stockPlan']==expect,'unattributed_existing_source_transition')
            after=active(m,info['commit'],info['tree'],destref,destid,auto,reader)
            same_after(intent['before'],after)
            write_transition(args,phase,intent['before'],after,stock_active(info['commit'],info['tree'],refs),True)
            return
        require(actual==oldcommit and intent is None,'prior_activation_outcome_unsettled_or_intervening_release')
        if rollback:
            old=active(m,new['commit'],new['tree'],e['reference'],e['imageId'],aut['reference'],reader)
            stock_active(new['commit'],new['tree'],{r:q['roles'][r]['reference'] for r in q['roles']})
        else:
            old=active(m,OLD,OLD_TREE,BASE_REF,BASE_ID,OLD_AUTOMATION,reader)
            require(same_baseline(old,q['before']),'live_state_changed_after_review')
            source_identity(dest,info['commit'],info['tree'],origin=True)
        require(stock_plan(dest,info,refs)==expect,'reviewed_stock_plan_changed')
        write(args.root/(phase+'-intent.json'),{'planSha256':args.plan_sha,'qualificationSha256':args.qualify_sha,'approvalSha256':args.approval_sha,'before':old,'stockPlan':expect,'startedAt':datetime.datetime.now(datetime.timezone.utc).isoformat()})
        cli=['python3','-B',dest/'ops/direct-release/deploy.py','deploy','--source',dest,'--expected-current',oldcommit]
        for r in ('engine','automation'):
            if r in refs:cli+=['--reuse',r+'='+refs[r]]
        with (args.root/(phase+'-stock.log')).open('xb') as f:
            sp.run(list(map(str,cli)),stdout=f,stderr=sp.STDOUT,check=True,timeout=960)
        after=active(m,info['commit'],info['tree'],destref,destid,auto,reader)
        same_after(old,after)
        write_transition(args,phase,old,after,stock_active(info['commit'],info['tree'],refs),False)
def verify(args):
    x,src=plan_open(args);q=pinned(args.root/'qualification.json',args.qualify_sha);m=module()
    source=(m.BASE/'direct-current').resolve().name
    e=q['roles']['engine'];a=q['roles']['automation'];reader=x['readersSha256']
    require(source in (OLD,x['source']['commit']),'intervening_release')
    stock_sha=None;state='prior_active'
    if source==OLD:
        rollback=(args.root/'rollback-intent.json').exists();auto=q['rollbackAutomationReferenceAfterRollback'] if rollback else OLD_AUTOMATION
        d=active(m,OLD,OLD_TREE,BASE_REF,BASE_ID,auto,reader)
        if rollback:
            refs,_=rollback_refs(x,q['roles']);stock_sha=stock_active(OLD,OLD_TREE,refs);state='rollback_active'
    else:
        d=active(m,x['source']['commit'],x['source']['tree'],e['reference'],e['imageId'],a['reference'],reader)
        require((args.root/'active-intent.json').is_file(),'unattributed_candidate_activation')
        stock_sha=stock_active(x['source']['commit'],x['source']['tree'],{r:q['roles'][r]['reference'] for r in q['roles']});state='candidate_active'
    same_after(q['before'],d)
    print(json.dumps({'contract':'rockingest.native-client-current-readback.v1','current':d,'activationState':state,'stockActiveReceiptSha256':stock_sha},sort_keys=True))
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('phase',choices=('plan','build','qualify','promote','rollback','verify'));p.add_argument('--plan',type=Path,required=True);p.add_argument('--sha256',required=True)
    p.add_argument('--role',choices=('engine','automation'));p.add_argument('--reconcile');p.add_argument('--qualification',type=Path);p.add_argument('--qualification-sha',dest='qualify_sha');p.add_argument('--approval',type=Path);p.add_argument('--approval-sha')
    a=p.parse_args();os.umask(0o077);require(os.geteuid()==0,'release_root_required')
    if a.phase=='plan':plan(a)
    else:
        x,src=plan_open(a)
        if a.phase=='build':
            require(a.role,'role_required');inherited_heavy_fd(required=True);build(a)
        elif a.phase=='qualify':qualify(a)
        elif a.phase=='verify':
            require(a.qualification==a.root/'qualification.json' and a.qualify_sha,'qualification_pin_required');verify(a)
        else:
            require(a.qualification==a.root/'qualification.json' and a.qualify_sha and a.approval and a.approval_sha,'independent_approval_required');activate(a,rollback=a.phase=='rollback')
if __name__=='__main__':
    try:main()
    except (ValueError,RuntimeError,sp.TimeoutExpired,sp.CalledProcessError,OSError) as e:
        reason=str(e)[:240]
        if isinstance(e,EngineCheckpointDeferred):
            print(json.dumps({'contract':'rockingest.native-client-release-deferred.v1','reason':e.receipt,
                'nextTrigger':'fresh_nonstarving_pressure_witness','activated':False,'engineCheckpoint':e.checkpoint},sort_keys=True));sys.exit(75)
        if isinstance(e,HeavyLaneDeferred) or reason in ('pressure_witness_stale','kernel_io_pressure_refused','io_pressure_refused','wabp_refused','guarded_engine_build_pressure_refused'):
            print(json.dumps({'contract':'rockingest.native-client-release-deferred.v1','reason':reason,'nextTrigger':'fresh_nonstarving_pressure_witness','activated':False},sort_keys=True));sys.exit(75)
        print('native release refused: '+reason,file=sys.stderr);sys.exit(1)
