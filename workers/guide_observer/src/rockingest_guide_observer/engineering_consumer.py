"""Autonomous, supervised worker for private reader candidates."""
import argparse
import re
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
from .proposal_protocol import BUDGET_REASON

REFERENCES = ('source-preview','page-image','captured-dom','page-text','source-crop','source-image')
WORK_FIELDS = ('contract','workId','claimant','generation','offerSha256')
JOURNAL = '''CREATE TABLE IF NOT EXISTS native_runs (
    key TEXT PRIMARY KEY, work_id TEXT NOT NULL REFERENCES work(id), phase TEXT NOT NULL,
    candidate TEXT, result_sha TEXT);
CREATE TABLE IF NOT EXISTS native_recovery_scans (
    kind TEXT PRIMARY KEY, basis TEXT NOT NULL, after_id TEXT NOT NULL, complete INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS native_recoveries (work_id TEXT PRIMARY KEY REFERENCES work(id), count INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS native_response_recoveries (
    work_id TEXT PRIMARY KEY REFERENCES work(id), previous_key TEXT NOT NULL UNIQUE,
    result_sha TEXT NOT NULL, contract TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS native_legacy_basis (
    work_id TEXT PRIMARY KEY REFERENCES work(id), reason TEXT NOT NULL, basis TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS native_prerequisite_by_reason ON work(json_extract(submission,'$.reason'),id)
    WHERE state='no_code';
CREATE INDEX IF NOT EXISTS native_runs_by_work ON native_runs(work_id,phase);
'''
MAX_RECOVERIES = 3
MAX_TRANSIENT_EVIDENCE_WAITS = 3


class WorkBlocked(Exception):
    pass


class StaticGateBlocked(WorkBlocked):
    """A genuine settled candidate refused by the trusted static verifier."""
    def __init__(self,candidate,gate,issue):
        super().__init__('reader_candidate_failed_static_gate_policy')
        self.candidate=candidate
        self.proof={'gateSha256':wire.hexsum(Path(gate.__file__).read_bytes()),'code':issue['code']}
        if isinstance(issue.get('path'),str):self.proof['path']=issue['path']


class BrokerUnavailable(Exception):
    pass


class PreDispatchRefusal(BrokerUnavailable):
    pass


class Broker:
    def __init__(self,origin,token_file,timeout,gate,engineer=None,*,policy_sha256=None):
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
        self.routing_url = origin.rstrip('/')+wire.ROUTING_PATH
        self.headers = {'X-Guide-Engineering-Token':token.decode('ascii'),'Content-Type':'application/json'}
        self.timeout,self.gate = timeout,gate
        self.engineer = engineer
        self.policy_sha256 = policy_sha256
        self.route_checked_at,self.route_snapshot = 0,None

    def routes(self):
        now = time.monotonic()
        if self.route_snapshot is not None and now-self.route_checked_at<45:
            return self.route_snapshot
        try:
            with self.opener.open(Request(self.routing_url,headers=self.headers),timeout=8) as response:
                limit = wire.ROUTE_STATUS_BYTES if self.policy_sha256 else 4096
                raw = response.read(limit+1)
                if len(raw)>limit:
                    raise ValueError
                result = wire.strict_json(raw)
        except (URLError,ValueError,OSError) as error:
            if isinstance(error,HTTPError):
                try:
                    payload=wire.strict_json(error.read(4097))
                    reason=payload.get('error')
                    if error.code==503 and reason in wire.DIAGNOSTIC_PREREQUISITES:
                        raise BrokerUnavailable(reason) from None
                except (ValueError,TypeError,AttributeError,OSError):
                    pass
                finally:
                    error.close()
            raise BrokerUnavailable('reader_engineering_route_status_unavailable') from None
        if not isinstance(result,dict):
            raise BrokerUnavailable('reader_engineering_route_status_invalid')
        if result.get('engineer')!=self.engineer:
            raise BrokerUnavailable(wire.PIN_REQUIRED if self.engineer is None else wire.PIN_MISMATCH)
        if result.get('policySha256')!=self.policy_sha256:
            raise BrokerUnavailable(wire.PIN_MISMATCH)
        expected = 'routeEpoch routeCount'+(' engineer reason' if self.engineer else '')
        if self.policy_sha256:
            expected += ' policySha256 routes reason apiAuthorization'
        if (not state.fields(result,expected) or not state.matches(SHA,result['routeEpoch']) or
                type(result['routeCount']) is not int or not 0<=result['routeCount']<=64):
            raise BrokerUnavailable('reader_engineering_route_status_invalid')
        if self.engineer and result['reason']!=(None if result['routeCount'] else wire.PIN_UNAVAILABLE):
            raise BrokerUnavailable('reader_engineering_route_status_invalid')
        if self.policy_sha256 and (
                not isinstance(result['routes'],list) or len(result['routes'])!=result['routeCount'] or
                not all(wire.valid_route_receipt(route) for route in result['routes']) or
                len({route['route'] for route in result['routes']})!=result['routeCount'] or
                result['reason']!=(None if result['routes'] else wire.POLICY_UNAVAILABLE) or
                result['apiAuthorization']!='shared_budget_unavailable'):
            raise BrokerUnavailable('reader_engineering_route_status_invalid')
        self.route_checked_at,self.route_snapshot = now,result
        return result

    def propose(self,value):
        if value.get('engineer')!=self.engineer or value.get('policySha256')!=self.policy_sha256:
            raise WorkBlocked(wire.PIN_MISMATCH)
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
            with closing(error):
                try:
                    reason = wire.strict_json(error.read(4097)).get('error')
                except (ValueError,TypeError,AttributeError,OSError):
                    reason = None
            if ((code==503 and reason in wire.DIAGNOSTIC_PREREQUISITES) or
                    (code==409 and reason=='reader_diagnostic_baseline_binding_changed')):
                self.route_snapshot=None
                raise PreDispatchRefusal(reason) from None
            if (code,reason) in ((409,'reader_engineering_route_changed_before_dispatch'),
                                 (424,'reader_engineering_source_feed_temporarily_unavailable'),
                                 (409,wire.PIN_REQUIRED),(409,wire.PIN_MISMATCH),
                                 (503,wire.PIN_UNAVAILABLE),(503,wire.PIN_CANARY_UNAVAILABLE),
                                 (503,wire.POLICY_UNAVAILABLE),(429,BUDGET_REASON)):
                if code in (409,503):
                    self.route_snapshot = None
                raise PreDispatchRefusal(reason) from None
            if code in (400,409,413,422):
                raise WorkBlocked(reason if reason==wire.PROVIDER_MISMATCH else
                                  'reader_engineering_broker_request_rejected') from None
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
                not state.matches(SHA,entry['originalSha256']) or not (wire.text(entry['section'],2048) or entry['section'] is None) or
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
    basis = wire.digest(sorted(scopes.items(),key=lambda entry:packed(entry)))
    scan = db.execute("SELECT * FROM native_recovery_scans WHERE kind='scope'").fetchone()
    if scan is not None and scan['basis']==basis and scan['complete']:
        return
    after = scan['after_id'] if scan is not None and scan['basis']==basis else ''
    with state.transaction(db):
        rows = db.execute('''SELECT id,observation,submission FROM work WHERE state='no_code'
            AND json_extract(submission,'$.reason')='independent_scope_unavailable' AND id>?
            ORDER BY id LIMIT ?''',(after,limit)).fetchall()
        for row in rows:
            observed = json.loads(row['observation'])
            scope = scopes.get(scope_identity(observed,observed['triage']['format']))
            if scope is None:
                continue
            previous = json.loads(row['submission'])
            reopen(db,row['id'],now,'independent_scope',previous,{'scope':scope})
        db.execute("""INSERT INTO native_recovery_scans VALUES('scope',?,?,?) ON CONFLICT(kind) DO UPDATE SET
            basis=excluded.basis,after_id=excluded.after_id,complete=excluded.complete""",
            (basis,rows[-1]['id'] if rows else after,len(rows)<limit))


