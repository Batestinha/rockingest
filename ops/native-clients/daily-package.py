#!/usr/bin/env python3
"""Durable official package units for the ordinary daily native updater.

The selected payload is produced by the exact installed stock installer in
an official Node runtime, not a BuildKit rootfs export. Every completed
provider part is immutable and resumable. No provider credentials or calls.
"""
import argparse,base64,gzip,hashlib,importlib.util,io,json,os,re,shutil,signal,stat,subprocess as sp,tarfile,time,urllib.request
from pathlib import Path
HERE=Path(__file__).resolve().parent
C=1024**2;CAP=3*1024**3
PRESSURE={'daily_package_upload_resume_required','pressure_witness_stale','kernel_io_pressure_refused','io_pressure_refused','wabp_refused','daily_package_pressure'}
NODE='docker.io/library/node@sha256:a05717adfe7289e2a0fa36a694dc430a510adab6467c7036e51551198935abef'
NODE_ID='sha256:37d261af2f28c985300159907b3575517a8d9f1f2f59a64d9c35d61dab65d030'
HEX=re.compile('[a-f0-9]{64}\\Z')
ROLES={'engine':('openai','anthropic','google','xai'),'auto_patch':('openai','anthropic','google')}
def load(n):
    s=importlib.util.spec_from_file_location(n,HERE/(n+'.py'));m=importlib.util.module_from_spec(s);s.loader.exec_module(m);return m
R=load('release')
N=load('native-layer')
J=load('resume-upload')
A=load('checkpoint-files')
def need(ok,code):
    if not ok:raise ValueError(code)
def sha(b):return hashlib.sha256(b).hexdigest()
def canonical(x):return (json.dumps(x,sort_keys=True,separators=(',',':'))+'\n').encode()
def write(p,v):
    data=v if isinstance(v,bytes) else canonical(v)
    if p.exists():need(R.direct(p)==data,'daily_package_receipt_changed');return sha(data)
    if isinstance(v,bytes):
        # Raw stock stdout must retain exact bytes. The journal atomic
        # helper also accepts bytes, so no incomplete final marker.
        return J.save(p,data,uid=os.geteuid())
    return J.save(p,v,uid=os.geteuid())
def sync(p):
    fd=os.open(p,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:os.fsync(fd)
    finally:os.close(fd)
def safe_dir(p):
    p.mkdir(mode=0o700,exist_ok=True);s=p.lstat()
    need(p.resolve()==p and stat.S_ISDIR(s.st_mode) and s.st_uid==0 and not s.st_mode&0o022,'daily_package_directory_changed')
def source_inputs(spec,root):
    src=Path(spec['sourcePath']);commit=spec['sourceCommit']
    need(R.sha(R.git_file(src,commit,R.PINS))==spec['pinsSha256'] and R.sha(R.git_file(src,commit,R.INSTALLER))==spec['installerSha256'],'daily_package_source_changed')
    original=R.git_file(src,commit,R.INSTALLER)
    need(original==R.direct(src/R.INSTALLER),'daily_package_installer_worktree_changed')
    need(spec['unitInstallerSha256']==spec['installerSha256'],'daily_package_unit_installer_changed')
    return json.loads(R.git_file(src,commit,R.PINS))
def units(pins):
    result={}
    for p in pins['providers']:
        for v in [p,*p['runtimeDependencies'],*(v for v in p['linuxX64'] if v['libc'] is None or 'glibc' in v['libc'])]:
            package=v['package'];version=v['version'];name=package.split('/')[-1]
            need(re.fullmatch(r'@[a-z0-9-]+/[a-z0-9-]+',package) and re.fullmatch(r'\d+\.\d+\.\d+(?:-linux-x64)?',version) and
                 v['tarball']==f'https://registry.npmjs.org/{package}/-/{name}-{version}.tgz' and re.fullmatch(r'[a-f0-9]{40}',v['shasum']) and
                 re.fullmatch(r'sha512-[A-Za-z0-9+/]{86}==',v['integrity']) and type(v['unpackedBytes']) is int and 0<v['unpackedBytes']<=800*C,'daily_package_official_pin_invalid')
            pin={k:v[k] for k in ('package','version','tarball','shasum','integrity','unpackedBytes')}
            if pin['shasum'] in result:need(result[pin['shasum']]==pin,'daily_package_conflicting_archive')
            result[pin['shasum']]=pin
    need(0<len(result)<=20,'daily_package_archive_roster_invalid')
    return list(result.values())
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*a,**kw):raise ValueError('daily_package_redirect_refused')
def file_identity(s):return [s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns]
def verify_archive(path,pin,admit=lambda:None):
    s=path.lstat();need(path.resolve()==path and stat.S_ISREG(s.st_mode) and s.st_uid==0 and s.st_nlink==1 and not s.st_mode&0o022 and 0<s.st_size<=pin['unpackedBytes']+8*C,'daily_package_archive_scope')
    h512=hashlib.sha512();h1=hashlib.sha1();h256=hashlib.sha256();total=0
    with path.open('rb') as src:
        while b:=src.read(C):
            if total%(4*C)==0:admit()
            h512.update(b);h1.update(b);h256.update(b);total+=len(b)
    need(total==s.st_size and h1.hexdigest()==pin['shasum'] and 'sha512-'+base64.b64encode(h512.digest()).decode()==pin['integrity'] and file_identity(path.stat())==file_identity(s),'daily_package_archive_integrity')
    return {'pin':pin,'bytes':total,'sha256':h256.hexdigest(),'fileIdentity':file_identity(s)}
