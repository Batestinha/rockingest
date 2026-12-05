"""Durable one-UUID confirmed-offset registry upload for verified local OCI bytes."""
import hashlib,json,os,re,stat,time,ctypes,http.client
from pathlib import Path
from urllib.parse import quote
PART=8*1024*1024
RATE=4*1024*1024
HEX=re.compile(r'[a-f0-9]{64}\Z')
class UploadDeferred(ValueError):pass
def need(ok,why):
    if not ok:raise ValueError(why)
def sha(b):return hashlib.sha256(b).hexdigest()
def canonical(value):return (json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False)+'\n').encode()
def syncdir(path):
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:os.fsync(fd)
    finally:os.close(fd)
def directory(path,uid=0):
    s=path.lstat();need(path.is_absolute() and path.resolve()==path and stat.S_ISDIR(s.st_mode) and s.st_uid==uid and not s.st_mode&0o022,'native_upload_directory_untrusted')
def read(path,uid=0):
    s=path.lstat();need(path.resolve()==path and stat.S_ISREG(s.st_mode) and s.st_uid==uid and s.st_nlink==1 and not s.st_mode&0o022 and 0<s.st_size<=65536,'native_upload_journal_file_untrusted')
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW),'rb') as f:
        b=f.read(65537);actual=os.fstat(f.fileno())
    need(len(b)==s.st_size and (s.st_dev,s.st_ino,s.st_mtime_ns,s.st_ctime_ns)==(actual.st_dev,actual.st_ino,actual.st_mtime_ns,actual.st_ctime_ns),'native_upload_journal_file_changed')
    return b
def save(path,value,uid=0):
    body=value if isinstance(value,bytes) else canonical(value);tmp=path.with_name(path.name+'.tmp')
    if tmp.exists():
        s=tmp.lstat();need(tmp.resolve()==tmp and stat.S_ISREG(s.st_mode) and s.st_uid==uid and s.st_nlink==1 and not s.st_mode&0o022,'native_upload_untrusted_partial_marker')
        tmp.unlink()
    with tmp.open('xb') as f:
        os.fchmod(f.fileno(),0o400);f.write(body);f.flush();os.fsync(f.fileno())
    # Exactly one writer holds normal guarded lease. Never replace a prior
    # immutable acknowledgement; kill before rename leaves only scratch.
    libc=ctypes.CDLL(None,use_errno=True);fn=getattr(libc,'renameat2',None)
    need(fn is not None,'native_upload_atomic_rename_unavailable')
    fn.argtypes=[ctypes.c_int,ctypes.c_char_p,ctypes.c_int,ctypes.c_char_p,ctypes.c_uint];fn.restype=ctypes.c_int
    if fn(-100,os.fsencode(tmp),-100,os.fsencode(path),1)!=0:raise OSError(ctypes.get_errno(),'native_upload_atomic_marker_refused')
    syncdir(path.parent);return sha(body)
def offset_of(h,size,*,zero=False):
    m=re.fullmatch(r'(?:bytes=)?0-([0-9]+)',h.get('range',''))
    need(m is not None,'native_upload_missing_range')
    n=int(m[1])+1
    if n==1 and zero:return 0
    need(1<n<=size,'native_upload_ambiguous_or_excess_range')
    return n
def load_state(scope,version,uid=0):
    p=scope/'upload-state';p.mkdir(mode=0o700,exist_ok=True);directory(p,uid)
    names=sorted(q.name for q in p.iterdir());valid=[n for n in names if re.fullmatch(r'[0-9]{6}\.json',n)]
    need(len(valid)<=2048 and valid==[f'{i:06d}.json' for i in range(len(valid))] and set(names)-set(valid)<={f'{len(valid):06d}.json.tmp'},'native_upload_journal_invalid')
    st=None;prior=None
    for name in valid:
        raw=read(p/name,uid);v=json.loads(raw)
        need(v['version']==version and v['priorSha256']==prior,'native_upload_binding_changed')
        st=v;prior=sha(raw)
    def add(d):
        nonlocal st,prior
        need(len(valid)<2048,'native_upload_journal_bound')
        q=p/f'{len(valid):06d}.json';st={'version':version,'priorSha256':prior,**d}
        prior=save(q,st,uid);valid.append(q.name);return st
    return st,add
