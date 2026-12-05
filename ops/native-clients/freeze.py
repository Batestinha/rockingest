#!/usr/bin/env python3
"""Durable production client freeze, using the existing indexed engine audit.

There is no source/owner or provider-policy mutation. An exact release/client
manifest is recorded once as a machine audit event. All ordinary direct client
image activation uses the same host lock and checks the DB fence.
"""
from contextlib import contextmanager
from hashlib import sha256
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import subprocess

RESOURCE='864acdb8-cfb4-50c1-82a1-588a2972fe92'
ACTION='native-clients.freeze'
CLOSE_ACTION='native-clients.freeze-closed'
LOCK=Path('/run/lock/rockingest-native-client-freeze.lock')
DATABASE='rockingest_engine_v1'
DATABASE_CONTAINER='rockingest-database-1'
CLIENTS=('codex','claude','gemini','grok')
ROLES=('engine','automation','ingestion')
SHA=re.compile(r'[a-f0-9]{64}\Z')
OID=re.compile(r'[a-f0-9]{40}\Z')
IMAGE=re.compile(r'sha256:[a-f0-9]{64}\Z')
VERSION=re.compile(r'[0-9A-Za-z][0-9A-Za-z.+_-]{0,100}\Z')
LATEST=f"""SELECT id,details,extract(epoch FROM created_at)::bigint AS created_at
 FROM audit WHERE resource_id='{RESOURCE}'::uuid AND action='{ACTION}' ORDER BY created_at DESC,id DESC LIMIT 1"""
LATEST_CLOSE=f"""SELECT id,details,extract(epoch FROM created_at)::bigint AS created_at
 FROM audit WHERE resource_id='{RESOURCE}'::uuid AND action='{CLOSE_ACTION}' ORDER BY created_at DESC,id DESC LIMIT 1"""
READ=f"""BEGIN READ ONLY; SET LOCAL statement_timeout='2500ms';
SELECT jsonb_build_object('now',floor(extract(epoch FROM clock_timestamp()))::bigint,
 'event',(SELECT to_jsonb(event) FROM ({LATEST}) AS event),
 'closed',(SELECT to_jsonb(event) FROM ({LATEST_CLOSE}) AS event));
ROLLBACK;"""

def need(ok,code):
    if not ok:raise ValueError(code)