def reopen(db,work_id,now,kind,old,details):
    db.execute("""UPDATE work SET state='queued',claimant=NULL,lease_until=NULL,offer=NULL,submission=NULL
        WHERE id=? AND state='no_code'""",(work_id,))
    state.event(db,work_id,now,'native_prerequisite_changed',{'prerequisite':kind,
        'priorSubmissionSha256':old['submissionSha256'],**details})


def evidence_basis(ledger,seen):
    refs = evidence_refs(ledger,seen)
    return wire.digest([(ref['evidenceId'],wire.hexsum(ref['capability'].encode())) for ref in refs]),bool(refs)


def observer_epoch(ledger):
    # data_version is local to this connection. The bounded file stamps ensure
    # a restart also notices offline commits and rotations without a full hash.
    name = ledger.execute('PRAGMA database_list').fetchone()[2]
    stamps = []
    if name:
        for path in (Path(name),Path(name+'-wal')):
            try:
                info = path.stat()
                stamps.append((info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns))
            except FileNotFoundError:
                stamps.append(None)
    return wire.digest([ledger.execute('PRAGMA data_version').fetchone()[0],stamps])


def recover_prerequisite(db,ledger,repo,kind,route_epoch,now,limit=32):
    adjustment = {'evidence':lambda:observer_epoch(ledger),'baseline':lambda:repo.baseline,'routing':lambda:route_epoch}
    latest = adjustment[kind]()
    if latest is None:
        return
    scan = db.execute('SELECT * FROM native_recovery_scans WHERE kind=?',(kind,)).fetchone()
    if scan is not None and scan['basis']==latest and scan['complete']:
        return
    # Finish an in-progress scan before starting another. An active observer
    # may advance while a large blocked population is traversed.
    continuing = scan is not None and not scan['complete']
    basis,after = (scan['basis'],scan['after_id']) if continuing else (latest,'')
    reasons = [reason for reason,assigned in state.NATIVE_PREREQUISITES.items() if assigned==kind]
    markers = ','.join('?'*len(reasons))
    readers_present = {}
    with state.transaction(db):
        rows = db.execute(f'''SELECT w.id,w.hold_key,w.observation,w.submission,coalesce(r.count,0) AS retries
            FROM work w LEFT JOIN native_recoveries r ON r.work_id=w.id WHERE w.state='no_code' AND
            json_extract(w.submission,'$.reason') IN ({markers}) AND w.id>?
            ORDER BY w.id LIMIT ?''',(*reasons,after,limit)).fetchall()
        for row in rows:
            if row['retries']>=MAX_RECOVERIES:
                continue
            old = json.loads(row['submission'])
            old_proof = old.get('nativePrerequisite')
            if old_proof is not None and old_proof['kind']!=kind:
                continue
            if kind=='evidence':
                seen = state.current(ledger,row['hold_key'])
                if not state.claimable(seen):
                    continue
                current_basis,usable = evidence_basis(ledger,seen)
                if not usable:
                    continue
            elif kind=='baseline':
                current_basis = wire.digest(repo.baseline)
                format_name = json.loads(row['observation'])['triage']['format']
                if format_name not in readers_present:
                    try:
                        readers_present[format_name] = bool(repo.readers(format_name))
                    except (WorkBlocked,ValueError):
                        readers_present[format_name] = False
                if not readers_present[format_name]:
                    continue
            else:
                current_basis = route_epoch
            if old_proof is not None and old_proof['basis']==current_basis:
                continue
            if old_proof is None and (kind=='routing' or old['reason'] in (
                    'source_evidence_changed_before_dispatch','source_evidence_changed_before_audit',
                    'source_evidence_changed_before_replay')):
                # Legacy records lacking an authoritative old input cannot be
                # treated as changed. Begin tracking the current proof once.
                db.execute('INSERT OR IGNORE INTO native_legacy_basis VALUES(?,?,?)',
                           (row['id'],old['reason'],current_basis))
                historic = db.execute('SELECT reason,basis FROM native_legacy_basis WHERE work_id=?',(row['id'],)).fetchone()
                if historic['reason']!=old['reason'] or historic['basis']==current_basis:
                    continue
            db.execute('''INSERT INTO native_recoveries VALUES(?,1) ON CONFLICT(work_id) DO UPDATE SET
                count=native_recoveries.count+1''',(row['id'],))
            reopen(db,row['id'],now,kind,old,{'basis':current_basis,'recovery':row['retries']+1})
        db.execute('''INSERT INTO native_recovery_scans VALUES(?,?,?,?) ON CONFLICT(kind) DO UPDATE SET
            basis=excluded.basis,after_id=excluded.after_id,complete=excluded.complete''',
            (kind,basis,rows[-1]['id'] if rows else after,len(rows)<limit))


