#!/usr/bin/env python3
"""Checker-only ordinary upload and pre-reader zero-state witness.

Run in an already isolated private qualification API/PG/owner lane, with source
worker stopped and the ordinary pause set. This is never an internal actor
endpoint. No owner writes, source-reader invocation, grants or administrative SQL.
"""
import argparse
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit
from uuid import UUID,uuid4

import engineering_full_replay as replay

gate=replay.gate
CHUNK=8*1024*1024


def need(test,reason):
    replay.require(test,reason)


def stamp():
    return datetime.now(timezone.utc).isoformat()


def private_origin(value):
    url=urlsplit(value)
    need(url.scheme in ('http','https') and url.hostname and not url.username and not url.password and
         url.path in ('','/') and not url.query and not url.fragment,'private_ingress_origin_invalid')
    return value.rstrip('/')


def original_manifest(path,expected,media):
    total=sha256();chunks=[];size=0
    with path.open('rb') as stream:
        while data:=stream.read(CHUNK):
            total.update(data);chunks.append(sha256(data).hexdigest());size+=len(data)
            need(size<=10_000_000_000,'private_ingress_original_size_invalid')
    need(size and total.hexdigest()==expected,'private_ingress_original_digest_differs')
    return {'fileName':path.name,'mediaType':media,'sizeBytes':size,'chunkSizeBytes':CHUNK,
            'chunkSha256s':chunks,'expectedSha256':expected}


def upload(client,path,manifest):
    ident=str(uuid4());outcomes=[]
    def checked(reply):
        need(200<=reply.status_code<300 and len(reply.content)<=1024*1024,'private_ingress_http_refused')
        outcomes.append({'status':reply.status_code,'bodySha256':sha256(reply.content).hexdigest()})
        return reply.json()
    created=checked(client.post('/uploads',json={'requestId':ident,'manifest':manifest}))
    upload_id=str(UUID(created['uploadId']));route='/uploads/'+upload_id
    then=0
    with path.open('rb') as stream:
        for index,expected in enumerate(manifest['chunkSha256s']):
            data=stream.read(CHUNK)
            need(sha256(data).hexdigest()==expected,'private_ingress_original_changed_during_upload')
            then+=len(data)
            status=checked(client.put(route+'/chunks/'+str(index*CHUNK),content=data,
                                      headers={'content-type':'application/octet-stream','x-upload-sha256':expected}))
            need(status['uploadId']==upload_id and status['committedBytes']==then,'private_ingress_chunk_unacknowledged')
        need(not stream.read(1),'private_ingress_original_changed_during_upload')
    reply=client.post(route+'/complete')
    body=checked(reply)
    need(then==manifest['sizeBytes'] and body['capture']['state']=='accepted' and
         body['verifiedSha256']==manifest['expectedSha256'] and body['preparation']['status']=='queued',
         'private_ingress_capture_not_queued')
    return {'requestId':ident,'uploadId':upload_id,'captureReply':body,'http':outcomes,
            'finalStatus':reply.status_code,'finalBodySha256':sha256(reply.content).hexdigest(),
            'finalBodyUtf8':reply.content.decode('utf-8')}


def owner_count(db,source):
    with db.transaction():
        db.execute('SET TRANSACTION READ ONLY')
        return db.execute('SELECT count(*) n FROM climbing.climb_deliveries WHERE source_id=%s',(source,)).fetchone()['n']


def source_census(db,source,sha):
    with db.transaction():
        db.execute('SET TRANSACTION READ ONLY')
        need(db.execute("SELECT current_setting('rockingest.qualification',true) lane").fetchone()['lane']=='foreground',
             'private_ingress_not_qualification')
        settings=db.execute('SELECT paused FROM settings WHERE id=1').fetchone()
        need(settings and settings['paused'] is True,'private_ingress_source_reader_not_paused')
        v=db.execute("""SELECT id::text edition,number,sha256,original_blob,current FROM versions
            WHERE source_id=%s AND current LIMIT 2""",(source,)).fetchall()
        need(len(v)==1 and v[0]['number']==1 and v[0]['sha256']==sha and v[0]['original_blob']==sha,
             'private_ingress_current_source_differs')
        edition=v[0]['edition']
        counts=db.execute("""SELECT
            (SELECT count(*) FROM facts WHERE version_id=%s) AS "sourceFacts",
            (SELECT count(*) FROM units WHERE version_id=%s AND kind='source_entry_inventory') AS "sourceInventories",
            (SELECT count(*) FROM climb_outbox WHERE source_id=%s) AS "sourceOutbox",
            (SELECT count(*) FROM source_import_sections WHERE version_id=%s) AS sections,
            (SELECT count(*) FROM climb_assemblies WHERE version_id=%s) AS assemblies,
            (SELECT count(*) FROM pages WHERE version_id=%s) AS pages""",(edition,edition,source,edition,edition,edition)).fetchone()
        jobs=db.execute("""SELECT id::text id,state,attempts,input->>'step' AS step FROM source_import_runs
                           WHERE version_id=%s ORDER BY id LIMIT 33""",(edition,)).fetchall()
        need(all(n==0 for n in counts.values()) and 1<=len(jobs)<=32 and
             all(j['state']=='ready' and j['attempts']==0 for j in jobs),
             'private_ingress_not_pre_reader_admission')
    return {'editionId':edition,'counts':counts,'jobs':jobs,'paused':True,'current':True}


