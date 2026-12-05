#!/usr/bin/env python3
"""Durable Strongsidecar->Fedora agent board relay; no account credentials."""
import argparse,datetime,fcntl,hashlib,json,os,re,sqlite3,stat,subprocess,tempfile,time,uuid,selectors,signal
from pathlib import Path
UTC=datetime.timezone.utc
ROOT=Path('/var/lib/topomare/rockingest/native-client-update/board-relay')
REMOTE='/opt/topomare/rockingest/native-client-controller/ops/native-clients/board-relay.py'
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
        visibility={'catalog_not_probed','client_not_installed','version_probe_unavailable','fresh_local_model_cache','stale_or_client_mismatched_cache','model_cache_unavailable','model_catalog_unavailable','local_cli_not_authenticated','fresh_local_authenticated_control','fresh_local_cli_models'}
        for name,x in o['providers'].items():
            need(set(x)<={'command','reportedVersion','installed','visibility','executableBytes','executableMtimeNs','installedLocation','catalogSha256','fetchedAt','cacheClientVersion','catalogClientVersion','catalogSource','identityConfidence','models'} and isinstance(x.get('models'),list) and len(x['models'])<=128,'relay_observation_provider_fields_invalid')
            need(x['command']==commands[name] and type(x['installed']) is bool and x['visibility'] in visibility and x['identityConfidence'] in ('unknown','cache_declared_unverified','local_authenticated_control_same_cli','local_authenticated_control_unmatched_account','local_authenticated_cli_declared') and (x['reportedVersion'] is None or re.fullmatch(r'\d+\.\d+\.\d+',x['reportedVersion'])),'relay_observation_provider_identity_invalid')
            if 'catalogSha256' in x:
                need(HEX.fullmatch(x['catalogSha256']) and ((name=='openai' and re.fullmatch(r'\d+\.\d+\.\d+',x['cacheClientVersion'])) or (name in ('anthropic','xai') and x.get('catalogSource')==('claude_control_initialize' if name=='anthropic' else 'grok_models') and re.fullmatch(r'\d+\.\d+\.\d+',x['catalogClientVersion']))),'relay_observation_cache_identity_invalid');parse(x['fetchedAt'])
            need(all((set(m)=={'model','reasoningEfforts'} or (name=='anthropic' and set(m)=={'model','label','concrete','reasoningEfforts'} and type(m['concrete']) is bool and re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}',m['label']))) and re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}',m['model']) and isinstance(m['reasoningEfforts'],list) and len(m['reasoningEfforts'])<=12 and all(re.fullmatch(r'[a-zA-Z0-9_-]{1,40}',s) for s in m['reasoningEfforts']) for m in x['models']),'relay_observation_model_fields_invalid')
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
def board_entry(line):
    m=re.match(r'- (\d{4}-\d{2}-\d{2} \d{2}:\d{2}Z) \| ([^|]+) \| (.+)',line)
    if not m:return None
    owner=m.group(2).strip().split(' to ',1)[0]
    return m.group(1),owner,m.group(3)
def terminal_message(text):
    low=text.casefold()
    if any(x in low for x in ('taking the heavy slot','retaking the heavy slot','starting one guarded','activating wabp','installing now','no other bot restart until my done')):return False
    return (low.startswith(('done:','done,','handoff:','handback:','handback.','finished:')) or
            any(x in low for x in ('lane is free','lanes free from my side','heavy slot is yours','heavy slot is free','handing the lane back','returning exclusive strongsidecar slot','release lane yielded','returning the heavy slot')) or
            ('cancelled' in low and ('may activate' in low or 'lane is yours' in low)))
def direct_inactive(text):
    low=text.casefold()
    if low.startswith(('done:','done,','finished:')) and not any(x in low for x in ('starting now','taking the lane','taking the heavy slot')):return True
    if terminal_message(text) and any(x in low for x in ('no host activity','no host operations','no running ','nothing of mine running','read-only follow-up','on fedora','lane is free','lanes free','heavy slot is free')):return True
    return False
