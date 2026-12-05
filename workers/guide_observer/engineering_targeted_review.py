#!/usr/bin/env python3
"""External, rejection-only review of a pinned native static-recheck handoff.

This never executes candidate or audit code, modifies the engineering ledger,
or substitutes target-only evidence for ordinary whole-corpus qualification.
"""
import argparse
from hashlib import sha256
import importlib.util
import os
from pathlib import Path
import stat
import sys

spec = importlib.util.spec_from_file_location('engineering_review',Path(__file__).resolve().with_name('engineering_review.py'))
review = importlib.util.module_from_spec(spec)
spec.loader.exec_module(review)

gate = review.gate
CONTRACT = 'rockingest.reader-engineering-targeted-negative.v1'
PROFILE = 'website-unchanged-numbered-marker-diagnostic.v1'
RECHECK = 'rockingest.reader-engineering-static-recheck.v1'
ARTIFACTS = ('handoff','staticRecheck','workerPlan','scopeRegistry',
             'currentInventory','auditProgram','auditResult')
SCOPE_KEYS = ('sourceId','editionId','originalSha256','section','format')
MAX_ARTIFACT = 8*1024**2


def need(condition, code):
    if not condition:
        raise review.ReviewError(code)


def same(a,b,keys):
    return all(k in a and k in b and a[k]==b[k] for k in keys)


def protected_file(path, maximum):
    i = path.lstat()
    need(path==path.resolve(strict=True) and stat.S_ISREG(i.st_mode)
         and i.st_uid in (0,os.geteuid()) and not i.st_mode&0o022,
         'targeted_review_input_not_protected')
    return gate.file_bytes(path,maximum)


def pinned(root,spec,*,decode=True):
    need(isinstance(spec,dict) and set(spec)=={'path','sha256'}
         and gate.valid_sha(spec['sha256']) and isinstance(spec['path'],str),
         'targeted_review_artifact_pin_invalid')
    path=root/spec['path']
    need(path.is_relative_to(root) and not Path(spec['path']).is_absolute()
         and path==path.resolve(strict=True),'targeted_review_artifact_scope_invalid')
    raw=protected_file(path,MAX_ARTIFACT)
    need(sha256(raw).hexdigest()==spec['sha256'],'targeted_review_artifact_digest_changed')
    return gate.json_bytes(raw) if decode else None


def one(items, code):
    need(len(items)==1,code)
    return items[0]


def recheck_binding(submission,recheck,manifest,plan):
    body={k:v for k,v in recheck.items() if k!='handoff'}
    need(recheck['contract']==RECHECK and recheck['decision']=='unreviewed_candidate'
         and recheck['currentGateIssue'] is None and recheck['priorGateIssue']
         and recheck['originalWorkerOutcome']=='no_code'
         and recheck['originalWorkerReason']=='reader_candidate_failed_static_gate_policy'
         and recheck['originalNativeOutcome']=='candidate' and recheck['nativeDispatches']==0
         and recheck['promotionAuthorized'] is False and recheck['workStateChanged'] is False
         and recheck['handoff']==submission and gate.digest(body)==submission['recheckProvenance']
         and gate.digest(['independent-static-recheck',body,submission['changes'],submission['affected']])==submission['submissionSha256']
         and recheck['pins']['planSha256']==manifest['workerPlan']['sha256']
         and recheck['pins']['scopeSha256']==manifest['scopeRegistry']['sha256'],
         'targeted_review_static_recheck_binding_changed')
    request=submission['changes']
    need(same(recheck,request,('baseline','candidate')) and same(recheck,submission,('workId',))
         and same(recheck,plan,('workId','requestKey'))
         and plan['selection']['snapshot']==recheck['sourceSnapshot']
         and plan['selection']['generation']==submission['generation']
         and plan['scope']['candidateRelease']==request['baseline'],
         'targeted_review_worker_plan_binding_changed')


def target_binding(submission,request,scopes,plan):
    target=one(request['targets'],'targeted_review_requires_one_declared_target')
    affected=one(submission['affected'],'targeted_review_requires_one_affected_hold')
    scope=one([{'id':entry['scope'],**entry} for entry in scopes
               if entry['scope']==target['scope']], 'targeted_review_independent_scope_ambiguous')
    need(all(gate.token(scope.get(k)) for k in ('sourceId','editionId','section','id'))
         and gate.valid_sha(scope.get('originalSha256')) and scope['format']=='website',
         'targeted_review_independent_scope_invalid')
    review.check_affected(submission,request,{'sectors':[scope]})
    primary=plan['primary']
    need(same(primary,affected,('sourceId','editionId','originalSha256','section','scope','workId','itemKey'))
         and same(primary,plan['scope'],('sourceId','editionId','originalSha256','section','inventoryId'))
         and affected['holdKey']==plan['selection']['holdKey']
         and primary['code']==target['code'] and primary['view']==target['view']
         and target['row'][:2]==primary['row'][:2]
         and target['row'][2] in (None,primary['row'][2])
         and type(target['view'][0]) is int and target['view'][0]>0
         and target['view'][1:]==[None,None],
         'targeted_review_ordinary_selector_changed')
    return target,affected,primary


