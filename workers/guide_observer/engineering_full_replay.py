#!/usr/bin/env python3
"""Independent full-source replay collector. Run only as the checker operator.

The candidate cannot supply this plan, source roster, checkpoint or result
descriptors. Neither a detector-only report nor historic owner history is a
pre-reader fork. This collector never starts a receiver, issues a grant or
writes a producer database.
"""
import argparse
from copy import deepcopy
from hashlib import sha256
import os
from pathlib import Path
import sys

import engineering_review as review
from engineering_review_service import full_pair_identity

gate=review.gate
PLAN='rockingest.independent-three-source-plan.v1'
RESULT='rockingest.independent-three-source-run.v1'
ZERO={'sourceFacts':0,'sourceInventories':0,'ownerReceipts':0,'sourceOutbox':0}
STATE=('producerStateSha256','receiverStateSha256','storageStateSha256')
SIDES=('baseline','candidate')


def require(ok,code):
    if not ok:
        raise review.ReviewError(code)


def load_checked(root,spec,*,decode=True):
    path=root/spec['path']
    require(path.is_absolute() and path==path.resolve(strict=True) and path.is_relative_to(root),
            'independent_replay_artifact_path_invalid')
    info=path.lstat()
    require(info.st_uid in (0,os.geteuid()) and not info.st_mode&0o022,
            'independent_replay_artifact_authority_invalid')
    return gate.Artifacts(root).read(spec,decode=decode)


def descriptor(root,path):
    path=path.absolute()
    require(path==path.resolve(strict=True) and path.is_relative_to(root),
            'independent_replay_artifact_path_invalid')
    raw=gate.file_bytes(path,gate.MAX_FILE)
    spec={'path':str(path.relative_to(root)),'sha256':sha256(raw).hexdigest()}
    load_checked(root,spec,decode=False)
    return spec


def put(root,name,value):
    return descriptor(root,review.immutable_file(root,name,value))


def original_sources(root,trust,inputs):
    scopes=gate.unique(trust['sectors'],lambda s:s['id'],'duplicate_independent_sector',gate.MAX_SCOPES)
    roster=gate.full_replay_roster(trust,scopes)
    require(isinstance(inputs,list) and len(inputs)==3,'independent_replay_admissions_incomplete')
    by_original={}
    for item in inputs:
        require(set(item)=={'originalSha256','admission','checkpoint','zeroCensus','snapshots'},'independent_replay_admission_descriptor_invalid')
        original=item['originalSha256']
        require(original in roster and original not in by_original,'independent_replay_admissions_incomplete')
        source,edition,_=roster[original]['identity']
        bind={'sourceId':source,'editionId':edition,'originalSha256':original}
        admission=load_checked(root,item['admission'])
        checkpoint=load_checked(root,item['checkpoint'])
        require(admission.get('contract')=='rockingest.independent-original-intake-http.v1' and
                admission.get('bind')==bind and admission.get('method') in ('ordinary_upload','ordinary_url') and
                type(admission.get('status')) is int and 200<=admission['status']<300 and
                gate.valid_sha(admission.get('bodySha256')) and admission.get('admittedState')=='queued_before_reader',
                'independent_replay_original_intake_invalid')
        require(checkpoint.get('contract')=='rockingest.independent-pre-reader-admission.v1' and
                all(checkpoint.get(k)==v for k,v in bind.items()) and
                checkpoint.get('method')==admission['method'] and
                checkpoint.get('intakeHttpSha256')==item['admission']['sha256'] and
                checkpoint.get('derived')==ZERO and checkpoint.get('current') is True and
                gate.token(checkpoint.get('checkpointId')) and all(gate.valid_sha(checkpoint.get(k)) for k in STATE),
                'independent_replay_not_pre_reader_admission')
        zero=load_checked(root,item['zeroCensus'])
        raw=load_checked(root,zero['rawHttp'])
        owner=load_checked(root,zero['ownerBefore'])
        body=raw['raw']['finalBodyUtf8'].encode()
        owner_body=owner['bodyUtf8'].encode()
        require(zero.get('bind')==bind and zero.get('admission')==item['admission'] and
                zero.get('derived')==ZERO and zero.get('current') is True and zero['census']['paused'] is True and
                zero['census']['editionId']==edition and all(n==0 for n in zero['census']['counts'].values()) and
                raw.get('originalSha256')==original and raw['raw']['finalStatus']==admission['status'] and
                sha256(body).hexdigest()==admission['bodySha256']==raw['raw']['finalBodySha256'] and
                gate.json_bytes(body)==raw['raw']['captureReply'] and
                raw['raw']['captureReply']['capture']['id']==source and
                raw['raw']['captureReply']['verifiedSha256']==original and
                raw['raw']['captureReply']['preparation']['status']=='queued' and
                owner['status']==200 and sha256(owner_body).hexdigest()==owner['bodySha256'] and
                gate.json_bytes(owner_body)==owner['body'] and owner['body']['sourceId']==source and
                owner['body']['records']==[] and owner['body']['heads']==[],
                'independent_replay_raw_admission_or_census_invalid')
        require(set(item['snapshots'])=={'producer','receiver','storage'},'independent_replay_snapshot_set_incomplete')
        for kind,spec in item['snapshots'].items():
            snapshot=load_checked(root,spec)
            require(snapshot.get('contract')=='rockingest.independent-quiesced-snapshot.v1' and
                    snapshot.get('bind')==bind and snapshot.get('component')==kind and snapshot.get('quiesced') is True and
                    snapshot.get('zeroCensusSha256')==item['zeroCensus']['sha256'] and
                    gate.token(snapshot.get('snapshotId')) and checkpoint[kind+'StateSha256']==spec['sha256'] and
                    snapshot['stateManifest']['sha256']==snapshot['stateManifestSha256'],
                    'independent_replay_physical_snapshot_manifest_invalid')
            load_checked(root,snapshot['stateManifest'],decode=False)
        by_original[original]={**item,**bind,'method':admission['method'],'scopes':sorted(roster[original]['scopes'])}
    return by_original


