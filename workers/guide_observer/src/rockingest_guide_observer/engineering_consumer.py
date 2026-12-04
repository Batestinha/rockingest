"""Autonomous, supervised worker for private reader candidates."""
import argparse
from contextlib import closing
import fcntl
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from . import engineering as state, engineering_native_protocol as wire
from .__main__ import NAME, SHA, NoRedirect, bounded, packed

REFERENCES = ('source-preview','page-image','captured-dom','page-text','source-crop','source-image')
WORK_FIELDS = ('contract','workId','claimant','generation','offerSha256')
JOURNAL = '''CREATE TABLE IF NOT EXISTS native_runs (
    key TEXT PRIMARY KEY, work_id TEXT NOT NULL REFERENCES work(id), phase TEXT NOT NULL,
    candidate TEXT, result_sha TEXT);
CREATE TABLE IF NOT EXISTS native_recovery_scans (
    kind TEXT PRIMARY KEY, basis TEXT NOT NULL, after_id TEXT NOT NULL, complete INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS native_no_code_reason ON work(json_extract(submission,'$.reason'),id)
    WHERE state='no_code' AND available=1;
'''


class WorkBlocked(Exception):
    pass


class BrokerUnavailable(Exception):
    pass


class Broker:
    def __init__(self,origin,token_file,timeout,gate):
        url = urlsplit(origin)
        if (url.scheme not in ('http','https') or not url.hostname or url.username is not None or url.password is not None or
                url.path not in ('','/') or url.query or url.fragment):
            raise ValueError('reader_engineering_broker_origin_invalid')
        if token_file.stat().st_mode & 0o077:
            raise ValueError('reader_engineering_broker_token_permissions')
        token = gate.file_bytes(token_file,257).strip()
        if not 32<=len(token)<=256 or any(byte<33 or byte>126 for byte in token):
            raise ValueError('reader_engineering_broker_token_invalid')
        self.opener = build_opener(ProxyHandler({}),NoRedirect())
        self.url = origin.rstrip('/')+wire.PATH
        self.headers = {'X-Guide-Engineering-Token':token.decode('ascii'),'Content-Type':'application/json'}
        self.timeout,self.gate = timeout,gate

    def propose(self,value):
        body = packed(value).encode()
        if len(body)>wire.MAX_BODY:
            raise WorkBlocked('reader_model_request_size_limit')
        request = Request(self.url,data=body,headers=self.headers)
        deadline = time.monotonic()+self.timeout
        try:
            with self.opener.open(request,timeout=self.timeout) as response:
                loaded = bytearray()
                while time.monotonic()<deadline:
                    chunk = response.read1(min(65536,wire.MAX_BODY+1-len(loaded)))
                    if not chunk:
                        return self.gate.json_bytes(loaded)
                    loaded.extend(chunk)
                    if len(loaded)>wire.MAX_BODY:
                        break
        except HTTPError as error:
            code = error.code
            error.close()
            if code in (400,409,413,422):
                raise WorkBlocked('reader_engineering_broker_request_rejected') from None
            raise BrokerUnavailable('reader_engineering_broker_unavailable') from None
        except (URLError,ValueError,OSError):
            raise BrokerUnavailable('reader_engineering_broker_unavailable') from None
        raise BrokerUnavailable('reader_engineering_broker_response_limit')


def scope_registry(path,gate):
    raw = state.read_document(path)
    if not isinstance(raw,list) or len(raw)>1024:
        raise ValueError('reader_engineering_scope_registry_invalid')
    scopes = {}
    for entry in raw:
        if (not state.fields(entry,'scope sourceId editionId originalSha256 section format') or
                not gate.token(entry['scope']) or not all(wire.valid_uuid(entry[key]) for key in ('sourceId','editionId')) or
                not state.matches(SHA,entry['originalSha256']) or not wire.text(entry['section'],2048) or
                entry['format'] not in gate.READERS):
            raise ValueError('reader_engineering_scope_registry_invalid')
        identity = scope_identity(entry,entry['format'])
        if identity in scopes or entry['scope'] in scopes.values():
            raise ValueError('reader_engineering_scope_registry_conflict')
        scopes[identity] = entry['scope']
    return scopes


