"""Arm an independent observer for one new, ordinary registration of an annotated PDF."""
import argparse
from datetime import datetime
import fcntl
from hashlib import file_digest, sha256
from http.client import HTTPException
import json
import os
from pathlib import Path
import signal
import ssl
import sys
import time
from types import SimpleNamespace
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import psycopg

from rockingest_engine import blobs, source_imports
from rockingest_engine.db import connect, digest
from compare_foreground_guide import read_reference, registered_reference
from fetch_native_evidence import (NativeEvidenceRefused, NativeEvidenceUnavailable, RETRYABLE_STATUSES,
                                   fetch_native_evidence, retry_after_seconds, valid_sha)
from interrupted_foreground import INTERRUPTED_EMPTY
from managed_lost_ack import journal_path
from record_publication_checks import PublicationChanged, assert_current_publications, record_views
from score_registered_boulder_guide import publication_keys, reader_status
from verify_foreground_photo import inspect as inspect_photos, read as read_photo_peer
from verify_foreground_result import publication_rows, score
from verify_source_recordings import inspect as inspect_recordings


ARTIFACTS = ('run.json', 'source-reading.json', 'owner-before.json', 'owner-after.json')
PHOTO_FILES = (*ARTIFACTS, 'archive-receipt.json', 'owner-published.json', 'photos.json', 'native-keys.json')
EVIDENCE_FILES = (*PHOTO_FILES, 'native-recordings.jsonl', 'native-score.json', 'full-comparison.json')
MAX_AUDITS = 4
MAX_TEMPORARY_RETRIES = 5
MAX_ARTIFACT_BYTES = 64 * 1024**2
MAX_ERROR_BYTES = 4096
DB_CREDENTIAL_ERRORS = (psycopg.errors.InvalidAuthorizationSpecification,psycopg.errors.InvalidPassword)


class DeadlineExceeded(Exception):
    pass


class PeerFailure(Exception):
    def __init__(self, service, operation, *, status=None, key=None, retry_after=0, problem=None):
        self.status=status
        self.retry_after=retry_after
        self.details={'service':service,'operation':operation}
        if status is not None:
            self.details['httpStatus']=status
        if key is not None:
            self.details['errorKey']=key
        result=f'returned HTTP {status}' if status is not None else problem
        super().__init__(f'{service} {operation} {result}'+(f' ({key})' if key else ''))


class PeerUnavailable(PeerFailure):
    pass


class PeerRefused(PeerFailure):
    pass


class RetryExhausted(ValueError):
    def __init__(self, failure):
        self.details={key:value for key,value in failure.items() if key not in ('type','reason')}
        super().__init__(f"The verifier exhausted its temporary-failure retries. {failure['reason']}")


def load(path):
    return json.loads(path.read_bytes())


