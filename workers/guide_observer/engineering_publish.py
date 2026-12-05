#!/usr/bin/env python3
"""Submit an independently verified reader branch for review, with no merge operation."""
import argparse
from contextlib import closing
import fcntl
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

# Script directory is deliberately absent from sys.path under python -I.
import importlib.util

spec = importlib.util.spec_from_file_location('engineering_review',Path(__file__).resolve().with_name('engineering_review.py'))
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)
gate = checker.gate
API_LIMIT = 1024*1024
MAX_POST_ATTEMPTS = 3
POST_SETTLE_SECONDS = 120
CONTRACT = 'rockingest.reader-engineering-publication.v1'
CREATE_ONLY_HOOK = '''#!/bin/sh
count=0
while read -r local_ref local_oid remote_ref remote_oid; do
    count=$((count + 1))
    if [ "$count" -ne 1 ] || [ "$local_oid" != "$ROCKINGEST_REVIEW_COMMIT" ] ||
       [ "$remote_ref" != "$ROCKINGEST_REVIEW_REF" ]; then
        exit 1
    fi
    case "$remote_oid" in ''|*[!0]*) exit 1 ;; esac
done
'''


class PublishError(Exception):
    def __init__(self,reason,*,retryable=False):
        super().__init__(reason)
        self.retryable = retryable


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None


class PullRequests:
    def __init__(self,origin,repository,token):
        self.opener = build_opener(ProxyHandler({}),NoRedirect())
        self.root = origin.rstrip('/')+'/repos/'+repository+'/pulls'
        self.repository = repository
        self.owner = repository.split('/')[0]
        self.headers = {'Accept':'application/vnd.github+json','Content-Type':'application/json',
                        'User-Agent':'Rockingest-reader-engineering','X-GitHub-Api-Version':'2022-11-28'}
        if token:
            self.headers['Authorization'] = f'Bearer {token}'

    def request(self, suffix='', body=None):
        request = Request(self.root+suffix,data=gate.canonical(body) if body is not None else None,headers=self.headers)
        deadline = time.monotonic()+8
        try:
            with self.opener.open(request,timeout=8) as response:
                loaded = bytearray()
                while time.monotonic()<deadline:
                    chunk = response.read1(min(65536,API_LIMIT+1-len(loaded)))
                    if not chunk:
                        return gate.json_bytes(loaded)
                    loaded.extend(chunk)
                    if len(loaded)>API_LIMIT:
                        break
        except HTTPError as error:
            error.close()
            retryable = error.code in (409,422,425,429) or 500<=error.code<=599
            raise PublishError(f'pull_request_peer_http_{error.code}',retryable=retryable) from None
        except (URLError,OSError,ValueError):
            raise PublishError('pull_request_peer_response_unavailable',retryable=True) from None
        raise PublishError('pull_request_peer_response_over_limit_or_deadline',retryable=True)

    def extract(self, response, base, branch, candidate):
        try:
            if (response['head']['ref']!=branch or response['head']['sha']!=candidate or
                    response['base']['ref']!=base or
                    any(response[side]['repo']['full_name'].casefold()!=self.repository.casefold() for side in ('base','head')) or
                    type(response['number']) is not int or response['number']<1 or response['state'] not in ('open','closed')):
                raise PublishError('existing_pull_request_identity_differs')
            return {'number':response['number'],'state':response['state'],'repository':self.repository}
        except (KeyError,AttributeError,TypeError):
            raise PublishError('pull_request_peer_response_invalid') from None

    def existing(self, base, branch, candidate):
        query = urlencode({'state':'all','base':base,'head':f'{self.owner}:{branch}','per_page':2})
        pull_requests = self.request('?'+query)
        if not isinstance(pull_requests,list) or len(pull_requests)>1:
            raise PublishError('ambiguous_pull_requests_for_review_branch')
        return self.extract(pull_requests[0],base,branch,candidate) if pull_requests else None

    def body(self, base, branch, review):
        return {'title':f"Reader engineering {review['workId'][:12]}",'head':branch,'base':base,
                'body':f"Independent reader gate passed.\n\nWork item `{review['workId']}`\n"
                       f"Candidate `{review['candidate']}`\nBaseline `{review['baseline']}`\n"
                       f"Manifest SHA-256 `{review['manifestSha256']}`\nGate result SHA-256 `{review['gateResultSha256']}`\n",
                'draft':True,'maintainer_can_modify':False}

    def create(self, body, candidate):
        return self.extract(self.request(body=body),body['base'],body['head'],candidate)


