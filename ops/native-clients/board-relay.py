#!/usr/bin/env python3
"""Durable Strongsidecar->Fedora agent board relay; no account credentials."""
import argparse,datetime,fcntl,hashlib,json,os,re,sqlite3,stat,subprocess,tempfile,time,uuid
from pathlib import Path
UTC=datetime.timezone.utc
ROOT=Path('/var/lib/topomare/rockingest/native-client-update/board-relay')
REMOTE='/opt/topomare/rockingest/direct-current/ops/native-clients/board-relay.py'
HEX=re.compile('[a-f0-9]{64}\\Z')
UUID=re.compile('[a-f0-9]{32}\\Z')
CONTRACT='rockingest.native-client-board-lease.v1'
REQUEST='rockingest.native-client-board-request.v1'
OBSERVATION='rockingest.native-client-workstation-observation.v1'
MARKER='native-client-daily-lease='
REQUEST_TTL=75
HEARTBEAT_TTL=45*60
MAX_REQUEST=16384
MAX_RECEIPT=131072

def need(ok,why):
    if not ok:raise ValueError(why)
def now():return datetime.datetime.now(UTC)
def iso(t):return t.isoformat()
def parse(t):
    z=datetime.datetime.fromisoformat(t.replace('Z','+00:00'));need(z.tzinfo is not None,'timezone_required');return z
def sha(v):return hashlib.sha256(v).hexdigest()
def canonical(x):return (json.dumps(x,sort_keys=True,separators=(',',':'))+'\n').encode()
def read_direct(p,limit,uid=None):
    p=Path(p);s=p.lstat();need(p.resolve()==p and stat.S_ISREG(s.st_mode) and s.st_nlink==1 and s.st_size<=limit and not s.st_mode&0o022 and (uid is None or s.st_uid==uid),'relay_file_not_owned_regular')
    with p.open('rb') as f:
        info=os.fstat(f.fileno());need((info.st_dev,info.st_ino)==(s.st_dev,s.st_ino),'relay_file_changed')
        raw=f.read(limit+1);need(len(raw)<=limit,'relay_file_too_large');return raw
def private_dir(p,uid):
    p.mkdir(parents=True,mode=0o700,exist_ok=True)
    s=p.lstat();need(p.resolve()==p and stat.S_ISDIR(s.st_mode) and s.st_uid==uid and stat.S_IMODE(s.st_mode)==0o700,'relay_private_directory_unowned')
def write_new(p,v):
    with p.open('xb') as f:f.write(canonical(v));f.flush();os.fsync(f.fileno())
def atomic(p,raw,mode):
    fd,tmp=tempfile.mkstemp(prefix='.native-client-board-',dir=p.parent)
    try:
        os.fchmod(fd,mode)
        with os.fdopen(fd,'wb') as f:f.write(raw);f.flush();os.fsync(f.fileno())
        os.replace(tmp,p)
        d=os.open(p.parent,os.O_DIRECTORY)
        try:os.fsync(d)
        finally:os.close(d)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
def validate_request(v,clock=None):
    clock=clock or now()
    need(v['contract']==REQUEST and UUID.fullmatch(v['requestId']) and HEX.fullmatch(v['attemptId']) and v['operation'] in ('acquire','heartbeat','release','observe'),'relay_request_identity_invalid')
    keys={'contract','requestId','attemptId','operation','createdAt','expiresAt','expectedEnd','outcome'}
    need(set(v)==keys,'relay_request_unexpected_fields')
    created,expires=(parse(v[k]) for k in ('createdAt','expiresAt'))
    need(0<(expires-created).total_seconds()<=REQUEST_TTL and (created-clock).total_seconds()<=5,'relay_request_time_invalid')
    if v['operation']=='acquire':
        x=parse(v['expectedEnd']);need(v['outcome'] is None and created<x<=created+datetime.timedelta(hours=48),'relay_expected_end_invalid')
    elif v['operation']=='release':
        need(v['expectedEnd'] is None and v['outcome'] in ('completed','blocked'),'relay_outcome_invalid')
    else:need(v['expectedEnd'] is None and v['outcome'] is None,'relay_request_extra_argument')
    return expires
