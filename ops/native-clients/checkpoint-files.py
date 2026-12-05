"""Crash-safe private artifact custody for one guarded writer.

Never infer completion from a missing process or file. A prepared marker
binds exact bytes before rename. An unprepared closed partial is retired
and only that bounded operation may be redone.
"""
import hashlib,importlib.util,json,os,re,stat,time
from pathlib import Path
HERE=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('native_upload_journal',HERE/'resume-upload.py')
U=importlib.util.module_from_spec(spec);spec.loader.exec_module(U)
def need(ok,why):
    if not ok:raise ValueError(why)
def identity(s):return [s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns]
def stable(s):return identity(s)[:4]
def starttime(pid):
    try:return Path(f'/proc/{pid}/stat').read_text().rsplit(')',1)[1].split()[19]
    except (FileNotFoundError,ProcessLookupError):return None
def own_writer():
    pid=os.getpid();start=starttime(pid);need(start is not None,'native_checkpoint_writer_identity_missing')
    return {'pid':pid,'start':start}
def writer_closed(v):
    need(type(v['pid']) is int and v['pid']>1 and isinstance(v['start'],str) and v['start'].isdecimal(),'native_checkpoint_writer_invalid')
    return starttime(v['pid'])!=v['start']
def safe_file(p,uid):
    s=p.lstat()
    need(p.resolve()==p and stat.S_ISREG(s.st_mode) and s.st_uid==uid and s.st_nlink==1 and not s.st_mode&0o022,'native_checkpoint_file_untrusted')
    return s
def exact_hash(p,st,admit):
    h=hashlib.sha256();count=0
    with os.fdopen(os.open(p,os.O_RDONLY|os.O_NOFOLLOW),'rb') as f:
        need(identity(os.fstat(f.fileno()))==identity(st),'native_checkpoint_file_changed')
        while b:=f.read(1024**2):
            admit();h.update(b);count+=len(b)
        need(identity(os.fstat(f.fileno()))==identity(st)==identity(p.lstat()),'native_checkpoint_file_changed')
    return count,h.hexdigest()