def fetch(pin,store,admit,opening=None,pace=True,*,uid=0):
    stem=pin['shasum'];dst=store/(stem+'.tgz');receipt=store/(stem+'.json')
    tx=A.Artifact(store,stem,stem+'.part',stem+'.tgz',stem+'.json',uid=uid)
    if dst.exists() and not receipt.exists() and not tx.intent.exists():
        # Complete old pre-journal archive: actual official full hashes,
        # not absence of a marker, authorize its immutable receipt.
        proof=verify_archive(dst,pin,admit);write(receipt,proof);return proof
    reopened=tx.reopen(admit)
    if reopened is not None:
        need(reopened['pin']==pin and reopened['bytes']==dst.stat().st_size,'daily_package_archive_identity_changed')
        # Every consuming stock installer still rehashes official SRI/SHA1.
        return reopened
    tx.begin()
    opener=opening or urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect()).open
    h1=hashlib.sha1();h512=hashlib.sha512();h256=hashlib.sha256();total=0;next_at=time.monotonic()
    try:
        admit()
        with opener(urllib.request.Request(pin['tarball'],headers={'Accept':'application/octet-stream','Accept-Encoding':'identity'}),timeout=30) as source,tx.part.open('xb') as out:
            need(source.status==200 and source.geturl()==pin['tarball'],'daily_package_official_response_changed')
            length=source.headers.get('Content-Length')
            need(length is None or length.isdecimal() and 0<int(length)<=pin['unpackedBytes']+8*C,'daily_package_official_size')
            while b:=source.read(C):
                admit();total+=len(b);need(total<=pin['unpackedBytes']+8*C,'daily_package_official_size')
                h1.update(b);h512.update(b);h256.update(b);out.write(b)
                if pace:
                    next_at=max(next_at,time.monotonic())+len(b)/(4*C);time.sleep(max(0,next_at-time.monotonic()))
            need(total>0 and (length is None or total==int(length)) and h1.hexdigest()==pin['shasum'] and 'sha512-'+base64.b64encode(h512.digest()).decode()==pin['integrity'],'daily_package_official_integrity')
            out.flush();os.fsync(out.fileno())
        proof={'pin':pin,'bytes':total,'sha256':h256.hexdigest()}
        return tx.finish(tx.prepare(proof,total,proof['sha256']),admit)
    except BaseException:
        tx.abandon_current(admit);raise

def node_image(admit):
    # The official base may be absent from the service daemon despite being
    # present in BuildKit. Guard owns bounded storage; no private builder.
    admit()
    r=sp.run(['docker','image','inspect','--format','{{json .}}',NODE],capture_output=True,timeout=20)
    if r.returncode:
        need(r.returncode==1 and (b'No such image' in r.stderr or b'No such object' in r.stderr),'daily_package_node_presence_unproven')
        argv=['docker','pull','--platform','linux/amd64',NODE]
        with open(os.devnull,'wb') as output:
            p=sp.Popen(argv,stdout=output,stderr=output)
            deadline=time.monotonic()+180
            reason=None
            while p.poll() is None:
                try:admit();need(time.monotonic()<deadline,'daily_package_node_pull_timeout')
                except ValueError as e:reason=str(e);break
                time.sleep(.5)
            if reason:
                if p.poll() is None:
                    current=Path(f'/proc/{p.pid}/cmdline').read_bytes().decode().rstrip('\0').split('\0')
                    need(current==argv,'daily_package_node_pull_identity_changed');p.send_signal(signal.SIGINT)
                p.wait(timeout=30)
                # Unknown daemon transfer is not a completed package unit.
                # The exact immutable reference is reopened on next ordinary
                # admission, no arbitrary or mutable pull allowed.
                raise ValueError(reason)
            need(p.returncode==0,'daily_package_node_pull_failed')
        r=sp.run(['docker','image','inspect','--format','{{json .}}',NODE],capture_output=True,timeout=20,check=True)
    i=json.loads(r.stdout);need(i['Id']==NODE_ID and i['Architecture']=='amd64' and i['Os']=='linux' and any(v in i['RepoDigests'] for v in (NODE,NODE.removeprefix('docker.io/library/'))),'daily_package_node_identity_changed')
    return NODE_ID