def recover_response_contract(db,ledger,repo,scopes,now,limit=32):
    """One upgrade of a settled invalid response; never a retry of ambiguity."""
    kind = 'response_contract'
    basis = wire.digest([wire.RESPONSE_CONTRACT,repo.baseline,sorted(((list(key),value) for key,value in scopes.items()),key=lambda entry:packed(entry)),
                         observer_epoch(ledger)])
    scan = db.execute('SELECT * FROM native_recovery_scans WHERE kind=?',(kind,)).fetchone()
    if scan is not None and scan['basis']==basis and scan['complete']:
        return
    after = scan['after_id'] if scan is not None and scan['basis']==basis else ''
    with state.transaction(db):
        rows = db.execute("""SELECT w.id,w.hold_key,w.observation,w.submission FROM work w
            WHERE w.state='no_code' AND json_extract(w.submission,'$.reason')=? AND w.id>?
            AND NOT EXISTS (SELECT 1 FROM native_response_recoveries r WHERE r.work_id=w.id)
            ORDER BY w.id LIMIT ?""",(wire.INVALID_REASON,after,limit)).fetchall()
        for row in rows:
            # The old worker recorded the exact receipt digest and provider attempt
            # before submitting this terminal no-code. A generic locally-created
            # refusal or a prepared/uncertain run is not sufficient.
            events = db.execute("""SELECT kind,details FROM events WHERE work_id=? AND kind IN
                ('native_no_code','native_uncertain','native_invalid_receipt','no_code','claimed','reclaimed')
                ORDER BY sequence DESC LIMIT 3""",(row['id'],)).fetchall()
            if len(events)<3 or [e['kind'] for e in events][:2]!=['no_code','native_no_code']:
                continue
            old,prior,claim = (json.loads(e['details']) for e in events)
            submission = json.loads(row['submission'])
            if (old!=submission or events[2]['kind'] not in ('claimed','reclaimed') or
                    prior.get('responseContract') is not None or prior.get('baseline')!=repo.baseline or
                    not wire.valid_uuid(prior.get('attemptId')) or not wire.valid_uuid(prior.get('canaryId')) or
                    not all(state.matches(SHA,prior.get(key)) for key in ('requestKey','resultSha256'))):
                continue
            run = db.execute("SELECT * FROM native_runs WHERE work_id=? AND key=? AND phase='no_code'",
                             (row['id'],prior['requestKey'])).fetchone()
            if run is None or run['result_sha']!=prior['resultSha256']:
                continue
            seen = state.current(ledger,row['hold_key'])
            if (not state.claimable(seen) or state.substantive(seen)!=state.substantive(claim['observation']) or
                    scope_identity(seen,seen['triage']['format']) not in scopes):
                continue
            db.execute('INSERT INTO native_response_recoveries VALUES(?,?,?,?)',
                       (row['id'],run['key'],run['result_sha'],wire.RESPONSE_CONTRACT))
            reopen(db,row['id'],now,kind,submission,{'responseContract':wire.RESPONSE_CONTRACT,'priorRequestKey':run['key'],
                                                     'priorResultSha256':run['result_sha']})
        db.execute("""INSERT INTO native_recovery_scans VALUES(?,?,?,?) ON CONFLICT(kind) DO UPDATE SET
            basis=excluded.basis,after_id=excluded.after_id,complete=excluded.complete""",
            (kind,basis,rows[-1]['id'] if rows else after,len(rows)<limit))


def hold_summary(seen, scope):
    row,view = seen['row'],seen['appearance']
    return {**{key:seen[key] for key in ('sourceId','editionId','originalSha256','section','inventoryId','itemKey')},
            'workId':seen['id'],'scope':scope,'code':seen['issue']['code'],
            'row':[row['place'],row['number'],row['name']] if (seen['itemKind']=='entry' or
                seen.get('externalFinding') and all(isinstance(row.get(key),str) and row[key] for key in ('place','number'))) else None,
            'view':[view.get('slot'),view.get('page'),view.get('panelId')] if view else None}


def evidence_refs(ledger, seen):
    if marker:=seen.get('externalFinding'):
        if not ledger.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='external_findings'").fetchone():
            return []
        row=ledger.execute('SELECT observation,refs,available FROM external_findings WHERE finding_id=?',(seen['holdKey'],)).fetchone()
        if not row or not row['available']:
            return []
        try:
            saved=json.loads(row['observation']);refs=json.loads(row['refs'])
            if saved!=seen or not isinstance(refs,list) or not refs:
                return []
            allowed={spec['id'] for spec in seen['evidence']}
            result=[]
            for item in refs:
                if (not state.fields(item,'workId itemKey evidenceId snapshot capability') or
                        item['workId']!=seen['id'] or item['itemKey']!=seen['itemKey'] or item['snapshot']!=marker['snapshot'] or
                        item['evidenceId'] not in allowed or not state.matches(wire.TICKET,item['capability'])):
                    return []
                result.append(item)
            if len({item['evidenceId'] for item in result})!=len(result):return []
            return result[:wire.MAX_EVIDENCE]
        except (ValueError,TypeError,KeyError,AttributeError):
            return []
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


def expanded_reader_context(repo,format_name,known,request,*,mode='search-v1'):
    """Pure ordinary context preparation; no source/ledger/provider access.

    Callers supply the already verified held work and evidence request.
    Mutates only the supplied request dictionary, returning it.
    """
    if mode not in ('search-v1','trace-v1') or not getattr(repo,'access_profile',None)==wire.EXTENDED_PROFILE:
        raise WorkBlocked('expanded_reader_access_not_commissioned')
    readers=request.get('readers') or repo.readers(format_name)
    if not readers:raise WorkBlocked('reader_baseline_format_unavailable')
    catalog=repo.source_index(mode=mode)
    # Rank only current offered symptom terms against actual historical
    # path/definition text. No known repair or future path is offered.
    terms={term for h in known for term in re.findall(r'[a-z0-9]{3,}',str(h.get('code','')).lower())
           if term not in ('source','unresolved','missing','pending','work','reader','required','website','numbered')}
    def priority(reader):
        path=reader['path'].lower();text=reader['content'].lower()
        return (-sum(12*(token in path)+min(5,text.count(token)) for token in terms),len(reader['content']),path)
    readers=sorted(readers,key=priority)
    editable=[{'path':r['path'],'sha256':r['sha256']} for r in readers]
    initial=[];size=0
    for item in readers:
        length=len(item['content'].encode())
        if size+length<=wire.EXTENDED_CONTEXT_BYTES:
            initial.append(item);size+=length
    request.update(accessProfile=wire.EXTENDED_PROFILE,sourceIndex=catalog,sourceIndexSha256=wire.digest(catalog),
                   codeIndexMode=mode,editableIndex=editable,readers=initial,responseContract=wire.expanded_contract(mode))
    # The catalogue is independently bound; reduce only eager code bytes,
    # never drop paths from the diagnostic universe. Deferred patch anchors
    # are available through actual signed code pages.
    while len(initial)>1 and len(packed(request).encode())>wire.MAX_BODY-24*1024:
        initial.pop()
    if len(packed(request).encode())>wire.MAX_BODY-24*1024:
        raise WorkBlocked('reader_code_catalog_size_limit')
    return request