def make_request(attempt,op,expected=None,outcome=None,clock=None):
    clock=clock or now()
    v={'contract':REQUEST,'requestId':uuid.uuid4().hex,'attemptId':attempt,'operation':op,'createdAt':iso(clock),'expiresAt':iso(clock+datetime.timedelta(seconds=REQUEST_TTL)),'expectedEnd':expected,'outcome':outcome}
    validate_request(v,clock);return v
def receipt(v,state,line=None,reason=None,deadline=None,observation=None,clock=None):
    t=clock or now()
    return {'contract':CONTRACT,'requestId':v['requestId'],'attemptId':v['attemptId'],'operation':v['operation'],'state':state,'boardLineSha256':sha(line.encode()) if line else None,'observedAt':iso(t),'deadlineAt':iso(deadline) if deadline else None,'reason':reason,'observation':observation}
def validate_receipt(a,v):
    need(set(a)=={'contract','requestId','attemptId','operation','state','boardLineSha256','observedAt','deadlineAt','reason','observation'} and a['contract']==CONTRACT and all(a[k]==v[k] for k in ('requestId','attemptId','operation')),'relay_ack_wrong_request')
    t=parse(a['observedAt']);need(parse(v['createdAt'])-datetime.timedelta(seconds=5)<=t<=parse(v['expiresAt'])+datetime.timedelta(seconds=5),'relay_ack_time_invalid')
    state=a['state'];allowed={'acquire':{'acquired','blocked'},'heartbeat':{'acquired','blocked'},'release':{'released','blocked'},'observe':{'observed','blocked'}}
    need(state in allowed[v['operation']],'relay_ack_state_invalid')
    if state=='acquired':
        need(isinstance(a['boardLineSha256'],str) and HEX.fullmatch(a['boardLineSha256']) and a['reason'] is None and a['observation'] is None,'relay_claim_not_bound')
        deadline=parse(a['deadlineAt']);need(t<deadline<=t+datetime.timedelta(seconds=HEARTBEAT_TTL),'relay_ack_deadline_invalid')
    elif state=='released':need(isinstance(a['boardLineSha256'],str) and HEX.fullmatch(a['boardLineSha256']) and a['deadlineAt'] is None and a['reason'] is None and a['observation'] is None,'relay_release_not_bound')
    elif state=='observed':
        o=a['observation'];need(a['boardLineSha256'] is None and a['deadlineAt'] is None and a['reason'] is None and o['contract']==OBSERVATION and HEX.fullmatch(o['boardSha256']) and o['host']=='fedora' and o['accountIdentityBinding']=='not_proven' and type(o['conflicts']) is int and 0<=o['conflicts']<=1024 and set(o['providers'])=={'openai','anthropic','google','xai'},'relay_observation_invalid')
        commands={'openai':'codex','anthropic':'claude','google':'gemini','xai':'grok'}
        visibility={'catalog_not_probed','client_not_installed','version_probe_unavailable','fresh_local_model_cache','stale_or_client_mismatched_cache','model_cache_unavailable'}
        for name,x in o['providers'].items():
            need(set(x)<={'command','reportedVersion','installed','visibility','executableBytes','executableMtimeNs','installedLocation','catalogSha256','fetchedAt','cacheClientVersion','identityConfidence','models'} and isinstance(x.get('models'),list) and len(x['models'])<=128,'relay_observation_provider_fields_invalid')
            need(x['command']==commands[name] and type(x['installed']) is bool and x['visibility'] in visibility and x['identityConfidence'] in ('unknown','cache_declared_unverified') and (x['reportedVersion'] is None or re.fullmatch(r'\d+\.\d+\.\d+',x['reportedVersion'])),'relay_observation_provider_identity_invalid')
            if 'catalogSha256' in x:
                need(name=='openai' and HEX.fullmatch(x['catalogSha256']) and re.fullmatch(r'\d+\.\d+\.\d+',x['cacheClientVersion']),'relay_observation_cache_identity_invalid');parse(x['fetchedAt'])
            need(all(set(m)=={'model','reasoningEfforts'} and re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}',m['model']) and isinstance(m['reasoningEfforts'],list) and len(m['reasoningEfforts'])<=12 and all(re.fullmatch(r'[a-zA-Z0-9_-]{1,40}',s) for s in m['reasoningEfforts']) for m in x['models']),'relay_observation_model_fields_invalid')
    else:need(isinstance(a['reason'],str) and re.fullmatch('[a-z0-9_]{1,80}',a['reason']) and a['deadlineAt'] is None and a['observation'] is None and (a['boardLineSha256'] is None or isinstance(a['boardLineSha256'],str) and HEX.fullmatch(a['boardLineSha256'])),'relay_refusal_invalid')
    return a
class Queue:
    def __init__(self,root,uid=0):
        private_dir(root,uid);self.root=root
        p=root/'queue.sqlite'
        if p.exists():
            meta=p.lstat();need(p.resolve()==p and stat.S_ISREG(meta.st_mode) and meta.st_uid==uid and meta.st_nlink==1 and stat.S_IMODE(meta.st_mode)==0o600 and meta.st_size<=64*1024*1024,'relay_queue_not_private')
        self.db=sqlite3.connect(p,timeout=5,isolation_level=None)
        p.chmod(0o600)
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.execute('CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY,attempt TEXT NOT NULL,op TEXT NOT NULL,created TEXT NOT NULL,expires TEXT NOT NULL,request BLOB NOT NULL,ack BLOB,timeout BLOB)')
        columns={r[1] for r in self.db.execute('PRAGMA table_info(events)')}
        if 'timeout' not in columns:self.db.execute('ALTER TABLE events ADD COLUMN timeout BLOB')
        self.db.execute('CREATE INDEX IF NOT EXISTS events_due_v2 ON events(created) WHERE ack IS NULL AND timeout IS NULL')
        self.db.execute('CREATE INDEX IF NOT EXISTS events_attempt ON events(attempt,op,created)')
    def submit(self,v):
        validate_request(v);self.db.execute('BEGIN IMMEDIATE')
        try:
            # If an earlier request is still live, wait for its exact durable
            # acknowledgement rather than double claiming a board operation.
            row=self.db.execute('SELECT request FROM events WHERE attempt=? AND op=? AND ack IS NULL AND timeout IS NULL AND expires>? ORDER BY created DESC LIMIT 1',(v['attemptId'],v['operation'],iso(now()))).fetchone()
            if row:
                old=json.loads(row[0]);need(old['expectedEnd']==v['expectedEnd'] and old['outcome']==v['outcome'],'relay_conflicting_pending_request');v=old
            else:self.db.execute('INSERT INTO events(id,attempt,op,created,expires,request,ack,timeout) VALUES(?,?,?,?,?,?,NULL,NULL)',(v['requestId'],v['attemptId'],v['operation'],v['createdAt'],v['expiresAt'],canonical(v)))
            self.db.execute('COMMIT');return v
        except BaseException:self.db.execute('ROLLBACK');raise
    def pull(self):
        # Expired requests are never processed by the workstation after the
        # requesting operator has left its bounded wait. Keep journal custody.
        row=self.db.execute('SELECT request FROM events WHERE ack IS NULL AND timeout IS NULL AND expires>? ORDER BY created LIMIT 1',(iso(now()),)).fetchone()
        return json.loads(row[0]) if row else None
    def acknowledge(self,a):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            row=self.db.execute('SELECT request,ack FROM events WHERE id=?',(a.get('requestId'),)).fetchone()
            need(row is not None,'relay_ack_unknown_request');v=json.loads(row[0]);validate_receipt(a,v)
            if row[1] is not None:need(row[1]==canonical(a),'relay_ack_conflict')
            else:self.db.execute('UPDATE events SET ack=? WHERE id=?',(canonical(a),a['requestId']))
            self.db.execute('COMMIT')
        except BaseException:self.db.execute('ROLLBACK');raise
    def get(self,v):
        row=self.db.execute('SELECT ack FROM events WHERE id=?',(v['requestId'],)).fetchone()
        return json.loads(row[0]) if row and row[0] is not None else None
    def timed_out(self,v):
        value=receipt(v,'blocked',reason='fedora_board_ack_unavailable')
        self.db.execute('BEGIN IMMEDIATE')
        try:
            row=self.db.execute('SELECT ack,timeout FROM events WHERE id=?',(v['requestId'],)).fetchone()
            need(row is not None,'relay_timeout_unknown_request')
            if row[0] is not None:value=json.loads(row[0])
            elif row[1] is not None:value=json.loads(row[1])
            else:self.db.execute('UPDATE events SET timeout=? WHERE id=?',(canonical(value),v['requestId']))
            self.db.execute('COMMIT');return value
        except BaseException:self.db.execute('ROLLBACK');raise
def active_bounds(lines):
    indices=[i for i,x in enumerate(lines) if x=='## Active'];need(len(indices)==1,'board_active_section_invalid')
    a=indices[0];b=next((i for i in range(a+1,len(lines)) if lines[i].startswith('## ')),len(lines))
    d=[i for i,x in enumerate(lines) if x=='## Done'];need(len(d)==1 and d[0]>=b,'board_done_section_invalid')
    return a,b,d[0]
def active_entries(lines):
    a,b,_=active_bounds(lines)
    content=[x for x in lines[a+1:b] if x.strip()]
    need(all(x.startswith('- ') for x in content),'board_active_noncanonical')
    return content
def own_line(line,attempt):return MARKER+attempt+' ' in line and line.count(MARKER)==1
def validate_board_line(line,attempt):
    pattern=r'- \d{4}-\d{2}-\d{2} \d{2}:\d{2}Z \| Rockingest native client updater \| Strongsidecar exclusive guarded maintenance; WABP priority; '+MARKER+attempt+r' expected-end=([^ ]+)'
    match=re.fullmatch(pattern,line);need(match is not None,'owned_board_line_changed')
    return parse(match.group(1))
def safe_local(line):
    # Explicitly documented local-only work may coexist. Ambiguous or any
    # WABP release/host-lane ownership never becomes implicit permission.
    low=line.casefold()
    explicit=any(x in low for x in ('local-only','local only','no host activity','no strongsidecar activity','no host operations','no host or production activity'))
    hazardous=any(x in low for x in ('owns the sole','exclusive slot','owns single','owns the single','heavy lane','heavy slot','strongsidecar heavy','host lane','strongsidecar release','wabp release','wabp rollout','shared main','merging main','push main','merge to main','registry build','production release'))
    # A line explicitly handing the slot back is still ambiguous to the relay
    # unless its author removes it; no automatic stale-line inference.
    return explicit and not hazardous and MARKER not in low
def conflicts(lines,attempt):
    return [line for line in active_entries(lines) if not own_line(line,attempt) and not safe_local(line)]
def board_state(board):
    raw=read_direct(board,2*1024*1024,os.getuid());need(raw.endswith(b'\n'),'board_not_complete')
    return raw,raw.decode('utf-8').splitlines()
def edit_board(v,board,lock,clock=None):
    fixed=clock is not None;clock=clock or now();expires=validate_request(v,clock)
    if clock>=expires:return receipt(v,'blocked',reason='relay_request_expired',clock=clock)
    fd=os.open(lock,os.O_RDWR|os.O_CLOEXEC|os.O_NOFOLLOW)
    try:
        s=os.fstat(fd);need(stat.S_ISREG(s.st_mode) and s.st_uid==os.getuid(),'board_lock_unowned')
        while True:
            try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB);break
            except BlockingIOError:
                if fixed or now()>=expires:return receipt(v,'blocked',reason='board_lock_busy',clock=clock if fixed else now())
                time.sleep(.1)
        if not fixed:clock=now()
        if clock>=expires:return receipt(v,'blocked',reason='relay_request_expired',clock=clock)
        raw,lines=board_state(board);a,b,d=active_bounds(lines);owned=[line for line in active_entries(lines) if own_line(line,v['attemptId'])]
        need(len(owned)<=1,'board_duplicate_owned_line')
        existing=owned[0] if owned else None
        if v['operation']=='observe':
            board_sha,count=sha(raw),len(conflicts(lines,v['attemptId']))
            # Never make CLI/cache probes while holding the shared board flock.
            fcntl.flock(fd,fcntl.LOCK_UN)
            ob=observe_host(board_sha,count,clock)
            t=clock if fixed else now()
            if t>=expires:return receipt(v,'blocked',reason='relay_observation_expired',clock=t)
            return receipt(v,'observed',observation=ob,clock=t)
        if v['operation']=='release':
            done=[line for line in lines[d+1:] if own_line(line,v['attemptId'])]
            if existing:
                validate_board_line(existing,v['attemptId'])
                line=existing+' | outcome='+v['outcome']+' at '+iso(clock)
                lines.remove(existing);_,_,d=active_bounds(lines);lines.insert(d+1,line)
                atomic(board,('\n'.join(lines)+'\n').encode(),stat.S_IMODE(board.stat().st_mode))
                return receipt(v,'released',line=line,clock=clock)
            if len(done)==1 and ('| outcome='+v['outcome']+' at ') in done[0]:return receipt(v,'released',line=done[0],clock=clock)
            return receipt(v,'blocked',reason='board_lease_absent_or_outcome_changed',clock=clock)
        other=conflicts(lines,v['attemptId'])
        if other:return receipt(v,'blocked',line=existing,reason='shared_board_conflict',clock=clock)
        if v['operation']=='heartbeat' and not existing:return receipt(v,'blocked',reason='board_lease_missing',clock=clock)
        if existing:
            end=validate_board_line(existing,v['attemptId'])
            if v['operation']=='acquire':need(parse(v['expectedEnd'])==end,'board_lease_end_changed')
        else:
            end=parse(v['expectedEnd'])
            existing='- '+clock.strftime('%Y-%m-%d %H:%MZ')+' | Rockingest native client updater | Strongsidecar exclusive guarded maintenance; WABP priority; '+MARKER+v['attemptId']+' expected-end='+iso(end)
            lines.insert(a+1,existing);atomic(board,('\n'.join(lines)+'\n').encode(),stat.S_IMODE(board.stat().st_mode))
        deadline=min(end,clock+datetime.timedelta(seconds=HEARTBEAT_TTL))
        if deadline<=clock:return receipt(v,'blocked',line=existing,reason='board_lease_deadline_expired',clock=clock)
        return receipt(v,'acquired',line=existing,deadline=deadline,clock=clock)
    finally:os.close(fd)