def absent_peer(name):
    p=sp.run(['docker','inspect','--type','container',name],capture_output=True,timeout=15)
    return p.returncode==1 and b'no such' in p.stderr.lower()
def unit_intent(stage,spec,role,provider,name):
    path=stage/'unit.intent.json'
    if not path.exists():return None
    v=json.loads(R.direct(path))
    need(v['contract']=='rockingest.native-client-unit-intent.v1' and all(v[k]==spec[k] for k in ('planSha256','pinsSha256','unitInstallerSha256')) and
         v['role']==role and v['provider']==provider and v['name']==name and v['nonce'].isdecimal(),'daily_package_unit_intent_changed')
    return v
def retire_unit(stage,intent,reason,*,returncode=None,uid=0):
    nonce=intent['nonce'];marker=stage/'unit.intent.json';data=stage/'files';cid=stage/'cid'
    exitpath=stage/f'unit-{nonce}.exit.json'
    record={'contract':'rockingest.native-client-unit-incomplete.v1','returncode':returncode,'reason':reason,'containerClosed':True,
            'prepared':False,'intentSha256':sha(R.direct(marker))}
    if exitpath.exists():
        prior=json.loads(R.direct(exitpath));need(prior['intentSha256']==record['intentSha256'] and prior['containerClosed'] is True and prior['prepared'] is False,'daily_package_unit_exit_changed')
    else:write(exitpath,record)
    if data.exists():
        st=data.lstat();need(data.resolve()==data and stat.S_ISDIR(st.st_mode) and st.st_uid==uid,'daily_package_unit_partial_scope')
        target=stage/f'unit-{nonce}.partial';need(not target.exists(),'daily_package_unit_partial_collision');data.rename(target)
    if cid.exists():
        target=stage/f'unit-{nonce}.cid';need(not target.exists(),'daily_package_unit_cid_collision');cid.rename(target)
    marker.rename(stage/f'unit-{nonce}.intent.json');sync(stage)
def reopen_unit(stage,spec,role,provider,name,*,uid=0):
    raw=stage/'unit-result.json';closure=stage/'unit-closure.json'
    if closure.exists():
        c=json.loads(R.direct(closure));need(c['returncode']==0 and c['containerClosed'] is True and c['nodeImageId']==NODE_ID and c['unitInstallerSha256']==spec['unitInstallerSha256'] and c['planSha256']==spec['planSha256'] and c['provider']==provider,'daily_package_unit_closure_changed')
        if 'intentSha256' in c:
            marker=stage/'unit.intent.json';intent=unit_intent(stage,spec,role,provider,name)
            need(intent is not None and sha(R.direct(marker))==c['intentSha256'],'daily_package_unit_closure_intent_changed')
        # Prior successfully closed stock stdout is completion evidence;
        # absence of a container is not.
        if not raw.exists():
            filename=c.get('stdoutFile','');need(re.fullmatch(r'unit-[0-9]+\.stdout',filename),'daily_package_unit_stdout_scope')
            body=R.direct(stage/filename,limit=128*1024);need(sha(body)==c['stdoutSha256'],'daily_package_unit_stdout_changed');write(raw,body)
        body=R.direct(raw);v=json.loads(body)
        need(sha(body)==c['stdoutSha256'] and v['contract']=='rockingest.native-client-build-unit.v1' and v['role']==role and v['pinSha256']==spec['pinsSha256'] and v['provider']['provider']==provider,'daily_package_unit_receipt_changed')
        return v
    need(not raw.exists(),'daily_package_unit_unbound_result')
    intent=unit_intent(stage,spec,role,provider,name)
    if intent is None:
        need(not (stage/'files').exists() and not (stage/'cid').exists(),'daily_package_unit_previous_attempt_unconfirmed')
        return None
    need(A.writer_closed(intent['writer']),'daily_package_unit_writer_still_active')
    child=stage/f"unit-{intent['nonce']}.child.json"
    if child.exists():
        v=json.loads(R.direct(child));need(v['contract']=='rockingest.native-client-unit-child.v1' and v['intentSha256']==sha(R.direct(stage/'unit.intent.json')) and A.writer_closed(v['writer']),'daily_package_unit_child_still_active')
    # A child without a marker cannot have executed Docker: the wrapper
    # writes its attempt-specific identity before checking the parent and
    # exec. Always check actual name and exact CID if one was returned.
    need(absent_peer(name),'daily_package_unit_container_still_active')
    cid=stage/'cid'
    if cid.exists():
        ident=cid.read_text().strip();need(re.fullmatch(r'[a-f0-9]{64}',ident) and absent_peer(ident),'daily_package_unit_container_still_active')
    retire_unit(stage,intent,'daily_package_unit_interrupted_no_completion',uid=uid)
    return None