def safe_local(text):
    low=text.casefold()
    explicit=any(x in low for x in ('local-only','local only','no host activity','no strongsidecar activity','no host operations','no host or production activity','local source and hosted checks first','source-only while','on fedora preparing'))
    hazardous=any(x in low for x in ('owns the sole','exclusive slot','owns single','owns the single','heavy lane','heavy slot','strongsidecar heavy','host lane','strongsidecar release','wabp release','wabp rollout','shared main','merging main','push main','merge to main','registry build','production release'))
    queued=any(x in low for x in ('release queued','taking the','ready for guarded','ready for its guarded','will use the heavy slot','starting a guarded'))
    if explicit and not hazardous and not queued:return True
    # Pixel/local competitor fixtures and bounded reads are unrelated if
    # they explicitly contain no host/release/merge/guarded operation.
    if ('pixel' in low or 'isolated local companion' in low) and ('fixture' in low or 'bounded' in low) and not any(x in low for x in ('strongsidecar','restart','release','build','heavy','merge','production')):return True
    if 'local source and hosted checks first' in low and 'will coordinate' in low and not queued:return True
    return False
def task_anchors(text):
    return set(re.findall(r'(?<![0-9])\d+\.\d+\.\d+(?![0-9])|#\d{2,6}',text))
def newer_completion(entry,lines):
    # Identity is exact sender/session, never a recipient mention. Require
    # affirmative newer evidence, never merely old age. Claude session IDs
    # can own many tasks: match the original release anchors before using a
    # later explicit withdrawal/handoff for that same sender.
    stamp,owner,task=entry;newer=[]
    a,b,d=active_bounds(lines)
    for line in lines[b+1:]:
        current=board_entry(line)
        if current and current[0]>stamp and current[1]==owner:newer.append(current)
    if not newer:return False
    newer.sort(key=lambda x:x[0],reverse=True)
    latest=newer[0][2];anchors=task_anchors(task)
    if not terminal_message(latest):return False
    if owner.startswith('Codex '):
        # The board's Codex field is its named task/session. Same sender and
        # explicit latest terminal event, without a newer owned work claim.
        if not anchors:return True
    if anchors:
        matching=[v for v in newer if anchors<=task_anchors(v[2]) and
                  (terminal_message(v[2]) or v[2].casefold().startswith(('installed:','release live','live:')))]
        return bool(matching)
    return False
def message_request(text,owner=''):
    """Explicit WABP release-lane ask, not incidental historic slot chatter."""
    low=text.casefold()
    if not re.search(r'\bwabp\b',low) and not re.match(r'^(codex|claude) wabp(?:[- ]|$)',owner.casefold()):return False
    # Acknowledge/quote another agent's request is not a self-assertion.
    if re.search(r'\b(?:acknowledged|acknowledging|received|noted)\b[^.]{0,100}\brequest\b',low):return False
    direct=None
    for clause in re.split(r'[.!?;]',low):
        direct=re.match(r'^(?:to [^:]{1,150}:\s*)?(?:(?:i am )?requesting|i request|request:)\s+(.{1,200})',clause.strip())
        if direct:break
    if not direct:return False
    ask=direct.group(1)
    lane=bool(re.search(r'\b(?:shared (?:release |heavy )?(?:lane|slot)|(?:strongsidecar )?heavy (?:release )?(?:lane|slot)|(?:strongsidecar |wabp )?release (?:lane|slot))\b',ask))
    activation=bool(re.search(r'\bwabp\b[^.]{0,100}\bactivation window\b',ask))
    handoff=bool(re.search(r'\bwabp handoff\b',ask) and re.search(r'\b(?:release|refresh|activation|rollout)\b',low))
    release=bool(re.search(r'\b(?:release|activation|activate|rollout|refresh)\b',low))
    return activation or handoff or lane and release

def affirmative_clause(clause,pattern):
    # No future promise, conditional handback, recipient request or quoted
    # signal is evidence that this sender actually returned the lane.
    m=re.search(pattern,clause)
    if not m:return False
    before=clause[:m.start()]
    after=clause[m.end():]
    if re.search(r'\b(?:after|when|once|until|will)\b',after) and not re.search(r'\b(?:now|completed|finished|verified|returned|handed)\b',clause):return False
    return not re.search(r'\b(?:please|when|once|after|until|will|would|if|expect(?:ed)?|request(?:ing)?|may|can)\b',before)