def measurement(repo,request,target,primary,plan,current,audit):
    need(same(audit,request,('baseline','candidate'))
         and same(audit,primary,('workId','sourceId','editionId','inventoryId'))
         and same(current,primary,('sourceId','editionId'))
         and [audit['printedNumber'],audit['name']]==primary['row'][1:]
         and audit['gallerySlot']==target['view'][0] and audit['earlyIssue']==target['code']
         and audit['targetCorrectedByCandidate'] is False and audit['promotionEligible'] is False
         and audit['newModelCalls']==0 and audit['ownerPosts']==0
         and type(audit['earlyIssuesBefore']) is int and audit['earlyIssuesBefore']>0
         and audit['earlyIssuesBefore']==audit['earlyIssuesAfter']
         and gate.valid_sha(audit['exactDetectorOutputSha256']),
         'targeted_review_negative_measurement_inconsistent')
    need(gate.valid_sha(audit['photoSha256']) and any(
        r.get('workId')==primary['workId'] and r.get('sourceSha256')==audit['photoSha256']
        and r.get('mime','').startswith('image/') and gate.valid_sha(r.get('bytesSha256'))
        for r in plan['refs']),'targeted_review_original_photo_not_in_native_plan')
    input=current['currentInput']
    head=one([h for h in current['heads'] if h.get('section')==primary['section']],
             'targeted_review_current_section_ambiguous')
    need(head['id']==primary['inventoryId'] and input['section']==primary['section']
         and head['key']==gate.digest(input) and head['basis']==input['basis']
         and int(head['stage'])==input['stage'] and input['stage']>=1
         and head['entries']==len(input['entries']),
         'targeted_review_current_inventory_changed')
    row=one([r for r in input['entries'] if [r.get('place'),r.get('number'),r.get('name')]==primary['row']],
            'targeted_review_current_row_ambiguous')
    need(row['subjectId']==audit['sourceSubjectId']
         and (row.get('name') if row.get('namedVariant') else None)==target['row'][2],
         'targeted_review_current_row_identity_changed')
    view=one([v for v in row['appearances'] if v.get('slot')==audit['gallerySlot'] and not v.get('panel')],
             'targeted_review_current_view_ambiguous')
    need(view['originalSha256']==audit['photoSha256'] and view['number']==audit['printedNumber']
         and view['traceRequirementId']==audit['finalTraceRequirementId'],
         'targeted_review_current_original_or_requirement_changed')
    marks=[i for i in view['issues'] if i.get('code')==target['code'] and i.get('label')==view['number']]
    need(len(marks)==audit['earlyIssuesAfter'] and all(
        i['originalSha256']==view['originalSha256'] and i['crop']['sourceOriginalSha256']==view['originalSha256']
        and gate.valid_sha(i['crop']['sha256']) for i in marks),
        'targeted_review_current_target_no_longer_present')
    witnessed=[(tuple(m['point']),m['photographCropSha256']) for m in audit['matchedNumerals']]
    observed=[(tuple(m['point']),m['crop']['sha256']) for m in marks]
    need(len(set(witnessed))==len(witnessed)==len(observed) and set(witnessed)==set(observed),
         'targeted_review_marker_witness_changed')
    # Still apply the current unmodified static policy to the exact branch.
    # An unchanged detector path alone is NOT a negative; the independent
    # audit above binds the repeated nonempty detector output to source marks.
    diff=gate.git_changes(repo,request['baseline'],request['candidate'],request['formats'])
    changed=sorted(v['path'] for v in diff['files'])
    unchanged=audit['unchangedEarlyDetectorPaths']
    need(changed and changed==sorted(audit['changedReaderFiles']) and isinstance(unchanged,list)
         and 1<=len(unchanged)<=32 and len(set(unchanged))==len(unchanged)
         and not set(changed)&set(unchanged) and all(
             isinstance(p,str) and not Path(p).is_absolute() and '..' not in Path(p).parts
             and gate.git(repo,'show',request['baseline']+':'+p)==gate.git(repo,'show',request['candidate']+':'+p)
             for p in unchanged),'targeted_review_detector_tree_changed')
    return {'row':target['row'],'view':target['view'],'scope':target['scope'],'code':target['code'],
            'inventoryId':primary['inventoryId'],'sourceSubjectId':audit['sourceSubjectId'],
            'photoSha256':audit['photoSha256'],'traceRequirementId':view['traceRequirementId'],
            'currentTrace':view['trace'],'beforeIssueCount':audit['earlyIssuesBefore'],
            'afterIssueCount':audit['earlyIssuesAfter'],'equalDetectorOutputSha256':audit['exactDetectorOutputSha256'],
            'sourceMarkerCropsSha256':[m['crop']['sha256'] for m in marks],
            'changedReaderFiles':changed,'baselineTree':diff['baselineTree'],'candidateTree':diff['candidateTree']}