def unit_action(spec,role,provider,stage,store,admit):
    """One slow provider install per isolated container; completed units never restart."""
    raw=stage/'unit-result.json';closure=stage/'unit-closure.json'
    prefix=spec['prefix'];need(role=='engine','daily_package_unit_role_invalid')
    name='rk-native-unit-'+spec['planSha256'][:12]+'-'+provider
    v=reopen_unit(stage,spec,role,provider,name)
    if v is not None:return v
    data=stage/'files';need(not data.exists(),'daily_package_unit_previous_attempt_unconfirmed')
    abandoned=list(stage.glob('unit-*.partial'));need(len(abandoned)<=16,'daily_package_unit_attempt_cap')
    for previous in abandoned:
        exitpath=previous.with_suffix('.exit.json');v=json.loads(R.direct(exitpath))
        st=previous.lstat();need(previous.resolve()==previous and stat.S_ISDIR(st.st_mode) and st.st_uid==0 and v['containerClosed'] is True and v['prepared'] is False and v['reason'] in PRESSURE|{'daily_package_unit_interrupted_no_completion'},'daily_package_unit_previous_attempt_unconfirmed')
        admit();shutil.rmtree(previous);sync(stage)
    node_image(admit)
    src=Path(spec['sourcePath']);cidfile=stage/'cid';need(not cidfile.exists(),'daily_package_unit_cid_present')
    need(absent_peer(name),'daily_package_unit_name_occupied')
    argv=['docker','run','--rm','--pull=never','--platform','linux/amd64','--name',name,'--label','de.topomare.task='+name,'--cidfile',str(cidfile),
          '--network','none','--read-only','--tmpfs','/tmp:rw,nosuid,nodev,size=96m,mode=1777','--cap-drop','ALL','--security-opt','no-new-privileges',
          '--user','0:0','--memory','1536m','--memory-swap','1536m','--cpus','.5','--pids-limit','64','--cgroup-parent','topomare-work-heavy.slice',
          '--mount',f'type=bind,src={data},dst={prefix}',
          '--mount',f'type=bind,src={store},dst=/native-tarballs,readonly',
          '--mount',f'type=bind,src={src/R.INSTALLER},dst=/native-install/install.mjs,readonly',
          '--mount',f'type=bind,src={src/R.PINS},dst=/native-install/pins.json,readonly',
          '-e','ROCKINGEST_NATIVE_TARBALL_DIR=/native-tarballs','-e','NODE_OPTIONS=--max-old-space-size=1024','-e','TMPDIR='+prefix,
          '--entrypoint','node',NODE,'/native-install/install.mjs','unit',role,prefix,'/native-install/pins.json',provider]
    nonce=str(time.time_ns());serial=stage/f'unit-{nonce}.stdout';error=serial.with_suffix('.stderr');reason=None
    intent={'contract':'rockingest.native-client-unit-intent.v1','nonce':nonce,'role':role,'provider':provider,'name':name,
            **{k:spec[k] for k in ('planSha256','pinsSha256','unitInstallerSha256')},'argv':argv,'writer':A.own_writer()}
    marker=stage/'unit.intent.json';pin=write(marker,intent)
    data.mkdir(mode=0o755)
    with serial.open('xb') as out,error.open('xb') as err:
        runner=['python3','-B',str(HERE/'unit-child.py'),str(marker),'--sha',pin]
        child=sp.Popen(runner,stdout=out,stderr=err)
        until=time.monotonic()+1800
        while child.poll() is None:
            try:admit();need(time.monotonic()<until,'daily_package_unit_wall_bound')
            except ValueError as e:
                reason=str(e);break
            time.sleep(.5)
        if reason:
            if cidfile.exists():
                cid=cidfile.read_text().strip();need(re.fullmatch(r'[a-f0-9]{64}',cid),'daily_package_unit_cid_changed')
                q=sp.run(['docker','inspect','--format','{{json .}}',cid],capture_output=True,timeout=12)
                if q.returncode==0:
                    x=json.loads(q.stdout);need(x['Id']==cid and x['Image']==NODE_ID and x['Name']=='/'+name and x['Config']['Labels'].get('de.topomare.task')==name,'daily_package_unit_identity_changed')
                    sp.run(['docker','stop','--time','3',cid],check=True,timeout=20)
            # A creating child without a CID is not an absence proof.
            child.wait(timeout=30)
        else:child.wait(timeout=30)
        out.flush();os.fsync(out.fileno());err.flush();os.fsync(err.fileno())
    need(absent_peer(name),'daily_package_unit_cleanup_unconfirmed')
    if reason:
        if cidfile.exists():
            cid=cidfile.read_text().strip();need(re.fullmatch(r'[a-f0-9]{64}',cid) and absent_peer(cid),'daily_package_unit_cleanup_unconfirmed')
        retire_unit(stage,intent,reason,returncode=child.returncode);raise ValueError(reason)
    need(child.returncode==0,'daily_package_unit_installer_failed')
    body=R.direct(serial,limit=128*1024);v=json.loads(body)
    need(v['contract']=='rockingest.native-client-build-unit.v1' and v['role']==role and v['pinSha256']==spec['pinsSha256'] and v['provider']['provider']==provider,'daily_package_unit_receipt_changed')
    cid=cidfile.read_text().strip();need(re.fullmatch('[a-f0-9]{64}',cid) and absent_peer(cid),'daily_package_unit_cid_invalid')
    # Close first, then copy exact original stdout into the final result.
    write(closure,{'contract':'rockingest.native-client-unit-closure.v1','planSha256':spec['planSha256'],'provider':provider,'nodeImageId':NODE_ID,'unitInstallerSha256':spec['unitInstallerSha256'],
                    'stdoutSha256':sha(body),'stdoutFile':serial.name,'intentSha256':pin,'returncode':0,'containerId':cid,'containerClosed':True})
    write(raw,body)
    return v

