"""Independent reviewer findings: immutable authority-bound observations, not invented reader holds."""
from contextlib import closing
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time
from uuid import UUID

RECORD='rockingest.external-reader-finding-record.v1'
MARKER='rockingest.external-reader-finding.v1'
AUTHORITY='rockingest.external-reader-source-authority.v1'
RESOLUTION='rockingest.external-reader-resolution.v1'
SHA=re.compile(r'[a-f0-9]{64}\Z')
CODE=re.compile(r'[a-z][a-z0-9_]{1,95}\Z')
REPORTER=re.compile(r'[a-zA-Z0-9_-]{1,64}\Z')
MIMES=frozenset(('text/plain','application/json','image/jpeg','image/png','image/webp'))
MAX_BLOB=1024*1024
MAX_DIAGNOSTIC=480*1024
MAX_REPORTS=512
MAX_EVIDENCE=5
STORE_SCHEMA="""
CREATE TABLE IF NOT EXISTS findings(
 id TEXT PRIMARY KEY,source TEXT NOT NULL,edition TEXT NOT NULL,first_seen INTEGER NOT NULL,
 record TEXT NOT NULL,signature TEXT NOT NULL,authority TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS findings_edition ON findings(source,edition,id);
CREATE TABLE IF NOT EXISTS resolutions(
 finding_id TEXT PRIMARY KEY REFERENCES findings(id),record TEXT NOT NULL,signature TEXT NOT NULL);
"""
OBSERVER_SCHEMA="""
CREATE TABLE IF NOT EXISTS external_findings(
 finding_id TEXT PRIMARY KEY, source TEXT NOT NULL, edition TEXT NOT NULL,
 first_seen INTEGER NOT NULL,last_seen INTEGER NOT NULL,available INTEGER NOT NULL,
 observation TEXT NOT NULL,refs TEXT NOT NULL,seen_snapshot TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS external_finding_edition ON external_findings(source,edition,finding_id);
CREATE TABLE IF NOT EXISTS external_scans(
 source TEXT NOT NULL,edition TEXT NOT NULL,cursor INTEGER NOT NULL DEFAULT 0,snapshot TEXT,
 next_at INTEGER NOT NULL DEFAULT 0,last_scan INTEGER NOT NULL DEFAULT 0,status TEXT NOT NULL DEFAULT 'new',
 error TEXT,PRIMARY KEY(source,edition));
"""
class Invalid(ValueError):pass

def require(condition,code):
    if not condition:raise Invalid(code)