def verify_review(repo, reviews, review_id, checker_id, reviewer_uid, baseline):
    if not gate.valid_sha(review_id) or not gate.valid_oid(baseline):
        raise PublishError('publication_pins_invalid')
    directory = checker.checked_directory(reviews.absolute())
    gate.inspect_root(repo,directory)
    path = directory/(review_id+'.json')
    attributes = path.lstat()
    if directory.stat().st_uid!=reviewer_uid or attributes.st_uid!=reviewer_uid or attributes.st_mode & 0o022:
        raise PublishError('reader_review_wrong_owner_or_permissions')
    report = checker.read_json(path,checker.MAX_REPORT)
    required_hashes = ('workId','submissionSha256','gateRequestSha256','manifestSha256')
    if (report['contract']!=checker.CONTRACT or report['checkerId']!=checker_id or
            not all(gate.valid_sha(report[key]) for key in required_hashes) or
            review_id!=gate.digest([report[key] for key in required_hashes]) or report['baseline']!=baseline or
            not gate.valid_oid(report.get('candidate')) or
            report['branch']!=f"reader-engineering/{report['workId']}/{report['candidate']}"):
        raise PublishError('reader_review_identity_conflict')
    result = report['gateResult']
    if (report['decision']!='passed' or result['decision']!='passed' or
            result['checkerId']!=checker_id or result['runnerId']!=report['runnerId'] or
            result['contract']!=gate.CONTRACT or result['failures'] or result['missingEvidence'] or
            result['trustSha256']!=report['manifestSha256'] or result['baseline']!=baseline or
            result['candidate']!=report['candidate'] or gate.digest(result)!=report['gateResultSha256']):
        raise PublishError('independent_reader_review_did_not_pass')
    checker.check_parent(repo,baseline,report['candidate'])
    changes = result['git']
    observed = gate.git_changes(repo,baseline,report['candidate'],gate.READERS)
    if not observed['files'] or changes!=observed:
        raise PublishError('reader_review_git_diff_conflict')
    if observed.get('qualification')==gate.FULL_REPLAY:
        full=result.get('fullReplay')
        if (not isinstance(full,list) or len(full)!=6 or
                any(not isinstance(row,dict) or set(row)!={'originalSha256','side','executionSha256','runId',
                    'admissionCheckpointSha256','forkSha256','processId','receiverId'} or
                    not all(gate.valid_sha(row[k]) for k in ('executionSha256','admissionCheckpointSha256','forkSha256')) or
                    not all(gate.token(row[k]) for k in ('runId','processId','receiverId')) for row in full) or
                {(row['originalSha256'],row['side']) for row in full}!=
                    {(source,side) for source in gate.FULL_ORIGINALS for side in ('baseline','candidate')} or
                any(len({row[k] for row in full})!=6 for k in ('runId','processId','receiverId','forkSha256')) or
                any(len({row['admissionCheckpointSha256'] for row in full if row['originalSha256']==source})!=1
                    for source in gate.FULL_ORIGINALS)):
            raise PublishError('three_source_replay_receipt_invalid')
    return report


def git_transport(repo, config, *args, extra_env=None):
    env = {'PATH':'/usr/bin:/bin','LANG':'C','GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':config,
           'GIT_TERMINAL_PROMPT':'0','GIT_NO_LAZY_FETCH':'1','GIT_ALLOW_PROTOCOL':'file:https'}
    command = [gate.GIT,'--no-replace-objects','--git-dir',str(repo),'-c','http.followRedirects=false',*args]
    try:
        return subprocess.run(command,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                              env={**env,**(extra_env or {})},cwd='/',timeout=20,check=True).stdout
    except (subprocess.CalledProcessError,subprocess.TimeoutExpired):
        raise PublishError('publisher_git_transport_failed') from None


def remote_refs(repo,config,remote,base,branch):
    output = git_transport(repo,config,'ls-remote','--refs',remote,base,branch)
    refs = {}
    for line in output.decode('ascii').splitlines():
        commit,ref = line.split('\t')
        if not gate.valid_oid(commit) or ref not in (base,branch) or ref in refs:
            raise PublishError('publisher_remote_refs_invalid')
        refs[ref] = commit
    return refs


def promotion_paused(pause):
    return pause.exists() or pause.with_name('freeze-promotions').exists()