class HashSink:
    def __init__(self,out):self.out=out;self.n=0;self.h=hashlib.sha256()
    def write(self,b):
        self.n+=len(b);need(self.n<=CAP,'daily_package_frame_compressed_cap')
        self.h.update(b);return self.out.write(b)
    def flush(self):return self.out.flush()

class FrameWriter:
    """Tar records without final zero blocks, independently gzip framed."""
    def __init__(self,raw,admit,pace):
        self.raw=raw;self.admit=admit;self.pace=pace;self.hash=hashlib.sha256();self.n=0;self.last=0;self.next=time.monotonic()
        self.z=gzip.GzipFile(filename='',fileobj=raw,mode='wb',mtime=0,compresslevel=1)
    def write(self,b):
        self.z.write(b);self.hash.update(b);self.n+=len(b);need(self.n<=N.MAX_PLAIN,'daily_package_frame_plain_cap')
        if self.n-self.last>=4*C:
            self.admit()
            if self.pace:
                self.next=max(self.next,time.monotonic())+(self.n-self.last)/(4*C);time.sleep(max(0,self.next-time.monotonic()))
            self.last=self.n
    def close(self):self.z.close()
    def member(self,t,source=None):
        self.write(t.tobuf(format=tarfile.PAX_FORMAT))
        if source is not None:
            total=0
            while b:=source.read(C):self.write(b);total+=len(b)
            need(total==t.size,'daily_package_member_short_read')
            self.write(b'\0'*((-total)%512))
def entry(name,kind,mode,raw=None,target=None):
    t=tarfile.TarInfo(name);t.uid=t.gid=0;t.mode=mode;t.mtime=0;t.type=kind
    if raw is not None:t.size=len(raw)
    if target is not None:t.linkname=target
    return t

def frame_path(frame,path,name,seen,inodes,*,uid=0):
    s=path.lstat();mode=stat.S_IMODE(s.st_mode)
    need(s.st_uid==uid and s.st_gid==(0 if uid==0 else os.getgid()) and not mode&0o7000 and (stat.S_ISLNK(s.st_mode) or not mode&0o022),'daily_package_unsafe_unit_member')
    need(name not in seen and len(seen)<75000,'daily_package_duplicate_member');seen.add(name)
    if stat.S_ISDIR(s.st_mode):
        frame.member(entry(name,tarfile.DIRTYPE,mode))
        for p in sorted(path.iterdir(),key=lambda p:p.name):frame_path(frame,p,name+'/'+p.name,seen,inodes,uid=uid)
    elif stat.S_ISLNK(s.st_mode):
        target=os.readlink(path);need(not target.startswith('/') and '..' not in target.split('/') or not target.startswith('/') and N.within(os.path.normpath(os.path.join(os.path.dirname(name),target))),'daily_package_unit_link_escape')
        frame.member(entry(name,tarfile.SYMTYPE,mode,target=target))
    elif stat.S_ISREG(s.st_mode):
        key=(s.st_dev,s.st_ino)
        if key in inodes:frame.member(entry(name,tarfile.LNKTYPE,mode,target=inodes[key]))
        else:
            inodes[key]=name;t=entry(name,tarfile.REGTYPE,mode);t.size=s.st_size
            with path.open('rb') as f:frame.member(t,f)
    else:raise ValueError('daily_package_unit_nonregular_member')

def hashed(path,admit=lambda:None):
    h=hashlib.sha256();n=0
    with path.open('rb') as f:
        while b:=f.read(C):
            if n%(4*C)==0:admit()
            h.update(b);n+=len(b)
    return n,h.hexdigest()