def installed_client(home,command):
    known=[home/'.local/bin'/command]
    if command=='grok':known.append(home/'.grok/bin/grok')
    known += [Path('/usr/local/bin')/command,Path('/usr/bin')/command]
    for path in known:
        if path.is_file() and os.access(path,os.X_OK):return path
    return None
def client_version(home,provider,command):
    path=installed_client(home,command)
    result={'command':command,'reportedVersion':None,'installed':path is not None,'visibility':'catalog_not_probed'}
    if path is None:return {**result,'visibility':'client_not_installed'}
    try:
        executable=path.resolve(strict=True);s=executable.stat();need(stat.S_ISREG(s.st_mode),'host_client_not_regular')
        with tempfile.TemporaryDirectory(prefix='native-client-version-') as scratch:
            env={'HOME':scratch,'PATH':str(home/'.local/bin')+':/usr/local/bin:/usr/bin:/bin','LANG':'C.UTF-8','TERM':'dumb','CODEX_HOME':scratch+'/.codex','GROK_HOME':scratch+'/.grok'}
            response=subprocess.run([str(path),'--version'],env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=8)
        after=executable.stat();need(path.resolve()==executable and (s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns)==(after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns),'host_client_changed_during_probe')
        need(response.returncode==0 and len(response.stdout)<=4096,'host_client_version_unavailable')
        displayed=response.stdout.decode().strip()
        matches=re.findall(r'(?<![\w.])(\d+\.\d+\.\d+)(?![\w.])',displayed);need(len(set(matches))==1,'host_client_version_unrecognized')
        return {**result,'reportedVersion':matches[0],'executableBytes':s.st_size,'executableMtimeNs':s.st_mtime_ns,'installedLocation':'user' if path.is_relative_to(home) else 'system'}
    except (OSError,ValueError,subprocess.TimeoutExpired,UnicodeError):
        return {**result,'visibility':'version_probe_unavailable'}