def canonical(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()

def digest(value):
    return sha256(canonical(value)).hexdigest()

def read_pin(path,expected,*,cap=128*1024,owner=0):
    path=Path(path).absolute();info=path.lstat()
    need(path==path.resolve(strict=True) and stat.S_ISREG(info.st_mode) and info.st_uid==owner and
         info.st_mode&0o022==0 and 0<info.st_size<=cap,'native_client_freeze_untrusted_input')
    raw=path.read_bytes();need(SHA.fullmatch(expected) and sha256(raw).hexdigest()==expected,'native_client_freeze_input_changed')
    return json.loads(raw)

def sql(script):
    # Fixed trusted local PostgreSQL role/path used by ordinary engine host
    # operators. Never print a query error, DSN or raw account configuration.
    result=subprocess.run(['docker','exec','-i',DATABASE_CONTAINER,'psql','-XAtq','-v','ON_ERROR_STOP=1',
                           '-U','climbing','-d',DATABASE],input=script.encode(),capture_output=True,timeout=12)
    need(result.returncode==0 and 0<len(result.stdout)<=128*1024,'native_client_freeze_database_unavailable')
    try:return json.loads(result.stdout)
    except (ValueError,UnicodeError):raise ValueError('native_client_freeze_database_unavailable') from None

def validate_manifest(value):
    need(isinstance(value,dict) and set(value)=={'contract','windowId','releaseCommit','releaseTree','pinsSha256','roleImages','clients','durationSeconds','purpose'}
         and value['contract']=='rockingest.native-client-freeze.v1' and SHA.fullmatch(value['windowId']) and
         OID.fullmatch(value['releaseCommit']) and OID.fullmatch(value['releaseTree']) and
         SHA.fullmatch(value['pinsSha256']) and value['durationSeconds']==172800 and value['purpose'] in ('manual_48h','daily_native_client_qualification') and
         isinstance(value['roleImages'],dict) and {'engine','automation'}<=set(value['roleImages'])<=set(ROLES) and
         all(IMAGE.fullmatch(v) for v in value['roleImages'].values()) and
         isinstance(value['clients'],dict) and set(value['clients'])==set(CLIENTS),'native_client_freeze_manifest_invalid')
    for entry in value['clients'].values():
        need(isinstance(entry,dict) and set(entry)=={'version','artifactSha256'} and
             VERSION.fullmatch(entry['version']) and SHA.fullmatch(entry['artifactSha256']),'native_client_freeze_manifest_invalid')
    return value

def status(*,execute=sql):
    raw=execute(READ)
    need(isinstance(raw,dict) and set(raw)=={'now','event','closed'} and type(raw['now']) is int,'native_client_freeze_database_invalid')
    now=raw['now'];event=raw['event']
    if event is None:
        need(raw['closed'] is None,'native_client_freeze_database_invalid')
        return {'contract':'rockingest.native-client-freeze-status.v1','state':'clear','databaseNow':now,'fence':None}
    need(set(event)=={'id','created_at','details'} and type(event['id']) is int and type(event['created_at']) is int,
         'native_client_freeze_database_invalid')
    details=event['details']
    need(isinstance(details,dict) and set(details)=={'manifest','startedAt','untilAt','manifestSha256'} and
         type(details['startedAt']) is int and type(details['untilAt']) is int and
         details['untilAt']==details['startedAt']+172800 and abs(details['startedAt']-event['created_at'])<=2 and
         details['startedAt']<=now+2,'native_client_freeze_database_invalid')
    manifest=validate_manifest(details['manifest'])
    need(details['manifestSha256']==digest(manifest),'native_client_freeze_database_invalid')
    closed=raw['closed'];closure=None
    if closed is not None:
        need(set(closed)=={'id','created_at','details'} and type(closed['id']) is int and type(closed['created_at']) is int,
             'native_client_freeze_database_invalid')
        c=closed['details']
        need(set(c)=={'windowId','manifestSha256','qualificationReceiptSha256','outcome','closedAt'} and
             SHA.fullmatch(c['windowId']) and SHA.fullmatch(c['manifestSha256']) and
             SHA.fullmatch(c['qualificationReceiptSha256']) and c['outcome'] in ('qualified','refused','superseded','interrupted') and
             type(c['closedAt']) is int and abs(c['closedAt']-closed['created_at'])<=2,
             'native_client_freeze_database_invalid')
        if c['windowId']==manifest['windowId']:
            need(c['manifestSha256']==details['manifestSha256'] and manifest['purpose']=='daily_native_client_qualification'
                 and details['startedAt']<=c['closedAt']<=now+2,'native_client_freeze_database_invalid')
            closure={'auditId':closed['id'],**c}
    return {'contract':'rockingest.native-client-freeze-status.v1','state':'frozen' if now<details['untilAt'] and closure is None else 'clear',
            'databaseNow':now,'fence':{'auditId':event['id'],**details,'closure':closure}}

@contextmanager
def host_lock(path=LOCK):
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('ab') as stream:
        fcntl.flock(stream,fcntl.LOCK_EX)
        yield

def verify_live_release(manifest):
    env={}
    for line in Path('/etc/topomare/rockingest/direct-releases/current.env').read_text().splitlines():
        if not line or line.startswith('#'):continue
        k,sep,v=line.partition('=');need(sep and k not in env,'native_client_freeze_live_identity_changed')
        env[k]=v
    need(env.get('ROCKINGEST_RELEASE_COMMIT')==manifest['releaseCommit'] and
         env.get('ROCKINGEST_RELEASE_TREE')==manifest['releaseTree'],'native_client_freeze_live_identity_changed')
    for role,expected in manifest['roleImages'].items():
        key='ROCKINGEST_'+role.upper()+'_IMAGE'
        reference=env.get(key)
        need(reference and '@sha256:' in reference,'native_client_freeze_live_identity_changed')
        value=subprocess.run(['docker','image','inspect','--format','{{.Id}}',reference],
                             capture_output=True,text=True,timeout=10)
        need(value.returncode==0 and value.stdout.strip()==expected,'native_client_freeze_live_identity_changed')
        if role=='engine':
            peer=subprocess.run(['docker','inspect','--format','{{.Image}}','rockingest-engine-1'],
                                 capture_output=True,text=True,timeout=10)
            need(peer.returncode==0 and peer.stdout.strip()==expected,'native_client_freeze_live_identity_changed')


def freeze(manifest,*,execute=sql,verify=verify_live_release,lock=host_lock):
    manifest=validate_manifest(manifest)
    with lock():
        verify(manifest)
        current=status(execute=execute);old=current['fence']
        if old and old['manifest']['windowId']==manifest['windowId']:
            need(old['manifest']==manifest,'native_client_freeze_window_identity_changed')
            return current
        need(current['state']=='clear','native_client_freeze_existing_window')
        encoded=canonical(manifest).decode().replace("'","''")
        # Same fixed resource/action, bounded by the existing
        # audit_resource_action_time index. Advisory lock also serializes
        # independent host operators; no update of settings or facts.
        query=f"""BEGIN; SET LOCAL statement_timeout='2500ms'; SET LOCAL lock_timeout='2500ms';
SELECT pg_advisory_xact_lock(hashtextextended('{ACTION}',0)) IS NULL;
WITH latest AS ({LATEST}), last_close AS ({LATEST_CLOSE}), clock AS (SELECT floor(extract(epoch FROM clock_timestamp()))::bigint AS at)
INSERT INTO audit(actor_id,action,resource_id,details,created_at)
SELECT NULL,'{ACTION}','{RESOURCE}'::uuid,
 jsonb_build_object('manifest','{encoded}'::jsonb,'manifestSha256','{digest(manifest)}',
                    'startedAt',clock.at,'untilAt',clock.at+172800),to_timestamp(clock.at)
 FROM clock WHERE NOT EXISTS(SELECT 1 FROM latest WHERE (details->>'untilAt')::bigint>clock.at
 AND NOT EXISTS(SELECT 1 FROM last_close WHERE last_close.details->>'windowId'=latest.details->'manifest'->>'windowId'
 AND last_close.details->>'manifestSha256'=latest.details->>'manifestSha256'));
COMMIT;"""
        # PostgreSQL advisory lock returns an output row, but this write
        # command has no arbitrary result. Use fixed DO block for a JSON
        # acknowledgement to the same bounded command.
        query=query.replace(f"SELECT pg_advisory_xact_lock(hashtextextended('{ACTION}',0)) IS NULL;",
                            f"DO $$ BEGIN PERFORM pg_advisory_xact_lock(hashtextextended('{ACTION}',0)); END $$;")
        query=query.replace("COMMIT;","SELECT jsonb_build_object('written',true); COMMIT;")
        receipt=execute(query);need(receipt=={'written':True},'native_client_freeze_write_unavailable')
        result=status(execute=execute)
        need(result['state']=='frozen' and result['fence']['manifest']==manifest,'native_client_freeze_write_not_confirmed')
        return result


def close(window_id,qualification_receipt_sha,outcome,*,execute=sql):
    need(SHA.fullmatch(window_id) and SHA.fullmatch(qualification_receipt_sha) and
         outcome in ('qualified','refused','superseded','interrupted'),'native_client_freeze_close_invalid')
    with host_lock():
        current=status(execute=execute);fence=current['fence']
        need(fence and fence['manifest']['windowId']==window_id and
             fence['manifest']['purpose']=='daily_native_client_qualification','native_client_freeze_close_not_owned')
        if fence['closure']:
            need((fence['closure']['qualificationReceiptSha256'],fence['closure']['outcome'])==(qualification_receipt_sha,outcome),
                 'native_client_freeze_close_changed')
            return current
        query=f"""BEGIN; SET LOCAL statement_timeout='2500ms'; SET LOCAL lock_timeout='2500ms';
DO $$ BEGIN PERFORM pg_advisory_xact_lock(hashtextextended('{ACTION}',0)); END $$;
WITH latest AS ({LATEST}), last_close AS ({LATEST_CLOSE}), clock AS (SELECT floor(extract(epoch FROM clock_timestamp()))::bigint AS at)
INSERT INTO audit(actor_id,action,resource_id,details,created_at)
SELECT NULL,'{CLOSE_ACTION}','{RESOURCE}'::uuid,jsonb_build_object('windowId','{window_id}',
 'manifestSha256','{fence['manifestSha256']}','qualificationReceiptSha256','{qualification_receipt_sha}',
 'outcome','{outcome}','closedAt',clock.at),to_timestamp(clock.at) FROM clock
 WHERE EXISTS(SELECT 1 FROM latest WHERE details->'manifest'->>'windowId'='{window_id}'
 AND details->>'manifestSha256'='{fence['manifestSha256']}')
 AND NOT EXISTS(SELECT 1 FROM last_close WHERE details->>'windowId'='{window_id}');
SELECT jsonb_build_object('written',true); COMMIT;"""
        need(execute(query)=={'written':True},'native_client_freeze_close_unavailable')
        result=status(execute=execute)
        need(result['state']=='clear' and result['fence']['closure'] and
             result['fence']['closure']['qualificationReceiptSha256']==qualification_receipt_sha,
             'native_client_freeze_close_not_confirmed')
        return result


@contextmanager
def direct_activation(images,identity,*,read=status,lock=host_lock):
    affected=set(images)&set(ROLES)
    if not affected:
        yield
        return
    with lock():
        current=read()  # Unavailable/malformed DB state is never clear.
        need(current['state'] in ('clear','frozen'),'native_client_freeze_database_invalid')
        if current['state']=='frozen':
            frozen=current['fence']['manifest']['roleImages']
            need(affected<=set(frozen) and all(identity(images[role])['Id']==frozen[role] for role in affected),
                 'native_client_release_frozen')
        yield

def main():
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='action',required=True)
    sub.add_parser('status')
    x=sub.add_parser('freeze');x.add_argument('--manifest',type=Path,required=True);x.add_argument('--sha256',required=True)
    x.add_argument('--live-observation',type=Path,required=True);x.add_argument('--live-sha256',required=True)
    a=p.parse_args()
    need(os.geteuid()==0,'native_client_freeze_root_required')
    if a.action=='status':result=status()
    else:
        manifest=validate_manifest(read_pin(a.manifest,a.sha256))
        live=read_pin(a.live_observation,a.live_sha256)
        # Independently captured actual release/role/client identities, not
        # self-proclaimed hashes in a freeze request.
        need(live.get('contract')=='rockingest.native-client-freeze-live.v1' and
             live.get('releaseCommit')==manifest['releaseCommit'] and live.get('releaseTree')==manifest['releaseTree'] and
             live.get('pinsSha256')==manifest['pinsSha256'] and live.get('roleImages')==manifest['roleImages'] and
             live.get('clients')==manifest['clients'],'native_client_freeze_live_identity_changed')
        result=freeze(manifest)
    print(json.dumps(result,sort_keys=True))

if __name__=='__main__':main()