def canonical(v):return json.dumps(v,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()
def digest(v):return sha256(canonical(v)).hexdigest()
def blob_digest(v):return sha256(v).hexdigest()
def matches(rx,v):return isinstance(v,str) and rx.fullmatch(v) is not None
def uuid(v):
    try:return isinstance(v,str) and str(UUID(v))==v
    except ValueError:return False
def fields(v,keys):return isinstance(v,dict) and set(v)==set(keys.split())
def printable(v,maxlen=2048):return isinstance(v,str) and 0<len(v)<=maxlen and all(c.isprintable() for c in v)

def authority(a):
    require(fields(a,'contract sourceId editionId originalSha256 sourceInventoryId section format sourceSnapshotSha256 kind') and a['contract']==AUTHORITY
        and uuid(a['sourceId']) and uuid(a['editionId']) and matches(SHA,a['originalSha256']) and matches(SHA,a['sourceSnapshotSha256'])
        and (a['sourceInventoryId'] is None or uuid(a['sourceInventoryId'])) and (a['section'] is None or printable(a['section']))
        and a['format'] in ('website','numbered_pdf') and a['kind'] in ('current_edition','retained_historical'),
        'external_finding_authority_invalid')
    require((a['sourceInventoryId'] is None)==(a['section'] is None),'external_finding_inventory_section_binding')
    return a

def clean_projection(v,depth=0):
    """The issuer must select public diagnostic fields; never forward capabilities/credentials."""
    require(depth<24,'external_finding_projection_depth')
    if isinstance(v,dict):
        forbidden={'token','credential','credentials','authorization','password','apikey','secret','privatekey','capability','cookie','grant','signedurl'}
        require(all(isinstance(k,str) and k.replace('_','').replace('-','').lower() not in forbidden for k in v),'external_finding_private_field')
        for item in v.values():clean_projection(item,depth+1)
    elif isinstance(v,list):
        require(len(v)<=10000,'external_finding_projection_count')
        for item in v:clean_projection(item,depth+1)
    else:
        require(v is None or type(v) in (str,int,float,bool),'external_finding_projection_type')
    return v

def valid_record(record,a):
    authority(a)
    require(fields(record,'contract reporterId reportType sourceAuthoritySha256 observedAt code row view diagnosticSha256 evidence') and
        record['contract']==RECORD and matches(REPORTER,record['reporterId']) and record['reportType'] in ('current_verified','historical_reconstruction')
        and (record['reportType']=='current_verified')==(a['kind']=='current_edition') and record['sourceAuthoritySha256']==digest(a)
        and type(record['observedAt']) is int and 0<record['observedAt']<=int(time.time())+300
        and matches(CODE,record['code']) and matches(SHA,record['diagnosticSha256'])
        and isinstance(record['evidence'],list) and 1<=len(record['evidence'])<=MAX_EVIDENCE,
        'external_finding_record_invalid')
    row,view=record['row'],record['view']
    require(row is None or (isinstance(row,list) and len(row)==3 and printable(row[0]) and printable(row[1],96) and
                (row[2] is None or printable(row[2]))),'external_finding_row_invalid')
    require(view is None or (row is not None and isinstance(view,list) and len(view)==3 and any(x is not None for x in view[:2]) and
                all(x is None or type(x) is int and 1<=x<=10000 for x in view[:2]) and (view[2] is None or printable(view[2],128))),
                'external_finding_view_invalid')
    seen=set()
    for e in record['evidence']:
        require(fields(e,'bytesSha256 sourceSha256 byteSize mime role') and all(matches(SHA,e[k]) for k in ('bytesSha256','sourceSha256'))
            and type(e['byteSize']) is int and 0<e['byteSize']<=MAX_BLOB and e['mime'] in MIMES and matches(CODE,e['role'])
            and e['bytesSha256'] not in seen,'external_finding_evidence_invalid')
        seen.add(e['bytesSha256'])
    return record

def key_for(record,a):
    # Re-observation of identical checked content must not create new work or erase its first age.
    return digest([RECORD,a,{k:v for k,v in record.items() if k!='observedAt'}])

def marker_for(record,a):
    valid_record(record,a)
    finding=key_for(record,a)
    evidence_set=digest(record['evidence'])
    return {'contract':MARKER,'findingId':finding,'sourceId':a['sourceId'],'editionId':a['editionId'],
            'originalSha256':a['originalSha256'],'snapshot':digest([MARKER,finding,a['sourceSnapshotSha256'],record['diagnosticSha256'],evidence_set]),
            'evidenceSetSha256':evidence_set}

def sign(key,value):
    require(isinstance(key,bytes) and len(key)==32,'external_finding_signing_key_invalid')
    return hmac.digest(key,canonical(value),'sha256').hex()

def private_root(root):
    root=Path(root).absolute();s=root.lstat()
    require(root==root.resolve(strict=True) and stat.S_ISDIR(s.st_mode) and not s.st_mode & 0o077 and s.st_uid in (0,os.geteuid()),'external_finding_store_scope')
    return root

def load_private(path,maximum):
    path=Path(path).absolute();s=path.lstat()
    require(path==path.resolve(strict=True) and stat.S_ISREG(s.st_mode) and not s.st_mode & 0o022 and 0<s.st_size<=maximum,
            'external_finding_private_file')
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as f:
        raw=f.read(maximum+1)
    require(len(raw)==s.st_size,'external_finding_private_file_changed')
    return raw

def read_blob(root,key,maximum=MAX_BLOB):
    require(matches(SHA,key),'external_finding_blob_key')
    data=load_private(root/'blobs'/key,maximum)
    require(blob_digest(data)==key,'external_finding_blob_changed')
    return data

def save_blob(root,key,data,maximum=MAX_BLOB):
    require(isinstance(data,bytes) and 0<len(data)<=maximum and blob_digest(data)==key,'external_finding_blob_changed')
    path=root/'blobs'/key
    try:fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o400)
    except FileExistsError:
        require(read_blob(root,key,maximum)==data,'external_finding_existing_blob_changed');return
    with os.fdopen(fd,'wb') as f:f.write(data);f.flush();os.fsync(f.fileno())