def queued_release(text):
    """Affirmative same-sender terminal lane event (not a promise to yield)."""
    low=text.casefold()
    if any(x in low for x in ('taking the heavy slot','retaking the heavy slot','starting one guarded','activating wabp','installing now')):return False
    patterns=(r'^(?:slot free|handoff|handback)\s*[:.!]|^handoff to\b',
        r'\b(?:returning|returned|handing|handed|yielding|yielded) (?:the |my )?(?:(?:shared|strongsidecar|wabp|heavy|release) )*(?:lane|slot)s?\b',
        r'\b(?:(?:the )?(?:shared|strongsidecar|wabp|heavy|release) )*(?:lane|slot)s? (?:is|are) (?:now )?(?:free|yours(?: again)?|handed back)\b',
        r'\b(?:withdraw(?:n|ing)?|cancel(?:led|ling)?) (?:my |the )?(?:wabp |shared |heavy |release )*(?:lane|slot|handoff) request\b',
        r'\b(?:lane|slot|handoff) request (?:is |was )?(?:withdrawn|cancelled)\b')
    return any(affirmative_clause(clause.strip(),pattern) for clause in re.split(r'[.;!?]',low) for pattern in patterns)

def queued_claim(text):
    low=text.casefold()
    pattern=r'\b(?:holds the shared lane|taking (?:the |your |this )?(?:(?:wabp|heavy|shared|release) )*(?:lane|slot|window)|using the lane|build started|activating wabp)\b'
    return any(affirmative_clause(c.strip(),pattern) for c in re.split(r'[.;!?]',low))

def queue_anchors(text):
    prs={x for x in task_anchors(text) if x.startswith('#')}
    prs|={'#'+x for x in re.findall(r'\b(?:PR|pull request)s?\s+#?(\d{2,6})\b',text,re.I)}
    return prs or task_anchors(text)

def queued_withdrawal(text):
    low=text.casefold()
    if re.match(r'^(?:withdrawn|cancelled):',low) and re.search(r'\b(?:wabp|lane|slot|handoff|release)\b',low):return True
    pattern=r'\b(?:withdraw(?:n|ing)?|cancel(?:led|ling)?) (?:my |the )?(?:wabp |shared |heavy |release )*(?:lane|slot|handoff) request\b|\b(?:lane|slot|handoff) request (?:is |was )?(?:withdrawn|cancelled)\b'
    return any(affirmative_clause(c.strip(),pattern) for c in re.split(r'[.;!?]',low))

def grant_anchors(entry,requests):
    """Bind an anchorless request to an exact contemporaneous named grant.

    Another sender's handoff may identify the task, never cancel the queue.
    """
    stamp,owner,_=entry;key=owner.casefold();matches=[]
    for line,other in requests:
        if other[0]!=stamp or other[1]==owner:continue
        low=other[2].casefold()
        # Require exact named recipient before a definite grant, not a
        # mention of that sender elsewhere in the board entry.
        raw_sender=line.split('|',2)[1].strip().casefold()
        recipient=low.startswith('to '+key+':') or raw_sender.endswith(' to '+key)
        if recipient and re.search(r'\b(?:hands? (?:the )?(?:shared |heavy |release )*lane to you now|(?:lane|slot) is yours(?: now)?)\b',low):
            a=queue_anchors(other[2])
            if a:matches.append(a)
    return matches[0] if matches and all(v==matches[0] for v in matches) else set()

def queued_done(text):
    low=text.casefold()
    return bool(re.search(r'^(?:done|finished|complete|pass)[.:, ]',low) or
                re.search(r'\b(?:release|rollout|activation|deployment|build) (?:is )?(?:complete|completed|verified|finished|live)\b',low) or
                re.search(r'\b(?:deployed signed wabp|wabp[^.]{0,100} is live)\b',low))

def queued_completed_message(text):
    # BUILD DONE is not the requested WABP release done. A new activation
    # or still-running host phase after a purported terminal is not a yield.
    low=text.casefold()
    if re.search(r'\b(?:pending|queued|not started|waiting|still running|will activate|next activation|build done)\b',low):return False
    return bool(re.match(r'^(?:done|finished|completed)[.:, ]',low) or
                re.search(r'\b(?:release|rollout|activation|deployment) (?:is )?(?:complete|completed|verified|finished|live)\b',low))