def sha(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def write(path, data):
    """Replace a checkpoint atomically, retaining its predecessor on interruption."""
    scratch=path.with_name('.'+path.name+'.tmp')
    scratch.unlink(missing_ok=True)
    try:
        with scratch.open('xb') as staged:
            staged.write(data)
            staged.flush()
            os.fsync(staged.fileno())
        os.replace(scratch,path)
    finally:
        scratch.unlink(missing_ok=True)
    fd=os.open(path.parent,os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def save(path, value):
    write(path,(json.dumps(value,ensure_ascii=False,indent=2)+'\n').encode())


def database_identity(db):
    return {name:getattr(db.info,name) for name in ('host','port','dbname','user')}


def registered_upload(db, expected):
    return db.execute('''SELECT s.id AS source,v.id AS version,s.kind,s.scope,s.parent_id,
        s.created_at,s.retired_at,v.captured_at,v.number,v.sha256,v.original_blob,v.media_type
        FROM sources s LEFT JOIN versions v ON v.source_id=s.id AND v.current
        WHERE s.identity=%s''',('file:'+expected,)).fetchone()


def bind_upload(row, state):
    if not row:
        if state.get('edition'):
            raise ValueError('The selected PDF registration disappeared')
        return None
    expected=state['sourceSha256']
    armed_at=datetime.fromisoformat(state['armedAt'])
    if (row['kind']!='file' or row['scope']=='attachment' or row['parent_id'] or row['retired_at'] or
            row['number']!=1 or row['media_type']!='application/pdf' or
            row['sha256']!=expected or row['original_blob']!=expected):
        raise ValueError('The matching upload is not a current original PDF registration')
    if min(row['created_at'],row['captured_at'])<armed_at:
        raise ValueError('The matching PDF was registered before this verifier was armed')
    edition={k:str(row[k]) for k in ('source','version')}
    if state.get('edition') and state['edition']!=edition:
        raise ValueError('The selected PDF registration changed')
    return edition


def peer_endpoint(path):
    if path.startswith('/v1/providers/rockdb-explorer/media/climbing/'):
        return 'RockDev','published drawing media GET'
    if path.startswith('/v1/rockdev-projections/source-maps/'):
        return 'Catalog','source media GET'
    if path.startswith('/v1/climbing/sources/') and path.endswith('/assembly-snapshot'):
        return 'Rockexplorer','source assembly snapshot GET'
    if path.startswith('/v1/climbing/sources/') and path.endswith('/public-appearance-cuts'):
        return 'Rockexplorer','public appearance cuts POST'
    if path.startswith('/v1/source-copies/'):
        return 'RockDB archive','source copy receipt GET'
    return 'Evidence peer','GET'


def known_error(error, peer):
    if getattr(error,'fp',None) is None:
        return None
    try:
        body=error.read(MAX_ERROR_BYTES+1)
        if len(body)>MAX_ERROR_BYTES:
            return None
        parsed=json.loads(body)
    except (ValueError,OSError,HTTPException):
        return None
    if (peer==('RockDev','published drawing media GET') and isinstance(parsed,dict) and
            parsed.get('error')=='media_provider_unavailable'):
        return 'media_provider_unavailable'
    if (peer==('Rockexplorer','public appearance cuts POST') and isinstance(parsed,dict) and
            parsed.get('error')=='public_appearance_epoch_changed'):
        return 'public_appearance_epoch_changed'
    return None


def read_peer(origin, path, token, ca, limit, *, body=None):
    peer=peer_endpoint(path)
    try:
        return read_photo_peer(origin,path,token,ca,limit,follow_redirects=False,**({'body':body} if body is not None else {}))
    except HTTPError as error:
        try:
            key=known_error(error,peer)
            retryable=error.code in RETRYABLE_STATUSES
            header=error.headers.get('Retry-After','') if retryable and error.headers else ''
            retry_after=retry_after_seconds(header[:128])
        finally:
            error.close()
        failure=PeerUnavailable if retryable else PeerRefused
        raise failure(*peer,status=error.code,key=key,retry_after=retry_after) from None
    except URLError as error:
        if isinstance(error.reason,ssl.SSLError):
            raise PeerRefused(*peer,problem='failed TLS validation') from None
        raise PeerUnavailable(*peer,problem='could not be reached') from None
    except ssl.SSLError:
        raise PeerRefused(*peer,problem='failed TLS validation') from None
    except (TimeoutError,ConnectionError,HTTPException):
        raise PeerUnavailable(*peer,problem='did not complete its response') from None


class Verifier:
    def __init__(self, path):
        self.config=cfg=load(path)
        self.root=Path(cfg['stateDirectory'])
        self.gold=Path(cfg['gold'])
        self.maps=Path(cfg['mapControls'])
        self.timeout=cfg.get('timeoutSeconds',48*3600)
        self.interval=cfg.get('pollSeconds',20)
        self.baseline=cfg.get('baseline','empty')
        self.fault=Path(cfg['faultMarker']) if cfg.get('faultMarker') else None
        self.interrupted=Path(cfg['interruptedEvidence']) if cfg.get('interruptedEvidence') else None
        if (type(self.timeout) is not int or not 1<=self.timeout<=48*3600 or
                type(self.interval) is not int or not 1<=self.interval<=60):
            raise ValueError('Invalid verifier timeout or poll interval')
        if (self.baseline not in ('empty','existing',INTERRUPTED_EMPTY) or
                bool(self.fault)!=bool(self.interrupted) or bool(self.fault)!=(self.baseline==INTERRUPTED_EMPTY)):
            raise ValueError('Invalid verifier baseline or interrupted evidence paths')
        self.peers={}
        for name in ('archive','owner','catalog','rockdev'):
            peer=cfg['peers'][name]
            origin=urlsplit(peer['origin'])
            if (origin.scheme!='https' or not origin.hostname or origin.username or origin.password or
                    origin.query or origin.fragment or origin.path.rstrip('/') not in ('','/api')):
                raise ValueError('Evidence peers must use explicit HTTPS service origins')
            self.peers[name]=(peer['origin'].rstrip('/'),Path(peer['tokenFile']),Path(peer['caFile']))
        configured_paths=(self.root,self.gold,self.maps,self.fault,self.interrupted,
                          *(path for _,token,ca in self.peers.values() for path in (token,ca)))
        if any(path is not None and not path.is_absolute() for path in configured_paths):
            raise ValueError('Verifier configuration paths must be absolute')
        self.state_path=self.root/'state.json'
        self.state=None

    def reference(self):
        if sha(self.gold)!=self.config['goldSha256'] or sha(self.maps)!=self.config['mapControlsSha256']:
            raise ValueError('The pinned verifier reference or map controls changed')
        reference=read_reference(self.gold)
        fields=reference['fieldReference']
        if not valid_sha(reference['originalSha256']) or sha(self.gold.with_name(fields['file']))!=fields['sha256']:
            raise ValueError('The verifier reference has invalid original or field evidence')
        if type(reference['lineAppearances']) is not int or reference['lineAppearances']<=0:
            raise ValueError('The pinned verifier reference contains no appearances')
        return reference

    def checkpoint(self, **fields):
        self.state.update(fields)
        save(self.state_path,self.state)

    def arm(self):
        reference=self.reference()
        with connect(5000) as db:
            source_imports.check_lane(db)
            identity=database_identity(db)
            if self.state_path.exists():
                self.state=load(self.state_path)
                if (self.state['schemaVersion']!=1 or self.state['configurationSha256']!=digest(self.config) or
                        self.state['database']!=identity or self.state['sourceSha256']!=reference['originalSha256']):
                    self.state=None
                    raise ValueError('The saved verifier attempt belongs to different inputs or another database')
                return
            armed_at=db.execute('SELECT clock_timestamp() AS now').fetchone()['now']
            preexisting=registered_upload(db,reference['originalSha256'])
        self.state={}
        self.checkpoint(schemaVersion=1,attemptId=str(uuid4()),configurationSha256=digest(self.config),
                        database=identity,sourceSha256=reference['originalSha256'],armedAt=armed_at.isoformat(),
                        deadlineUnix=time.time()+self.timeout,audits=0,retries=0,stage='waiting_for_intake')
        if preexisting:
            raise ValueError('The matching PDF was registered before this verifier was armed')

    def observe(self):
        with connect(5000) as db:
            self.check_database(db)
            edition=bind_upload(registered_upload(db,self.state['sourceSha256']),self.state)
            if not edition:
                return None
            if 'edition' not in self.state:
                self.checkpoint(edition=edition,stage='waiting_for_reader')
            status=reader_status(db,edition['version'])
        if not status:
            if self.state.get('jobs'):
                raise ValueError('A previously selected reader or publication job disappeared')
            return None
        version,reader,publication,receipt=status
        if str(version['source_id'])!=edition['source'] or version['sha256']!=self.state['sourceSha256']:
            raise ValueError('The completed reader belongs to different source bytes')
        jobs={'reader':str(reader['id']),'publication':str(publication['id']),
              'artifacts':{name:reader['outcome']['artifacts'][name] for name in ARTIFACTS},
              'archiveReceiptSha256':digest(receipt)}
        if 'jobs' not in self.state:
            self.checkpoint(jobs=jobs)
        elif jobs!=self.state['jobs']:
            raise ValueError('The selected reader, artifact, archive receipt or publication job changed')
        return publication,receipt

    def check_database(self, db):
        source_imports.check_lane(db)
        if database_identity(db)!=self.state['database']:
            raise ValueError('The verifier database identity changed')

    def args(self, out):
        args=SimpleNamespace(gold=self.gold,map_controls=self.maps,baseline=self.baseline,
                             fault_marker=self.fault,interrupted_evidence=self.interrupted,
                             source=self.state['edition']['source'],pdf=blobs.path(self.state['sourceSha256']),
                             copy_receipt=out/'archive-receipt.json',snapshot_output=out/'owner-published.json',
                             run=out,snapshot=out/'owner-published.json',photos=out/'photos.json',
                             recordings=out/'native-score.json',climb=None,received_assets=None)
        for name,(origin,token,ca) in self.peers.items():
            vars(args).update({name:origin,name+'_token':token,name+'_ca':ca})
        return args

    def owner_response(self, source):
        origin,token,ca=self.peers['owner']
        raw=read_peer(origin,'/v1/climbing/sources/'+source+'/assembly-snapshot',token,ca,32*1024**2)
        result=json.loads(raw)
        if not isinstance(result,dict) or result.get('sourceId')!=source:
            raise ValueError('The receiver returned a different source')
        return raw,result

    def owner(self, source):
        return self.owner_response(source)[1]

    def archive_receipt(self):
        origin,token,ca=self.peers['archive']
        version=self.state['edition']['version']
        expected=self.state['sourceSha256']
        receipt=json.loads(read_peer(origin,f'/v1/source-copies/{version}/receipt?sha256={expected}',token,ca,4096))
        if digest(receipt)!=self.state['jobs']['archiveReceiptSha256']:
            raise ValueError('The archive no longer confirms the selected source copy')
        return receipt

    def photo_basis(self, source):
        # A change in the current head or cuts can justify a new audit; changing
        # catalogue timestamps alone does not reset a failed comparison.
        cuts=[]
        for row in source['records']:
            for media in row['record'].get('media',[]):
                if publication:=media.get('publication'):
                    routes=sorted(digest({name:r.get(name) for name in ('climbId','labelDrawn','start','number','color')})
                                  for r in publication['routes'])
                    cuts.append(digest([media.get('id'),media.get('assetId'),media['versionId'],media['sha256'],
                                        media.get('byteSize'),publication['photoSha256'],
                                        sorted(publication['expectedClimbIds']),routes]))
        imports=sorted((row['id'],row['complete']) for row in source.get('imports',()))
        return digest([sorted((h['climb_id'],h['revision_id']) for h in source['heads']),sorted(cuts),imports])

    def check_photo_change(self, args):
        if args.snapshot_output.is_file():
            before=load(args.snapshot_output)
            if self.photo_basis(before)!=self.photo_basis(self.owner(args.source)):
                raise PublicationChanged('Publication changed during photo collection')

    def photo_attempt(self):
        raw,owner=self.owner_response(self.state['edition']['source'])
        basis=self.photo_basis(owner)
        attempt=self.state['audits']
        previous=self.state.get('photoBasis')
        # A previous verifier could write the snapshot exclusively and die
        # before scoring it. Recover its audit index using the current owner.
        legacy=attempt and previous is None and self.state['stage']=='collecting_photos'
        if legacy:
            path=self.root/f'audit-{attempt:02}'/'owner-published.json'
            try:
                if path.stat().st_size<=32*1024**2:
                    prior=load(path)
                    if prior['sourceId']==owner['sourceId']:
                        previous=self.photo_basis(prior)
            except (FileNotFoundError,ValueError,TypeError,KeyError):
                pass
        if not attempt or (previous!=basis and not (legacy and previous is None)):
            attempt+=1
            if attempt>MAX_AUDITS:
                raise ValueError('The limit for fresh publication audits was reached after material owner changes')
            self.checkpoint(audits=attempt,photoBasis=basis,photoSnapshotSha256=None,photoEvidence=None,
                            nativeAttempts=0,cutRechecks=0,stage='collecting_photos',evidence=None,attachedAt=None)
        elif self.state.get('photoBasis')!=basis:
            self.checkpoint(photoBasis=basis,photoSnapshotSha256=None)
        out=self.root/f'audit-{attempt:02}'
        out.mkdir(mode=0o700,exist_ok=True)
        args=self.args(out)
        snapshot=args.snapshot_output
        pinned=self.state.get('photoSnapshotSha256')
        if pinned and snapshot.is_file():
            if snapshot.stat().st_size>32*1024**2:
                raise ValueError('The retained owner response exceeds its verifier bound')
            raw=snapshot.read_bytes()
            if sha256(raw).hexdigest()!=pinned:
                raise ValueError('The retained owner snapshot differs from its verifier checkpoint')
        else:
            if self.state.get('photoEvidence'):
                raise ValueError('The retained verified owner snapshot is missing')
            checksum=sha256(raw).hexdigest()
            self.checkpoint(photoSnapshotSha256=checksum)
            if not snapshot.is_file() or snapshot.stat().st_size!=len(raw) or sha(snapshot)!=checksum:
                write(snapshot,raw)
        return out,args,raw

    def new_photos(self, receipt):
        if self.archive_receipt()!=receipt:
            raise ValueError('The archive receipt disagrees with the ordinary import receipt')
        out,args,raw=self.photo_attempt()
        if self.state.get('photoEvidence'):
            self.verify_files(out,self.state['photoEvidence'])
            self.checkpoint(stage='photos_verified')
            return
        reference=self.reference()
        if args.copy_receipt.is_file():
            if load(args.copy_receipt)!=receipt:
                raise ValueError('The retained archive receipt differs from the current receipt')
        else:
            save(args.copy_receipt,receipt)
        if registered_reference(args.gold,args.pdf,args.copy_receipt)['sourceVersionId']!=self.state['edition']['version']:
            raise ValueError('The archive receipt identifies a different registered edition')
        for name,expected in self.state['jobs']['artifacts'].items():
            target=out/name
            source=target if target.is_file() else blobs.path(expected)
            if source.stat().st_size>MAX_ARTIFACT_BYTES:
                raise ValueError('A selected reader artifact exceeds its verifier bound')
            if source==target:
                if sha(target)!=expected:
                    raise ValueError(f'The retained {name} differs from its verifier checkpoint')
            else:
                write(target,blobs.read(expected))
        try:
            photos=inspect_photos(args,read_peer=read_peer,owner_snapshot=raw)
        except PeerRefused as error:
            if error.status in (404,409):
                self.check_photo_change(args)
            raise
        save(args.photos,photos)
        cuts=publication_keys(photos)
        save(out/'native-keys.json',cuts)
        if photos['issues'] or not photos['mapChecks']['passed'] or len(cuts)!=reference['lineAppearances']:
            self.check_photo_change(args)
            raise ValueError('The current photo comparison did not verify every reference appearance')
        self.checkpoint(stage='photos_verified',photoEvidence={name:sha(out/name) for name in PHOTO_FILES})

    def current_cuts(self, out):
        keys=load(out/'native-keys.json')
        rows=[{'climbId':cut['climb'],'publication':{'revisionId':cut['revision'],'sha256':cut['png']},
               'cleanedSha256':cut['background']} for cut in keys]
        previous=load(out/'owner-published.json')
        assert_current_publications(self.owner(previous['sourceId']),previous,rows)

    @staticmethod
    def verify_files(out, manifest):
        for name,expected in manifest.items():
            if sha(out/name)!=expected:
                raise ValueError(f'The retained {name} differs from its verifier checkpoint')

    def compare(self, out, deadline):
        if self.fault and not (self.fault.is_file() and self.interrupted.is_file()):
            return
        self.verify_files(out,self.state['photoEvidence'])
        self.reference()
        self.current_cuts(out)
        args=self.args(out)
        recordings=out/'native-recordings.jsonl'
        staging=out/'.native-recordings.part'
        staging.unlink(missing_ok=True)
        if not recordings.exists():
            native_attempts=self.state['nativeAttempts']+1
            if native_attempts>MAX_TEMPORARY_RETRIES:
                raise ValueError('The verifier exhausted its native evidence collection attempts')
            self.checkpoint(nativeAttempts=native_attempts)
            try:
                fetch_native_evidence(*self.peers['rockdev'],load(out/'native-keys.json'),recordings,deadline,staging=staging)
            except NativeEvidenceRefused as error:
                if error.status in (404,409):
                    self.current_cuts(out)
                raise
            except httpx.TransportError as error:
                raise ValueError('RockDev native evidence transport or TLS refused the request') from error
        save(args.recordings,inspect_recordings(args.gold,args.pdf,args.photos,recordings))
        optional=()
        if self.fault:
            args.fault_marker=out/'fault-marker.jsonl'
            args.interrupted_evidence=out/'interrupted-evidence.json'
            evidence={args.fault_marker:self.fault,args.interrupted_evidence:self.interrupted}
            sibling=journal_path(self.fault)
            if sibling.exists():
                evidence[journal_path(args.fault_marker)]=sibling
            else:
                journal_path(args.fault_marker).unlink(missing_ok=True)
            for path,source in evidence.items():
                if source.stat().st_size>MAX_ARTIFACT_BYTES:
                    raise ValueError('Interrupted-import evidence exceeds its verifier bound')
                write(path,source.read_bytes())
            optional=tuple(path.name for path in evidence)
        result=score(args)
        save(out/'full-comparison.json',result)
        if not result['engineeringSourceChecksPassed']:
            raise ValueError('The independent full comparison did not pass')
        if result['sourceVersion']!=self.state['edition']['version'] or result['sourceId']!=self.state['edition']['source']:
            raise ValueError('The comparison identifies a different registered edition')
        sealed={name:sha(out/name) for name in (*EVIDENCE_FILES,*optional)}
        self.checkpoint(stage='record_pending',evidence=sealed)

    def attach(self, out):
        self.verify_files(out,self.state['evidence'])
        result=load(out/'full-comparison.json')
        owner=load(out/'owner-published.json')
        rows=publication_rows(result,owner)
        expected=self.reference()['lineAppearances']
        if not result['engineeringSourceChecksPassed'] or len(rows)!=expected:
            raise ValueError('Only a complete passing comparison can attach publication evidence')
        self.archive_receipt()
        record_views(self.state['edition']['version'],result['photoReferenceSha256'],rows,owner,
                     read_current=self.owner,guard=self.check_database)
        self.checkpoint(stage='waiting_for_settlement',attachedAt=time.time())

    def settled(self, publication, out):
        if publication['state']!='completed':
            if publication['state']=='blocked':
                blocked=publication['updated_at'].isoformat()
                if self.state.get('checkedBlock')!=blocked:
                    self.current_cuts(out)
                    self.checkpoint(checkedBlock=blocked)
            return False
        result=load(out/'full-comparison.json')
        expected=result['owner']['expected']+len(result['variants'])
        counts=publication['outcome']
        if (not expected or any(counts.get(key)!=expected for key in ('identified','received','allViewsChecked')) or
                counts.get('unresolvedSourceReadings')!=0):
            raise ValueError('The completed ordinary publication job reports unexpected appearance counts')
        self.verify_files(out,self.state['evidence'])
        self.archive_receipt()
        self.current_cuts(out)
        return True

    def delay(self, deadline):
        delay=max(self.interval,self.state.get('retryAfterUnix',0)-time.time())
        remaining=deadline-time.monotonic()
        if remaining<=0:
            raise DeadlineExceeded('The verifier deadline expired')
        time.sleep(min(delay,remaining))

    def run(self, deadline):
        if self.state['stage']=='failed':
            return 2
        replay=self.state['stage']=='passed'
        if self.state.get('retryAfterUnix',0)>time.time():
            self.delay(deadline)
        while time.monotonic()<deadline:
            try:
                status=self.observe()
                if replay:
                    out=self.root/f"audit-{self.state['audits']:02}"
                    if not status or not self.settled(status[0],out):
                        raise ValueError('The saved comparison no longer describes the settled publication')
                    if self.state['retries']:
                        self.checkpoint(retries=0,retryAfterUnix=0,lastRetry=None)
                    return 0
                if status:
                    publication,receipt=status
                    stage=self.state['stage']
                    out=self.root/f"audit-{self.state['audits']:02}"
                    if stage in ('waiting_for_reader','collecting_photos'):
                        self.new_photos(receipt)
                    elif stage=='photos_verified':
                        self.compare(out,deadline)
                    elif stage=='record_pending':
                        self.attach(out)
                    elif stage=='waiting_for_settlement' and self.settled(publication,out):
                        self.checkpoint(stage='passed',passedAt=time.time())
                        return 0
                    if self.state['retries']:
                        self.checkpoint(retries=0,retryAfterUnix=0,lastRetry=None)
                    if self.state['stage']!=stage:
                        continue
            except PublicationChanged as error:
                if replay:
                    raise
                rechecks=self.state.get('cutRechecks',0)+1
                self.checkpoint(stage='waiting_for_reader',lastChange=str(error),cutRechecks=rechecks)
                if rechecks>=MAX_TEMPORARY_RETRIES:
                    raise ValueError('Publication repeatedly changed while collecting an audit. '+str(error)) from error
            except (PeerUnavailable,NativeEvidenceUnavailable,psycopg.OperationalError) as error:
                if isinstance(error,DB_CREDENTIAL_ERRORS):
                    raise ValueError('The qualification database credential was refused') from error
                retries=self.state['retries']+1
                failure={'type':type(error).__name__,
                         'reason':'Qualification database unavailable' if isinstance(error,psycopg.Error) else str(error)}
                retry_after=0
                if isinstance(error,PeerUnavailable):
                    failure.update(error.details)
                    retry_after=error.retry_after
                delay=min(120,max(self.interval*2**retries,retry_after))
                self.checkpoint(retries=retries,retryAfterUnix=time.time()+delay,lastRetry=failure)
                if retries>=MAX_TEMPORARY_RETRIES:
                    raise RetryExhausted(failure) from error
            self.delay(deadline)
        raise DeadlineExceeded('The verifier deadline expired')


def expired(_number,_frame):
    raise DeadlineExceeded('The verifier deadline expired')


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',type=Path,required=True)
    options=parser.parse_args(argv)
    verifier=None
    previous_umask=os.umask(0o077)
    previous=signal.signal(signal.SIGALRM,expired)
    try:
        signal.setitimer(signal.ITIMER_REAL,60)
        verifier=Verifier(options.config)
        verifier.root.mkdir(mode=0o700,parents=True,exist_ok=True)
        if verifier.root.is_symlink() or verifier.root.stat().st_mode & 0o077:
            raise ValueError('The verifier requires a private state directory')
        with (verifier.root/'.lock').open('a') as lock:
            try:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                return 75
            try:
                verifier.arm()
                state=verifier.state
                remaining=60 if state['stage']=='passed' else state['deadlineUnix']-time.time()
                if state['stage']=='failed':
                    return 2
                if remaining<=0:
                    raise DeadlineExceeded('The verifier deadline expired while stopped')
                signal.setitimer(signal.ITIMER_REAL,remaining)
                status=verifier.run(time.monotonic()+remaining)
                if status==0:
                    print(json.dumps({'attemptId':state['attemptId'],'stage':state['stage'],'edition':state['edition'],
                                      'comparison':str(verifier.root/f"audit-{state['audits']:02}"/'full-comparison.json')}))
                return status
            except psycopg.OperationalError as error:
                # Startup can race the isolated worker or database service.
                # Authentication refusals are permanent, other failures use the unit's start limit.
                if not isinstance(error,DB_CREDENTIAL_ERRORS):
                    print('The qualification database is temporarily unavailable',file=sys.stderr)
                    return 1
                print('The qualification database credential was refused',file=sys.stderr)
                return 2
            except psycopg.errors.UndefinedTable:
                print('The qualification worker has not prepared the source registry',file=sys.stderr)
                return 1
            except (DeadlineExceeded,PeerRefused,PeerUnavailable,ValueError,RuntimeError,KeyError,OSError) as error:
                signal.setitimer(signal.ITIMER_REAL,0)
                failure={'type':type(error).__name__,'reason':str(error),**getattr(error,'details',{})}
                if verifier.state is not None:
                    if isinstance(error,DeadlineExceeded) and (last:=verifier.state.get('lastRetry')) and 'service' in last:
                        failure.update({key:value for key,value in last.items() if key not in ('type','reason')})
                        failure['reason']+=f". Last unavailable dependency: {last['reason']}"
                    verifier.checkpoint(stage='failed',failure=failure)
                print(f"Independent PDF verification failed: {failure['reason']}",file=sys.stderr)
                return 2
    except (DeadlineExceeded,ValueError,KeyError,OSError) as error:
        print(f'Independent PDF verifier configuration failed: {error}',file=sys.stderr)
        return 2
    finally:
        signal.setitimer(signal.ITIMER_REAL,0)
        signal.signal(signal.SIGALRM,previous)
        os.umask(previous_umask)


if __name__=='__main__':
    raise SystemExit(main())
