#!/usr/bin/env python3
"""Bounded cached BuildKit rootfs tar -> verified native-only OCI gzip.

No extraction, images or registry access. The stock guard owns the exact
buildx process; stdout is a pipe, not an exporter image or full rootfs file.
"""
import argparse,base64,copy,gzip,hashlib,importlib.util,io,json,os,posixpath,re,select,signal,stat,subprocess as sp,sys,tarfile,threading,time
from pathlib import Path
HERE=Path(__file__).resolve().parent

def load(name):
    p=HERE/(name+'.py');s=importlib.util.spec_from_file_location(name,p);m=importlib.util.module_from_spec(s);s.loader.exec_module(m);return m
N=load('native-layer')
R=N.R
require=R.require
RATE=4*1024**2
BLOCK=64*1024
ROOTFS_CAP=10*1024**3
ROOTFS_MEMBERS=250000
PROGRESS_CAP=8*1024**2
HEX=re.compile('[0-9a-f]{64}\\Z')
DIGEST=re.compile('sha256:[0-9a-f]{64}\\Z')

def sha(b):return hashlib.sha256(b).hexdigest()
def raw(p,maxsize=PROGRESS_CAP):
    p=Path(p);st=p.lstat()
    require(p.resolve()==p and stat.S_ISREG(st.st_mode) and st.st_uid==0 and st.st_nlink==1 and not st.st_mode&0o022 and 0<st.st_size<=maxsize,'unsafe_stream_input')
    return p.read_bytes()
def pinned(p,h):
    b=raw(p);require(HEX.fullmatch(h) and sha(b)==h,'stream_input_pin_changed:'+str(Path(p).name));return b
def canonical(x):return (json.dumps(x,sort_keys=True,separators=(',',':'))+'\n').encode()
def write(p,value):
    b=value if isinstance(value,bytes) else canonical(value)
    with p.open('xb') as f:f.write(b);f.flush();os.fsync(f.fileno())
    return sha(b)