def queued_entries(lines):
    # The board keeps Messages and rolling Done. Process actual explicit
    # release requests only from Messages; Active remains stock authority.
    _,b,d=active_bounds(lines)
    if b>=len(lines) or lines[b]!='## Messages':return []
    return [(line,e) for line in lines[b+1:d] if (e:=board_entry(line))]

def queue_conflicts(lines,active):
    """Unresolved explicit requests, exactly attributed to the same sender.

    No age expiration or recipient-as-sender. A later owning Active line
    replaces the queue evidence while conflicting. Explicit completed or
    withdrawn lane claims settle it, including historical handbacks. A
    grant by a *different* sender alone does not settle the request.
    """
    requests=queued_entries(lines)
    _,_,d=active_bounds(lines)
    history=[(entry,False,i) for i,(_,entry) in enumerate(requests)]
    history += [(entry,True,None) for line in lines[d+1:] if (entry:=board_entry(line))]
    by_owner={}
    for e,done,idx in history:by_owner.setdefault(e[1],[]).append((e,done,idx))
    active_by_owner={}
    for line in active:
        if (entry:=board_entry(line)):active_by_owner.setdefault(entry[1],[]).append(entry)
    for line in active_entries(lines):
        if (e:=board_entry(line)):by_owner.setdefault(e[1],[]).append((e,False,None))
    out=[];seen=set()
    for request_idx,(line,entry) in enumerate(requests):
        if not message_request(entry[2],entry[1]):continue
        stamp,owner,text=entry;anchors=queue_anchors(text) or grant_anchors(entry,requests)
        # If the exact owner already has a conflicting Active claim for this
        # request, don't count that very same lane request a second time.
        if any(a[0]>=stamp and (not anchors or anchors==queue_anchors(a[2]))
               for a in active_by_owner.get(owner,[])):continue
        # Walk affirmative later events in timestamp order. A claim can
        # supply a missing task anchor, but a crossed new request/claim
        # cannot be used to discharge an older anchored obligation.
        # For minute-resolution ties only a newer Messages row (newest
        # first) or an exact anchored Done row can settle this request.
        events=[(e,done,idx) for e,done,idx in by_owner.get(owner,[])
                if e[0]>stamp or e[0]==stamp and (idx is not None and idx<request_idx or
                    done and bool(anchors) and anchors==queue_anchors(e[2]))]
        events.sort(key=lambda x:(x[0][0],-x[2] if x[2] is not None else 1))
        claimed=False;closed=False;crossed=False
        for e,done,_ in events:
            t=e[2];other=queue_anchors(t)
            if message_request(t,owner):
                if not (anchors and other and anchors==other) and t.casefold()!=text.casefold():crossed=True
                continue
            if queued_claim(t):
                if anchors and other and anchors!=other:crossed=True
                elif not crossed:claimed=True;anchors=anchors or other
                continue
            same=bool(anchors) and anchors==other
            if queued_withdrawal(t) and (same or not crossed and not other):
                closed=True;break
            if queued_release(t) and (same or not crossed and not other):
                closed=True;break
            if (done and queued_done(t) or queued_completed_message(t)) and (same or not crossed and (claimed and not other or not anchors and owner.startswith('Codex '))):
                closed=True;break
        if not closed:
            key=(owner,tuple(sorted(anchors)) if anchors else text.casefold())
            if key not in seen:seen.add(key);out.append(line)
    return out