def frame(stage,admit,writer,pace=True,*,uid=0):
    tx=A.Artifact(stage,'frame','frame.part','frame.gz','frame.json',uid=uid)
    reopened=tx.reopen(admit)
    if reopened is not None:return reopened
    tx.begin()
    try:
        with tx.part.open('xb') as raw:
            sink=HashSink(raw);f=FrameWriter(sink,admit,pace);writer(f);f.close();raw.flush();os.fsync(raw.fileno())
        v={'bytes':sink.n,'sha256':sink.h.hexdigest(),'plainBytes':f.n,'plainSha256':f.hash.hexdigest()}
        prepared=tx.prepare(v,v['bytes'],v['sha256'])
        return tx.finish(prepared,admit)
    except BaseException:
        tx.abandon_current(admit);raise
def make_provider_frame(stage,p,admit,*,uid=0):
    prefix=N.PREFIX;data=stage/'files';scope=p['package'].split('/')[0];cmd=p['command']
    if (stage/'frame.gz').exists():
        return frame(stage,admit,lambda f:None,uid=uid)
    need({x.name for x in data.iterdir()}=={'bin','lib'} and {x.name for x in (data/'bin').iterdir()}=={cmd} and {x.name for x in (data/'lib').iterdir()}=={'node_modules'} and {x.name for x in (data/'lib/node_modules').iterdir()}=={scope},'daily_package_unit_roster_changed')
    def emit(f):
        seen=set();inodes={};frame_path(f,data/'bin'/cmd,prefix+'/bin/'+cmd,seen,inodes,uid=uid)
        frame_path(f,data/'lib/node_modules'/scope,prefix+'/lib/node_modules/'+scope,seen,inodes,uid=uid)
    return frame(stage,admit,emit,uid=uid)

def final_engine(root,spec,pins,store,admit,*,uid=0):
    receipt=root/'payload.json';layer=root/'native-layer.tar.gz'
    if receipt.exists():
        v=json.loads(R.direct(receipt));need(all(v[k]==spec[k] for k in ('planSha256','sourceCommit','pinsSha256','installerSha256','unitInstallerSha256')) and layer.is_file() and layer.stat().st_size==v['layer']['size'],'daily_package_final_layer_changed')
        return v
    N.set_prefix(spec['prefix'],spec['pinsSha256'])
    provider_frames=[];providers=[]
    for p in pins['providers']:
        stage=root/('unit-'+p['provider']);safe_dir(stage);admit();v=unit_action(spec,'engine',p['provider'],stage,store,admit)
        providers.append(v['provider']);provider_frames.append((stage,make_provider_frame(stage,p,admit)))
    # Tar framing is independent, but the uncompressed stream is a single
    # canonical tar: parent dirs then provider records then receipt/aliases,
    # and one final end marker. Standard OCI concatenated gzip members.
    build={'contract':'rockingest.native-client-build.v1','role':'engine','platform':pins['platform'],'pinSha256':spec['pinsSha256'],'providers':providers}
    pretty=(json.dumps(build,ensure_ascii=False,indent=2)+'\n').encode()
    paths={'app/native-client-pins.json':R.git_file(Path(spec['sourcePath']),spec['sourceCommit'],R.PINS),'app/native-client-install.mjs':R.git_file(Path(spec['sourcePath']),spec['sourceCommit'],R.INSTALLER),N.RECEIPT:pretty}
    initial=root/'frame-start';end=root/'frame-end';safe_dir(initial);safe_dir(end)
    def start(f):
        for n in (N.PREFIX,N.PREFIX+'/bin',N.PREFIX+'/lib',N.PREFIX+'/lib/node_modules',N.PREFIX+'/share',N.PREFIX+'/share/rockingest'):f.member(entry(n,tarfile.DIRTYPE,0o755))
    def finish(f):
        for n,v in sorted(paths.items()):f.member(entry(n,tarfile.REGTYPE,0o644,raw=v),io.BytesIO(v))
        for n,target in sorted(N.CANON.items()):f.member(entry(n,tarfile.SYMTYPE,0o777,target=target))
        f.write(b'\0'*1024)
    frames=[(initial,frame(initial,admit,start,uid=uid)),*provider_frames,(end,frame(end,admit,finish,uid=uid))]
    layer=root/'native-layer.tar.gz';temp=root/'native-layer.part';receipt=root/'payload.json';assembled=root/'assembled.json'
    tx=A.Artifact(root,'assembled','native-layer.part','native-layer.tar.gz','assembled.json',uid=uid)
    previous=tx.reopen(admit)
    frame_proofs=[{'part':stage.name,**r} for stage,r in frames]
    if previous is not None:
        ar=previous;st=layer.lstat()
        need(layer.resolve()==layer and stat.S_ISREG(st.st_mode) and st.st_uid==uid and ar['fileIdentity']==file_identity(st) and ar['frames']==frame_proofs and ar['planSha256']==spec['planSha256'],'daily_package_assembled_changed')
        desc=ar['layer'];diff_id=ar['diffId']
    else:
        tx.begin()
        diff=hashlib.sha256();compressed=hashlib.sha256();count=0;next_at=time.monotonic()
        def consume(n):
            nonlocal next_at
            admit();next_at=max(next_at,time.monotonic())+n/(4*C);time.sleep(max(0,next_at-time.monotonic()))
        try:
            with temp.open('xb') as out:
                for stage,r in frames:
                    p=stage/'frame.gz';h=hashlib.sha256()
                    with p.open('rb') as src:
                        while b:=src.read(C):consume(len(b));out.write(b);h.update(b);compressed.update(b);count+=len(b);need(count<=CAP,'daily_package_final_cap')
                    need(h.hexdigest()==r['sha256'],'daily_package_frame_changed')
                    dh=hashlib.sha256();plain=0
                    with gzip.open(p,'rb') as src:
                        while b:=src.read(C):consume(len(b));diff.update(b);dh.update(b);plain+=len(b)
                    need(plain==r['plainBytes'] and dh.hexdigest()==r['plainSha256'],'daily_package_frame_plain_changed')
                out.flush();os.fsync(out.fileno())
            desc={'mediaType':'application/vnd.oci.image.layer.v1.tar+gzip','digest':'sha256:'+compressed.hexdigest(),'size':count}
            diff_id='sha256:'+diff.hexdigest()
            ready={'contract':'rockingest.native-client-assembled-gzip.v1','planSha256':spec['planSha256'],'layer':desc,'diffId':diff_id,'frames':frame_proofs}
            tx.finish(tx.prepare(ready,count,desc['digest'][7:]),admit)
        except BaseException:
            tx.abandon_current(admit);raise
    files={k:sha(v) for k,v in paths.items() if k!=N.RECEIPT}
    with layer.open('rb') as f:measured=N.verify_layer(f,desc,diff_id,files,pins,admit,True)
    need(measured['buildReceiptSha256']==sha(pretty),'daily_package_complete_receipt_changed')
    v={'contract':'rockingest.native-client-daily-official-payload.v1','planSha256':spec['planSha256'],'sourceCommit':spec['sourceCommit'],'pinsSha256':spec['pinsSha256'],'installerSha256':spec['installerSha256'],'unitInstallerSha256':spec['unitInstallerSha256'],
       'nodeImageId':NODE_ID,'layer':desc,'diffId':diff_id,'verifiedLayer':measured,'frames':frame_proofs,'stockReceipt':build,'unitClosures':{p['provider']:sha(R.direct(root/('unit-'+p['provider'])/'unit-closure.json')) for p in pins['providers']}}
    write(receipt,v);return v