def make_request(gate,ledger,repo,scopes,offer,route_epoch=None,engineer=None,*,policy_sha256=None,
                 response_contract=None,previous_invalid=None):
    primary = offer['observation']
    format_name = primary['triage']['format']
    external=primary.get('externalFinding')
    known, options = [],[]
    for seen in [primary,*([] if external else offer.get('relatedHolds',[]))]:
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
    readers = repo.readers(format_name)
    if not readers:
        raise WorkBlocked('reader_baseline_format_unavailable')
    request = {'contract':wire.CONTRACT,'baseline':repo.baseline,'format':format_name,'primaryWorkId':primary['id'],
               'holds':known,'refs':selected[:wire.MAX_EVIDENCE],'readers':readers}
    if getattr(repo,'access_profile',None)==wire.EXTENDED_PROFILE:
        expanded_reader_context(repo,format_name,known,request,mode='trace-v1')
        if external:request['externalFinding']=external
    if route_epoch is not None:
        request['routeEpoch'] = route_epoch
    if engineer is not None:
        request['engineer'] = engineer
    if policy_sha256 is not None:
        request['policySha256'] = policy_sha256
    if response_contract:
        request['responseContract'] = response_contract
        if previous_invalid:
            request['previousInvalid'] = previous_invalid
    request['key'] = wire.request_key(request)
    try:
        return wire.parse_request(gate,request)
    except (ValueError,TypeError,KeyError,gate.GateError):
        raise WorkBlocked('reader_model_scope_or_baseline_invalid') from None


class CandidateRepo:
    def __init__(self,path,baseline,gate,scratch,*,access_profile=None):
        self.path,self.baseline,self.gate,self.scratch = path.absolute(),baseline,gate,scratch
        self.access_profile=access_profile
        if access_profile not in (None,wire.EXTENDED_PROFILE) or access_profile and getattr(gate,'EXTENDED_PROFILE',None)!=access_profile:
            raise ValueError('authoritative_reader_write_profile_unavailable')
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
        if len(raw)>(wire.EXTENDED_READER_BYTES if self.access_profile else wire.MAX_READER_BYTES):
            raise WorkBlocked('reader_baseline_file_size_limit')
        return mode,raw

    def source_index(self,*,mode='search-v1'):
        if not self.access_profile:raise WorkBlocked('expanded_reader_access_not_commissioned')
        catalog=[]
        for line in self.git('ls-tree','-r','-l','-z',self.baseline).split(b'\0'):
            if not line:continue
            head,rawpath=line.split(b'\t',1)
            filemode,kind,oid,size=head.decode('ascii').split()
            try:path=rawpath.decode('utf-8')
            except UnicodeDecodeError:continue
            if not wire.historical_code_path(self.gate,path,mode):continue
            if kind!='blob' or filemode not in ('100644','100755') or not self.gate.valid_oid(oid):
                raise WorkBlocked('reader_code_catalog_irregular_entry')
            catalog.append({'path':path,'blob':oid,'byteSize':int(size)})
        if len(catalog)>4000:
            raise WorkBlocked('reader_code_catalog_size_limit')
        return sorted(catalog,key=lambda row:row['path'])

    def read_code(self,path):
        if not self.access_profile or not wire.historical_code_path(self.gate,path,'trace-v1'):
            raise WorkBlocked('reader_code_path_not_available')
        entry=next((row for row in self.source_index(mode='trace-v1') if row['path']==path),None)
        if not entry or entry['byteSize']>self.gate.MAX_FILE:raise WorkBlocked('reader_code_path_not_available')
        raw=self.gate.git(self.path,'cat-file','blob',entry['blob'])
        if len(raw)!=entry['byteSize']:raise WorkBlocked('reader_code_catalog_changed')
        return {**entry,'baseline':self.baseline,'sha256':wire.hexsum(raw),'content':raw.decode('utf-8')}

    def readers(self, format_name):
        readers = []
        paths=wire.allowed_paths(self.gate,format_name,self.access_profile)
        if self.access_profile:paths|={row['path'] for row in self.source_index() if self.gate.new_reader_path(row['path'])}
        for path in sorted(paths):
            found = self.base_file(path)
            if found is not None:
                _,raw = found
                try:
                    content = raw.decode('utf-8')
                except UnicodeDecodeError:
                    raise WorkBlocked('reader_baseline_metadata_invalid') from None
                readers.append({'path':path,'sha256':wire.hexsum(raw),'content':content})
        return readers

    def stage(self, request, answer, first_seen):
        replacements = exact_replacements(request,answer,repo=self)
        with TemporaryDirectory(prefix='.reader-index-',dir=self.scratch) as root:
            stamp = f'@{first_seen} +0000'
            env = {'GIT_INDEX_FILE':str(Path(root)/'index'),'GIT_AUTHOR_NAME':'Rockingest Reader Engineering',
                   'GIT_AUTHOR_EMAIL':'reader-engineering@rockingest.invalid','GIT_AUTHOR_DATE':stamp,
                   'GIT_COMMITTER_NAME':'Rockingest Reader Engineering','GIT_COMMITTER_EMAIL':'reader-engineering@rockingest.invalid',
                   'GIT_COMMITTER_DATE':stamp}
            self.git('read-tree',self.baseline,env=env)
            for path,new in sorted(replacements.items()):
                found=self.base_file(path)
                supplied = next((row for row in request['readers'] if row['path']==path),None)
                if found is None:
                    if self.access_profile!=wire.EXTENDED_PROFILE or not self.gate.new_reader_path(path) or supplied is not None:
                        raise WorkBlocked('reader_baseline_bytes_differ')
                    mode,base='100644',b''
                    supplied={'sha256':wire.hexsum(b''),'content':''}
                else:
                    mode,base=found
                    if supplied is None and self.access_profile==wire.EXTENDED_PROFILE:
                        deferred=next((r for r in request['editableIndex'] if r['path']==path),None)
                        if deferred:supplied={**deferred,'content':base.decode('utf-8')}
                if supplied is None or wire.hexsum(base)!=supplied['sha256'] or base!=supplied['content'].encode():
                    raise WorkBlocked('reader_baseline_bytes_differ')
                blob = self.git('hash-object','-w','--stdin',raw=new,env=env).decode('ascii')
                self.git('update-index',*(['--add'] if found is None else []),'--cacheinfo',f'{mode},{blob},{path}',env=env)
            tree = self.git('write-tree',env=env).decode('ascii')
            candidate = self.git('commit-tree',tree,'-p',self.baseline,'-m',f"Reader candidate {request['key']}",env=env).decode('ascii')
        try:
            result = self.gate.git_changes(self.path,self.baseline,candidate,[request['format']])
        except self.gate.GateError as error:
            raise StaticGateBlocked(candidate,self.gate,error.issue) from None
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