class ScopeSource:
    def __init__(self,path,gate):
        self.path,self.gate = path,gate
        self.stamp,self.scopes = None,None

    def current(self):
        try:
            info = self.path.stat()
            stamp = (info.st_dev,info.st_ino,info.st_mtime_ns,info.st_size)
            if stamp!=self.stamp:
                self.scopes = scope_registry(self.path,self.gate)
                self.stamp = stamp
        except (OSError,ValueError,TypeError,state.EngineeringError):
            raise BrokerUnavailable('reader_engineering_scope_registry_unavailable') from None
        return self.scopes


def scope_identity(item, format_name):
    return (*[item[key] for key in ('sourceId','editionId','originalSha256','section')],format_name)


def recover_scope(db, scopes, now, limit=64):
    """Reopen prior scope prerequisite outcomes once for each registry revision."""
    basis = wire.digest(sorted(scopes.items()))
    scan = db.execute("SELECT * FROM native_recovery_scans WHERE kind='scope'").fetchone()
    if scan is not None and scan['basis']==basis and scan['complete']:
        return
    after = scan['after_id'] if scan is not None and scan['basis']==basis else ''
    with state.transaction(db):
        rows = db.execute('''SELECT w.id,w.observation,w.submission FROM work w JOIN work_profiles p ON p.work_id=w.id
            WHERE w.state='no_code' AND w.available=1 AND p.triage='reader_ready'
              AND json_extract(w.submission,'$.reason')='independent_scope_unavailable' AND w.id>?
            ORDER BY w.id LIMIT ?''',(after,limit)).fetchall()
        for row in rows:
            observed = json.loads(row['observation'])
            scope = scopes.get(scope_identity(observed,observed['triage']['format']))
            if scope is None:
                continue
            previous = json.loads(row['submission'])
            db.execute("""UPDATE work SET state='queued',claimant=NULL,lease_until=NULL,offer=NULL,submission=NULL
                WHERE id=?""",(row['id'],))
            state.event(db,row['id'],now,'native_prerequisite_changed',{'prerequisite':'independent_scope',
                'scope':scope,'priorSubmissionSha256':previous['submissionSha256']})
        db.execute("""INSERT INTO native_recovery_scans VALUES('scope',?,?,?) ON CONFLICT(kind) DO UPDATE SET
            basis=excluded.basis,after_id=excluded.after_id,complete=excluded.complete""",
            (basis,rows[-1]['id'] if rows else after,len(rows)<limit))


def hold_summary(seen, scope):
    row,view = seen['row'],seen['appearance']
    return {**{key:seen[key] for key in ('sourceId','editionId','originalSha256','section','inventoryId','itemKey')},
            'workId':seen['id'],'scope':scope,'code':seen['issue']['code'],
            'row':[row['place'],row['number'],row['name']] if seen['itemKind']=='entry' else None,
            'view':[view.get('slot'),view.get('page'),view.get('panelId')] if view else None}


def evidence_refs(ledger, seen):
    supported = [spec for spec in seen['evidence'] if spec.get('kind') in REFERENCES and state.matches(SHA,spec.get('id'))]
    options = sorted(supported,key=lambda spec:(REFERENCES.index(spec['kind']),spec['id']))
    refs = []
    for ref in options:
        ticket = ledger.execute('''SELECT capability FROM observed_evidence
            WHERE (source,edition,section,item_key,id,snapshot)=(?,?,?,?,?,?)''',
            (seen['sourceId'],seen['editionId'],seen['section'],seen['itemKey'],ref['id'],seen['snapshot'])).fetchone()
        if ticket and state.matches(wire.TICKET,ticket['capability']):
            refs.append({'workId':seen['id'],'itemKey':seen['itemKey'],'evidenceId':ref['id'],
                         'snapshot':seen['snapshot'],'capability':ticket['capability']})
        if len(refs)==wire.MAX_EVIDENCE:
            break
    return refs