def prepare(root,repo,submission,trust,inputs):
    request=review.validate_candidate(submission)
    require(trust.get('contract')==gate.CONTRACT and all(gate.token(trust.get(k)) for k in ('checkerId','runnerId')),
            'independent_replay_checker_identity_invalid')
    require(all('baseline' not in s and 'candidate' not in s for s in trust['sectors']),
            'independent_replay_roster_must_precede_execution')
    gate.inspect_root(repo,root)
    review.check_parent(repo,request['baseline'],request['candidate'])
    review.check_affected(submission,request,trust)
    diff=gate.git_changes(repo,request['baseline'],request['candidate'],request['formats'])
    require(diff.get('qualification')==gate.FULL_REPLAY,'independent_replay_profile_not_required')
    load_checked(root,trust['reference'],decode=False)
    for sector in trust['sectors']:
        load_checked(root,sector['inventory'])
    sources=original_sources(root,trust,inputs)
    cases=[]
    for original,item in sorted(sources.items()):
        for side in SIDES:
            # The runtime manifest never contains gold, checks or expected
            # answers. Scope labels and source identities are not a result.
            case={**item,'side':side,'commit':request[side],'tree':diff[side+'Tree']}
            cases.append({'caseId':gate.digest(case),**case})
    return {'contract':PLAN,'candidateHandoffSha256':gate.digest(submission),
            'independentRosterSha256':gate.digest(trust),'checkerId':trust['checkerId'],
            'runnerId':trust['runnerId'],'cases':cases}