def exact_replacements(request,answer,repo=None):
    readers = {reader['path']:reader['content'].encode() for reader in request['readers']}
    offsets = {}
    for edit in answer['edits']:
        path = edit['path']
        before,after = edit['before'].encode(),edit['after'].encode()
        original = readers.get(path)
        if original is None and request.get('accessProfile')==wire.EXTENDED_PROFILE and wire.new_reader_path(path):
            original=b'';readers[path]=original
        if original is None and repo is not None and request.get('accessProfile')==wire.EXTENDED_PROFILE:
            deferred=next((r for r in request['editableIndex'] if r['path']==path),None)
            found=repo.base_file(path) if deferred else None
            if found and wire.hexsum(found[1])==deferred['sha256']:
                original=found[1];readers[path]=original
        if original is None:raise WorkBlocked('reader_edit_path_unavailable')
        if request.get('accessProfile')==wire.EXTENDED_PROFILE and not original and not before:
            if path in offsets or not after:raise WorkBlocked('reader_edit_anchor_missing_or_ambiguous')
            offsets[path]=[(0,0,after)];continue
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
        if new==original or len(new)>(wire.EXTENDED_READER_BYTES if request.get('accessProfile')==wire.EXTENDED_PROFILE else wire.MAX_READER_BYTES):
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


def confirmed_reply(reply,request,*,policy_routes=(),repo=None):
    engineer = request.get('engineer')
    policy = request.get('policySha256')
    expected = 'contract key inputSha256 status reason output evidence provider'+(' engineer routeEpoch' if engineer else '')
    if policy:
        expected += ' policySha256 routeEpoch'
    if 'responseContract' in request:
        expected += ' responseContract validation'
        if 'previousInvalid' in request:
            expected += ' previousInvalid'
    if request.get('accessProfile')==wire.EXTENDED_PROFILE:
        expected+=' diagnostics'
        diagnostics=reply.get('diagnostics') if isinstance(reply,dict) else None
        if not wire.valid_diagnostics(diagnostics,request):
            raise WorkBlocked('reader_native_diagnostic_receipt_invalid')
    if isinstance(reply,dict) and 'uncertainCalls' in reply:
        if (reply.get('status'),reply.get('reason'),reply.get('provider'),reply.get('output'))!=(
                'no_code','native_attempt_unconfirmed',None,None) or not wire.valid_uncertain_calls(reply['uncertainCalls']):
            raise WorkBlocked('reader_native_receipt_invalid')
        expected += ' uncertainCalls'
    if (not state.fields(reply,expected) or
            reply['contract']!=wire.CONTRACT or reply['key']!=request['key'] or
            not state.matches(SHA,reply['inputSha256']) or reply['status'] not in ('candidate','no_code')):
        raise WorkBlocked('reader_native_receipt_invalid')
    if 'responseContract' in request:
        validation = reply['validation']
        invalid = reply['reason']==wire.INVALID_REASON
        if (reply['responseContract']!=request['responseContract'] or
                reply.get('previousInvalid')!=request.get('previousInvalid') or
                invalid and (not isinstance(validation,str) or validation not in wire.VALIDATION_CODES) or
                not invalid and validation is not None):
            raise WorkBlocked('reader_native_receipt_invalid')
    provider = reply['provider']
    if policy and ((reply['policySha256'],reply['routeEpoch'])!=(policy,request['routeEpoch']) or
                   (provider is not None or reply['status']=='candidate') and
                   (not isinstance(provider,dict) or wire.route_receipt(provider) not in policy_routes or
                    provider.get('kind')!='reader_engineering' or
                    not all(wire.valid_uuid(provider.get(key)) for key in ('attemptId','canaryId')) or
                    provider['attemptId']==provider['canaryId'] or
                    not state.matches(SHA,provider.get('nativeResponseSha256')))):
        raise WorkBlocked(wire.PROVIDER_MISMATCH)
    if engineer and ((reply['engineer'],reply['routeEpoch'])!=(engineer,request['routeEpoch']) or
                      (provider is not None or reply['status']=='candidate') and
                      (not wire.provider_matches(provider,engineer) or
                       not all(state.matches(SHA,provider.get(key)) for key in ('route','catalogSha256')) or
                       not all(wire.valid_uuid(provider.get(key)) for key in ('attemptId','canaryId')))):
        raise WorkBlocked(wire.PROVIDER_MISMATCH)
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
        if request.get('responseContract')==wire.TRACE_RESPONSE_CONTRACT and reply['output'] is not None:
            if (not isinstance(provider,dict) or not all(wire.valid_uuid(provider.get(k)) for k in ('attemptId','canaryId')) or
                    provider['attemptId']==provider['canaryId'] or provider.get('kind')!='reader_engineering' or
                    not state.matches(SHA,provider.get('nativeResponseSha256')) or wire.digest([request['key'],evidence])!=reply['inputSha256']):
                raise WorkBlocked('reader_native_receipt_invalid')
            def citation(path,line):
                try:
                    if repo is None:return False
                    baseline=next(row for row in request['sourceIndex'] if row['path']==path)
                    raw=repo.gate.git(repo.path,'cat-file','blob',baseline['blob'])
                    if len(raw)!=baseline['byteSize']:return False
                    pages=[page for turn in reply['diagnostics'] for page in turn['pages']]
                    return wire.citation_visible(request,pages,path,line,raw)
                except (OSError,ValueError,TypeError,KeyError,StopIteration,UnicodeError,repo.gate.GateError):
                    return False
            try:
                answer=wire.parse_answer(reply['output'],request,evidence,read_citation=citation)
            except (ValueError,TypeError,KeyError):
                raise WorkBlocked('reader_native_receipt_invalid') from None
            if answer['decision']!='no_code' or answer['reason']!=reply['reason']:
                raise WorkBlocked('reader_native_receipt_invalid')
        if 'responseContract' in request and reply['reason']==wire.INVALID_REASON and (
                reply['output'] is not None or not isinstance(provider,dict) or
                not all(wire.valid_uuid(provider.get(key)) for key in ('attemptId','canaryId')) or
                provider['attemptId']==provider['canaryId'] or provider.get('kind')!='reader_engineering' or
                not state.matches(SHA,provider.get('nativeResponseSha256')) or
                wire.digest([request['key'],evidence])!=reply['inputSha256'] or not evidence):
            raise WorkBlocked('reader_native_receipt_invalid')
        if not state.matches(NAME,reply['reason']):
            raise WorkBlocked('reader_native_receipt_invalid')
        return None
    if (not isinstance(provider,dict) or not all(wire.valid_uuid(provider.get(key)) for key in ('attemptId','canaryId')) or
            not state.matches(SHA,provider.get('route')) or wire.digest([request['key'],evidence])!=reply['inputSha256']):
        raise WorkBlocked('reader_native_receipt_invalid')
    try:
        def exact_file(path,edit):
            if repo is None:raise ValueError('deferred_reader_unavailable')
            found=repo.base_file(path)
            if not found:raise ValueError('deferred_reader_unavailable')
            raw=found[1];before=edit['before'].encode();start=raw.find(before)
            if start<0 or raw.find(before,start+1)>=0:raise ValueError('deferred_reader_anchor_invalid')
            spans=[]
            for turn in reply.get('diagnostics',[]):
                for page in turn['pages']:
                    if page['kind'] in ('code','code_window','code_symbol') and page['key']==path:
                        if page['sha256']!=wire.hexsum(raw) or wire.hexsum(raw[page['start']:page['end']])!=page['pageSha256']:
                            raise ValueError('deferred_reader_page_changed')
                        spans.append((page['start'],page['end']))
            end=start
            for left,right in sorted(spans):
                if left<=end<right:end=right
            if end<start+len(before):raise ValueError('deferred_reader_not_read')
            return raw
        answer = wire.parse_answer(reply['output'],request,evidence,read_file=exact_file)
    except (TypeError,ValueError,KeyError):
        raise WorkBlocked('reader_native_receipt_invalid') from None
    if answer['decision']!='candidate':
        raise WorkBlocked('reader_native_receipt_invalid')
    return answer