def codex_cache(home,version,clock):
    p=home/'.codex/models_cache.json'
    try:
        raw=read_direct(p,2*1024*1024,os.getuid());x=json.loads(raw)
        fetched=parse(x['fetched_at']);age=(clock-fetched).total_seconds()
        need(isinstance(x['models'],list) and len(x['models'])<=128 and isinstance(x['client_version'],str),'model_cache_shape_invalid')
        models=[]
        for m in x['models']:
            if m.get('visibility')!='list':continue
            name=m['slug'];need(re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}',name),'model_cache_slug_invalid')
            levels=[level['effort'] for level in m.get('supported_reasoning_levels',[])]
            need(len(levels)<=12 and len(set(levels))==len(levels) and all(re.fullmatch(r'[a-zA-Z0-9_-]{1,40}',s) for s in levels),'model_cache_reasoning_invalid')
            models.append({'model':name,'reasoningEfforts':levels})
        need(len({m['model'] for m in models})==len(models),'model_cache_model_duplicate')
        fresh=-60<=age<=86400 and x['client_version']==version
        return {'visibility':'fresh_local_model_cache' if fresh else 'stale_or_client_mismatched_cache','catalogSha256':sha(raw),'fetchedAt':x['fetched_at'],'cacheClientVersion':x['client_version'],'identityConfidence':'cache_declared_unverified' if isinstance(x.get('identity'),str) and x['identity'] else 'unknown','models':models if fresh else []}
    except (OSError,ValueError,KeyError,TypeError):
        return {'visibility':'model_cache_unavailable','identityConfidence':'unknown','models':[]}