def connect(root,writable=False):
    root=private_root(root);p=root/'findings.sqlite'
    require(not p.is_symlink(),'external_finding_store_link')
    if writable:
        db=sqlite3.connect(p);db.executescript(STORE_SCHEMA)
    else:
        require(p.is_file(),'external_finding_store_missing')
        db=sqlite3.connect(p.as_uri()+'?mode=ro',uri=True)
    db.row_factory=sqlite3.Row;db.execute('PRAGMA foreign_keys=ON')
    return db

def reporter_key(keys,value):
    key=keys.get(value)
    require(isinstance(key,bytes) and len(key)==32,'external_finding_unknown_reporter')
    return key

def register(root,record,signature,a,blobs,projection,*,trusted_keys,verify_source):
    """Trusted checker's explicit call; verifier derives source witness independently.

    No source, owner or observer DB writes. `verify_source` must validate the
    complete actual authority record, including immutable original and snapshot.
    """
    root=private_root(root);valid_record(record,a)
    key=reporter_key(trusted_keys,record['reporterId'])
    require(matches(SHA,signature) and hmac.compare_digest(sign(key,record),signature),'external_finding_signature_invalid')
    require(verify_source(a) is True,'external_finding_source_authority_refused')
    # JSON projection is typed source material and safe stage logs only.
    require(fields(projection,'projection logs') and isinstance(projection['projection'],dict) and isinstance(projection['logs'],list)
        and len(projection['logs'])<=12,'external_finding_diagnostic_invalid')
    clean_projection(projection);raw=canonical(projection)
    require(len(raw)<=MAX_DIAGNOSTIC and blob_digest(raw)==record['diagnosticSha256'],'external_finding_diagnostic_changed')
    require(set(blobs)=={e['bytesSha256'] for e in record['evidence']},'external_finding_evidence_roster_changed')
    for e in record['evidence']:
        body=blobs[e['bytesSha256']]
        require(isinstance(body,bytes) and len(body)==e['byteSize'] and blob_digest(body)==e['bytesSha256'],'external_finding_evidence_changed')
        if e['mime']=='application/json':clean_projection(json.loads(body))
        if e['mime']=='text/plain':require('\x00' not in body.decode('utf-8'),'external_finding_text_invalid')
        if e['mime']=='image/jpeg':require(body.startswith(b'\xff\xd8\xff'),'external_finding_image_magic')
        if e['mime']=='image/png':require(body.startswith(b'\x89PNG\r\n\x1a\n'),'external_finding_image_magic')
        if e['mime']=='image/webp':require(body.startswith(b'RIFF') and body[8:12]==b'WEBP','external_finding_image_magic')
    blobroot=root/'blobs';blobroot.mkdir(mode=0o700,exist_ok=True);private_root(blobroot)
    finding=key_for(record,a)
    with closing(connect(root,True)) as db,db:
        db.execute('BEGIN IMMEDIATE')
        prior=db.execute('SELECT * FROM findings WHERE id=?',(finding,)).fetchone()
        if prior:
            decode(prior,trusted_keys)
            return {'findingId':finding,'firstSeen':prior['first_seen'],'unchanged':True}
        require(db.execute('SELECT count(*) FROM findings WHERE source=? AND edition=?',(a['sourceId'],a['editionId'])).fetchone()[0]<MAX_REPORTS,
                'external_finding_edition_limit')
        for e in record['evidence']:save_blob(root,e['bytesSha256'],blobs[e['bytesSha256']])
        save_blob(root,record['diagnosticSha256'],raw,MAX_DIAGNOSTIC)
        db.execute('INSERT INTO findings VALUES(?,?,?,?,?,?,?)',(finding,a['sourceId'],a['editionId'],record['observedAt'],canonical(record).decode(),signature,canonical(a).decode()))
    return {'findingId':finding,'firstSeen':record['observedAt'],'unchanged':False}