def record_native(db,offer,request,now,phase,*,candidate=None,reply=None,static_gate=None):
    digest = wire.digest(reply) if reply is not None else None
    with state.transaction(db):
        found = db.execute('SELECT * FROM native_runs WHERE key=?',(request['key'],)).fetchone()
        if found is not None:
            if found['work_id']!=offer['workId'] or (digest and found['result_sha'] not in (digest,None)) or (
                    candidate and found['candidate'] not in (candidate,None)):
                raise WorkBlocked('reader_native_replay_identity_changed')
            if found['phase']==phase or phase=='prepared' and found['phase']!='not_dispatched':
                return
        if phase=='prepared' and db.execute("""SELECT 1 FROM native_runs WHERE work_id=? AND key<>?
                AND phase IN ('prepared','staged','uncertain','static_rejected') LIMIT 1""",(offer['workId'],request['key'])).fetchone():
            # A different proof/route produces a new key. The earlier request
            # has no recorded outcome, so a new provider call is unsafe.
            raise WorkBlocked('native_attempt_unconfirmed')
        db.execute('''INSERT INTO native_runs(key,work_id,phase,candidate,result_sha) VALUES(?,?,?,?,?)
            ON CONFLICT(key) DO UPDATE SET phase=excluded.phase,candidate=coalesce(excluded.candidate,native_runs.candidate),
              result_sha=coalesce(excluded.result_sha,native_runs.result_sha)''',
            (request['key'],offer['workId'],phase,candidate,digest))
        provider = reply.get('provider') if isinstance(reply,dict) else None
        details = {'requestKey':request['key'],'baseline':request['baseline'],'candidate':candidate,'resultSha256':digest,
                   'phase':phase,'attemptId':provider.get('attemptId') if isinstance(provider,dict) else None}
        if 'engineer' in request:
            details.update(engineer=request['engineer'],routeEpoch=request['routeEpoch'],
                           canaryId=provider.get('canaryId') if isinstance(provider,dict) else None)
        if 'policySha256' in request:
            details.update(policySha256=request['policySha256'],routeEpoch=request['routeEpoch'],
                           route=wire.route_receipt(provider) if isinstance(provider,dict) and
                           wire.valid_route_receipt(wire.route_receipt(provider)) else None,
                           canaryId=provider.get('canaryId') if isinstance(provider,dict) and
                           wire.valid_uuid(provider.get('canaryId')) else None)
        if 'responseContract' in request:
            details.update(responseContract=request['responseContract'],
                           previousInvalid=request.get('previousInvalid'),
                           validation=reply.get('validation') if isinstance(reply,dict) and isinstance(reply.get('validation'),str)
                           and reply['validation'] in wire.VALIDATION_CODES else None,
                           nativeResponseSha256=provider.get('nativeResponseSha256') if isinstance(provider,dict)
                           and state.matches(SHA,provider.get('nativeResponseSha256')) else None)
        if request.get('accessProfile')==wire.EXTENDED_PROFILE and isinstance(reply,dict):
            details['diagnostics']=reply.get('diagnostics',[])
            if (phase=='no_code' and request.get('responseContract')==wire.TRACE_RESPONSE_CONTRACT and
                    isinstance(reply.get('output'),dict) and reply['output'].get('decision')=='no_code'):
                details['modelDiagnosis']={'status':'unreviewed','proposed':reply['output']['diagnosis']}
        if phase=='static_rejected' and static_gate is not None:
            details['staticGate']=static_gate
        if phase=='uncertain' and isinstance(reply,dict) and 'uncertainCalls' in reply and wire.valid_uncertain_calls(reply['uncertainCalls']):
            details['uncertainCalls'] = reply['uncertainCalls']
        state.event(db,offer['workId'],now,'native_'+phase,details)