def conflicts(lines,attempt):
    out=[]
    for line in active_entries(lines):
        if own_line(line,attempt):continue
        if MARKER in line:
            out.append(line);continue
        entry=board_entry(line)
        text=entry[2] if entry else line
        if direct_inactive(text) or safe_local(text) or (entry and newer_completion(entry,lines)):continue
        out.append(line)
    return out+queue_conflicts(lines,out)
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
            if done and ('| outcome='+v['outcome']+' at ') in done[0]:return receipt(v,'released',line=done[0],clock=clock)
            return receipt(v,'blocked',reason='board_lease_absent_or_outcome_changed',clock=clock)
        other=conflicts(lines,v['attemptId'])
        if other:return receipt(v,'blocked',line=existing,reason='shared_board_conflict',clock=clock)
        if v['operation']=='heartbeat' and not existing:return receipt(v,'blocked',reason='board_lease_missing',clock=clock)
        if existing:
            end=validate_board_line(existing,v['attemptId'])
            # An acknowledged or ack-lost same attempt retains its original
            # cutoff; another request cannot silently extend it.
            if v['operation']=='acquire':need(parse(v['expectedEnd'])>=end,'board_lease_end_changed')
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
def codex_native(home,version,clock,*,seconds=12):
    """Official local login metadata only; no thread, turn, tool or renewal request."""
    unknown={'visibility':'model_catalog_unavailable','identityConfidence':'unknown','models':[]}
    path=installed_client(home,'codex')
    if not path:return unknown
    process=None;selector=None;scratch=None
    try:
        executable=path.resolve(strict=True);before=executable.stat()
        need(stat.S_ISREG(before.st_mode),'codex_metadata_client_not_regular')
        # Use the normal existing local login, never copy/read the auth file
        # ourselves and never inherit environment API-key credentials.
        env={'HOME':str(home),'CODEX_HOME':str(home/'.codex'),
             'PATH':str(home/'.local/bin')+':/usr/local/bin:/usr/bin:/bin','LANG':'C.UTF-8','TERM':'dumb'}
        scratch=tempfile.TemporaryDirectory(prefix='native-codex-catalog-')
        process=subprocess.Popen([str(path),'app-server','--listen','stdio://'],cwd=scratch.name,env=env,
                                 stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,start_new_session=True)
        selector=selectors.DefaultSelector();selector.register(process.stdout,selectors.EVENT_READ)
        deadline=time.monotonic()+seconds;buf=b'';seen_bytes=0
        def send(message):
            process.stdin.write(canonical(message));process.stdin.flush()
        def rpc(identifier,method,params):
            nonlocal buf,seen_bytes
            send({'id':identifier,'method':method,'params':params})
            while time.monotonic()<deadline:
                while b'\n' in buf:
                    line,buf=buf.split(b'\n',1)
                    data=json.loads(line)
                    need(isinstance(data,dict),'codex_metadata_message_invalid')
                    if 'id' not in data:
                        # Notifications may describe local configuration or account
                        # visibility. They are never recorded or acted upon. No
                        # task/turn/thread messages are allowed in this path.
                        name=data.get('method')
                        need(isinstance(name,str) and not any(word in name.lower() for word in ('turn','thread','item/','approval','tool/')),
                             'codex_metadata_nonmetadata_notification')
                        continue
                    need(data['id']==identifier and 'method' not in data and 'error' not in data and isinstance(data.get('result'),dict),
                         'codex_metadata_response_unmatched')
                    return data['result']
                for key,_ in selector.select(max(0,min(0.5,deadline-time.monotonic()))):
                    part=os.read(key.fileobj.fileno(),65536)
                    need(bool(part),'codex_metadata_stream_closed')
                    seen_bytes+=len(part);need(seen_bytes<=2*1024*1024,'codex_metadata_response_too_large')
                    buf+=part
            raise ValueError('codex_metadata_timeout')
        rpc(1,'initialize',{'clientInfo':{'name':'rockingest-native-catalog','title':'Rockingest Native Catalogue','version':'1.0'}})
        send({'method':'initialized','params':{}})
        account=rpc(2,'account/read',{'refreshToken':False}).get('account')
        # A provider-reported current ChatGPT login is the only identity
        # assertion. No email, plan, token, account ID, or raw reply leaves.
        need(isinstance(account,dict) and account.get('type')=='chatgpt','codex_metadata_subscription_login_unconfirmed')
        models=[];names=set();cursor=None;cursors=set()
        for page in range(5):
            result=rpc(3+page,'model/list',{'limit':100,'includeHidden':False,'cursor':cursor})
            rows=result.get('data')
            need('nextCursor' in result and isinstance(rows,list) and len(rows)<=100,'codex_metadata_model_page_invalid')
            for row in rows:
                need(isinstance(row,dict) and row.get('hidden') is not True,'codex_metadata_model_row_invalid')
                name=row.get('model');efforts=row.get('supportedReasoningEfforts')
                need(isinstance(name,str) and re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,159}',name) and name not in names and isinstance(efforts,list) and len(efforts)<=12,'codex_metadata_model_invalid')
                levels=[v['reasoningEffort'] for v in efforts]
                need(len(set(levels))==len(levels) and all(isinstance(v,str) and re.fullmatch(r'[a-zA-Z0-9_-]{1,40}',v) for v in levels),'codex_metadata_effort_invalid')
                names.add(name);models.append({'model':name,'reasoningEfforts':levels})
                need(len(models)<=128,'codex_metadata_model_roster_too_large')
            cursor=result.get('nextCursor')
            if cursor is None:break
            need(isinstance(cursor,str) and 0<len(cursor)<=2048 and cursor not in cursors,
                 'codex_metadata_pagination_invalid')
            cursors.add(cursor)
        need(cursor is None and bool(models),'codex_metadata_incomplete')
        after=executable.stat()
        need(path.resolve()==executable and (before.st_dev,before.st_ino,before.st_size,before.st_mtime_ns)==(after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns),'codex_metadata_client_changed')
        return {'visibility':'fresh_local_authenticated_native_catalog','identityConfidence':'local_authenticated_native_same_cli',
                'catalogSource':'codex_app_server_model_list','catalogSha256':sha(canonical(models)),'fetchedAt':iso(clock),
                'catalogClientVersion':version,'models':models,'metadataOnly':True,'complete':True}
    except (OSError,ValueError,KeyError,TypeError,AttributeError,subprocess.SubprocessError,UnicodeError):
        return unknown
    finally:
        if selector is not None:selector.close()
        if process is not None:
            # Reap only our own process group, including children. No search
            # for unrelated Codex sessions on the workstation.
            try:
                if process.poll() is None:
                    os.killpg(process.pid,signal.SIGTERM)
                    try:process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid,signal.SIGKILL);process.wait(timeout=2)
            except ProcessLookupError:pass
            for stream in (process.stdin,process.stdout):
                if stream is not None:stream.close()
        if scratch is not None:scratch.cleanup()