def observe_host(board_sha,count,clock=None):
    clock=clock or now();home=Path.home()
    providers={}
    for provider,command in (('openai','codex'),('anthropic','claude'),('google','gemini'),('xai','grok')):
        info=client_version(home,provider,command)
        if provider=='openai' and info['reportedVersion']:
            info.update(codex_cache(home,info['reportedVersion'],clock))
        else:info.update({'identityConfidence':'unknown','models':[]})
        providers[provider]=info
    return {'contract':OBSERVATION,'host':'fedora','observedAt':iso(clock),'boardSha256':board_sha,'conflicts':count,'providers':providers,'accountIdentityBinding':'not_proven'}
def ssh(action,body=None):
    need(action in ('pull','ack'),'relay_remote_action_invalid')
    p=subprocess.run(['ssh','-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','-o','ConnectTimeout=5','-o','ServerAliveInterval=5','-o','ServerAliveCountMax=2','strongsidecar','sudo','-n','python3','-B',REMOTE,action],input=body,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=20)
    need(p.returncode==0 and len(p.stdout)<=MAX_RECEIPT,'relay_ssh_unavailable')
    return json.loads(p.stdout)
def workstation_once(folder=None,board=None,lock=None):
    folder=folder or Path.home()/'.local/state/topomare-native-client-relay'
    board=board or Path.home()/'agent-guidelines/agent-board.md'
    lock=lock or Path.home()/'agent-guidelines/.agent-board.lock'
    private_dir(folder,os.getuid())
    packet=ssh('pull')
    need(packet['contract']==REQUEST and 'request' in packet,'relay_pull_contract_invalid')
    v=packet['request']
    if v is None:return False
    validate_request(v);event=folder/(v['requestId']+'.json')
    if event.exists():
        saved=json.loads(read_direct(event,MAX_RECEIPT,os.getuid()));need(saved['request']==v,'workstation_receipt_request_changed')
        a=saved['receipt'];validate_receipt(a,v)
    else:
        try:a=edit_board(v,board,lock)
        except (OSError,ValueError,KeyError,TypeError) as err:
            code=str(err);code=code if re.fullmatch('[a-z0-9_]{1,80}',code) else 'workstation_board_unavailable'
            a=receipt(v,'blocked',reason=code)
        validate_receipt(a,v)
        write_new(event,{'request':v,'receipt':a})
    ack=ssh('ack',canonical(a));need(ack=={'acknowledged':True,'requestId':v['requestId']},'relay_ack_delivery_unconfirmed')
    return True