def finish_no_code(db,ledger,repo,offer,work,reason,route_epoch,*,diagnosis=None):
    kind = state.NATIVE_PREREQUISITES.get(reason)
    if kind=='evidence':
        basis,_ = evidence_basis(ledger,offer['observation'])
    elif kind=='baseline':
        basis = wire.digest(repo.baseline)
    else:
        basis = route_epoch
    extras = {'nativePrerequisite':{'kind':kind,'basis':basis}} if kind and basis else {}
    result = state.submit(db,ledger,{**work,'outcome':'no_code','reason':reason,**extras},int(time.time()))
    if reason=='outside_reader_scope' and getattr(repo,'access_profile',None)==wire.EXTENDED_PROFILE:
        seen=offer['observation']
        with state.transaction(db):
            if not db.execute("SELECT 1 FROM events WHERE work_id=? AND kind='external_engineering_proposal'",(offer['workId'],)).fetchone():
                state.event(db,offer['workId'],int(time.time()),'external_engineering_proposal',{
                    'contract':'rockingest.external-engineering-proposal.v1','baseline':repo.baseline,
                    'holdKey':seen['holdKey'],'sourceId':seen['sourceId'],'editionId':seen['editionId'],
                    'originalSha256':seen['originalSha256'],'section':seen['section'],'itemKey':seen['itemKey'],
                    'code':seen['issue']['code'],'sourceEvidence':[wire.reference_id(ref) for ref in evidence_refs(ledger,seen)],
                    'writeAuthorized':False,**({'modelDiagnosis':{'status':'unreviewed','proposed':diagnosis}} if diagnosis else {})})
    # A v1 request may finish after initial migration. Revisit the cursor
    # once; v2 refusals already have a responseContract and never reopen.
    if reason==wire.INVALID_REASON:
        with state.transaction(db):
            if db.execute("SELECT 1 FROM native_runs WHERE work_id=? AND phase='no_code'",(offer['workId'],)).fetchone():
                db.execute("DELETE FROM native_recovery_scans WHERE kind='response_contract'")
    return result


def current_request(db,ledger,repo,scopes,offer,route_epoch,engineer=None,*,policy_sha256=None):
    legacy = make_request(repo.gate,ledger,repo,scopes,offer,route_epoch,engineer,policy_sha256=policy_sha256)
    if getattr(repo,'access_profile',None)==wire.EXTENDED_PROFILE:
        previous=db.execute('SELECT key FROM native_runs WHERE work_id=?',(offer['workId'],)).fetchall()
        if any(row['key']!=legacy['key'] for row in previous):
            raise WorkBlocked('native_attempt_unconfirmed')
        return legacy
    recovery = db.execute('SELECT * FROM native_response_recoveries WHERE work_id=?',(offer['workId'],)).fetchone()
    existing = db.execute('SELECT phase FROM native_runs WHERE key=?',(legacy['key'],)).fetchone()
    if existing is not None and recovery is None:
        # Complete an exact pre-upgrade in-flight replay without changing
        # its key/schema. A changed identity remains protected by the journal.
        request = legacy
    else:
        request = {**legacy,'responseContract':wire.RESPONSE_CONTRACT}
        if recovery:
            request['previousInvalid']={'key':recovery['previous_key'],'resultSha256':recovery['result_sha']}
        request['key']=wire.request_key(request)
        wire.parse_request(repo.gate,request)
    # A crash after recording a settled broker receipt but before submitting
    # the work result must replay the identical key, never silently charge a
    # changed request. Prior completed prerequisites still have a no_code event.
    last = db.execute("""SELECT kind,details FROM events WHERE work_id=? AND
         kind IN ('native_no_code','native_invalid_receipt','native_uncertain','native_static_rejected','no_code','candidate')
         ORDER BY sequence DESC LIMIT 1""",(offer['workId'],)).fetchone()
    if last and last['kind'].startswith('native_') and json.loads(last['details']).get('requestKey')!=request['key']:
        raise WorkBlocked('native_attempt_unconfirmed')
    return request


def consume(db,ledger,repo,scopes,broker,worker,lease,paused,*,route_epoch=None,route_ready=True,engineer=None,
            policy_sha256=None,policy_routes=()):
    if paused():
        return None
    now = int(time.time())
    recover_scope(db,scopes,now)
    for kind in ('evidence','baseline','routing'):
        recover_prerequisite(db,ledger,repo,kind,route_epoch if route_ready else None,now)
    if not route_ready:
        return None
    if getattr(repo,'access_profile',None)!=wire.EXTENDED_PROFILE:
        recover_response_contract(db,ledger,repo,scopes,now)
    offer = state.claim(db,ledger,worker,int(time.time()),lease)
    if not offer:
        return None
    work = {key:offer[key] for key in WORK_FIELDS}
    request, reply = None,None
    try:
        request = current_request(db,ledger,repo,scopes,offer,route_epoch,engineer,policy_sha256=policy_sha256)
        record_native(db,offer,request,int(time.time()),'prepared')
        if paused():
            return None
        reply = broker.propose(request)
        try:
            answer = confirmed_reply(reply,request,policy_routes=policy_routes,repo=repo)
        except WorkBlocked:
            if engineer or policy_sha256:
                record_native(db,offer,request,int(time.time()),'invalid_receipt',reply=reply)
            raise
        if paused():
            return None
        if answer is None:
            reason = reply['reason']
            phase = ('uncertain' if reason=='native_attempt_unconfirmed' else
                     'prerequisite' if reason in state.NATIVE_PREREQUISITES else 'no_code')
            record_native(db,offer,request,int(time.time()),phase,reply=reply)
            if phase=='no_code' and request.get('responseContract')==wire.TRACE_RESPONSE_CONTRACT and isinstance(reply.get('output'),dict):
                return finish_no_code(db,ledger,repo,offer,work,reason,route_epoch,diagnosis=reply['output']['diagnosis'])
            raise WorkBlocked(reply['reason'])
        candidate = repo.stage(request,answer,offer['observation']['firstSeen'])
        changes,affected = declaration(request,answer,candidate)
        state.declared_targets(db,ledger,offer['workId'],changes,affected)
        record_native(db,offer,request,int(time.time()),'staged',candidate=candidate,reply=reply)
        if paused():
            return None
        repo.stage_ref(offer['workId'],candidate)
        return state.submit(db,ledger,{**work,'outcome':'candidate','changes':changes,'affected':affected},int(time.time()))
    except PreDispatchRefusal as error:
        record_native(db,offer,request,int(time.time()),'not_dispatched')
        if paused():
            return None
        if str(error)=='reader_engineering_source_feed_temporarily_unavailable':
            wait = db.execute('SELECT attempts FROM work_wait WHERE work_id=?',(offer['workId'],)).fetchone()
            if wait is not None and wait['attempts']>=MAX_TRANSIENT_EVIDENCE_WAITS:
                return finish_no_code(db,ledger,repo,offer,work,'scoped_source_evidence_unavailable',route_epoch)
        return state.defer(db,offer,int(time.time()),str(error))
    except StaticGateBlocked as error:
        # No new native reservation or candidate ref. Retain the exact
        # original settled response digest and actual verifier refusal.
        record_native(db,offer,request,int(time.time()),'static_rejected',candidate=error.candidate,reply=reply,static_gate=error.proof)
        if paused():return None
        return finish_no_code(db,ledger,repo,offer,work,str(error),route_epoch)
    except WorkBlocked as error:
        if paused():
            return None
        return finish_no_code(db,ledger,repo,offer,work,str(error),route_epoch)