def codex_models(home,version,clock):
    result=codex_native(home,version,clock)
    if result.get('complete') is True:return result
    # An explicit cache fallback is never a fresh authenticated provider
    # observation; it retains its own original client version and timestamp.
    return {**codex_cache(home,version,clock),'catalogSource':'codex_local_cache','nativeCatalogStatus':'unavailable'}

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
def claude_control(home,version,clock):
    path=installed_client(home,'claude')
    unknown={'visibility':'model_catalog_unavailable','identityConfidence':'unknown','models':[]}
    if not path:return unknown
    env={'HOME':str(home),'PATH':str(home/'.local/bin')+':/usr/local/bin:/usr/bin:/bin','LANG':'C.UTF-8','TERM':'dumb'}
    try:
        auth=subprocess.run([str(path),'auth','status'],env=env,cwd=home,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=10)
        need(auth.returncode==0 and len(auth.stdout)<=65536,'claude_local_auth_status_unavailable')
        status=json.loads(auth.stdout)
        if status.get('loggedIn') is not True:return {**unknown,'visibility':'local_cli_not_authenticated'}
        rid=uuid.uuid4().hex
        packet={'type':'control_request','request_id':rid,'request':{'subtype':'initialize'}}
        args=[str(path),'-p','--input-format','stream-json','--output-format','stream-json','--verbose','--no-session-persistence','--tools','','--strict-mcp-config','--mcp-config','{"mcpServers":{}}','--setting-sources','']
        result=subprocess.run(args,input=canonical(packet),env=env,cwd=home,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=15)
        need(result.returncode==0 and 0<len(result.stdout)<=512*1024,'claude_control_unavailable')
        responses=[]
        for raw in result.stdout.splitlines():
            x=json.loads(raw)
            if x.get('type')=='control_response':responses.append(x['response'])
            else:need(x.get('type')=='system' and x.get('subtype')=='ui_invalidate','claude_unexpected_nonmetadata_event')
        need(len(responses)==1 and responses[0].get('request_id')==rid and responses[0].get('subtype')=='success','claude_control_response_unmatched')
        response=responses[0]['response']
        need(response['claude_code_version']==version and isinstance(response['models'],list) and len(response['models'])<=128,'claude_control_identity_changed')
        account=response.get('account') or {}
        local_bound=any(isinstance(status.get(k),str) and status[k] and status[k]==account.get(k) for k in ('email',))
        # Account identifiers and details are used in-memory only. No raw
        # status, account, commands, diagnostics, environment or session is
        # retained or transmitted. Cross-host identity is never asserted.
        models=[];seen=set()
        for row in response['models']:
            label=row['value'];resolved=row.get('resolvedModel')
            need(re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}',label) and label not in seen,'claude_control_model_invalid')
            seen.add(label)
            concrete=isinstance(resolved,str) and bool(re.fullmatch(r'claude-[a-zA-Z0-9][a-zA-Z0-9._-]{0,120}',resolved))
            model=resolved if concrete else label
            levels=row.get('supportedEffortLevels') or []
            need(isinstance(levels,list) and len(levels)<=12 and len(set(levels))==len(levels) and all(re.fullmatch(r'[a-zA-Z0-9_-]{1,40}',s) for s in levels),'claude_control_effort_invalid')
            models.append({'model':model,'label':label,'concrete':concrete,'reasoningEfforts':levels})
        return {'visibility':'fresh_local_authenticated_control','identityConfidence':'local_authenticated_control_same_cli' if local_bound else 'local_authenticated_control_unmatched_account','catalogSource':'claude_control_initialize','catalogSha256':sha(result.stdout),'fetchedAt':iso(clock),'catalogClientVersion':version,'models':models}
    except (OSError,ValueError,KeyError,TypeError,subprocess.TimeoutExpired,UnicodeError):
        return unknown