class Artifact:
    def __init__(self,stage,stem,part,final,receipt,*,uid=0):
        self.stage=Path(stage);self.uid=uid;U.directory(self.stage,uid)
        need(all(isinstance(n,str) and re.fullmatch('[a-z0-9.-]{1,100}',n) for n in (stem,part,final,receipt)),'native_checkpoint_name_invalid')
        self.part=self.stage/part;self.final=self.stage/final;self.receipt=self.stage/receipt
        self.intent=self.stage/(stem+'.intent.json');self.prepared=self.stage/(stem+'.prepared.json');self.stem=stem
    def read(self,p):return json.loads(U.read(p,self.uid))
    def matching_intent(self):
        v=self.read(self.intent)
        need(v['contract']=='rockingest.native-checkpoint-writer.v1' and v['part']==self.part.name and v['final']==self.final.name and v['receipt']==self.receipt.name and isinstance(v['nonce'],str) and v['nonce'].isdecimal(),'native_checkpoint_intent_changed')
        return v
    def begin(self):
        need(not any(x.exists() for x in (self.part,self.final,self.receipt,self.intent,self.prepared)),'native_checkpoint_begin_not_empty')
        v={'contract':'rockingest.native-checkpoint-writer.v1','part':self.part.name,'final':self.final.name,'receipt':self.receipt.name,'writer':own_writer(),'nonce':str(time.time_ns())}
        U.save(self.intent,v,self.uid)
        return v
    def _verify_prepared(self,prepared,admit,*,rehash):
        v=self.matching_intent();need(prepared['contract']=='rockingest.native-checkpoint-prepared.v1' and prepared['intentSha256']==U.sha(U.read(self.intent,self.uid)),'native_checkpoint_prepared_binding_changed')
        need(self.part.exists()!=self.final.exists(),'native_checkpoint_prepared_file_unresolved')
        found=self.final if self.final.exists() else self.part
        s=safe_file(found,self.uid)
        need(stable(s)==prepared['stableIdentity'] and s.st_size==prepared['bytes'],'native_checkpoint_prepared_file_changed')
        if rehash:need(exact_hash(found,s,admit)==(prepared['bytes'],prepared['sha256']),'native_checkpoint_prepared_digest_changed')
        return found
    def prepare(self,proof,size,digest):
        v=self.matching_intent();need(v['writer']==own_writer() and not self.prepared.exists() and not self.final.exists() and not self.receipt.exists(),'native_checkpoint_prepare_writer_changed')
        st=safe_file(self.part,self.uid);need(st.st_size==size and size>0 and U.HEX.fullmatch(digest),'native_checkpoint_prepare_size_changed')
        obj={'contract':'rockingest.native-checkpoint-prepared.v1','intentSha256':U.sha(U.read(self.intent,self.uid)),'stableIdentity':stable(st),'bytes':size,'sha256':digest,'proof':proof}
        U.save(self.prepared,obj,self.uid)
        return obj
    def finish(self,prepared,admit,*,rehash=False):
        found=self._verify_prepared(prepared,admit,rehash=rehash)
        if found==self.part:
            need(not self.final.exists(),'native_checkpoint_final_collision');found.rename(self.final);U.syncdir(self.stage)
        st=safe_file(self.final,self.uid);need(stable(st)==prepared['stableIdentity'],'native_checkpoint_renamed_file_changed')
        result={**prepared['proof'],'fileIdentity':identity(st)}
        U.save(self.receipt,result,self.uid)
        return result
    def reopen(self,admit):
        if self.receipt.exists():
            v=self.read(self.receipt);st=safe_file(self.final,self.uid)
            need(not self.part.exists() and v['fileIdentity']==identity(st),'native_checkpoint_receipt_changed')
            return v
        if not self.intent.exists():
            need(not any(p.exists() for p in (self.part,self.final,self.prepared)),'native_checkpoint_unattributed_partial')
            return None
        v=self.matching_intent()
        need(writer_closed(v['writer']),'native_checkpoint_writer_still_active')
        if self.prepared.exists():
            # Real write completion is already independently bound. If a
            # crash occurred between rename and receipt, reopen exact bytes.
            return self.finish(self.read(self.prepared),admit,rehash=True)
        need(not self.final.exists(),'native_checkpoint_unsealed_final')
        # An incomplete, ended writer is not a completed artifact. Preserve
        # intent and explicit abandoned-byte witness; remove only exact part.
        part_size=None
        if self.part.exists():part_size=safe_file(self.part,self.uid).st_size
        aborted=self.stage/(self.stem+'-aborted-'+v['nonce']+'.json')
        record={'contract':'rockingest.native-checkpoint-abandoned.v1','intentSha256':U.sha(U.read(self.intent,self.uid)),'writerClosed':True,'prepared':False,'partialBytes':part_size}
        if aborted.exists():
            old=self.read(aborted);need(all(old[k]==record[k] for k in ('contract','intentSha256','writerClosed','prepared')) and (part_size is None or old['partialBytes']==part_size),'native_checkpoint_abort_changed')
        else:U.save(aborted,record,self.uid)
        if self.part.exists():admit();self.part.unlink();U.syncdir(self.stage)
        dest=self.stage/(self.stem+'-intent-'+v['nonce']+'.json');need(not dest.exists(),'native_checkpoint_aborted_intent_collision')
        self.intent.rename(dest);U.syncdir(self.stage)
        return None
    def abandon_current(self,admit):
        # Graceful pressure after a known writer stop: the process itself is
        # still running but no file descriptor remains open in this phase.
        # Preserve the raw intent and place an explicit terminal marker so
        # the next process can retire that exact partial without guessing.
        if not self.intent.exists() or self.prepared.exists() or self.receipt.exists():return
        v=self.matching_intent();need(v['writer']==own_writer() and not self.final.exists(),'native_checkpoint_current_writer_changed')
        part_size=safe_file(self.part,self.uid).st_size if self.part.exists() else None
        aborted=self.stage/(self.stem+'-aborted-'+v['nonce']+'.json')
        U.save(aborted,{'contract':'rockingest.native-checkpoint-abandoned.v1','intentSha256':U.sha(U.read(self.intent,self.uid)),'writerClosed':True,'prepared':False,'partialBytes':part_size},self.uid)
        if self.part.exists():self.part.unlink();U.syncdir(self.stage)
        self.intent.rename(self.stage/(self.stem+'-intent-'+v['nonce']+'.json'));U.syncdir(self.stage)