def read_engineer_pin(gate,path,*,policy=False):
    try:
        pin = path.absolute()
        info = pin.lstat()
        if pin!=pin.resolve(strict=True) or info.st_uid not in (0,os.geteuid()) or info.st_mode & 0o022:
            raise ValueError
        value = gate.json_bytes(gate.file_bytes(pin,4096))
        if policy:
            if state.fields(value,'policySha256') and state.matches(SHA,value['policySha256']):
                return value['policySha256']
        elif wire.valid_engineer(value):
            return value
    except (OSError,ValueError,TypeError,gate.GateError):
        pass
    raise WorkBlocked('reader_engineering_campaign_pin_invalid')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--enable',action='store_true')
    parser.add_argument('--pause-file',type=Path)
    parser.add_argument('--state',type=Path)
    parser.add_argument('--ledger',type=Path)
    parser.add_argument('--scope-file',type=Path)
    parser.add_argument('--git-dir',type=Path)
    parser.add_argument('--baseline')
    parser.add_argument('--access-profile',choices=[wire.EXTENDED_PROFILE])
    parser.add_argument('--read-code',help='Read exact pinned source by path; no provider or work claim')
    parser.add_argument('--list-code',action='store_true')
    parser.add_argument('--gate',type=Path)
    parser.add_argument('--gate-sha256')
    parser.add_argument('--broker-origin')
    parser.add_argument('--broker-token-file',type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--engineer-pin',type=Path)
    mode.add_argument('--policy-pin',type=Path)
    mode.add_argument('--generic-routing',action='store_true')
    parser.add_argument('--worker',default='native-reader-engineer')
    parser.add_argument('--lease-seconds',type=bounded(120,3600),default=2400)
    parser.add_argument('--request-seconds',type=bounded(15,2000),default=1900)
    parser.add_argument('--poll-seconds',type=bounded(30,3600),default=60)
    parser.add_argument('--once',action='store_true')
    args = parser.parse_args()
    if args.read_code is not None or args.list_code:
        if not all((args.access_profile,args.git_dir,args.baseline,args.gate,args.gate_sha256)) or args.read_code is not None and args.list_code:
            parser.error('pinned baseline, gate and expanded read profile required')
        gate=wire.gate_module(args.gate,args.gate_sha256)
        repo=CandidateRepo(args.git_dir,args.baseline,gate,args.git_dir.parent,access_profile=args.access_profile)
        print(packed(repo.read_code(args.read_code) if args.read_code is not None else repo.source_index(mode='trace-v1')))
        return
    if not args.enable or args.pause_file is None:
        print(packed({'status':'reader_engineering_consumer_disabled'}))
        return
    if args.engineer_pin is None and args.policy_pin is None and not args.generic_routing:
        parser.error('select --engineer-pin, --policy-pin or --generic-routing')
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
        engineer = read_engineer_pin(gate,args.engineer_pin) if args.engineer_pin is not None else None
        policy_sha256 = read_engineer_pin(gate,args.policy_pin,policy=True) if args.policy_pin is not None else None
        scopes = ScopeSource(args.scope_file,gate)
        repo = CandidateRepo(args.git_dir,args.baseline,gate,args.state.absolute().parent,access_profile=args.access_profile)
        broker = Broker(args.broker_origin,args.broker_token_file,args.request_seconds,gate,engineer,
                        policy_sha256=policy_sha256)
        with args.state.with_name(args.state.name+'.native.lock').open('ab') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            with closing(state.writable(args.state)) as db, closing(state.readonly(args.ledger)) as ledger:
                db.executescript(JOURNAL)
                previous,delay = None,args.poll_seconds
                while not stop.is_set():
                    paused = lambda: stop.is_set() or args.pause_file.exists()
                    try:
                        current_scopes = {} if paused() else scopes.current()
                        if not paused():
                            recover_scope(db,current_scopes,int(time.time()))
                        current_routes = {'routeEpoch':None,'routeCount':0} if paused() else broker.routes()
                        result = consume(db,ledger,repo,current_scopes,broker,args.worker,args.lease_seconds,paused,
                            route_epoch=current_routes['routeEpoch'],route_ready=bool(current_routes['routeCount']),
                            engineer=engineer,policy_sha256=policy_sha256,policy_routes=current_routes.get('routes',()))
                        status = {'status':'reader_engineering_consumer_paused' if paused() else 'idle'}
                        if not paused() and not current_routes['routeCount']:
                            status = {'status':current_routes.get('reason') or 'reader_engineering_commissioned_route_unavailable'}
                        if result:
                            status = {key:result[key] for key in ('workId','outcome','reviewStatus')}
                            if result.get('reason'):
                                status['reason'] = result['reason']
                        delay = args.poll_seconds
                    except (BrokerUnavailable,state.EngineeringError) as error:
                        status = {'status':str(error)}
                        delay = max(args.poll_seconds,min(delay*2,600))
                    alarm = state.uncertain_alarm(db)
                    if alarm['active']:
                        status['uncertainNativeAlarm'] = alarm
                    if engineer:
                        status['engineer'] = engineer
                    if policy_sha256:
                        status['policySha256'] = policy_sha256
                    if args.once or packed(status)!=previous:
                        previous = packed(status)
                        print(previous,flush=True)
                    if args.once:
                        return
                    stop.wait(delay)
    except WorkBlocked as error:
        print(packed({'error':str(error)}),file=sys.stderr)
        raise SystemExit(2) from None
    except (ValueError,TypeError,KeyError,AttributeError,OSError,sqlite3.Error,subprocess.SubprocessError):
        print(packed({'error':'reader_engineering_consumer_state_unavailable'}),file=sys.stderr)
        raise SystemExit(2) from None


if __name__=='__main__':
    main()