def grok_models(home,version,clock):
    path=installed_client(home,'grok')
    unknown={'visibility':'model_catalog_unavailable','identityConfidence':'unknown','models':[]}
    if not path:return unknown
    env={'HOME':str(home),'PATH':str(home/'.grok/bin')+':'+str(home/'.local/bin')+':/usr/local/bin:/usr/bin:/bin','LANG':'C.UTF-8','TERM':'dumb'}
    try:
        result=subprocess.run([str(path),'models'],env=env,cwd=home,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=15)
        need(result.returncode==0 and 0<len(result.stdout)<=65536,'grok_models_unavailable')
        lines=[x.strip() for x in result.stdout.decode().splitlines() if x.strip()]
        need(len(lines)>=4 and lines[0]=='You are logged in with grok.com.' and lines[2]=='Available models:','grok_models_authenticated_header_missing')
        default=re.fullmatch(r'Default model: (grok-[a-zA-Z0-9][a-zA-Z0-9._-]{0,120})',lines[1]);need(default is not None,'grok_models_default_invalid')
        models=[];seen=set()
        for line in lines[3:]:
            m=re.fullmatch(r'(?:[*-] )?(grok-[a-zA-Z0-9][a-zA-Z0-9._-]{0,120})(?: \(default\))?',line)
            need(m is not None and m.group(1) not in seen,'grok_models_row_invalid');seen.add(m.group(1))
            models.append({'model':m.group(1),'reasoningEfforts':[]})
        need(1<=len(models)<=128 and default.group(1) in seen,'grok_models_roster_invalid')
        return {'visibility':'fresh_local_cli_models','identityConfidence':'local_authenticated_cli_declared','catalogSource':'grok_models','catalogSha256':sha(result.stdout),'fetchedAt':iso(clock),'catalogClientVersion':version,'models':models}
    except (OSError,ValueError,KeyError,TypeError,subprocess.TimeoutExpired,UnicodeError):return unknown
def observe_host(board_sha,count,clock=None):
    clock=clock or now();home=Path.home()
    providers={}
    for provider,command in (('openai','codex'),('anthropic','claude'),('google','gemini'),('xai','grok')):
        info=client_version(home,provider,command)
        if provider=='openai' and info['reportedVersion']:
            info.update(codex_models(home,info['reportedVersion'],clock))
        elif provider=='anthropic' and info['reportedVersion']:
            info.update(claude_control(home,info['reportedVersion'],clock))
        elif provider=='xai' and info['reportedVersion']:
            info.update(grok_models(home,info['reportedVersion'],clock))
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
