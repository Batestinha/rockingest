#!/usr/bin/env python3
"""Continuous independent reader qualification handoff and optional draft publication."""
import argparse
from contextlib import closing,contextmanager
import fcntl
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
from threading import Event
import time
from types import SimpleNamespace
from zipfile import BadZipFile


def trusted_module(name):
    p = Path(__file__).resolve().with_name(name+'.py')
    spec = importlib.util.spec_from_file_location(name,p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


review = trusted_module('engineering_review')
website = trusted_module('engineering_website_pair')
gate = review.gate
CONTRACT = 'rockingest.reader-engineering-supervisor.v1'
PIN = 'rockingest.reader-engineering-independent-pin.v1'
WORK = '''CREATE TABLE IF NOT EXISTS cursor(id INTEGER PRIMARY KEY CHECK(id=1), sequence INTEGER NOT NULL);
INSERT OR IGNORE INTO cursor VALUES(1,0);
CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,sequence INTEGER UNIQUE NOT NULL, submission TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued', retry_at INTEGER NOT NULL DEFAULT 0, waits INTEGER NOT NULL DEFAULT 0,
    last TEXT, review_id TEXT);
CREATE INDEX IF NOT EXISTS due ON jobs(status,retry_at,sequence);
CREATE TABLE IF NOT EXISTS history(sequence INTEGER PRIMARY KEY, job_id TEXT NOT NULL, at INTEGER NOT NULL,
    status TEXT NOT NULL, details TEXT NOT NULL);
'''
PUBLICATION = '''CREATE TABLE IF NOT EXISTS cursor(id INTEGER PRIMARY KEY CHECK(id=1), sequence INTEGER NOT NULL);
INSERT OR IGNORE INTO cursor VALUES(1,0);
CREATE TABLE IF NOT EXISTS drafts(review_id TEXT PRIMARY KEY, sequence INTEGER UNIQUE NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued', retry_at INTEGER NOT NULL DEFAULT 0, receipt TEXT);
CREATE INDEX IF NOT EXISTS draft_due ON drafts(status,retry_at,sequence);
'''


class ServiceError(Exception):
    pass


class WaitForEvidence(Exception):
    pass


class UnsupportedQualification(Exception):
    pass


def fields(value,keys):
    return isinstance(value,dict) and set(value)==set(keys.split())


def required_directory(value,uid=None):
    path = review.checked_directory(Path(value))
    if uid is not None and path.stat().st_uid!=uid:
        raise ServiceError('independent_directory_owner_differs')
    return path


def admin_file(path,uid,maximum):
    info = path.lstat()
    if info.st_uid not in (0,uid) or info.st_mode & 0o022:
        raise ServiceError('independent_file_owner_or_permissions_invalid')
    return gate.file_bytes(path,maximum)


def config(path,publication=False):
    value = gate.json_bytes(admin_file(path,os.geteuid(),32*1024))
    common = 'contract stateDirectory control reviewDirectory baseline checkerId'
    expected = ('reviewState reviewerUid gitDir gitRemote gitConfig baseBranch apiOrigin repository apiTokenFile' if publication else
                'coordinatorState stagingGit checkerGit artifactDirectory pinDirectory artifactUid qualification')
    if (not fields(value,f'{common} {expected}') or value['contract']!=CONTRACT or not gate.valid_oid(value['baseline']) or
            not gate.token(value['checkerId'])):
        raise ServiceError('independent_supervisor_configuration_invalid')
    value['stateDirectory'] = required_directory(value['stateDirectory'],os.geteuid())
    value['control'] = required_directory(value['control'])
    value['reviewDirectory'] = required_directory(value['reviewDirectory'],value.get('reviewerUid',os.geteuid()))
    if publication:
        for name in ('reviewState','gitDir','gitConfig','apiTokenFile'):
            value[name] = Path(value[name]).absolute() if value[name] is not None else None
        if type(value['reviewerUid']) is not int or value['reviewerUid']<0:
            raise ServiceError('independent_reviewer_uid_invalid')
        return value
    uid = value['artifactUid']
    if type(uid) is not int or uid<0:
        raise ServiceError('independent_artifact_uid_invalid')
    for key in ('artifactDirectory','pinDirectory'):
        value[key] = required_directory(value[key],uid)
    value['coordinatorState'] = Path(value['coordinatorState']).absolute()
    value['stagingGit'] = required_directory(value['stagingGit'])
    value['checkerGit'] = required_directory(value['checkerGit'],os.geteuid())
    if value['checkerGit']==value['stagingGit'] or any(
            gate.git(value[name],'rev-parse','--is-bare-repository').strip()!=b'true' for name in ('checkerGit','stagingGit')):
        raise ServiceError('independent_checker_requires_two_separate_bare_repositories')
    gate.git_commit(value['checkerGit'],value['baseline'])
    plan = value['qualification']
    if isinstance(plan,dict) and plan.get('profile')==gate.FULL_REPLAY:
        if not fields(plan,'profile runnerId fullSourceRoster') or not gate.token(plan['runnerId']):
            raise ServiceError('independent_full_source_replay_plan_invalid')
        roster=plan['fullSourceRoster']
        if (not isinstance(roster,list) or len(roster)!=3 or any(
                not fields(item,'originalSha256 sourceId editionId format scopes') or
                not all(gate.token(item[k]) for k in ('sourceId','editionId','format')) or
                not isinstance(item['scopes'],list) or not item['scopes'] or
                not all(gate.token(v) for v in item['scopes']) or len(set(item['scopes']))!=len(item['scopes'])
                for item in roster) or {item['originalSha256'] for item in roster}!=gate.FULL_ORIGINALS):
            raise ServiceError('independent_full_source_replay_roster_invalid')
        return value
    plan_fields = 'profile scope archive fonts sitePackages seconds runnerId'
    scoped = isinstance(plan,dict) and plan.get('profile')==website.SCOPED_PROFILE
    if not fields(plan,plan_fields+(' sourceManifest' if scoped else '')) or plan['profile'] not in (
            website.PROFILE,website.SCOPED_PROFILE):
        raise ServiceError('independent_qualification_profile_invalid')
    scope,archive = plan['scope'],plan['archive']
    if (not fields(scope,'id sourceId editionId originalSha256 section') or not all(gate.token(scope[key]) for key in scope) or
            not fields(archive,'path sha256') or not gate.valid_sha(archive['sha256']) or scope['originalSha256']!=archive['sha256'] or
            not fields(plan['fonts'],'path sha256') or not gate.valid_sha(plan['fonts']['sha256']) or
            not Path(plan['fonts']['path']).is_absolute() or
            not Path(archive['path']).is_absolute() or not gate.token(plan['runnerId']) or
            type(plan['seconds']) is not int or not 1<=plan['seconds']<=240):
        raise ServiceError('independent_qualification_scope_invalid')
    plan['sitePackages'] = required_directory(plan['sitePackages'])
    if scoped:
        spec = plan['sourceManifest']
        if (not fields(spec,'path sha256') or not isinstance(spec['path'],str) or not Path(spec['path']).is_absolute() or
                not gate.valid_sha(spec['sha256'])):
            raise ServiceError('independent_website_source_manifest_descriptor_invalid')
        raw = admin_file(Path(spec['path']),uid,1024*1024)
        if sha256(raw).hexdigest()!=spec['sha256']:
            raise ServiceError('independent_website_source_manifest_digest_differs')
        try:
            plan['source'] = website.source_manifest(gate,gate.json_bytes(raw),scope)
        except website.MeasurementError as error:
            raise ServiceError(str(error)) from None
    return value


@contextmanager
def permit(control):
    # Same shared activity lease as the qualification supervisor. Pausing waits
    # for the whole measurement, review or publish unit to drain.
    lock_fd = os.open(control/'activity.lock',os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(lock_fd,'rb') as lock:
        if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode):
            raise ServiceError('independent_supervision_lock_invalid')
        try:
            fcntl.flock(lock,fcntl.LOCK_SH|fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield not (control/'pause').exists()


def database(path,schema=None):
    if schema is not None and path.is_symlink():
        raise ServiceError('independent_state_path_invalid')
    db = sqlite3.connect(path if schema is not None else path.resolve(strict=True).as_uri()+'?mode=ro',uri=schema is None)
    db.row_factory = sqlite3.Row
    if schema is not None:
        db.execute('PRAGMA journal_mode=WAL')
        db.executescript(schema)
    return db


def insert_events(db,src,now):
    last = db.execute('SELECT sequence FROM cursor').fetchone()[0]
    rows = src.execute('SELECT sequence,work_id,kind,details FROM events WHERE sequence>? ORDER BY sequence LIMIT 48',
                       (last,)).fetchall()
    if not rows:
        return
    with db:
        for event in rows:
            if event['kind']!='candidate' or not gate.valid_sha(event['work_id']):
                continue
            raw = event['details']
            try:
                value = gate.json_bytes(raw) if len(raw.encode())<=1024*1024 else None
            except (ValueError,TypeError,RecursionError):
                value = None
            identity = gate.digest([CONTRACT,event['work_id'],value])
            # Keep malformed candidate events visible without holding up later jobs.
            if not isinstance(value,dict) or value.get('workId')!=event['work_id']:
                value = {}
            db.execute('INSERT OR IGNORE INTO jobs(id,sequence,submission,retry_at) VALUES(?,?,?,?)',
                       (identity,event['sequence'],gate.canonical(value).decode(),now))
        db.execute('UPDATE cursor SET sequence=? WHERE id=1',(rows[-1]['sequence'],))


def transition(db,job,now,status,details,retry=False):
    now = max(now,int(time.time()))
    observed = gate.canonical(details).decode()
    delay = now+min(600,30*2**min(job['waits'],5)) if retry else 0
    with db:
        db.execute('UPDATE jobs SET status=?,retry_at=?,waits=?,last=?,review_id=? WHERE id=?',
                   (status,delay,job['waits']+1 if retry else 0,observed,details.get('reviewId'),job['id']))
        if job['status']!=status or job['last']!=observed:
            db.execute('INSERT INTO history(job_id,at,status,details) VALUES(?,?,?,?)',(job['id'],now,status,observed))
    return {'jobId':job['id'],'status':status,**details}


def write_git(repo,*args,raw=None,env=None):
    settings = {'PATH':'/usr/bin:/bin','LANG':'C','GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null',
                'GIT_TERMINAL_PROMPT':'0','GIT_NO_LAZY_FETCH':'1','GIT_ALLOW_PROTOCOL':''}
    try:
        return subprocess.run([gate.GIT,'--no-replace-objects','--git-dir',str(repo),'-c','core.hooksPath=/dev/null',*args],
                              input=raw,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,check=True,
                              cwd='/',env={**settings,**(env or {})},timeout=15).stdout.strip().decode('ascii')
    except (subprocess.CalledProcessError,subprocess.TimeoutExpired):
        raise ServiceError('independent_checker_object_write_failed') from None


def pin_objects(settings,job_id,submission,request,scratch):
    source,destination = settings['stagingGit'],settings['checkerGit']
    baseline,candidate = request['baseline'],request['candidate']
    if baseline!=settings['baseline']:
        raise ServiceError('candidate_baseline_differs_from_checker_pin')
    try:
        staged = gate.git(source,'show-ref','--verify','--hash','refs/heads/'+submission['branch']).decode('ascii').strip()
    except gate.GateError:
        raise WaitForEvidence('private_staging_ref_unavailable') from None
    if staged!=candidate:
        raise ServiceError('private_staging_ref_commit_differs')
    review.check_parent(source,baseline,candidate)
    changes = gate.git_changes(source,baseline,candidate,request['formats'])
    if not changes['files'] or gate.git_commit(destination,baseline)!=changes['baselineTree']:
        raise ServiceError('checker_baseline_or_reader_diff_invalid')
    env = {'GIT_INDEX_FILE':str(scratch/'checker-index')}
    write_git(destination,'read-tree',baseline,env=env)
    for change in changes['files']:
        path = change['path']
        raw = gate.git(source,'cat-file','blob',change['afterBlob'])
        mode = '100644' if change.get('added') else gate.git(destination,'ls-tree',baseline,'--',path).split(b' ',1)[0].decode('ascii')
        blob = write_git(destination,'hash-object','-t','blob','-w','--stdin',raw=raw)
        if blob!=change['afterBlob']:
            raise ServiceError('candidate_reader_blob_identity_differs')
        write_git(destination,'update-index',*(['--add'] if change.get('added') else []),'--cacheinfo',f'{mode},{blob},{path}',env=env)
    if write_git(destination,'write-tree',env=env)!=changes['candidateTree']:
        raise ServiceError('candidate_reconstructed_tree_differs')
    raw_commit = gate.git(source,'cat-file','commit',candidate)
    if write_git(destination,'hash-object','-t','commit','-w','--stdin',raw=raw_commit)!=candidate:
        raise ServiceError('candidate_reconstructed_commit_differs')
    ref = 'refs/reader-checker/'+job_id
    existing = gate.git(destination,'for-each-ref','--format=%(objectname)',ref).decode('ascii').strip()
    if existing==candidate:
        return
    if existing:
        raise ServiceError('checker_pinned_candidate_ref_conflict')
    write_git(destination,'update-ref','--no-deref',ref,candidate,'0'*len(candidate))


def qualification_scope(settings,submission,request):
    plan = settings['qualification']
    scope = plan['scope']
    formats = request.get('formats')
    if formats==['numbered_pdf']:
        raise UnsupportedQualification('numbered_pdf_has_no_independent_qualification_adapter')
    if formats!=['website']:
        raise UnsupportedQualification('unsupported_reader_format_for_fixed_website_qualification')
    if request.get('affectedSectors')!=[scope['id']]:
        raise UnsupportedQualification('affected_scope_has_no_independent_qualification_profile')
    trust = {'sectors':[{'format':'website',**scope}]}
    review.check_affected(submission,request,trust)
    return scope


def independent_manifest(settings,pin,raw_sha,job,submission,request):
    bound = {'contract':PIN,'jobId':job['id'],'pairSha256':raw_sha,'baseline':request['baseline'],
             'candidate':request['candidate'],'gateRequestSha256':submission['gateRequestSha256']}
    if not fields(pin,'contract jobId pairSha256 baseline candidate gateRequestSha256 trust') or any(
            pin[key]!=expected for key,expected in bound.items()):
        raise WaitForEvidence('independent_pin_binds_different_measurements')
    spec = pin['trust']
    if not fields(spec,'path sha256') or not gate.valid_sha(spec['sha256']) or not isinstance(spec['path'],str):
        raise WaitForEvidence('independent_manifest_descriptor_invalid')
    directory = settings['artifactDirectory']
    path = directory/spec['path']
    if Path(spec['path']).is_absolute() or path!=path.resolve() or not path.is_relative_to(directory):
        raise WaitForEvidence('independent_manifest_path_invalid')
    try:
        raw = admin_file(path,settings['artifactUid'],gate.MAX_FILE)
    except FileNotFoundError:
        raise WaitForEvidence('independent_gate_manifest_unavailable') from None
    if sha256(raw).hexdigest()!=spec['sha256']:
        raise WaitForEvidence('independent_gate_manifest_digest_differs')
    manifest = gate.json_bytes(raw)
    if (manifest.get('checkerId')!=settings['checkerId'] or
            manifest.get('runnerId')!=settings['qualification']['runnerId']):
        raise WaitForEvidence('independent_gate_manifest_authority_differs')
    if settings['qualification']['profile']==gate.FULL_REPLAY:
        if (manifest.get('qualificationProfile')!=gate.FULL_REPLAY or
                manifest.get('fullSourceRoster')!=settings['qualification']['fullSourceRoster']):
            raise WaitForEvidence('independent_full_source_replay_roster_differs')
        expected_pair=full_pair_identity(request,manifest)
        if expected_pair!=raw_sha:
            raise WaitForEvidence('independent_full_source_replay_pair_differs')
    descriptors = [manifest['reference']]
    if manifest.get('viewReviews'):
        descriptors.append(manifest['viewReviews'])
    for sector in manifest['sectors']:
        if not sector.get('inventory') or any(side not in sector for side in ('baseline','candidate')):
            raise WaitForEvidence('independent_gate_measurements_incomplete')
        descriptors.append(sector['inventory'])
        for side in ('baseline','candidate'):
            if not all(name in sector[side] for name in ('ledger','owner','receipts','checks')):
                raise WaitForEvidence('independent_gate_measurements_incomplete')
            descriptors.extend(sector[side][name] for name in ('ledger','owner','receipts','checks'))
            if settings['qualification']['profile']==gate.FULL_REPLAY:
                if 'replay' not in sector[side]:
                    raise WaitForEvidence('independent_full_source_replay_pending')
                descriptors.append(sector[side]['replay'])
    reader = gate.Artifacts(path.parent)
    # A missing immutable artifact must arrive before the first immutable gate
    # receipt. Otherwise a later arrival could require two answers for one pin.
    seen=set()
    while descriptors:
        artifact=descriptors.pop(0)
        if not fields(artifact,'path sha256') or not isinstance(artifact['path'],str):
            raise WaitForEvidence('independent_gate_artifact_descriptor_invalid')
        artifact_path = path.parent/artifact['path']
        if not artifact_path.is_relative_to(directory) or artifact_path!=artifact_path.resolve():
            raise WaitForEvidence('independent_gate_artifact_path_invalid')
        if not artifact_path.is_file():
            raise WaitForEvidence('independent_gate_artifacts_pending')
        info = artifact_path.lstat()
        if info.st_uid not in (0,settings['artifactUid']) or info.st_mode & 0o022:
            raise WaitForEvidence('independent_gate_artifact_permissions_invalid')
        identity=(artifact['path'],artifact['sha256'])
        if identity in seen:continue
        seen.add(identity)
        try:
            reader.read(artifact,decode=False)
            if settings['qualification']['profile']==gate.FULL_REPLAY:
                # Full replay's nested custody descriptors receive the same
                # checker uid/path/digest checks before an immutable review.
                # JSON artifacts too; the reference may be arbitrary bytes.
                try:value=reader.read(artifact)
                except (ValueError,TypeError,UnicodeError):value=None
                if isinstance(value,dict):
                    if value.get('contract')=='rockingest.independent-ordinary-source-replay.v1':
                        descriptors.extend([value['intake']['receipt'],value['readback']['receipt'],
                                            value['admissionCheckpoint'],value['fork']])
                    elif value.get('contract')=='rockingest.independent-intake-http.v1':
                        descriptors.append(value['originalAdmission'])
        except (KeyError,TypeError,gate.GateError) as error:
            reason=error.issue['code'] if isinstance(error,gate.GateError) else 'descriptor_invalid'
            raise WaitForEvidence('independent_gate_artifact_'+reason) from None
    return path,spec['sha256']


def full_pair_identity(request,manifest):
    try:
        bindings=sorted((sector['id'],side,sector[side]['replay']['sha256'])
                        for sector in manifest['sectors'] for side in ('baseline','candidate'))
        if not bindings or not all(gate.valid_sha(v[2]) for v in bindings):
            raise ValueError
    except (KeyError,TypeError,ValueError,AttributeError):
        raise WaitForEvidence('independent_full_source_replay_pending') from None
    return gate.digest([gate.FULL_REPLAY,request['baseline'],request['candidate'],bindings])


def full_pair(settings,job,submission,request):
    # The external isolated runner owns actual intake/readback artifacts.
    # Do not invoke the existing detector-only website pair as a substitute.
    try:
        pin=gate.json_bytes(admin_file(settings['pinDirectory']/(job['id']+'.json'),settings['artifactUid'],16*1024))
    except FileNotFoundError:
        raise WaitForEvidence('independent_full_source_replay_pin_pending') from None
    pair=pin.get('pairSha256')
    if not gate.valid_sha(pair):
        raise WaitForEvidence('independent_full_source_replay_pair_invalid')
    trust,trust_sha=independent_manifest(settings,pin,pair,job,submission,request)
    scratch=settings['stateDirectory']/('scratch-'+job['id'])
    if scratch.exists():
        required_directory(scratch,os.geteuid());shutil.rmtree(scratch)
    scratch.mkdir(mode=0o700)
    try:
        pin_objects(settings,job['id'],submission,request,scratch)
    finally:
        shutil.rmtree(scratch)
    return pair,pin,trust,trust_sha


def raw_pair(settings,job,submission,request,scope):
    root = settings['stateDirectory']/'paired'
    root.mkdir(mode=0o750,exist_ok=True)
    required_directory(root,os.geteuid())
    pair_path = root/(job['id']+'.json')
    plan = settings['qualification']
    source_sha = (plan.get('sourceManifest') or {}).get('sha256')
    if pair_path.exists():
        raw = gate.file_bytes(pair_path,review.MAX_REPORT)
        value = gate.json_bytes(raw)
        if (value.get('jobId')!=job['id'] or value.get('workId')!=submission['workId'] or
                value.get('submissionSha256')!=submission['submissionSha256'] or value.get('gateRequest')!=request or
                value.get('gateRequestSha256')!=submission['gateRequestSha256'] or
                value.get('scope')!=scope or value.get('archiveSha256')!=scope['originalSha256'] or
                value.get('readerFontsSha256')!=plan['fonts']['sha256'] or value.get('profile')!=plan['profile'] or
                value.get('sourceManifestSha256')!=source_sha or
                value['baseline']['commit']!=request['baseline'] or
                value['candidate']['commit']!=request['candidate']):
            raise ServiceError('retained_raw_pair_binding_differs')
        return sha256(raw).hexdigest()
    scratch = settings['stateDirectory']/('scratch-'+job['id'])
    if scratch.exists():
        required_directory(scratch,os.geteuid())
        shutil.rmtree(scratch)
    scratch.mkdir(mode=0o700)
    try:
        pin_objects(settings,job['id'],submission,request,scratch)
        raw = website.pair(gate,settings['checkerGit'],request,scope,plan['archive'],plan['fonts'],
                           plan['sitePackages'],plan['seconds'],scratch,source=plan.get('source'),source_sha=source_sha)
        value = {**raw,'jobId':job['id'],'workId':submission['workId'],'submissionSha256':submission['submissionSha256'],
                 'gateRequest':request,'gateRequestSha256':submission['gateRequestSha256']}
        review.immutable_file(root,job['id'],value)
        return gate.digest(value)
    finally:
        shutil.rmtree(scratch)


def poll_review(settings,db,src,now):
    insert_events(db,src,now)
    job = db.execute("""SELECT * FROM jobs WHERE status IN ('queued','missing_prerequisite') AND retry_at<=?
                        ORDER BY retry_at,sequence LIMIT 1""",(now,)).fetchone()
    if job is None:
        return None
    pair_sha = None
    try:
        submission = gate.json_bytes(job['submission'])
        if not fields(submission,'contract workId generation submissionSha256 outcome ownerStatus changes affected '
                      'branch gateRequestSha256 reviewStatus'):
            raise ServiceError('candidate_handoff_has_unexpected_fields')
        request = review.validate_candidate(submission)
        if settings['qualification']['profile']==gate.FULL_REPLAY:
            pair_sha,pin,trust,trust_sha=full_pair(settings,job,submission,request)
        else:
            scope = qualification_scope(settings,submission,request)
            pair_sha = raw_pair(settings,job,submission,request,scope)
            try:
                pin = gate.json_bytes(admin_file(settings['pinDirectory']/(job['id']+'.json'),settings['artifactUid'],16*1024))
            except FileNotFoundError:
                raise WaitForEvidence('independent_gate_pin_pending') from None
            trust,trust_sha = independent_manifest(settings,pin,pair_sha,job,submission,request)
        last = gate.json_bytes(job['last']) if job['last'] else {}
        if (last.get('decision')=='inconclusive' and pin.get('pairSha256')==pair_sha and
                last.get('manifestSha256')==(pin.get('trust') or {}).get('sha256')):
            return transition(db,job,now,'missing_prerequisite',last,True)
        result = review.review(submission,settings['checkerGit'],trust,trust_sha,settings['baseline'],settings['reviewDirectory'])
        status = {'passed':'checked','rejected':'rejected','inconclusive':'missing_prerequisite'}[result['decision']]
        return transition(db,job,now,status,{**result,'pairSha256':pair_sha},status=='missing_prerequisite')
    except (WaitForEvidence,website.MeasurementError) as error:
        return transition(db,job,now,'missing_prerequisite',{'reason':str(error),'pairSha256':pair_sha},True)
    except UnsupportedQualification as error:
        return transition(db,job,now,'unsupported_prerequisite',{'reason':str(error)})
    except (ServiceError,gate.GateError,review.ReviewError) as error:
        reason = error.issue['code'] if isinstance(error,gate.GateError) else str(error)
        return transition(db,job,now,'rejected',{'reason':reason,'pairSha256':pair_sha})
    except (OSError,ValueError,TypeError,KeyError,AttributeError,BadZipFile,RecursionError):
        return transition(db,job,now,'missing_prerequisite',{'reason':'independent_measurement_input_unavailable',
                          'pairSha256':pair_sha},True)


def poll_publication(settings,db,src,now):
    if (settings['control']/'freeze-promotions').exists():
        return {'status':'promotion_frozen'}
    cursor = db.execute('SELECT sequence FROM cursor').fetchone()[0]
    rows = src.execute('SELECT sequence,status,details FROM history WHERE sequence>? ORDER BY sequence LIMIT 48',
                       (cursor,)).fetchall()
    if rows:
        with db:
            for row in rows:
                if row['status']!='checked':
                    continue
                accepted = gate.json_bytes(row['details'])
                identifier = accepted.get('reviewId')
                if (gate.valid_sha(identifier) and accepted.get('decision')=='passed' and
                        accepted.get('baseline')==settings['baseline'] and accepted.get('checkerId')==settings['checkerId']):
                    db.execute('INSERT OR IGNORE INTO drafts(review_id,sequence,retry_at) VALUES(?,?,?)',
                               (identifier,row['sequence'],now))
            db.execute('UPDATE cursor SET sequence=? WHERE id=1',(rows[-1]['sequence'],))
    row = db.execute("""SELECT * FROM drafts WHERE status IN ('queued','pending') AND retry_at<=?
                        ORDER BY retry_at,sequence LIMIT 1""",(now,)).fetchone()
    if row is None:
        return None
    publisher = trusted_module('engineering_publish')
    args = SimpleNamespace(state_directory=settings['stateDirectory'],review_directory=settings['reviewDirectory'],
        review_id=row['review_id'],checker_id=settings['checkerId'],reviewer_uid=settings['reviewerUid'],
        git_dir=settings['gitDir'],git_remote=settings['gitRemote'],git_config=settings['gitConfig'],
        baseline=settings['baseline'],base_branch=settings['baseBranch'],api_origin=settings['apiOrigin'],
        repository=settings['repository'],api_token_file=settings['apiTokenFile'],pause_file=settings['control']/'pause')
    try:
        result = publisher.publish(args)
        status = {'submitted_for_review':'draft_submitted','pull_request_creation_needs_review':'publisher_needs_review'}.get(
            result['status'],'pending')
    except (publisher.PublishError,publisher.checker.ReviewError,publisher.gate.GateError) as error:
        result = {'reason':str(error)}
        status = 'publisher_needs_review'
    except (OSError,ValueError,sqlite3.Error,TypeError,AttributeError,KeyError):
        result = {'reason':'independent_publisher_unavailable'}
        status = 'pending'
    retry_at = min(now+600,max(now+30,result.get('retryAt',now+60))) if status=='pending' else 0
    record = {'reviewId':row['review_id'],'status':status,'publication':result}
    with db:
        db.execute('UPDATE drafts SET status=?,retry_at=?,receipt=? WHERE review_id=?',
                   (status,retry_at,gate.canonical(record).decode(),row['review_id']))
    return record


def status_report(path,table,after,limit):
    with closing(database(path)) as db:
        if table=='history':
            rows = db.execute('SELECT * FROM history WHERE sequence>? ORDER BY sequence LIMIT ?',
                              (after,limit)).fetchall()
            records = [{**dict(row),'details':gate.json_bytes(row['details'])} for row in rows]
        else:
            rows = db.execute('SELECT * FROM drafts WHERE sequence>? ORDER BY sequence LIMIT ?',
                              (after,limit)).fetchall()
            records = [{**dict(row),'receipt':gate.json_bytes(row['receipt']) if row['receipt'] else None} for row in rows]
    return {'contract':CONTRACT,'records':records,'nextAfter':rows[-1]['sequence'] if rows else after}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('role',choices=('review','publish','status','publication-status'))
    parser.add_argument('--config',type=Path,required=True)
    parser.add_argument('--enable',action='store_true')
    parser.add_argument('--once',action='store_true')
    parser.add_argument('--poll-seconds',type=int,default=60)
    parser.add_argument('--after',type=int,default=0)
    parser.add_argument('--limit',type=int,default=16)
    args = parser.parse_args(argv)
    if args.role in ('review','publish') and not args.enable:
        print(gate.canonical({'contract':CONTRACT,'status':'disabled'}).decode())
        return 0
    if not 30<=args.poll_seconds<=600 or not 1<=args.limit<=64 or not 0<=args.after<2**63:
        parser.error('poll or replay limit outside supported range')
    os.umask(0o077)
    publisher_role = args.role in ('publish','publication-status')
    try:
        settings = config(args.config,publisher_role)
        root = settings['stateDirectory']
        path = root/('publication-supervisor.sqlite' if publisher_role else 'review-supervisor.sqlite')
        if args.role in ('status','publication-status'):
            output = status_report(path,'drafts' if publisher_role else 'history',args.after,args.limit)
            print(gate.canonical(output).decode())
            return 0
        stop = Event()
        for sig in (signal.SIGTERM,signal.SIGINT):
            signal.signal(sig,lambda *_:stop.set())
        source = settings['reviewState' if publisher_role else 'coordinatorState']
        schema = PUBLICATION if publisher_role else WORK
        tick = poll_publication if publisher_role else poll_review
        with (root/(args.role+'.lock')).open('ab') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            previous = None
            while not stop.is_set():
                with permit(settings['control']) as enabled:
                    if enabled:
                        try:
                            with closing(database(source)) as source_db, closing(database(path,schema)) as db:
                                result = tick(settings,db,source_db,int(time.time())) or {'status':'idle'}
                        except (FileNotFoundError,sqlite3.OperationalError):
                            result = {'status':'missing_prerequisite','reason':'trusted_work_feed_or_state_unavailable'}
                    else:
                        result = {'status':'paused'}
                output = gate.canonical({'contract':CONTRACT,**result}).decode()
                if args.once or output!=previous:
                    print(output,flush=True)
                    previous = output
                if args.once:
                    return 0
                stop.wait(args.poll_seconds)
    except (ServiceError,gate.GateError,review.ReviewError,OSError,ValueError,KeyError,TypeError,AttributeError,
            sqlite3.Error,RecursionError) as error:
        reason = str(error) if isinstance(error,(ServiceError,gate.GateError,review.ReviewError)) else 'supervisor_unavailable'
        print(gate.canonical({'contract':CONTRACT,'error':reason}).decode(),file=sys.stderr)
        return 2
    return 0


if __name__=='__main__':
    raise SystemExit(main())