def request_wait(queue,v):
    current=queue.submit(v);deadline=parse(current['expiresAt'])
    while True:
        a=queue.get(current)
        if a is not None:return a
        if now()>=deadline:
            return queue.timed_out(current)
        time.sleep(1)
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=('acquire','heartbeat','release','observe','pull','ack','relay-loop','relay-once','local-observe'))
    p.add_argument('--attempt');p.add_argument('--expected-end');p.add_argument('--outcome',choices=('completed','blocked'))
    a=p.parse_args();os.umask(0o077)
    if a.action in ('relay-loop','relay-once','local-observe'):
        need(os.getuid()!=0,'workstation_relay_must_be_unprivileged')
        if a.action=='local-observe':
            v=make_request('0'*64,'observe');print(json.dumps(edit_board(v,Path.home()/'agent-guidelines/agent-board.md',Path.home()/'agent-guidelines/.agent-board.lock'),sort_keys=True));return
        if a.action=='relay-once':workstation_once();return
        last=None
        while True:
            try:
                handled=workstation_once()
                if last!='available':print('native client board relay available',flush=True);last='available'
                time.sleep(3 if handled else 25)
            except (OSError,ValueError,KeyError,TypeError,subprocess.TimeoutExpired):
                if last!='deferred':print('native client board relay deferred; waiting for authenticated peer',flush=True);last='deferred'
                time.sleep(30)
    need(os.geteuid()==0,'host_board_broker_root_required')
    q=Queue(ROOT)
    if a.action=='pull':
        print(json.dumps({'contract':REQUEST,'request':q.pull()},sort_keys=True));return
    if a.action=='ack':
        raw=__import__('sys').stdin.buffer.read(MAX_RECEIPT+1);need(len(raw)<=MAX_RECEIPT,'relay_ack_too_large')
        ack=json.loads(raw);q.acknowledge(ack);print(json.dumps({'acknowledged':True,'requestId':ack['requestId']},sort_keys=True));return
    need(a.attempt and HEX.fullmatch(a.attempt),'relay_attempt_invalid')
    result=request_wait(q,make_request(a.attempt,a.action,a.expected_end,a.outcome))
    print(json.dumps(result,sort_keys=True))
    if result['state']=='blocked':raise SystemExit(75)
if __name__=='__main__':
    try:main()
    except (OSError,ValueError,KeyError,TypeError,sqlite3.Error,subprocess.TimeoutExpired) as e:
        code=str(e);code=code if re.fullmatch('[a-z0-9_]{1,80}',code) else 'relay_unavailable'
        print(json.dumps({'contract':CONTRACT,'state':'blocked','reason':code},sort_keys=True));raise SystemExit(75)