def send(core,scope,registry,repo,file,path,st,layer,verified_sha,admit=lambda:None,*,pace=True,chunk_size=PART,uid=0):
    need(type(chunk_size) is int and 2<=chunk_size<=PART and HEX.fullmatch(verified_sha),'native_upload_chunk_or_verification_pin')
    core.unchanged(file,path,st)
    version={'contract':'rockingest.native-registry-upload.v1','registry':core.R.REGISTRY,'repository':repo,'layer':layer,
             'fileIdentity':list(core.identity(st)),'verifiedReceiptSha256':verified_sha}
    state,save=load_state(scope,version,uid)
    def call(method,*args,**kwargs):
        # Only a durable known UUID permits safe transport reentry. A lost
        # POST response never authorizes a guessed/sibling upload session.
        try:return registry.metadata(method,*args,**kwargs)
        except (OSError,http.client.HTTPException,TimeoutError):
            if state and state.get('phase') in ('ack','patch-intent','finish-intent'):
                raise UploadDeferred('daily_package_upload_resume_required') from None
            raise ValueError('native_upload_start_ack_unresolved') from None
    try:present=registry.head_blob(repo,layer)
    except (OSError,http.client.HTTPException,TimeoutError):
        if state and state.get('phase') in ('ack','patch-intent','finish-intent'):
            raise UploadDeferred('daily_package_upload_resume_required') from None
        raise
    if present:
        if state and state.get('phase')!='complete':save({'phase':'complete','offset':layer['size'],'recoveredCommittedBlob':True})
        return {'blobExisted':True,'uploadedBytes':0,'uploadChunks':0,'retainedOffset':layer['size']}
    need(not state or state.get('phase')!='complete','native_upload_committed_blob_missing')
    size=layer['size']
    def start():
        nonlocal state
        expired=state if state and state.get('phase')=='expired' else None
        admit();state=save({'phase':'start-intent',**({'previousExpiredUuid':expired['uuid'],'previousOffset':expired['offset']} if expired else {})})
        code,h,_=call('POST',f'/v2/{repo}/blobs/uploads/',body=b'')
        need(code==202,'native_upload_start_refused')
        uuid,location=core.upload_location(h,repo);core.upload_range(h,0)
        need(expired is None or uuid!=expired['uuid'],'native_upload_expired_uuid_reused')
        state=save({'phase':'ack','offset':0,'uuid':uuid,'location':location})
    if state is None or state.get('phase')=='expired':
        start()
    else:
        need(state.get('phase') in ('ack','patch-intent','finish-intent'),'native_upload_start_ack_unresolved')
        uuid,location=state['uuid'],state['location']
        _,opaque=core.upload_location({'docker-upload-uuid':uuid,'location':location},repo,uuid);admit()
        # Distribution specifies the exact returned opaque Location,
        # including its query. A status request never guesses a handle.
        code,h,_=call('GET',opaque)
        if code==404:
            try:present=registry.head_blob(repo,layer)
            except (OSError,http.client.HTTPException,TimeoutError):raise UploadDeferred('daily_package_upload_resume_required') from None
            if present:
                save({'phase':'complete','offset':size,'recoveredCommittedBlob':True})
                return {'blobExisted':True,'uploadedBytes':0,'uploadChunks':0,'retainedOffset':size}
            # Definitive absence of that exact UUID and exact immutable
            # blob; retain all old offsets and allow a fresh audited UUID.
            state=save({'phase':'expired','uuid':uuid,'offset':state['offset'],'status':404,'verifiedBlobAbsent':True})
            start()
        else:
            need(code==204,'native_upload_exact_session_status_unavailable')
            _,newloc=core.upload_location(h,repo,uuid);low=state['offset'];high=state.get('end',low);got=offset_of(h,size,zero=low==0)
            need(low<=got<=high and not (got==0 and state['phase']=='patch-intent'),'native_upload_unresolved_range')
            state=save({'phase':'ack','uuid':uuid,'location':newloc,'offset':got})
    sent=state['offset'];initial=sent;chunks=0;uuid=state['uuid'];loc=state['location'];file.seek(sent)
    while sent<size:
        core.unchanged(file,path,st);admit()
        amount=min(chunk_size,size-sent);data=file.read(amount);need(len(data)==amount,'native_upload_source_truncated')
        start=time.monotonic()
        if pace:time.sleep(max(0,amount/RATE-(time.monotonic()-start)))
        admit();state=save({'phase':'patch-intent','uuid':uuid,'location':loc,'offset':sent,'end':sent+amount})
        status,h,_=call('PATCH',loc,headers={'Content-Type':'application/octet-stream','Content-Range':f'{sent}-{sent+amount-1}','Content-Length':str(amount)},body=data)
        need(status==202,'native_upload_patch_refused')
        _,loc=core.upload_location(h,repo,uuid);core.upload_range(h,sent+amount);sent+=amount;chunks+=1
        state=save({'phase':'ack','uuid':uuid,'location':loc,'offset':sent})
    core.unchanged(file,path,st);admit();state=save({'phase':'finish-intent','uuid':uuid,'location':loc,'offset':sent})
    finish=loc+('&' if '?' in loc else '?')+'digest='+quote(layer['digest'],safe=':')
    code,h,_=call('PUT',finish,headers={'Content-Type':'application/octet-stream','Content-Length':'0'},body=b'')
    need(code==201 and h.get('docker-content-digest')==layer['digest'],'native_upload_commit_unconfirmed')
    try:present=registry.head_blob(repo,layer)
    except (OSError,http.client.HTTPException,TimeoutError):raise UploadDeferred('daily_package_upload_resume_required') from None
    need(present,'native_upload_commit_unconfirmed')
    save({'phase':'complete','offset':sent,'recoveredCommittedBlob':False})
    return {'blobExisted':False,'uploadedBytes':sent-initial,'uploadChunks':chunks,'retainedOffset':sent}