def decode(row,keys):
    record,a=json.loads(row['record']),json.loads(row['authority'])
    valid_record(record,a)
    require(row['id']==key_for(record,a) and hmac.compare_digest(sign(reporter_key(keys,record['reporterId']),record),row['signature']) and
        (row['source'],row['edition'],row['first_seen'])==(a['sourceId'],a['editionId'],record['observedAt']),'external_finding_record_changed')
    return record,a

def resolve(root,proof,signature,*,trusted_keys,proof_bytes,verify_proof):
    require(fields(proof,'contract findingId snapshot reporterId resolvedAt proofSha256') and proof['contract']==RESOLUTION and
        all(matches(SHA,proof[k]) for k in ('findingId','snapshot','proofSha256')) and type(proof['resolvedAt']) is int and 0<proof['resolvedAt']<=int(time.time())+300,
        'external_finding_resolution_invalid')
    require(matches(SHA,signature) and hmac.compare_digest(sign(reporter_key(trusted_keys,proof['reporterId']),proof),signature),'external_finding_resolution_signature')
    require(isinstance(proof_bytes,bytes) and blob_digest(proof_bytes)==proof['proofSha256'] and verify_proof(proof['proofSha256']) is True,'external_finding_resolution_proof_changed')
    with closing(connect(root,True)) as db,db:
        db.execute('BEGIN IMMEDIATE')
        row=db.execute('SELECT * FROM findings WHERE id=?',(proof['findingId'],)).fetchone()
        require(row is not None,'external_finding_unknown')
        record,a=decode(row,trusted_keys)
        require(proof['reporterId']==record['reporterId'] and proof['snapshot']==marker_for(record,a)['snapshot'] and proof['resolvedAt']>=row['first_seen'],'external_finding_resolution_scope')
        old=db.execute('SELECT record,signature FROM resolutions WHERE finding_id=?',(proof['findingId'],)).fetchone()
        if old:require(tuple(old)==(canonical(proof).decode(),signature),'external_finding_resolution_conflict');return False
        save_blob(private_root(root),proof['proofSha256'],proof_bytes,MAX_DIAGNOSTIC)
        db.execute('INSERT INTO resolutions VALUES(?,?,?)',(proof['findingId'],canonical(proof).decode(),signature));return True

def checked_resolution(row,record,a,keys):
    if row['resolution'] is None:return False
    value=json.loads(row['resolution']);marker=marker_for(record,a)
    require(fields(value,'contract findingId snapshot reporterId resolvedAt proofSha256') and value['contract']==RESOLUTION and
        value['findingId']==marker['findingId'] and value['snapshot']==marker['snapshot'] and value['reporterId']==record['reporterId'] and
        matches(SHA,value['proofSha256']) and type(value['resolvedAt']) is int and value['resolvedAt']>=row['first_seen'] and
        hmac.compare_digest(sign(reporter_key(keys,value['reporterId']),value),row['resolution_signature']),
        'external_finding_resolution_record_changed')
    return True

