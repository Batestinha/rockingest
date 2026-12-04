#!/usr/bin/env python3
"""Bind a reader candidate to an independent gate result and retained manifest."""
import argparse
from hashlib import sha256
import importlib.util
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile


def trusted_module(name):
    path = Path(__file__).resolve().with_name(name+'.py')
    spec = importlib.util.spec_from_file_location(name,path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gate = trusted_module('engineering_gate')
CONTRACT = 'rockingest.reader-engineering-review.v1'
HANDOFF_CONTRACT = 'rockingest.reader-engineering.v1'
MAX_REPORT = 32*1024**2


class ReviewError(Exception):
    pass


def read_json(path, limit):
    return gate.json_bytes(gate.file_bytes(path,limit))


def immutable_file(root, key, report):
    path = root/(key+'.json')
    content = gate.canonical(report)
    if len(content)>MAX_REPORT:
        raise ReviewError('reader_review_too_large')
    with NamedTemporaryFile(dir=root,prefix='.review-',delete=False) as stream:
        scratch = Path(stream.name)
        try:
            stream.write(content)
            stream.flush()
            os.fchmod(stream.fileno(),0o640)
            os.fsync(stream.fileno())
            try:
                os.link(scratch,path)
            except FileExistsError:
                if gate.file_bytes(path,MAX_REPORT)!=content:
                    raise ReviewError('review_identity_already_has_another_result') from None
            directory = os.open(root,os.O_RDONLY|os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            scratch.unlink()
    return path


def checked_directory(path):
    if path.absolute()!=path.resolve(strict=True) or not path.is_dir() or path.stat().st_mode & 0o022:
        raise ReviewError('checker_directory_not_protected')
    return path


def validate_candidate(submission):
    if (submission.get('contract')!=HANDOFF_CONTRACT or submission.get('outcome')!='candidate' or
            submission.get('reviewStatus')!='unreviewed' or not all(gate.valid_sha(submission.get(key))
            for key in ('workId','submissionSha256','gateRequestSha256'))):
        raise ReviewError('candidate_handoff_invalid')
    changes = submission['changes']
    if (not all(gate.valid_oid(changes.get(key)) for key in ('baseline','candidate')) or
            gate.digest(changes)!=submission['gateRequestSha256'] or
            submission['branch']!=f"reader-engineering/{submission['workId']}/{changes['candidate']}"):
        raise ReviewError('candidate_identity_conflict')
    return changes


def check_affected(submission, request, trust):
    scopes = gate.unique(trust['sectors'],lambda scoped:scoped['id'],'duplicate_independent_sector',gate.MAX_SCOPES)
    _, _, targets = gate.request_scope(request,scopes)
    declared = submission['affected']
    if not isinstance(declared,list) or not 1<=len(declared)==len(targets)<=64:
        raise gate.GateError('coordinator_affected_hold_set_invalid')
    ids = set()
    for item,target in zip(declared,request['targets'],strict=True):
        scope_id = target['scope']
        independent = scopes[scope_id]
        if (item.get('scope')!=scope_id or not all(gate.valid_sha(item.get(key)) for key in ('workId','holdKey','itemKey')) or
                item['workId'] in ids or any(item.get(key)!=independent[key]
                for key in ('sourceId','editionId','originalSha256','section','format'))):
            raise gate.GateError('coordinator_scope_differs_from_independent_manifest',scope=scope_id)
        ids.add(item['workId'])
    if submission['workId'] not in ids:
        raise gate.GateError('primary_hold_missing_from_declaration')


def check_parent(repo, baseline, candidate):
    parents = gate.git(repo,'rev-list','--parents','-n1',candidate).decode('ascii').split()
    if parents!=[candidate,baseline]:
        raise gate.GateError('candidate_must_be_one_commit_on_pinned_baseline')


def review(submission, repo, trust_file, trust_sha, baseline, reviews):
    request = validate_candidate(submission)
    if not gate.valid_sha(trust_sha) or not gate.valid_oid(baseline):
        raise ReviewError('checker_manifest_or_baseline_pin_invalid')
    check_root = checked_directory(trust_file.absolute().parent)
    gate.inspect_root(repo,check_root)
    checked_directory(reviews.absolute())
    if reviews.stat().st_uid!=os.geteuid():
        raise ReviewError('review_directory_must_be_owned_by_checker')
    gate.inspect_root(repo,reviews.absolute())
    raw = gate.file_bytes(trust_file,gate.MAX_FILE)
    if sha256(raw).hexdigest()!=trust_sha:
        raise ReviewError('independent_manifest_digest_mismatch')
    trust = gate.json_bytes(raw)
    if trust.get('contract')!=gate.CONTRACT or not all(gate.token(trust.get(key)) for key in ('checkerId','runnerId')):
        raise ReviewError('independent_checker_or_runner_identity_invalid')
    try:
        if request['baseline']!=baseline:
            raise gate.GateError('candidate_baseline_differs_from_independent_pin')
        check_parent(repo,baseline,request['candidate'])
        check_affected(submission,request,trust)
        result = gate.evaluate(repo,request,trust,gate.Artifacts(check_root),trust_sha)
    except gate.GateError as error:
        key = 'failures' if error.decision=='rejected' else 'missingEvidence'
        result = {'contract':gate.CONTRACT,'decision':error.decision,key:[error.issue]}
    except (OSError,ValueError,TypeError,KeyError,AttributeError,RecursionError):
        result = {'contract':gate.CONTRACT,'decision':'inconclusive',
                  'missingEvidence':[{'code':'gate_input_unavailable_or_malformed'}]}
    binding = {key:submission[key] for key in ('workId','submissionSha256','gateRequestSha256','branch')}
    binding.update(baseline=request['baseline'],candidate=request['candidate'],manifestSha256=trust_sha,
                   checkerId=trust['checkerId'],runnerId=trust['runnerId'],decision=result['decision'],
                   gateResultSha256=gate.digest(result))
    report = {'contract':CONTRACT,**binding,'gateResult':result}
    key = gate.digest([binding[name] for name in ('workId','submissionSha256','gateRequestSha256','manifestSha256')])
    immutable_file(reviews,key,report)
    return {'reviewId':key,**binding}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--candidate-file',type=Path,required=True)
    parser.add_argument('--git-dir',type=Path,required=True)
    parser.add_argument('--baseline',required=True,help='Exact independently supplied baseline commit')
    parser.add_argument('--trust',type=Path,required=True)
    parser.add_argument('--trust-sha256',required=True)
    parser.add_argument('--review-directory',type=Path,required=True,help='Checker-owned directory for immutable results')
    args = parser.parse_args()
    try:
        submission = read_json(args.candidate_file,1024*1024)
        outcome = review(submission,args.git_dir.resolve(strict=True),args.trust,args.trust_sha256,
                         args.baseline,args.review_directory)
        print(gate.canonical(outcome).decode())
    except (ReviewError,gate.GateError,OSError,ValueError,TypeError,KeyError,AttributeError,RecursionError) as error:
        problem = str(error) if isinstance(error,(ReviewError,gate.GateError)) else 'reader_review_input_unavailable'
        print(gate.canonical({'error':problem}).decode(),file=sys.stderr)
        raise SystemExit(2) from None


if __name__=='__main__':
    main()