def evaluate(repo,manifest_path,manifest_sha,baseline,reviews,*,persist=True):
    root=review.checked_directory(manifest_path.absolute().parent)
    gate.inspect_root(repo,root)
    review.checked_directory(reviews.absolute())
    need(reviews.stat().st_uid==os.geteuid(),'targeted_review_directory_not_owned_by_checker')
    gate.inspect_root(repo,reviews.absolute())
    raw=protected_file(manifest_path.absolute(),gate.MAX_FILE)
    need(sha256(raw).hexdigest()==manifest_sha,'targeted_review_manifest_digest_changed')
    manifest=gate.json_bytes(raw)
    need(set(manifest)=={'contract','profile','checkerId','runnerId',*ARTIFACTS}
         and manifest['contract']==CONTRACT and manifest['profile']==PROFILE
         and all(gate.token(manifest.get(k)) for k in ('checkerId','runnerId')),
         'targeted_review_manifest_invalid')
    values={k:pinned(root,manifest[k],decode=(k!='auditProgram')) for k in ARTIFACTS}
    submission=values['handoff']
    request=review.validate_candidate(submission)
    need(request['baseline']==baseline,'targeted_review_baseline_changed')
    review.check_parent(repo,baseline,request['candidate'])
    plan=values['workerPlan']
    recheck_binding(submission,values['staticRecheck'],manifest,plan)
    target,affected,primary=target_binding(submission,request,values['scopeRegistry'],plan)
    observed=measurement(repo,request,target,primary,plan,values['currentInventory'],values['auditResult'])
    result={'contract':CONTRACT,'decision':'rejected','profile':PROFILE,
            'checkerId':manifest['checkerId'],'runnerId':manifest['runnerId'],
            'trustSha256':manifest_sha,'baseline':baseline,'candidate':request['candidate'],
            'failures':[{'code':'independent_target_diagnostic_unchanged','observation':observed}],
            'missingEvidence':[{'code':'independent_full_corpus_not_run'}],
            'coverage':{'targetedHoldsMeasured':1,'wholeCorpus':'not_run','ownerReceipts':'not_requalified',
                        'otherTargets':'not_measured'},
            'affectedHold':affected,'originalWorkerOutcome':values['staticRecheck']['originalWorkerOutcome'],
            'sourceSnapshot':values['staticRecheck']['sourceSnapshot'],
            'auditProgramSha256':manifest['auditProgram']['sha256'],'auditResultSha256':manifest['auditResult']['sha256'],
            'staticRecheckSha256':manifest['staticRecheck']['sha256'],'promotionAuthorized':False,
            'nativeDispatches':0,'ownerPosts':0,'workerStateChanged':False}
    binding={key:submission[key] for key in ('workId','submissionSha256','gateRequestSha256','branch')}
    binding.update(baseline=baseline,candidate=request['candidate'],manifestSha256=manifest_sha,
                   checkerId=manifest['checkerId'],runnerId=manifest['runnerId'],decision='rejected',
                   gateResultSha256=gate.digest(result))
    report={'contract':review.CONTRACT,**binding,'gateResult':result}
    identity=gate.digest([binding[key] for key in ('workId','submissionSha256','gateRequestSha256','manifestSha256')])
    if persist:
        review.immutable_file(reviews,identity,report)
    return {'reviewId':identity,**binding,'qualification':result['coverage'],'persisted':persist}


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--git-dir',type=Path,required=True);p.add_argument('--baseline',required=True)
    p.add_argument('--trust',type=Path,required=True);p.add_argument('--trust-sha256',required=True)
    p.add_argument('--review-directory',type=Path,required=True)
    p.add_argument('--record',action='store_true',help='Write the immutable rejection; default is verification only')
    a=p.parse_args(argv)
    try:
        result=evaluate(a.git_dir.resolve(strict=True),a.trust,a.trust_sha256,a.baseline,a.review_directory,persist=a.record)
        print(gate.canonical(result).decode());return 0
    except (review.ReviewError,gate.GateError,OSError,ValueError,TypeError,KeyError,AttributeError,RecursionError,IndexError) as error:
        code=str(error) if isinstance(error,(review.ReviewError,gate.GateError)) else 'targeted_review_input_unavailable_or_malformed'
        print(gate.canonical({'error':code}).decode(),file=sys.stderr);return 2


if __name__=='__main__':
    raise SystemExit(main())