def make_request(gate,ledger,repo,scopes,offer):
    primary = offer['observation']
    format_name = primary['triage']['format']
    known, options = [],[]
    for seen in [primary,*offer.get('relatedHolds',[])]:
        scope = scopes.get(scope_identity(seen,format_name))
        if scope is None:
            if seen is primary:
                raise WorkBlocked('independent_scope_unavailable')
            continue
        fresh = state.current(ledger,seen['holdKey'])
        if not state.claimable(fresh) or state.substantive(fresh)!=state.substantive(seen):
            if seen is primary:
                raise WorkBlocked('source_evidence_changed_before_dispatch')
            continue
        refs = evidence_refs(ledger,fresh)
        if not refs:
            if seen is primary:
                raise WorkBlocked('scoped_source_evidence_unavailable')
            continue
        known.append(hold_summary(fresh,scope))
        options.append(refs)
        if len(known)==wire.MAX_HOLDS:
            break
    selected = [refs[0] for refs in options]
    selected.extend(ref for refs in options for ref in refs[1:])
    request = {'contract':wire.CONTRACT,'baseline':repo.baseline,'format':format_name,'primaryWorkId':primary['id'],
               'holds':known,'refs':selected[:wire.MAX_EVIDENCE],'readers':repo.readers(format_name)}
    request['key'] = wire.request_key(request)
    try:
        return wire.parse_request(gate,request)
    except (ValueError,TypeError,KeyError,gate.GateError):
        raise WorkBlocked('reader_model_scope_or_baseline_invalid') from None


class CandidateRepo:
    def __init__(self,path,baseline,gate,scratch):
        self.path,self.baseline,self.gate,self.scratch = path.absolute(),baseline,gate,scratch
        if (self.path!=path.resolve(strict=True) or not path.is_dir() or path.stat().st_uid!=os.geteuid() or
                path.stat().st_mode & 0o022 or gate.git(self.path,'rev-parse','--is-bare-repository').strip()!=b'true'):
            raise ValueError('reader_candidate_repository_must_be_private_and_bare')
        if gate.git(self.path,'remote').strip():
            raise ValueError('reader_candidate_repository_must_have_no_remote')
        gate.git_commit(self.path,baseline)

    def git(self,*args,raw=None,env=None):
        # Trusted local plumbing. There is no checkout, diff driver, hook,
        # filter, Git network transport, replacement object, or candidate execution.
        local = {'PATH':'/usr/bin:/bin','LANG':'C','GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null',
                 'GIT_TERMINAL_PROMPT':'0','GIT_NO_LAZY_FETCH':'1','GIT_ALLOW_PROTOCOL':'','GIT_OPTIONAL_LOCKS':'0'}
        return subprocess.run([self.gate.GIT,'--no-replace-objects','--git-dir',str(self.path),'-c','core.hooksPath=/dev/null',*args],
                              input=raw,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,check=True,
                              env={**local,**(env or {})},cwd='/',timeout=20).stdout.strip()

    def base_file(self,path):
        entry = self.gate.git(self.path,'ls-tree','-z',self.baseline,'--',path)
        if not entry:
            return None
        metadata,found = entry.removesuffix(b'\0').split(b'\t',1)
        mode,kind,oid = metadata.decode('ascii').split()
        if (found.decode()!=path or kind!='blob' or mode not in ('100644','100755') or not self.gate.valid_oid(oid)):
            raise WorkBlocked('reader_baseline_metadata_invalid')
        raw = self.gate.git(self.path,'cat-file','blob',oid)
        if len(raw)>wire.MAX_READER_BYTES:
            raise WorkBlocked('reader_baseline_file_size_limit')
        return mode,raw

    def readers(self, format_name):
        readers = []
        for path in sorted(wire.allowed_paths(self.gate,format_name)):
            found = self.base_file(path)
            if found is not None:
                _,raw = found
                readers.append({'path':path,'sha256':wire.hexsum(raw),'content':raw.decode('utf-8')})
        return readers

    def stage(self, request, answer, first_seen):
        replacements = exact_replacements(request,answer)
        with TemporaryDirectory(prefix='.reader-index-',dir=self.scratch) as root:
            stamp = f'@{first_seen} +0000'
            env = {'GIT_INDEX_FILE':str(Path(root)/'index'),'GIT_AUTHOR_NAME':'Rockingest Reader Engineering',
                   'GIT_AUTHOR_EMAIL':'reader-engineering@rockingest.invalid','GIT_AUTHOR_DATE':stamp,
                   'GIT_COMMITTER_NAME':'Rockingest Reader Engineering','GIT_COMMITTER_EMAIL':'reader-engineering@rockingest.invalid',
                   'GIT_COMMITTER_DATE':stamp}
            self.git('read-tree',self.baseline,env=env)
            for path,new in sorted(replacements.items()):
                mode,base = self.base_file(path)
                supplied = next(row for row in request['readers'] if row['path']==path)
                if wire.hexsum(base)!=supplied['sha256'] or base!=supplied['content'].encode():
                    raise WorkBlocked('reader_baseline_bytes_differ')
                blob = self.git('hash-object','-w','--stdin',raw=new,env=env).decode('ascii')
                self.git('update-index','--cacheinfo',f'{mode},{blob},{path}',env=env)
            tree = self.git('write-tree',env=env).decode('ascii')
            candidate = self.git('commit-tree',tree,'-p',self.baseline,'-m',f"Reader candidate {request['key']}",env=env).decode('ascii')
        try:
            result = self.gate.git_changes(self.path,self.baseline,candidate,[request['format']])
        except self.gate.GateError:
            raise WorkBlocked('reader_candidate_failed_static_gate_policy') from None
        if {change['path'] for change in result['files']}!=replacements.keys():
            raise WorkBlocked('reader_candidate_files_differ_from_declared_edits')
        return candidate

    def stage_ref(self,work_id,candidate):
        ref = 'refs/heads/'+state.candidate_branch(work_id,candidate)
        try:
            self.git('update-ref','--no-deref',ref,candidate,'0'*len(candidate))
        except subprocess.CalledProcessError:
            if self.git('show-ref','--verify','--hash',ref).decode('ascii')!=candidate:
                raise WorkBlocked('reader_private_branch_already_points_elsewhere') from None