def listed(root,source,edition,keys):
    with closing(connect(root)) as db:
        rows=db.execute('''SELECT f.*,r.record resolution,r.signature resolution_signature FROM findings f LEFT JOIN resolutions r ON r.finding_id=f.id
            WHERE f.source=? AND f.edition=? ORDER BY f.id LIMIT ?''',(source,edition,MAX_REPORTS+1)).fetchall()
        require(len(rows)<=MAX_REPORTS,'external_finding_edition_limit')
        result=[]
        for row in rows:
            record,a=decode(row,keys)
            if not checked_resolution(row,record,a,keys):result.append((record,a))
        return result

def offer(record,a,signer):
    marker=marker_for(record,a);finding=marker['findingId']
    work=digest(['external-reader-work',finding]);item=digest(['external-reader-item',finding])
    refs=[];evidence=[]
    for e in record['evidence']:
        eid=digest([finding,e]);scope=[MARKER,finding,a['sourceId'],a['editionId'],a['originalSha256'],item,eid,marker['snapshot'],marker['evidenceSetSha256']]
        evidence.append({'id':eid,**e});refs.append({'workId':work,'itemKey':item,'evidenceId':eid,'snapshot':marker['snapshot'],'capability':signer({'scope':scope})})
    r=record['row'] or [None,None,None];v=record['view']
    seen={'id':work,'holdKey':finding,'itemKey':item,'itemKind':'externalFinding','sourceId':a['sourceId'],'editionId':a['editionId'],
          'originalSha256':a['originalSha256'],'section':None,'firstSeen':record['observedAt'],'inventoryId':None,
          'readerBasis':a['sourceSnapshotSha256'],'snapshot':marker['snapshot'],'row':dict(zip(('place','number','name'),r))|{'sourceSubjectId':None},
          'appearance':dict(zip(('slot','page','panelId'),v)) if v else None,'issue':{'code':record['code'],'kind':'externalFinding','locator':{},'detail':None},
          'evidence':evidence,'ownerStatus':'external_verified_observation_unreviewed','triage':{'status':'reader_ready','format':a['format'],'groupId':work},
          'externalFinding':marker}
    return {'observation':seen,'refs':refs}

def selected(root,source,edition,finding,keys):
    with closing(connect(root)) as db:
        row=db.execute('''SELECT f.*,r.record resolution,r.signature resolution_signature FROM findings f LEFT JOIN resolutions r ON r.finding_id=f.id
          WHERE f.id=? AND f.source=? AND f.edition=?''',(finding,source,edition)).fetchone()
        if not row:return None
        record,a=decode(row,keys)
        return None if checked_resolution(row,record,a,keys) else (record,a)

def table_exists(db,name='external_findings'):
    return db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?",(name,)).fetchone() is not None