def ensure_branch(repo, config, remote, base, report, state_dir, pause):
    base_ref, branch_ref = f'refs/heads/{base}',f"refs/heads/{report['branch']}"
    git_transport(repo,config,'check-ref-format',base_ref)
    refs = remote_refs(repo,config,remote,base_ref,branch_ref)
    if refs.get(base_ref)!=report['baseline']:
        raise PublishError('upstream_base_moved_from_reviewed_revision')
    if refs.get(branch_ref) not in (None,report['candidate']):
        raise PublishError('upstream_review_branch_already_points_elsewhere')
    if branch_ref in refs:
        return
    if promotion_paused(pause):
        raise PublishError('reader_publication_paused')
    # The hook refuses an existing ref at advertisement time. Receive-pack uses
    # the advertised (empty) old object ID as a compare-and-swap on the server.
    with TemporaryDirectory(prefix='.reader-hooks-',dir=state_dir) as hooks:
        hook = Path(hooks)/'pre-push'
        hook.write_text(CREATE_ONLY_HOOK)
        hook.chmod(0o700)
        try:
            git_transport(repo,config,'-c',f'core.hooksPath={hooks}','push','--porcelain',remote,
                          f"{report['candidate']}:{branch_ref}",extra_env={
                              'ROCKINGEST_REVIEW_COMMIT':report['candidate'],'ROCKINGEST_REVIEW_REF':branch_ref})
        except PublishError:
            if remote_refs(repo,config,remote,base_ref,branch_ref).get(branch_ref)!=report['candidate']:
                raise
    verified = remote_refs(repo,config,remote,base_ref,branch_ref)
    if verified.get(branch_ref)!=report['candidate'] or verified.get(base_ref)!=report['baseline']:
        raise PublishError('publisher_remote_revision_changed')


def endpoint(args):
    origin = urlsplit(args.api_origin)
    if not re.fullmatch(r'[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+',args.repository) or any(
            part in ('.','..') for part in args.repository.split('/')):
        raise PublishError('publisher_repository_invalid')
    if args.api_origin.rstrip('/')=='https://api.github.com':
        if args.git_remote!=f'https://github.com/{args.repository}.git' or args.api_token_file is None:
            raise PublishError('publisher_github_destination_invalid')
    else:
        if (origin.scheme!='http' or origin.hostname!='127.0.0.1' or origin.port is None or
                origin.username is not None or origin.password is not None or origin.path not in ('','/') or
                origin.query or origin.fragment or args.api_token_file is not None or args.git_config is not None):
            raise PublishError('publisher_api_origin_invalid')
        local = Path(args.git_remote)
        if not local.is_absolute() or local!=local.resolve(strict=True) or not local.is_dir():
            raise PublishError('publisher_local_remote_invalid')
    token = None
    if args.api_token_file is not None:
        path = args.api_token_file
        if path.stat().st_mode & 0o077:
            raise PublishError('publisher_api_token_file_permissions_invalid')
        raw = gate.file_bytes(path,256).strip()
        if not re.fullmatch(rb'[A-Za-z0-9_.-]{16,256}',raw):
            raise PublishError('publisher_api_token_invalid')
        token = raw.decode('ascii')
    return PullRequests(args.api_origin,args.repository,token)


def open_journal(db):
    db.row_factory = sqlite3.Row
    with db:
        db.execute('''CREATE TABLE IF NOT EXISTS attempts(
            destination TEXT PRIMARY KEY, phase TEXT NOT NULL, review_id TEXT NOT NULL, since INTEGER NOT NULL,
            receipt TEXT, post_attempts INTEGER NOT NULL DEFAULT 1, request_sha TEXT)''')
        columns = {row['name'] for row in db.execute('PRAGMA table_info(attempts)')}
        if 'post_attempts' not in columns:
            db.execute('ALTER TABLE attempts ADD COLUMN post_attempts INTEGER NOT NULL DEFAULT 1')
        if 'request_sha' not in columns:
            db.execute('ALTER TABLE attempts ADD COLUMN request_sha TEXT')


def create_or_reconcile(db,peer,report,args,destination,saved):
    base, branch, commit = args.base_branch,report['branch'],report['candidate']
    observed = peer.existing(base,branch,commit)
    if observed:
        return observed,None
    payload = peer.body(base,branch,report)
    payload_sha = gate.digest(payload)
    now = int(time.time())
    status = {'contract':CONTRACT,'status':'pull_request_creation_unconfirmed','reviewId':args.review_id}
    if saved is not None:
        if saved['review_id']!=args.review_id or saved['request_sha'] not in (None,payload_sha):
            raise PublishError('publisher_retry_identity_differs_from_durable_intent')
        if saved['phase']=='blocked' or saved['post_attempts']>=MAX_POST_ATTEMPTS:
            return None,{**status,'status':'pull_request_creation_needs_review','postAttempts':saved['post_attempts']}
        if now<saved['since']+POST_SETTLE_SECONDS:
            return None,{**status,'retryAt':saved['since']+POST_SETTLE_SECONDS,'postAttempts':saved['post_attempts']}
    if promotion_paused(args.pause_file):
        return None,{'contract':CONTRACT,'status':'paused_or_disabled'}
    attempts = 1 if saved is None else saved['post_attempts']+1
    # Persist intent before sending. Previous attempts must have settled and an
    # all-state lookup must be empty before a bounded, exact-payload retry.
    with db:
        db.execute('''INSERT INTO attempts(destination,phase,review_id,since,post_attempts,request_sha)
            VALUES(?,'posting',?,?,?,?) ON CONFLICT(destination) DO UPDATE SET
            phase=excluded.phase,since=excluded.since,post_attempts=excluded.post_attempts,request_sha=excluded.request_sha''',
            (destination,args.review_id,now,attempts,payload_sha))
    try:
        return peer.create(payload,commit),None
    except PublishError as error:
        if not error.retryable:
            with db:
                db.execute("UPDATE attempts SET phase='blocked' WHERE destination=?",(destination,))
        observed = peer.existing(base,branch,commit)
        if observed:
            return observed,None
        if not error.retryable or attempts>=MAX_POST_ATTEMPTS:
            return None,{**status,'status':'pull_request_creation_needs_review','postAttempts':attempts}
        return None,{**status,'retryAt':now+POST_SETTLE_SECONDS,'postAttempts':attempts}


