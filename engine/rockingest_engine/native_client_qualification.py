"""Qualification-owned 48h client freeze. No Docker, host or provider access."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import time
from datetime import datetime,timezone

from .db import audit,connect

RESOURCE='864acdb8-cfb4-50c1-82a1-588a2972fe92'
ACTION='native-clients.freeze'
CLOSE='native-clients.freeze-closed'
PURPOSE='unattended_48h_qualification'
SECONDS=172800
HEX=re.compile(r'[a-f0-9]{64}\Z')
OID=re.compile(r'[a-f0-9]{40}\Z')
IMAGE=re.compile(r'sha256:[a-f0-9]{64}\Z')
COMMANDS={'codex','claude','gemini','grok'}

def need(ok,code):
    if not ok:raise ValueError(code)

def digest(value):
    return sha256(json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()).hexdigest()

def validate(manifest):
    need(isinstance(manifest,dict) and set(manifest)=={'contract','windowId','releaseCommit','releaseTree',
         'pinsSha256','roleImages','clients','durationSeconds','purpose'} and
         manifest['contract']=='rockingest.native-client-freeze.v1' and manifest['purpose']==PURPOSE and
         HEX.fullmatch(manifest['windowId']) and OID.fullmatch(manifest['releaseCommit']) and
         OID.fullmatch(manifest['releaseTree']) and HEX.fullmatch(manifest['pinsSha256']) and
         manifest['durationSeconds']==SECONDS and {'engine','automation'}<=set(manifest['roleImages'])<=
         {'engine','automation','ingestion'} and all(IMAGE.fullmatch(x) for x in manifest['roleImages'].values()) and
         set(manifest['clients'])==COMMANDS and all(set(v)=={'version','artifactSha256'} and
            re.fullmatch(r'\d+\.\d+\.\d+',v['version']) and HEX.fullmatch(v['artifactSha256']) for v in manifest['clients'].values()),
         'unattended_native_client_witness_invalid')
    return manifest

def paced_hash(path):
    h=sha256();since=0
    with Path(path).open('rb') as stream:
        while chunk:=stream.read(1024*1024):
            h.update(chunk);since+=len(chunk)
            if since>=4*1024*1024:time.sleep(0.10);since=0
    return h.hexdigest()


def verify_runtime(manifest,*,pins_path=Path('/app/native-client-pins.json'),which=shutil.which,prefixes=None):
    validate(manifest)
    # Immutable own client bytes are independently readable inside the engine;
    # the other exact image IDs belong to the externally checked launch
    # witness. No host socket, git credentials, provider turns or Docker.
    need(os.environ.get('ROCKINGEST_ENGINE_REVISION')==manifest['releaseCommit'],
         'unattended_native_client_runtime_revision_changed')
    raw=pins_path.read_bytes();need(sha256(raw).hexdigest()==manifest['pinsSha256'],'unattended_native_client_pins_changed')
    pins=json.loads(raw);rows=pins['providers']
    need(len(rows)==4 and {r['command'] for r in rows}==COMMANDS,'unattended_native_client_roster_changed')
    for row in rows:
        expected=manifest['clients'][row['command']]
        need(expected=={'version':row['version'],'artifactSha256':digest({'integrity':row['integrity'],'linuxX64':row['linuxX64']})},
             'unattended_native_client_pin_changed')
    prefixes=prefixes or [Path('/opt/rockingest-native-clients-'+manifest['pinsSha256'][:16]),Path('/opt/rockingest-native-clients')]
    active={command:Path(which(command) or '/missing-native-client').resolve(strict=True) for command in COMMANDS}
    receipts=[]
    for prefix in prefixes:
        if not all(p.is_relative_to(prefix) for p in active.values()):continue
        path=prefix/'share/rockingest/native-client-build.json'
        if not path.is_file():continue
        raw=path.read_bytes();doc=json.loads(raw)
        need(doc['contract']=='rockingest.native-client-build.v1' and doc['role']=='engine' and
             doc['pinSha256']==manifest['pinsSha256'] and {r['command'] for r in doc['providers']}==COMMANDS and
             len(doc['providers'])==4,'unattended_native_client_receipt_changed')
        for r in doc['providers']:
            p=(prefix/r['actualBin']).resolve(strict=True)
            need(p==active[r['command']] and r['version']==manifest['clients'][r['command']]['version'] and
                 paced_hash(p)==r['executableSha256'],'unattended_native_client_executable_changed')
        receipts.append(sha256(raw).hexdigest())
    need(len(receipts)==1,'unattended_native_client_runtime_receipt_missing')
    return {'releaseCommit':manifest['releaseCommit'],'pinsSha256':manifest['pinsSha256'],'engineBuildReceiptSha256':receipts[0]}

def _row(db,action,window=None):
    key="details->'manifest'->>'windowId'" if action==ACTION else "details->>'windowId'"
    extra=f' AND {key}=%s' if window else ''
    params=(RESOURCE,action,window) if window else (RESOURCE,action)
    return db.execute('SELECT id,details,extract(epoch FROM created_at)::bigint AS created_at FROM audit'
        ' WHERE resource_id=%s AND action=%s'+extra+' ORDER BY created_at DESC,id DESC LIMIT 1',params).fetchone()

def _now(db):
    return db.execute('SELECT floor(extract(epoch FROM clock_timestamp()))::bigint AS at').fetchone()['at']

def window(db,window_id=None):
    event=_row(db,ACTION,window_id);now=_now(db)
    if not event:return None
    d=event['details'];m=d['manifest']
    need(digest(m)==d['manifestSha256'] and d['untilAt']==d['startedAt']+SECONDS and
         abs(d['startedAt']-event['created_at'])<=2,'unattended_native_client_freeze_invalid')
    closed=_row(db,CLOSE,m['windowId'])
    if closed:
        c=closed['details']
        need(c['windowId']==m['windowId'] and c['manifestSha256']==d['manifestSha256'] and
             c['closedAt']>=d['startedAt'] and c['closedAt']<=now+2,'unattended_native_client_freeze_invalid')
    return {'auditId':event['id'],**d,'closure':None if not closed else {'auditId':closed['id'],**closed['details']},
            'databaseNow':now}

def acquire(manifest,*,connection=connect):
    validate(manifest)
    with connection(5000) as db:
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended('native-clients.freeze',0))")
        exact=window(db,manifest['windowId'])
        if exact:
            need(exact['manifest']==manifest,'unattended_native_client_freeze_changed')
            return exact,False
        opening=_row(db,'native-clients.activation-open')
        ending=_row(db,'native-clients.activation-closed')
        need(not opening or ending and ending['details']['operationId']==opening['details']['operationId'],
             'unattended_native_client_activation_unconfirmed')
        latest=window(db)
        need(not latest or latest['closure'] is not None or latest['databaseNow']>=latest['untilAt'],
             'unattended_native_client_other_freeze_active')
        now=_now(db)
        details={'manifest':manifest,'manifestSha256':digest(manifest),'startedAt':now,'untilAt':now+SECONDS}
        # Same existing indexed durable audit resource and advisory lock as
        # the ordinary external native-client activation fence.
        from .db import Jsonb
        db.execute('INSERT INTO audit(actor_id,action,resource_id,details,created_at) VALUES(NULL,%s,%s,%s,to_timestamp(%s))',
                   (ACTION,RESOURCE,Jsonb(details),now))
        exact=window(db,manifest['windowId'])
        need(exact and exact['manifest']==manifest,'unattended_native_client_freeze_write_unconfirmed')
        return exact,True

def close(manifest,receipt,outcome,*,connection=connect):
    validate(manifest);need(HEX.fullmatch(receipt) and outcome in ('qualified','refused','interrupted','elapsed'),
                           'unattended_native_client_close_invalid')
    with connection(5000) as db:
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended('native-clients.freeze',0))")
        exact=window(db,manifest['windowId'])
        need(exact and exact['manifest']==manifest,'unattended_native_client_freeze_changed')
        if exact['closure']:
            need(exact['closure']['outcome']==outcome and exact['closure']['qualificationReceiptSha256']==receipt,
                 'unattended_native_client_close_changed')
            return exact
        now=_now(db)
        need(outcome=='interrupted' or now>=exact['untilAt'],'unattended_native_client_48h_not_elapsed')
        from .db import Jsonb
        d={'windowId':manifest['windowId'],'manifestSha256':exact['manifestSha256'],
           'qualificationReceiptSha256':receipt,'outcome':outcome,'closedAt':now}
        db.execute('INSERT INTO audit(actor_id,action,resource_id,details,created_at) VALUES(NULL,%s,%s,%s,to_timestamp(%s))',
                   (CLOSE,RESOURCE,Jsonb(d),now))
        return window(db,manifest['windowId'])

def timestamp(seconds):
    return datetime.fromtimestamp(seconds,timezone.utc).isoformat()