def fsync_dir(p):
    fd=os.open(p,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:os.fsync(fd)
    finally:os.close(fd)
class RateAccount:
    """One pacing clock for aggregate input + output, not two 4MiB bursts."""
    def __init__(self,enabled=True):self.enabled=enabled;self.next=time.monotonic()
    def consume(self,n):
        if not self.enabled:return
        now=time.monotonic();self.next=max(self.next,now)+n/RATE
        delay=self.next-now
        if delay>0:time.sleep(delay)
class Input:
    def __init__(self,stream,rate,abort=lambda:False,pipe=False):self.stream=stream;self.rate=rate;self.abort=abort;self.pipe=pipe;self.count=0;self.hash=hashlib.sha256();self.tail=b''
    def read(self,n=BLOCK):
        require(n>=0,'unbounded_rootfs_read')
        if not n:return b''
        require(not self.abort(),'stream_guard_cancelled')
        n=min(n,BLOCK)
        if self.pipe:
            while not select.select([self.stream.fileno()],[],[],.25)[0]:require(not self.abort(),'stream_guard_cancelled')
            b=os.read(self.stream.fileno(),n)
        else:b=self.stream.read(n)
        self.rate.consume(len(b));self.count+=len(b);require(self.count<=ROOTFS_CAP,'rootfs_stream_byte_cap');self.hash.update(b);self.tail=(self.tail+b)[-1024:];return b
    def address(self):return 'sha256:'+self.hash.hexdigest()
class Output:
    def __init__(self,stream,rate=None,cap=N.MAX_COMPRESSED,flush_disk=False):
        self.stream=stream;self.rate=rate;self.cap=cap;self.count=0;self.hash=hashlib.sha256();self.flush_disk=flush_disk;self.synced=0
    def write(self,b):
        total=0
        for start in range(0,len(b),BLOCK):
            chunk=b[start:start+BLOCK];require(self.count+len(chunk)<=self.cap,'filtered_layer_byte_cap')
            if self.rate:self.rate.consume(len(chunk))
            n=self.stream.write(chunk);require(n==len(chunk),'filtered_layer_short_write')
            self.hash.update(chunk);self.count+=n;total+=n
            if self.flush_disk and self.count-self.synced>=16*1024**2:
                self.stream.flush();os.fdatasync(self.stream.fileno());self.synced=self.count
        return total
    def tell(self):return self.count
    def flush(self):self.stream.flush()
    def address(self):return 'sha256:'+self.hash.hexdigest()
class FileReader:
    def __init__(self,source,receipt=False):self.source=source;self.hash=hashlib.sha256();self.count=0;self.buf=bytearray() if receipt else None
    def read(self,n):
        b=self.source.read(n);self.hash.update(b);self.count+=len(b)
        if self.buf is not None:
            require(len(self.buf)+len(b)<=128*1024,'native_build_receipt_too_large');self.buf.extend(b)
        return b

def filter_rootfs(stream,dest,files,pins,expected_receipt,*,pace=True,abort=lambda:False,pipe=False,disk=False):
    rate=RateAccount(pace);reader=Input(stream,rate,abort,pipe);compressed=Output(dest,rate,N.MAX_COMPRESSED,disk)
    seen={};metadata={};stock=None;total_members=0;selected_members=0
    with gzip.GzipFile(filename='',mode='wb',fileobj=compressed,mtime=0,compresslevel=1) as z:
        plain=Output(z,None,N.MAX_PLAIN)
        with tarfile.open(fileobj=reader,mode='r|',bufsize=BLOCK) as src,tarfile.open(fileobj=plain,mode='w|',format=tarfile.PAX_FORMAT) as out:
            for e in src:
                require(not abort(),'stream_guard_cancelled')
                total_members+=1;require(total_members<=ROOTFS_MEMBERS,'rootfs_stream_member_cap')
                path=N.clean(e.name)
                # Full Node filesystem is a source only. Discard untouched
                # base paths (even their metadata); never replay them onto
                # the retained engine. Only exact new native paths enter.
                if not (N.within(path) or path in N.CANON or path in files):
                    require(not path.startswith('app/') and path!='native-install' and not path.startswith('native-install/'),'unexpected_cached_application_or_mount_residue')
                    continue
                selected_members+=1;require(selected_members<=N.MAX_MEMBERS and path not in seen,'native_filtered_member_duplicate_or_cap')
                require(e.uid==e.gid==0 and not e.mode&0o7000 and (e.issym() or not e.mode&0o022) and not e.sparse and not any('xattr' in k.lower() or 'sparse' in k.lower() for k in e.pax_headers),'unsafe_filtered_native_member')
                t=tarfile.TarInfo(path);t.type=e.type;t.mode=e.mode&0o7777;t.uid=t.gid=0;t.mtime=0
                if path in N.CANON:
                    require(e.issym() and e.linkname==N.CANON[path],'canonical_filtered_native_link_changed')
                    t.linkname=e.linkname;out.addfile(t);seen[path]='link';continue
                if e.issym() or e.islnk():
                    require(N.within(path) and not e.linkname.startswith('/'),'native_filtered_link_outside_prefix')
                    target=posixpath.normpath(posixpath.join(posixpath.dirname(path),e.linkname)) if e.issym() else N.clean(e.linkname)
                    require(N.within(target),'native_filtered_link_escape')
                    t.linkname=e.linkname if e.issym() else target
                    metadata[path]={'target':target};seen[path]='link';out.addfile(t);continue
                if e.isdir():
                    require(N.within(path),'native_filtered_directory_outside_prefix');seen[path]='dir';out.addfile(t);continue
                require(e.isfile() and 0<=e.size<=2*1024**3,'native_filtered_nonregular_or_oversize')
                t.type=tarfile.REGTYPE;t.size=e.size
                with src.extractfile(e) as raw_file:
                    f=FileReader(raw_file,path==N.RECEIPT);out.addfile(t,f)
                require(f.count==e.size,'native_filtered_file_short_read')
                h=f.hash.hexdigest();metadata[path]={'sha256':h,'bytes':e.size};seen[path]='file'
                if path in files:require(h==files[path] and t.mode==0o644,'native_filtered_git_input_changed')
                if f.buf is not None:
                    stock=json.loads(f.buf);require(stock==expected_receipt,'cached_native_receipt_differs_from_prior_official_installer_stdout')
            require(not any(src.fileobj.buf),'unexpected_buffered_rootfs_tar_trailer')
            while b:=reader.read(BLOCK):require(not any(b),'unexpected_rootfs_tar_trailer')
            require(reader.count%512==0 and reader.tail==b'\0'*1024,'rootfs_tar_end_marker_unproven')
    compressed.flush()
    require(set(files)|set(N.CANON)|{N.RECEIPT}<=set(seen) and stock is not None,'filtered_native_required_paths_missing')
    for path in seen:
        parent=posixpath.dirname(path)
        while parent and N.within(parent):
            require(seen.get(parent)=='dir','native_filtered_parent_missing');parent=posixpath.dirname(parent)
    def target(path):
        visited=set()
        while 'target' in metadata.get(path,{}):
            require(path not in visited and len(visited)<12,'native_filtered_link_cycle');visited.add(path);path=metadata[path]['target']
        require(seen.get(path) in ('file','dir'),'native_filtered_link_target_missing');return path
    for p,v in metadata.items():
        if 'target' in v:target(p)
    for dest in N.CANON.values():require(dest[1:] in seen,'native_filtered_canonical_target_missing')
    pmap={p['command']:p for p in pins['providers']};require(set(pmap)==set(N.CMDS),'native_filtered_command_roster')
    require(stock['contract']=='rockingest.native-client-build.v1' and stock['role']=='engine' and stock['platform']==pins['platform'] and stock['pinSha256']==files['app/native-client-pins.json'],'native_filtered_receipt_identity')
    require(len(stock['providers'])==len(pmap) and {p['command'] for p in stock['providers']}==set(pmap),'native_filtered_receipt_roster')
    for p in stock['providers']:
        approved=pmap[p['command']];require(all(p[k]==approved[k] for k in ('provider','package','version','command')) and p.get('declaredBin')==approved['bin'],'native_filtered_package_receipt_changed')
        actual=target(N.PREFIX+'/bin/'+p['command'])
        require(actual==target(N.PREFIX+'/'+p['actualBin']) and metadata[actual]['sha256']==p['executableSha256'],'native_filtered_executable_changed')
    verified={'compressedBytes':compressed.count,'uncompressedBytes':plain.count,'members':selected_members,'executables':{p['command']:p['executableSha256'] for p in stock['providers']},'buildReceiptSha256':metadata[N.RECEIPT]['sha256']}
    return {'rootfsInputSha256':reader.address(),'rootfsInputBytes':reader.count,'rootfsMembers':total_members,'filteredLayerSha256':compressed.address(),'filteredLayerDiffId':plain.address(),'filteredLayerBytes':compressed.count,'verifiedLayer':verified}

class Progress:
    """v0.33.1 raw SolveStatus.vertexes/cached, no heuristic CACHED text."""
    def __init__(self):
        self.vertex=None;self.started=None;self.done=None;self.miss=False;self.error=None
    def feed(self,line):
        try:x=json.loads(line)
        except (ValueError,UnicodeError):return
        if not isinstance(x,dict):return
        for v in x.get('vertexes',[]):
            name=v.get('name','')
            if not (name.startswith('RUN ') or ' RUN ' in name) or '/native-install/install.mjs engine /'+N.PREFIX not in name:continue
            ident=v.get('digest');require(isinstance(ident,str) and DIGEST.fullmatch(ident),'cache_run_vertex_identity')
            require(self.vertex in (None,ident),'multiple_native_run_vertices');self.vertex=ident
            if v.get('started') and self.started is None:self.started=time.monotonic()
            if v.get('error'):self.error='cached_run_vertex_error'
            if v.get('completed'):
                if v.get('cached') is True and not self.miss:
                    if self.done is None:self.done=time.monotonic()
                else:self.miss=True
        if self.vertex and self.done is None:
            for v in x.get('logs',[]):
                if v.get('vertex')==self.vertex and v.get('data'):self.miss=True
    def confirmed(self):return self.vertex is not None and self.done is not None and not self.miss and self.error is None

def decode_installer_run_logs(lines,expected_pin):
    """Generic cacheonly seed: recover only one actual stock RUN stdout JSON.

    This does not authorize a cache-only seed or turn a cached run without
    a previous durable receipt into a new authenticated provider install.
    """
    vertex=None;chunks=[];size=0;completed=False;cached=False
    for line in lines:
        try:x=json.loads(line)
        except (ValueError,UnicodeError):continue
        if not isinstance(x,dict):continue
        for v in x.get('vertexes',[]):
            name=v.get('name','')
            if not (name.startswith('RUN ') or ' RUN ' in name) or '/native-install/install.mjs engine /'+N.PREFIX not in name:continue
            ident=v.get('digest');require(isinstance(ident,str) and DIGEST.fullmatch(ident) and vertex in (None,ident),'seed_native_run_identity')
            vertex=ident;require(not v.get('error'),'seed_native_run_failed')
            if v.get('completed'):completed=True;cached=v.get('cached') is True
        for v in x.get('logs',[]):
            if vertex and v.get('vertex')==vertex and v.get('stream')==1:
                b=base64.b64decode(v['data'],validate=True);size+=len(b);require(size<=512*1024,'seed_installer_stdout_cap');chunks.append(b)
    require(vertex is not None and completed,'seed_native_run_completion_unproven')
    if cached:
        require(not chunks,'cached_seed_unexpected_new_stdout')
        return {'cacheVertex':vertex,'cached':True,'receipt':None,'receiptLineSha256':None}
    hits=[]
    for line in b''.join(chunks).splitlines():
        try:x=json.loads(line)
        except (ValueError,UnicodeError):continue
        if isinstance(x,dict) and x.get('contract')=='rockingest.native-client-build.v1':hits.append((line,x))
    require(len(hits)==1 and hits[0][1]['role']=='engine' and hits[0][1]['pinSha256']==expected_pin,'seed_native_installer_stdout_unproven')
    return {'cacheVertex':vertex,'cached':False,'receipt':hits[0][1],'receiptLineSha256':sha(hits[0][0])}

def build_argv(context,tag,labels,output='tar'):
    require(output in ('tar','cacheonly'),'stream_exporter_mode_invalid')
    body=['/usr/bin/docker','buildx','build','--builder','topomare-guarded','--platform','linux/amd64','--pull=false','--output','type=tar,dest=-' if output=='tar' else 'type=cacheonly','--provenance=false','--progress','rawjson','--file',str(context/'Dockerfile'),'--tag',tag]
    for k,v in labels.items():body+=['--label',k+'='+v]
    return [*body,str(context)]
def pid_start(pid):
    try:return Path(f'/proc/{pid}/stat').read_text().rsplit(')',1)[1].split()[19]
    except (OSError,IndexError):return None
def exact_pid(p,started,argv):
    try:
        actual=Path(f'/proc/{p.pid}/cmdline').read_bytes().decode().rstrip('\0').split('\0')
        executable=Path(f'/proc/{p.pid}/exe').resolve(strict=True)
        return p.poll() is None and started is not None and pid_start(p.pid)==started and executable==Path(argv[0]).resolve(strict=True) and Path(actual[0]).name=='docker' and actual[1:]==argv[1:]
    except (OSError,UnicodeError,IndexError):return False

def exact_plugin(p,started,argv):
    # Docker CLI normally forwards SIGINT. If it is still waiting, only a
    # unique descendant with the complete same Buildx command may be
    # signalled independently; no process-name or global matching.
    if p.poll() is not None or pid_start(p.pid)!=started:return None
    pending=[p.pid];seen=set();matches=[]
    while pending:
        pid=pending.pop()
        if pid in seen:continue
        seen.add(pid);require(len(seen)<256,'stream_buildx_descendants_unbounded')
        try:
            pending.extend(map(int,Path(f'/proc/{pid}/task/{pid}/children').read_text().split()))
            if pid==p.pid:continue
            actual=Path(f'/proc/{pid}/cmdline').read_bytes().decode().rstrip('\0').split('\0')
            executable=Path(f'/proc/{pid}/exe').resolve(strict=True);st=executable.stat()
            allowed=executable.name=='docker-buildx' and st.st_uid==0 and not st.st_mode&0o022 and str(executable).startswith(('/usr/libexec/docker/cli-plugins/','/usr/lib/docker/cli-plugins/','/usr/local/libexec/docker/cli-plugins/'))
            if allowed and actual[1:] in (argv[1:],argv[2:]):matches.append((pid,pid_start(pid)))
        except (OSError,UnicodeError,IndexError):continue
    return matches[0] if len(matches)==1 else None

def stream_run(root,spec,context,pins,stock,src_label,tag,*,admit_module='legacy-live-invariants'):
    require(admit_module in ('legacy-live-invariants','release_runtime'),'stream_guard_module_invalid')
    live=load(admit_module);live.pressure()
    argv=build_argv(context,tag,src_label);progress=Progress();end=threading.Event();cancel=threading.Event();state={'reason':None,'peak':0.0,'signalled':False,'signalledAt':None,'pluginSignalled':False}
    log=root/'engine-stream-progress.jsonl';part=root/'native-layer.tar.gz.part';final=root/'native-layer.tar.gz'
    require(not log.exists() and not part.exists() and not final.exists(),'cached_stream_attempt_already_present')
    launched=time.monotonic()
    with log.open('xb',buffering=0) as plog,part.open('xb',buffering=0) as out:
        p=sp.Popen(argv,stdin=sp.DEVNULL,stdout=sp.PIPE,stderr=sp.PIPE,bufsize=0)
        started=pid_start(p.pid)
        def stop(reason):
            if state['reason'] is None:state['reason']=reason
            cancel.set()
            if not state['signalled'] and exact_pid(p,started,argv):
                os.kill(p.pid,signal.SIGINT);state['signalled']=True;state['signalledAt']=time.monotonic()
            if p.poll() is None and not state['pluginSignalled'] and (not state['signalled'] or time.monotonic()-state['signalledAt']>15):
                matched=exact_plugin(p,started,argv)
                if matched and matched[1] is not None and pid_start(matched[0])==matched[1]:
                    os.kill(matched[0],signal.SIGINT);state['pluginSignalled']=True
        def read_progress():
            n=0;pending=bytearray()
            try:
                while b:=p.stderr.read(BLOCK):
                    n+=len(b);require(n<=PROGRESS_CAP,'cache_progress_log_cap');plog.write(b);pending.extend(b)
                    while b'\n' in pending:
                        line,_,rest=pending.partition(b'\n');pending=bytearray(rest);progress.feed(line)
                    require(len(pending)<=PROGRESS_CAP,'cache_progress_line_cap')
                if pending:progress.feed(pending)
            except Exception:
                stop('cached_progress_unavailable')
        def watchdog():
            while not end.wait(.5):
                try:
                    full=next(s for s in Path('/proc/pressure/io').read_text().splitlines() if s.startswith('full '))
                    val=float(full.split()[1].split('=')[1]);state['peak']=max(state['peak'],val)
                    if val>8:stop('cached_stream_kernel_pressure')
                    else:live.pressure(running=True)
                except Exception:stop('cached_stream_host_pressure')
                if progress.miss:stop('native_run_cache_miss_detected')
                if progress.error:stop(progress.error)
                if progress.started is not None and not progress.confirmed() and time.monotonic()-progress.started>8:stop('native_run_cache_unconfirmed_timeout')
                if time.monotonic()-launched>2100:stop('cached_stream_wall_time_bound')
                if cancel.is_set():stop(state['reason'] or 'cached_stream_cancelled')
        t=threading.Thread(target=read_progress,daemon=True);w=threading.Thread(target=watchdog,daemon=True);t.start();w.start()
        data=None
        try:
            # Require confirmed cached execution BEFORE reading any tar.
            while not progress.confirmed():
                require(not cancel.is_set() and p.poll() is None,'cached_run_not_proven')
                time.sleep(.05)
            require(progress.vertex==spec['priorNativeRunVertex'],'cached_native_run_vertex_not_prior_exact')
            files={'app/native-client-pins.json':spec['pinsSha256'],'app/native-client-install.mjs':spec['installerSha256']}
            data=filter_rootfs(p.stdout,out,files,pins,stock,pace=True,abort=cancel.is_set,pipe=True,disk=True)
        except BaseException as e:
            stop(state['reason'] or 'cached_stream_filter_refused');failure=type(e).__name__
        else:failure=None
        # Closing only the exact caller pipe can unblock a canceled exporter;
        # never target unrelated processes or let an active child outlive
        # this guarded supervisor's storage lease.
        p.stdout.close()
        while p.poll() is None:
            if cancel.is_set():stop(state['reason'] or 'cached_stream_cancelled')
            time.sleep(.2)
        t.join(5);os.fsync(plog.fileno());out.flush();os.fsync(out.fileno())
        end.set();w.join(2)
    good=p.returncode==0 and failure is None and not cancel.is_set() and progress.confirmed() and data is not None and state['peak']<=8
    receipt={'contract':'rockingest.native-client-cache-stream-exit.v1','returncode':p.returncode,'cacheVertex':progress.vertex,'cachedRunObserved':progress.confirmed(),'cacheMiss':progress.miss,'reason':state['reason'],'signalledExactPid':state['signalled'] or state['pluginSignalled'],'maxKernelIoFullAvg10':state['peak'],'filterFailure':failure}
    write(root/'engine-stream-exit.json',receipt)
    if not good:
        part.unlink();fsync_dir(root);raise ValueError(state['reason'] or 'cached_stream_incomplete')
    # Verified stream is durable before any new registry work. A later
    # guard refusal reuses this path without repeating the cached export.
    final_receipt={**spec,**data,'contract':'rockingest.native-client-cache-stream.v1',
                   'cachedRunObserved':True,'cacheMiss':False,'buildExit':0,'guardPeakKernelFull':state['peak'],
                   'cacheVertex':progress.vertex,'cacheResolutionSeconds':max(0,(progress.done-(progress.started or progress.done))),
                   'buildProgressSha256':sha(raw(log)),'inputAndOutputRateBytesPerSecond':RATE}
    pin=write(root/'engine-stream-receipt.json',final_receipt);fsync_dir(root)
    os.rename(part,final);fsync_dir(root)
    checkpoint={'contract':'rockingest.streamed-native-layer-checkpoint.v1','gzipPath':str(final),'compressedSha256':data['filteredLayerSha256'],'diffId':data['filteredLayerDiffId'],'size':data['filteredLayerBytes'],'buildStreamReceiptSha256':pin}
    cp=write(root/'native-layer-checkpoint.json',checkpoint);fsync_dir(root)
    return {'checkpointSha256':cp,'buildStreamReceiptSha256':pin,'cacheVertex':progress.vertex,'filteredLayerBytes':checkpoint['size']}