def publish(args):
    repo = args.git_dir.resolve(strict=True)
    report = verify_review(repo,args.review_directory,args.review_id,args.checker_id,args.reviewer_uid,args.baseline)
    peer = endpoint(args)
    state_dir = checker.checked_directory(args.state_directory.absolute())
    config = '/dev/null' if args.git_config is None else str(args.git_config.resolve(strict=True))
    base, branch, commit = args.base_branch,report['branch'],report['candidate']
    destination = gate.digest([args.api_origin.rstrip('/'),args.repository,base,branch,args.git_remote])
    with (state_dir/'publisher.lock').open('ab') as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            return {'contract':CONTRACT,'status':'publisher_busy'}
        with closing(sqlite3.connect(state_dir/'publication.sqlite')) as db:
            open_journal(db)
            saved = db.execute('SELECT * FROM attempts WHERE destination=?',(destination,)).fetchone()
            if saved is not None and saved['phase']=='submitted':
                return json.loads(saved['receipt'])
            if promotion_paused(args.pause_file):
                return {'contract':CONTRACT,'status':'paused_or_disabled'}
            ensure_branch(repo,config,args.git_remote,base,report,state_dir,args.pause_file)
            if promotion_paused(args.pause_file):
                return {'contract':CONTRACT,'status':'paused_or_disabled'}
            observed,pending = create_or_reconcile(db,peer,report,args,destination,saved)
            if pending is not None:
                return pending
            receipt = {'contract':CONTRACT,'status':'submitted_for_review','reviewId':args.review_id,
                       'branch':branch,'candidate':commit,'pullRequest':observed}
            with db:
                db.execute('''INSERT INTO attempts(destination,phase,review_id,since,receipt)
                    VALUES(?,?,?,?,?) ON CONFLICT(destination) DO UPDATE SET
                    phase=excluded.phase,receipt=excluded.receipt''',
                    (destination,'submitted',args.review_id,int(time.time()),gate.canonical(receipt).decode()))
            return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--enable',action='store_true')
    parser.add_argument('--pause-file',type=Path)
    parser.add_argument('--state-directory',type=Path,required=True)
    parser.add_argument('--review-directory',type=Path,required=True)
    parser.add_argument('--review-id',required=True)
    parser.add_argument('--checker-id',required=True)
    parser.add_argument('--reviewer-uid',type=int,required=True,help='Expected owner of the checker directory and receipts')
    parser.add_argument('--git-dir',type=Path,required=True)
    parser.add_argument('--git-config',type=Path,help='Optional dedicated credential-helper configuration')
    parser.add_argument('--git-remote',required=True)
    parser.add_argument('--baseline',required=True)
    parser.add_argument('--base-branch',required=True)
    parser.add_argument('--api-origin',required=True)
    parser.add_argument('--repository',required=True)
    parser.add_argument('--api-token-file',type=Path)
    args = parser.parse_args()
    if not args.enable or args.pause_file is None or promotion_paused(args.pause_file):
        print(gate.canonical({'contract':CONTRACT,'status':'paused_or_disabled'}).decode())
        return
    os.umask(0o077)
    try:
        print(gate.canonical(publish(args)).decode())
    except (PublishError,checker.ReviewError,gate.GateError,sqlite3.Error,OSError,ValueError,TypeError,KeyError,
            AttributeError,RecursionError) as error:
        problem = str(error) if isinstance(error,(PublishError,checker.ReviewError,gate.GateError)) else 'reader_publication_unavailable'
        print(gate.canonical({'error':problem}).decode(),file=sys.stderr)
        raise SystemExit(2) from None


if __name__=='__main__':
    main()