def exact_replacements(request,answer):
    readers = {reader['path']:reader['content'].encode() for reader in request['readers']}
    offsets = {}
    for edit in answer['edits']:
        path = edit['path']
        before,after = edit['before'].encode(),edit['after'].encode()
        original = readers[path]
        start = original.find(before)
        if start<0 or original.find(before,start+1)>=0:
            raise WorkBlocked('reader_edit_anchor_missing_or_ambiguous')
        offsets.setdefault(path,[]).append((start,start+len(before),after))
    result = {}
    for path,operations in offsets.items():
        chunks,position = [],0
        original = readers[path]
        for start,end,after in sorted(operations):
            if start<position:
                raise WorkBlocked('reader_edit_anchors_overlap')
            chunks.extend((original[position:start],after))
            position = end
        chunks.append(original[position:])
        new = b''.join(chunks)
        if new==original or len(new)>wire.MAX_READER_BYTES:
            raise WorkBlocked('reader_edit_has_no_effect_or_exceeds_budget')
        result[path] = new
    return result


def declaration(request,answer,candidate):
    holds = {hold['workId']:hold for hold in request['holds']}
    affected, targets = [],[]
    for target in answer['targets']:
        hold = holds[target['workId']]
        affected.append({'workId':hold['workId'],'scope':hold['scope'],'format':request['format']})
        row = hold['row']
        if row and not target['namedVariant']:
            row = [*row[:2],None]
        targets.append({'scope':hold['scope'],'row':row,'view':hold['view'],'code':hold['code']})
    changes = {'contract':state.GATE_CONTRACT,'baseline':request['baseline'],'candidate':candidate,
               'formats':[request['format']],'affectedSectors':sorted({target['scope'] for target in targets}),'targets':targets}
    return changes,affected