def capture(args):
    import httpx
    import psycopg
    from psycopg.rows import dict_row
    from rockingest_engine.db import database_url
    root=replay.review.checked_directory(args.root.absolute())
    need(args.confirm_private_qualification=='workers-stopped-and-paused','private_ingress_quiescence_not_confirmed')
    need(args.original_sha256 in gate.FULL_ORIGINALS,'private_ingress_original_not_registered')
    media='application/pdf' if args.original_sha256.startswith('e9d63ad3') else 'application/zip'
    manifest=original_manifest(args.original,args.original_sha256,media)
    headers={'x-engine-token':args.engine_token_file.read_text().strip(),'x-engine-actor':str(UUID(args.actor))}
    owner_headers={'authorization':'Bearer '+args.owner_token_file.read_text().strip()}
    with closing(psycopg.connect(database_url(),autocommit=True,row_factory=dict_row,
              options='-c statement_timeout=8000 -c default_transaction_read_only=on')) as db, closing(
              psycopg.connect(args.owner_database_url_file.read_text().strip(),autocommit=True,row_factory=dict_row,
              options='-c statement_timeout=8000 -c default_transaction_read_only=on')) as owner:
        # Same exact session lock as the normal deterministic worker. It is
        # not an admission bypass and cannot persist after this process.
        need(db.execute("SELECT pg_try_advisory_lock(hashtext('rockingest-deterministic-reader')) locked").fetchone()['locked'],
             'private_ingress_native_reader_active')
        try:
            need(db.execute("SELECT current_setting('rockingest.qualification',true) lane").fetchone()['lane']=='foreground',
                 'private_ingress_not_qualification')
            need(db.execute('SELECT paused FROM settings WHERE id=1').fetchone()['paused'] is True,
                 'private_ingress_source_reader_not_paused')
            need(not db.execute('SELECT 1 FROM versions WHERE sha256=%s LIMIT 1',(args.original_sha256,)).fetchone(),
                 'private_ingress_original_already_admitted')
            begin=stamp()
            with httpx.Client(base_url=private_origin(args.engine_origin),headers=headers,timeout=90,follow_redirects=False,
                              trust_env=False) as client:
                raw=upload(client,args.original,manifest)
            # Preserve real HTTP receipt immediately; no invented edition if
            # a later check fails. A failure must retain custody, not resume.
            rid=raw['requestId']
            raw_http=replay.put(root,'ordinary-upload-http-'+rid,{'startedAt':begin,'finishedAt':stamp(),'raw':raw,
                'originalSha256':args.original_sha256})
            source=str(UUID(raw['captureReply']['capture']['id']))
            census=source_census(db,source,args.original_sha256)
            need(owner_count(owner,source)==0,'private_ingress_owner_receipts_exist')
            # Explicit private CA, not ambient trust_env (which is disabled).
            import ssl
            trust=ssl.create_default_context(cafile=str(args.tls_ca_file)) if args.tls_ca_file else True
            with httpx.Client(base_url=private_origin(args.owner_origin),headers=owner_headers,timeout=15,
                              follow_redirects=False,trust_env=False,verify=trust) as client:
                response=client.get('/v1/climbing/sources/'+source+'/assembly-snapshot')
                need(response.status_code==200 and len(response.content)<=1024*1024,'private_ingress_owner_readback_unavailable')
                body=response.json()
                need(body.get('sourceId')==source and body.get('records')==[] and body.get('heads')==[],
                     'private_ingress_owner_state_not_empty')
                owner_before=replay.put(root,'ordinary-owner-before-'+rid,{'status':response.status_code,
                    'bodySha256':sha256(response.content).hexdigest(),'body':body,'bodyUtf8':response.content.decode('utf-8')})
            bind={'sourceId':source,'editionId':census['editionId'],'originalSha256':args.original_sha256}
            observation={'contract':'rockingest.independent-original-intake-http.v1','bind':bind,'method':'ordinary_upload',
                'status':raw['finalStatus'],'bodySha256':raw['finalBodySha256'],'admittedState':'queued_before_reader'}
            intake=replay.put(root,'ordinary-original-admission-'+rid,observation)
            derived={k:census['counts'][k] for k in ('sourceFacts','sourceInventories','sourceOutbox')}
            derived['ownerReceipts']=0
            final=replay.put(root,'ordinary-pre-reader-census-'+rid,{'bind':bind,'admission':intake,
                'census':census,'derived':derived,'current':True,'observedAt':stamp(),
                'rawHttp':raw_http,'ownerBefore':owner_before})
            print(gate.canonical({'admission':intake,'zeroCensus':final,'source':bind}).decode())
        finally:
            db.execute("SELECT pg_advisory_unlock(hashtext('rockingest-deterministic-reader'))")