def plan_checkpoint(root,spec):
    name='daily-package-checkpoint.json';p=root/name
    v={'contract':'rockingest.native-client-daily-package-checkpoint.v1','planSha256':spec['planSha256'],'pinsSha256':spec['pinsSha256'],'installerSha256':spec['installerSha256'],'unitInstallerSha256':spec['unitInstallerSha256'],'sourceCommit':spec['sourceCommit']}
    write(p,v);return p
def verification_receipt(scope,request,spec,v,core,f,path,st,pins,files,admit):
    p=scope/'publication-verification.json'
    expected={'contract':'rockingest.native-client-official-publication-verification.v1','planSha256':spec['planSha256'],
              'sourceCommit':spec['sourceCommit'],'pinsSha256':spec['pinsSha256'],'packageReceiptSha256':request['packageSha256'],
              'layer':v['layer'],'diffId':v['diffId'],'fileIdentity':list(core.identity(st)),'verifiedLayer':v['verifiedLayer']}
    if p.exists():
        raw=R.direct(p);need(json.loads(raw)==expected,'daily_package_publication_verification_changed')
        core.unchanged(f,path,st);return expected['verifiedLayer'],sha(raw)
    measured=N.verify_layer(f,v['layer'],v['diffId'],files,pins,admit,True)
    need(measured==v['verifiedLayer'],'daily_package_publication_layer_changed');core.unchanged(f,path,st)
    # This exact immutable inode/size/mtime/ctime was fully verified. A
    # resumed upload reopens the receipt and inode, not the 560MB layer.
    return measured,write(p,expected)