def validate_offer(value,source,edition,original):
    require(fields(value,'observation refs'),'external_finding_offer_invalid')
    o=value['observation'];m=o.get('externalFinding',{});refs=value['refs']
    require(fields(m,'contract findingId sourceId editionId originalSha256 snapshot evidenceSetSha256') and m['contract']==MARKER and
        (m['sourceId'],m['editionId'],m['originalSha256'])==(source,edition,original) and all(matches(SHA,m[k]) for k in ('findingId','snapshot','evidenceSetSha256')),
        'external_finding_offer_scope')
    finding=m['findingId'];work=digest(['external-reader-work',finding]);item=digest(['external-reader-item',finding])
    require(fields(o,'id holdKey itemKey itemKind sourceId editionId originalSha256 section firstSeen inventoryId readerBasis snapshot row appearance issue evidence ownerStatus triage externalFinding') and
        (o['id'],o['holdKey'],o['itemKey'],o['itemKind'],o['sourceId'],o['editionId'],o['originalSha256'],o['snapshot'])==
        (work,finding,item,'externalFinding',source,edition,original,m['snapshot']) and o['section'] is None and o['inventoryId'] is None and
        type(o['firstSeen']) is int and 0<o['firstSeen']<=int(time.time())+300 and matches(SHA,o['readerBasis']) and
        fields(o['triage'],'status format groupId') and o['triage']['status']=='reader_ready' and o['triage']['groupId']==work and
        o['triage']['format'] in ('website','numbered_pdf') and o['ownerStatus']=='external_verified_observation_unreviewed' and
        fields(o['issue'],'code kind locator detail') and matches(CODE,o['issue']['code']) and o['issue']['kind']=='externalFinding' and
        o['issue']['locator']=={} and o['issue']['detail'] is None and fields(o['row'],'place number name sourceSubjectId'),
        'external_finding_offer_observation')
    evidence=o['evidence']
    require(isinstance(evidence,list) and 1<=len(evidence)<=MAX_EVIDENCE and isinstance(refs,list) and len(refs)==len(evidence),
        'external_finding_offer_evidence')
    specs=[]
    for e,ref in zip(evidence,refs):
        require(fields(e,'id bytesSha256 sourceSha256 byteSize mime role') and fields(ref,'workId itemKey evidenceId snapshot capability'),
                'external_finding_offer_evidence')
        spec={k:v for k,v in e.items() if k!='id'};specs.append(spec)
        require(all(matches(SHA,e[k]) for k in ('id','bytesSha256','sourceSha256')) and e['id']==digest([finding,spec]) and
              type(e['byteSize']) is int and 0<e['byteSize']<=MAX_BLOB and e['mime'] in MIMES and matches(CODE,e['role']) and
              (ref['workId'],ref['itemKey'],ref['evidenceId'],ref['snapshot'])==(work,item,e['id'],m['snapshot']) and
              isinstance(ref['capability'],str) and 1<=len(ref['capability'])<=7000,'external_finding_offer_ref')
    require(digest(specs)==m['evidenceSetSha256'] and len({e['id'] for e in evidence})==len(evidence),'external_finding_offer_evidence_set')
    return o,refs

def poll(db,feed,now,interval):
    """One independent bounded edition page; never close a partial/failed scan."""
    from .__main__ import FeedError,record_feed_diagnostic
    with db:
        db.execute("""INSERT INTO external_scans(source,edition)
            SELECT e.source,e.edition FROM observed_editions e JOIN discovery d ON d.key=e.source||'/'||e.edition
            WHERE d.status='active' AND NOT EXISTS(SELECT 1 FROM external_scans x WHERE (x.source,x.edition)=(e.source,e.edition))
            ORDER BY e.source,e.edition LIMIT 32""")
    row=db.execute("""SELECT x.*,e.original_sha256 FROM external_scans x JOIN observed_editions e USING(source,edition)
        JOIN discovery d ON d.key=x.source||'/'||x.edition WHERE d.status='active' AND x.next_at<=?
        ORDER BY x.last_scan,x.next_at,x.source,x.edition LIMIT 1""",(now,)).fetchone()
    if row is None:return 'no_external_finding_poll_due'
    source,edition=row['source'],row['edition']
    try:
        page=feed.page(f'/editions/{source}/{edition}/external-findings',row['cursor'],row['snapshot'],16)
        require(page['total']<=MAX_REPORTS,'external_finding_offer_limit')
        values=[validate_offer(item,source,edition,row['original_sha256']) for item in page['items']]
        require(len({o['holdKey'] for o,_ in values})==len(values),'external_finding_offer_duplicate')
        with db:
            for o,refs in values:
                fid=o['holdKey'];prior=db.execute('SELECT * FROM external_findings WHERE finding_id=?',(fid,)).fetchone()
                observed=canonical(o).decode();tickets=canonical(refs).decode()
                if prior:
                    require(prior['observation']==observed and (prior['source'],prior['edition'])==(source,edition),'external_finding_observation_changed')
                    db.execute("""UPDATE external_findings SET refs=?,available=1,seen_snapshot=?,last_seen=?
                        WHERE finding_id=? AND (refs,available,seen_snapshot) IS NOT (?,1,?)""",
                        (tickets,page['snapshot'],now,fid,tickets,page['snapshot']))
                else:
                    db.execute('INSERT INTO external_findings VALUES(?,?,?,?,?,?,?,?,?)',(fid,source,edition,o['firstSeen'],now,1,observed,tickets,page['snapshot']))
            if page['nextOffset'] is None:
                db.execute('UPDATE external_findings SET available=0 WHERE source=? AND edition=? AND available=1 AND seen_snapshot<>?',(source,edition,page['snapshot']))
                db.execute("""UPDATE external_scans SET cursor=0,snapshot=NULL,next_at=?,last_scan=?,status='complete',error=NULL
                    WHERE source=? AND edition=?""",(now+interval,now,source,edition))
            else:
                db.execute("""UPDATE external_scans SET cursor=?,snapshot=?,next_at=?,last_scan=?,status='scanning',error=NULL
                    WHERE source=? AND edition=?""",(page['nextOffset'],page['snapshot'],now,now,source,edition))
            record_feed_diagnostic(db,feed,'external-findings/'+source+'/'+edition,now)
        return 'external_findings_observed'
    except (FeedError,Invalid,ValueError,TypeError,KeyError) as exc:
        issue=exc if isinstance(exc,FeedError) else FeedError(422,'external_finding_feed_invalid')
        with db:
            db.execute("""UPDATE external_scans SET cursor=0,snapshot=NULL,next_at=?,last_scan=?,status='unavailable',error=?
                WHERE source=? AND edition=?""",(now+interval,now,issue.reason,source,edition))
            record_feed_diagnostic(db,feed,'external-findings/'+source+'/'+edition,now,issue)
        return issue.reason