def checkpoint(args):
    root=replay.review.checked_directory(args.root.absolute())
    def read(path):return replay.load_checked(root,replay.descriptor(root,path))
    data=read(args.zero_census)
    need(data.get('derived')==replay.ZERO and data.get('current') is True and data['census']['paused'] is True,
         'private_ingress_not_pre_reader_admission')
    # Each state descriptor is the independently sealed physical snapshot
    # manifest (not a mutable directory name and not the database password).
    manifests={};snapshots={}
    for prefix,path in (('producer',args.producer_snapshot_manifest),('receiver',args.receiver_snapshot_manifest),
                        ('storage',args.storage_snapshot_manifest)):
        spec=replay.descriptor(root,path)
        observed=read(path)
        need(observed.get('contract')=='rockingest.independent-quiesced-snapshot.v1' and
             observed.get('component')==prefix and observed.get('bind')==data['bind'] and
             observed.get('zeroCensusSha256')==replay.descriptor(root,args.zero_census)['sha256'] and
             observed.get('quiesced') is True and gate.token(observed.get('snapshotId')) and
             isinstance(observed.get('stateManifest'),dict) and
             observed['stateManifest'].get('sha256')==observed.get('stateManifestSha256'),
             'private_ingress_snapshot_manifest_invalid')
        replay.load_checked(root,observed['stateManifest'],decode=False)
        manifests[prefix+'StateSha256']=spec['sha256'];snapshots[prefix]=spec
    value={'contract':'rockingest.independent-pre-reader-admission.v1',**data['bind'],'method':'ordinary_upload',
           'intakeHttpSha256':data['admission']['sha256'],'checkpointId':gate.digest([data['bind'],manifests]),
           **manifests,'derived':data['derived'],'current':True}
    print(gate.canonical({'originalSha256':data['bind']['originalSha256'],'admission':data['admission'],
          'checkpoint':replay.put(root,'pre-reader-checkpoint-'+value['checkpointId'],value),
          'zeroCensus':replay.descriptor(root,args.zero_census),'snapshots':snapshots}).decode())


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='phase',required=True)
    a=sub.add_parser('capture-upload')
    a.add_argument('--root',type=Path,required=True)
    a.add_argument('--original',type=Path,required=True)
    a.add_argument('--original-sha256',required=True)
    a.add_argument('--actor',required=True)
    a.add_argument('--engine-origin',required=True)
    a.add_argument('--engine-token-file',type=Path,required=True)
    a.add_argument('--owner-origin',required=True)
    a.add_argument('--tls-ca-file',type=Path,help='Explicit private issuer CA, never disable certificate verification')
    a.add_argument('--owner-token-file',type=Path,required=True)
    a.add_argument('--owner-database-url-file',type=Path,required=True)
    a.add_argument('--confirm-private-qualification',required=True)
    b=sub.add_parser('checkpoint')
    for name in ('root','zero-census','producer-snapshot-manifest','receiver-snapshot-manifest','storage-snapshot-manifest'):
        b.add_argument('--'+name,type=Path,required=True)
    args=parser.parse_args()
    try:
        (capture if args.phase=='capture-upload' else checkpoint)(args)
        return 0
    except (gate.GateError,replay.review.ReviewError) as error:
        print(gate.canonical({'error':str(error)}).decode(),file=sys.stderr)
    except Exception:
        # Driver/HTTP/DB exceptions can include credential-bearing connection details.
        print(gate.canonical({'error':'private_pre_reader_capture_unavailable'}).decode(),file=sys.stderr)
    return 2


if __name__=='__main__':
    raise SystemExit(main())