def seal(root,repo,submission,trust,inputs,plan,results):
    require(plan==prepare(root,repo,submission,trust,inputs),'independent_replay_plan_changed')
    request=review.validate_candidate(submission)
    manifest=deepcopy(trust)
    by_scope={scope['id']:scope for scope in manifest['sectors']}
    require(isinstance(results,list) and len(results)==6,'independent_replay_execution_set_incomplete')
    found={}
    run_ids=set();process_ids=set();receiver_ids=set()
    for item in results:
        require(isinstance(item,dict) and set(item)=={'caseId','result'},'independent_replay_result_descriptor_invalid')
        ident=item['caseId'];require(ident not in found,'independent_replay_execution_identity_repeated')
        found[ident]=item['result']
    require(set(found)=={c['caseId'] for c in plan['cases']},'independent_replay_execution_set_incomplete')
    for case in plan['cases']:
        measured=load_checked(root,found[case['caseId']])
        require(measured.get('contract')==RESULT and measured.get('caseId')==case['caseId'] and
                measured.get('runnerId')==trust['runnerId'] and
                set(measured)=={'contract','caseId','runnerId','startedAt','finishedAt','fork','intake','readback',
                                'ledger','owner','receipts','checks'},
                'independent_replay_run_binding_invalid')
        side=case['side']
        fork=load_checked(root,measured['fork']); intake=load_checked(root,measured['intake'])
        receiver=load_checked(root,measured['readback'])
        ledger=load_checked(root,measured['ledger']);owner=load_checked(root,measured['owner'])
        receipts=load_checked(root,measured['receipts'])
        common={k:case[k] for k in ('sourceId','editionId','originalSha256','commit','tree')}
        run_id=fork.get('runId')
        for value,seen in ((run_id,run_ids),(fork.get('processId'),process_ids),(fork.get('receiverId'),receiver_ids)):
            require(gate.token(value) and value not in seen,'independent_replay_execution_identity_repeated')
            seen.add(value)
        require(ledger.get('versionId')==case['editionId'] and owner.get('sourceId')==case['sourceId'] and
                isinstance(receipts,list) and ledger.get('totalEntries')==len(ledger['entries']) and
                {s['section'] for s in ledger['sections']}=={by_scope[key]['section'] for key in case['scopes']},
                'independent_replay_edition_projection_incomplete')
        require(intake.get('originalAdmission')==case['admission'] and
                fork.get('admissionCheckpointSha256')==case['checkpoint']['sha256'] and
                receiver.get('bind')=={'runId':run_id,**common},
                'independent_replay_execution_not_from_planned_fork')
        assets={k:measured[k] for k in ('ledger','owner','receipts')}
        hashes={k+'Sha256':v['sha256'] for k,v in assets.items()}
        witness={'contract':'rockingest.independent-ordinary-source-replay.v1','profile':gate.FULL_REPLAY,
            **common,**hashes,'checkerId':trust['checkerId'],'runnerId':trust['runnerId'],
            'referenceSha256':trust['reference']['sha256'],'scopes':case['scopes'],'runId':run_id,
            'entryCount':len(ledger['entries']),'receiptCount':len(receipts),
            'startedAt':measured['startedAt'],'finishedAt':measured['finishedAt'],
            'intake':{'method':case['method'],'receipt':measured['intake'],'sourceSha256':case['originalSha256']},
            'readback':{'method':'ordinary_authenticated_owner','receipt':measured['readback'],'settled':True},
            'admissionCheckpoint':case['checkpoint'],'fork':measured['fork']}
        assets['replay']=put(root,'replay-'+gate.digest(witness),witness)
        checks=measured['checks']
        require(isinstance(checks,dict) and set(checks)==set(case['scopes']),
                'independent_replay_scope_checks_incomplete')
        for key in case['scopes']:
            scope=by_scope[key]
            # Preserve independent checker assertions byte-for-byte. The
            # collector attaches only the exact known execution SHA to the
            # already independently bound source/commit/receiver checks.
            check=load_checked(root,checks[key])
            expected={'scope':key,'section':scope['section'],**common,
                      'checkerId':trust['checkerId'],'runnerId':trust['runnerId'],
                      'referenceSha256':trust['reference']['sha256'],**hashes}
            require(check.get('bind')==expected,'independent_replay_scope_checks_binding_differs')
            check={**check,'bind':{**expected,'replaySha256':assets['replay']['sha256']}}
            scope[side]={**assets,'checks':put(root,'checks-'+gate.digest(check),check)}
            # Re-use the unmodified full gate custody verifier immediately;
            # a bad run cannot be sealed as an independently complete corpus.
            verification=gate.Comparison()
            gate.full_replay_binding(gate.Artifacts(root),scope[side],scope,
                {'commit':case['commit'],'tree':case['tree']},manifest,side,ledger,receipts,verification)
            require(not verification.missing and not verification.failures,'independent_replay_run_proof_incomplete')
    output=put(root,'full-corpus-'+gate.digest(manifest),manifest)
    # Match the existing durable supervisor's candidate-event identity.
    from engineering_review_service import CONTRACT as SERVICE_CONTRACT
    job=gate.digest([SERVICE_CONTRACT,submission['workId'],submission])
    pin={'contract':'rockingest.reader-engineering-independent-pin.v1','jobId':job,
         'pairSha256':full_pair_identity(request,manifest),'baseline':request['baseline'],
         'candidate':request['candidate'],'gateRequestSha256':submission['gateRequestSha256'],'trust':output}
    return pin


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('phase',choices=('prepare','seal'))
    p.add_argument('--root',required=True,type=Path,help='Checker-only permanent artifact directory')
    p.add_argument('--git-dir',required=True,type=Path)
    p.add_argument('--handoff',required=True,type=Path)
    p.add_argument('--roster',required=True,type=Path)
    p.add_argument('--admissions',required=True,type=Path)
    p.add_argument('--plan',type=Path)
    p.add_argument('--results',type=Path)
    p.add_argument('--pin-directory',type=Path)
    a=p.parse_args(argv)
    try:
        root=review.checked_directory(a.root.absolute())
        repo=a.git_dir.resolve(strict=True)
        def read(path):
            return load_checked(root,descriptor(root,path))
        handoff=read(a.handoff); roster=read(a.roster); admissions=read(a.admissions)
        if a.phase=='prepare':
            value=prepare(root,repo,handoff,roster,admissions)
            print(gate.canonical({'plan':put(root,'plan-'+gate.digest(value),value),'caseCount':6}).decode())
        else:
            require(a.plan and a.results and a.pin_directory,'independent_replay_seal_arguments_missing')
            pin=seal(root,repo,handoff,roster,admissions,read(a.plan),read(a.results))
            pin_dir=review.checked_directory(a.pin_directory.absolute());gate.inspect_root(repo,pin_dir)
            review.immutable_file(pin_dir,pin['jobId'],pin)
            print(gate.canonical(pin).decode())
    except (review.ReviewError,gate.GateError,OSError,ValueError,TypeError,KeyError,AttributeError) as error:
        reason=str(error) if isinstance(error,(review.ReviewError,gate.GateError)) else 'independent_replay_input_unavailable'
        print(gate.canonical({'error':reason}).decode(),file=sys.stderr);return 2
    return 0


if __name__=='__main__':
    raise SystemExit(main())