def confirmed_reply(reply,request):
    if (not state.fields(reply,'contract key inputSha256 status reason output evidence provider') or
            reply['contract']!=wire.CONTRACT or reply['key']!=request['key'] or
            not state.matches(SHA,reply['inputSha256']) or reply['status'] not in ('candidate','no_code')):
        raise WorkBlocked('reader_native_receipt_invalid')
    evidence = reply['evidence']
    if not isinstance(evidence,list) or len(evidence)>wire.MAX_EVIDENCE:
        raise WorkBlocked('reader_native_receipt_invalid')
    offered = {(ref['workId'],ref['evidenceId']) for ref in request['refs']}
    for item in evidence:
        if (not state.fields(item,'workId evidenceId bytesSha256 sourceSha256 kind') or
                not all(state.matches(SHA,item[key]) for key in ('workId','evidenceId','bytesSha256','sourceSha256')) or
                (item['workId'],item['evidenceId']) not in offered):
            raise WorkBlocked('reader_native_receipt_invalid')
    if reply['status']=='no_code':
        if not state.matches(NAME,reply['reason']):
            raise WorkBlocked('reader_native_receipt_invalid')
        return None
    provider = reply['provider']
    if (not isinstance(provider,dict) or not all(wire.valid_uuid(provider.get(key)) for key in ('attemptId','canaryId')) or
            not state.matches(SHA,provider.get('route')) or wire.digest([request['key'],evidence])!=reply['inputSha256']):
        raise WorkBlocked('reader_native_receipt_invalid')
    try:
        answer = wire.parse_answer(reply['output'],request,evidence)
    except (TypeError,ValueError,KeyError):
        raise WorkBlocked('reader_native_receipt_invalid') from None
    if answer['decision']!='candidate':
        raise WorkBlocked('reader_native_receipt_invalid')
    return answer


def record_native(db,offer,request,now,phase,*,candidate=None,reply=None):
    digest = wire.digest(reply) if reply is not None else None
    with state.transaction(db):
        found = db.execute('SELECT * FROM native_runs WHERE key=?',(request['key'],)).fetchone()
        if found is not None:
            if found['work_id']!=offer['workId'] or (digest and found['result_sha'] not in (digest,None)) or (
                    candidate and found['candidate'] not in (candidate,None)):
                raise WorkBlocked('reader_native_replay_identity_changed')
            if found['phase']==phase or phase=='prepared':
                return
        db.execute('''INSERT INTO native_runs(key,work_id,phase,candidate,result_sha) VALUES(?,?,?,?,?)
            ON CONFLICT(key) DO UPDATE SET phase=excluded.phase,candidate=coalesce(excluded.candidate,native_runs.candidate),
              result_sha=coalesce(excluded.result_sha,native_runs.result_sha)''',
            (request['key'],offer['workId'],phase,candidate,digest))
        provider = reply.get('provider') if reply else None
        details = {'requestKey':request['key'],'baseline':request['baseline'],'candidate':candidate,'resultSha256':digest,
                   'phase':phase,'attemptId':provider.get('attemptId') if isinstance(provider,dict) else None}
        state.event(db,offer['workId'],now,'native_'+phase,details)