def current(ledger,key):
    if not table_exists(ledger):return None
    row=ledger.execute("""SELECT f.observation FROM external_findings f JOIN external_scans x USING(source,edition)
        JOIN discovery d ON d.key=f.source||'/'||f.edition
        WHERE f.finding_id=? AND f.available=1 AND x.status='complete' AND d.status='active'""",(key,)).fetchone()
    return json.loads(row['observation']) if row else None

def intake(db,ledger,now,limit,state):
    """Separate bounded cursor, preserving ordinary queue/generations/receipt history."""
    if not table_exists(ledger):return 0
    cursor=db.execute('SELECT after_key FROM external_intake WHERE singleton=1').fetchone()[0]
    rows=ledger.execute('SELECT finding_id,observation FROM external_findings WHERE finding_id>? ORDER BY finding_id LIMIT ?',(cursor,limit)).fetchall()
    count=0
    for row in rows:
        key=row['finding_id'];seen=json.loads(row['observation']);available=current(ledger,key) is not None
        prior=db.execute('SELECT * FROM work WHERE hold_key=?',(key,)).fetchone()
        if not available and not prior:continue
        if prior is None:
            db.execute('INSERT INTO work(id,hold_key,first_seen,available,observation) VALUES(?,?,?,?,?)',
                (seen['id'],key,seen['firstSeen'],True,canonical(seen).decode()))
            state.store_profile(db,seen);state.event(db,seen['id'],now,'external_finding_opened',seen);count+=1
        else:
            require(prior['id']==seen['id'] and json.loads(prior['observation'])==seen,'external_finding_work_identity_changed')
            if prior['available']!=available:
                db.execute('UPDATE work SET available=? WHERE id=?',(available,seen['id']))
                state.event(db,seen['id'],now,'external_finding_reopened' if available else 'external_finding_no_current_evidence',{'findingId':key});count+=1
    following=rows[-1]['finding_id'] if len(rows)==limit else ''
    if cursor!=following:db.execute('UPDATE external_intake SET after_key=? WHERE singleton=1',(following,))
    return count