def publish(request,root):
    spec=request['spec'];need(root==Path(spec['root']) and root.parent==R.HOST_ROOT and root.name.startswith('rockingest-native-release-') and root.resolve()==root and stat.S_IMODE(root.stat().st_mode)==0o700 and root.stat().st_uid==0,'daily_package_publication_scope')
    package=Path(request['package']);need(package==root/'engine-official-payload/payload.json','daily_package_publication_file_scope')
    v=R.pinned(package,request['packageSha256']);need(v['contract']=='rockingest.native-client-daily-official-payload.v1' and all(v[k]==spec[k] for k in ('planSha256','sourceCommit','pinsSha256','installerSha256','unitInstallerSha256')),'daily_package_publication_identity')
    pins=source_inputs(spec,root);N.set_prefix(spec['prefix'],spec['pinsSha256'])
    providers=[]
    for p in pins['providers']:
        stage=package.parent/('unit-'+p['provider']);c=R.pinned(stage/'unit-closure.json',v['unitClosures'][p['provider']])
        recorded=R.pinned(stage/'unit-result.json',c['stdoutSha256'])
        need(c['contract']=='rockingest.native-client-unit-closure.v1' and c['containerClosed'] is True and c['returncode']==0 and c['nodeImageId']==NODE_ID and c['unitInstallerSha256']==spec['unitInstallerSha256'] and
             recorded['contract']=='rockingest.native-client-build-unit.v1' and recorded['pinSha256']==spec['pinsSha256'] and recorded['role']=='engine' and recorded['provider']['provider']==p['provider'],'daily_package_publication_unit_changed')
        providers.append(recorded['provider'])
    need(v['stockReceipt']['providers']==providers,'daily_package_publication_stock_roster_changed')
    path=package.parent/'native-layer.tar.gz';files={'app/native-client-pins.json':spec['pinsSha256'],'app/native-client-install.mjs':spec['installerSha256']}
    live=R.module()
    def admit():live.pressure(running=True)
    core=load('stream-publish-core');registry=core.R.Registry()
    try:
        st=path.lstat();need(path.resolve()==path and stat.S_ISREG(st.st_mode) and st.st_uid==0 and st.st_nlink==1 and not st.st_mode&0o022 and st.st_size==v['layer']['size'],'daily_package_publication_layer_scope')
        with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW),'rb') as f:
            core.unchanged(f,path,st)
            measured,verified_sha=verification_receipt(package.parent,request,spec,v,core,f,path,st,pins,files,admit)
            journal=load('resume-upload')
            def upload(registry,repo,file,path,st,layer,admit,**kwargs):
                return journal.send(core,package.parent,registry,repo,file,path,st,layer,verified_sha,admit,pace=kwargs.get('pace',True))

            result=core.publish_verified_stream(registry,base=request['base'],target=request['target'],file=f,path=path,st=st,layer=v['layer'],diff_id=v['diffId'],measured=measured,labels=request['labels'],commit=spec['sourceCommit'],base_id=request['baseId'],stream_receipt_sha=request['packageSha256'],base_layer_count=request['baseLayers'],admit=admit,receipt_kind='official-package',upload=upload)
        return {'contract':'rockingest.native-client-official-oci-publication.v1','provenance':'verified_official_package_units','packageReceiptSha256':request['packageSha256'],'verificationReceiptSha256':verified_sha,**result}
    except ValueError as e:
        if str(e) not in PRESSURE:raise
        return {'contract':'rockingest.native-client-daily-package-deferred.v1','reason':str(e),'checkpointSha256':sha(R.direct(root/'daily-package-checkpoint.json'))}
    finally:registry.close()

def main():
    need(os.geteuid()==0,'daily_package_root_required');os.umask(0o077)
    p=argparse.ArgumentParser();p.add_argument('action',choices=('prepare','engine','publish'));p.add_argument('spec',type=Path);p.add_argument('--spec-sha',required=True);a=p.parse_args()
    spec=R.pinned(a.spec,a.spec_sha)
    if a.action=='publish':
        print(json.dumps(publish(spec,a.spec.parent),sort_keys=True));return
    root=a.spec.parent;need(root==Path(spec['root']) and root.parent==R.HOST_ROOT and root.name.startswith('rockingest-native-release-') and root.resolve()==root and root.stat().st_uid==0 and stat.S_IMODE(root.stat().st_mode)==0o700,'daily_package_stage_scope')
    checkpoint=plan_checkpoint(root,spec);pins=source_inputs(spec,root);need(spec['prefix']=='/opt/rockingest-native-clients-'+spec['pinsSha256'][:16],'daily_package_prefix_changed');store=root/'official-tarballs';safe_dir(store)
    live=R.module()
    def admit():live.pressure(running=True)
    try:
        need(spec['nodeManifestDigest']==NODE.split('@')[1] and spec['nodeConfigDigest']==NODE_ID,'daily_package_node_pin_changed')
        roster=[fetch(v,store,admit) for v in units(pins)]
        ready={'contract':'rockingest.native-client-daily-official-archives.v1','planSha256':spec['planSha256'],'pinsSha256':spec['pinsSha256'],'archives':roster}
        write(root/'archive-receipt.json',ready)
        if a.action=='engine':
            work=root/'engine-official-payload';safe_dir(work);value=final_engine(work,spec,pins,store,admit)
        else:value=ready
    except ValueError as e:
        if str(e) not in PRESSURE:raise
        value={'contract':'rockingest.native-client-daily-package-deferred.v1','reason':str(e),'checkpointSha256':sha(R.direct(checkpoint))}
    print(json.dumps(value,sort_keys=True))
if __name__=='__main__':main()