def consume(db,ledger,repo,scopes,broker,worker,lease,paused):
    if paused():
        return None
    recover_scope(db,scopes,int(time.time()))
    offer = state.claim(db,ledger,worker,int(time.time()),lease)
    if not offer:
        return None
    work = {key:offer[key] for key in WORK_FIELDS}
    request, reply = None,None
    try:
        request = make_request(repo.gate,ledger,repo,scopes,offer)
        record_native(db,offer,request,int(time.time()),'prepared')
        if paused():
            return None
        reply = broker.propose(request)
        answer = confirmed_reply(reply,request)
        if paused():
            return None
        if answer is None:
            record_native(db,offer,request,int(time.time()),'abstained',reply=reply)
            raise WorkBlocked(reply['reason'])
        candidate = repo.stage(request,answer,offer['observation']['firstSeen'])
        changes,affected = declaration(request,answer,candidate)
        state.declared_targets(db,ledger,offer['workId'],changes,affected)
        record_native(db,offer,request,int(time.time()),'staged',candidate=candidate,reply=reply)
        if paused():
            return None
        repo.stage_ref(offer['workId'],candidate)
        return state.submit(db,ledger,{**work,'outcome':'candidate','changes':changes,'affected':affected},int(time.time()))
    except WorkBlocked as error:
        if paused():
            return None
        return state.submit(db,ledger,{**work,'outcome':'no_code','reason':str(error)},int(time.time()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--enable',action='store_true')
    parser.add_argument('--pause-file',type=Path)
    parser.add_argument('--state',type=Path)
    parser.add_argument('--ledger',type=Path)
    parser.add_argument('--scope-file',type=Path)
    parser.add_argument('--git-dir',type=Path)
    parser.add_argument('--baseline')
    parser.add_argument('--gate',type=Path)
    parser.add_argument('--gate-sha256')
    parser.add_argument('--broker-origin')
    parser.add_argument('--broker-token-file',type=Path)
    parser.add_argument('--worker',default='native-reader-engineer')
    parser.add_argument('--lease-seconds',type=bounded(120,3600),default=2400)
    parser.add_argument('--request-seconds',type=bounded(15,2000),default=1900)
    parser.add_argument('--poll-seconds',type=bounded(30,3600),default=60)
    parser.add_argument('--once',action='store_true')
    args = parser.parse_args()
    if not args.enable or args.pause_file is None:
        print(packed({'status':'reader_engineering_consumer_disabled'}))
        return
    if not all((args.state,args.ledger,args.scope_file,args.git_dir,args.baseline,args.gate,args.gate_sha256,
                args.broker_origin,args.broker_token_file)) or args.state.resolve()==args.ledger.resolve() or (
                args.request_seconds>=args.lease_seconds-60) or not state.matches(state.WORKER,args.worker):
        parser.error('separate ledger and state, pinned baseline and gate, independent scope and a bounded broker lease are required')
    os.umask(0o077)
    stop = Event()
    for signum in (signal.SIGTERM,signal.SIGINT):
        signal.signal(signum,lambda *_:stop.set())
    try:
        gate = wire.gate_module(args.gate,args.gate_sha256)
        scopes = ScopeSource(args.scope_file,gate)
        repo = CandidateRepo(args.git_dir,args.baseline,gate,args.state.absolute().parent)
        broker = Broker(args.broker_origin,args.broker_token_file,args.request_seconds,gate)
        with args.state.with_name(args.state.name+'.native.lock').open('ab') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            with closing(state.writable(args.state)) as db, closing(state.readonly(args.ledger)) as ledger:
                db.executescript(JOURNAL)
                previous,delay = None,args.poll_seconds
                while not stop.is_set():
                    paused = lambda: stop.is_set() or args.pause_file.exists()
                    try:
                        current_scopes = {} if paused() else scopes.current()
                        result = consume(db,ledger,repo,current_scopes,broker,args.worker,args.lease_seconds,paused)
                        status = {'status':'reader_engineering_consumer_paused' if paused() else 'idle'}
                        if result:
                            status = {key:result[key] for key in ('workId','outcome','reviewStatus')}
                        delay = args.poll_seconds
                    except (BrokerUnavailable,state.EngineeringError) as error:
                        status = {'status':str(error)}
                        delay = max(args.poll_seconds,min(delay*2,600))
                    if args.once or packed(status)!=previous:
                        previous = packed(status)
                        print(previous,flush=True)
                    if args.once:
                        return
                    stop.wait(delay)
    except (ValueError,TypeError,KeyError,AttributeError,OSError,sqlite3.Error,subprocess.SubprocessError):
        print(packed({'error':'reader_engineering_consumer_state_unavailable'}),file=sys.stderr)
        raise SystemExit(2) from None


if __name__=='__main__':
    main()
