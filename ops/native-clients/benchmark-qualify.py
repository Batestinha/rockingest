#!/usr/bin/env python3
"""Execute the independently registered six-case client/model benchmark.

The runner owns real frozen admission, provider meter and independent checker.
This adapter never grants protected references to its native actor, invents a
pass, or applies an assignment on missing evidence. Client-only qualification
and optional stronger-model qualification are different decisions.
"""
import argparse
from hashlib import sha256
import json
import os
import re
import importlib.util
from pathlib import Path
import subprocess
import time
from datetime import datetime,timezone

from update import need,read,dump,now
import freeze
import native_comparison as comparison

CASES=('catalog-photo','source-number','grade-systems','approach-proof','legend-cliff','historical-sheet')
CONTRACT='rockingest.native-client-benchmark-qualification.v1'

def trusted_exec(item):
    need(set(item)=={'path','sha256'},'native_client_benchmark_executable_invalid')
    p=Path(item['path']);st=p.lstat()
    need(p.is_absolute() and p.resolve()==p and st.st_uid==0 and st.st_mode&0o022==0 and
         st.st_size<=2*1024*1024 and sha256(p.read_bytes()).hexdigest()==item['sha256'],
         'native_client_benchmark_executable_changed')
    return p

def invoke(item,*args,timeout):
    executable=trusted_exec(item)
    # Fixed protocol and independently registered executable, never arbitrary
    # commands from an actor, a model answer, or the mutable source catalogue.
    result=subprocess.run(['/usr/bin/python3',str(executable),*[str(a) for a in args]],
        capture_output=True,timeout=timeout,env={'PATH':'/usr/local/bin:/usr/bin:/bin','LANG':'C.UTF-8','HOME':'/root'})
    need(result.returncode==0 and 0<len(result.stdout)<=1024*1024,'native_client_benchmark_execution_failed')
    return json.loads(result.stdout)

def load_manifest(path):
    data,digest=read(path)
    need(set(data)=={'contract','runner','checker','corpus','cases','budget','maxCaseSeconds'} and
         data['contract']=='rockingest.native-client-benchmark-runner.v1' and
         set(data['cases'])==set(CASES) and all(freeze.SHA.fullmatch(x) for x in data['cases'].values()) and
         freeze.SHA.fullmatch(data['corpus']) and type(data['maxCaseSeconds']) is int and 60<=data['maxCaseSeconds']<=10800 and
         isinstance(data['budget'],dict),'native_client_benchmark_manifest_invalid')
    b=data['budget']
    need(set(b)=={'maxProviderCalls','maxCallsPerCase','maxConcurrentProviderCalls','paidApiCalls','minQuotaRemainingPercent'} and
         type(b['maxProviderCalls']) is int and 1<=b['maxProviderCalls']<=600 and
         type(b['maxCallsPerCase']) is int and 1<=b['maxCallsPerCase']<=49 and
         b['maxConcurrentProviderCalls']==1 and b['paidApiCalls']==0 and b['minQuotaRemainingPercent']>=30,
         'native_client_benchmark_budget_invalid')
    trusted_exec(data['runner']);trusted_exec(data['checker'])
    return data,digest

def compare(base,new,case,expected):
    sets=[]
    for index,value in enumerate((base,new)):
        need(value.get('contract')=='rockingest.native-client-independent-case-check.v1' and
             value['case']==case and value['caseSha256']==expected and value['complete'] is True and
             value['checkPassed'] is True and value['independent'] is True and
             all(freeze.SHA.fullmatch(value.get(k,'')) for k in ('replaySha256','checkerSha256','inputSha256','scopeSha256')) and
             type(value['score']) is int and type(value['maximum']) is int and
             0<=value['score']<=value['maximum'] and value['maximum']>0 and type(value['newFailures']) is int and value['newFailures']>=0 and (index==0 or value['newFailures']==0),
             'native_client_benchmark_independent_check_invalid')
        pair=[]
        for key in ('passedChecks','failedChecks','heldChecks'):
            ids=value[key]
            need(isinstance(ids,list) and len(ids)==len(set(ids)) and all(isinstance(x,str) and 0<len(x)<=160 for x in ids),
                 'native_client_benchmark_check_roster_invalid')
            pair.append(set(ids))
        need(len(pair[0]|pair[1]|pair[2])==sum(map(len,pair))==value['maximum'] and len(pair[0])==value['score'],
             'native_client_benchmark_check_roster_invalid')
        sets.append(pair)
    need(base['inputSha256']==new['inputSha256'] and base['scopeSha256']==new['scopeSha256'] and
         base['replaySha256']!=new['replaySha256'] and base['maximum']==new['maximum'] and
         base['checkerSha256']==new['checkerSha256'] and set.union(*sets[0])==set.union(*sets[1]),
         'native_client_benchmark_unmatched_case')
    return (new['score']>=base['score'] and sets[0][0]<=sets[1][0] and
            sets[1][1]<=sets[0][1] and sets[1][2]<=sets[0][2])

def candidate_pairs(value):
    # Older registered runner may supply only the first exact pair. Do not
    # imply a complete opportunity roster when the field is absent.
    if value.get('decision')!='benchmark':
        need(not value.get('candidates'),'native_client_model_candidate_roster_invalid')
        return []
    pairs=value.get('candidates',[{'old':value.get('old'),'new':value.get('new')}])
    need(isinstance(pairs,list) and 0<len(pairs)<=4096 and
         all(isinstance(x,dict) and set(x)=={'old','new'} and isinstance(x['old'],dict) and
             isinstance(x['new'],dict) and x['old']!=x['new'] for x in pairs) and
         len({freeze.digest(x) for x in pairs})==len(pairs) and
         {'old':value.get('old'),'new':value.get('new')} in pairs,'native_client_model_candidate_roster_invalid')
    return pairs

def selection_visibility(value):
    """Retain exact observed but not executable opportunities; no false pass."""
    decision=value.get('decision')
    need(decision in ('benchmark','no_stronger_candidate','candidate_pending'),'native_client_benchmark_selection_invalid')
    details=value.get('opportunities',[])
    coverage=value.get('accountCoverage',[])
    count=value.get('pendingOpportunityCount',0)
    need(isinstance(details,list) and len(details)<=4096 and isinstance(coverage,list) and len(coverage)<=32 and
         all(isinstance(i,dict) and i.get('status') in ('eligible','pending','ineligible') and isinstance(i.get('reason'),str) for i in details)
         and type(count) is int and count==sum(i['status']=='pending' for i in details),'native_client_model_visibility_invalid')
    if decision=='candidate_pending':
        need(count>0 and value.get('old') is None and value.get('new') is None,'native_client_pending_model_candidate_unbound')
    elif decision=='no_stronger_candidate':
        need(count==0 and value.get('old') is None and value.get('new') is None,'native_client_model_visibility_inconsistent')
    pairs=candidate_pairs(value)
    return {'pendingOpportunityCount':count,'opportunities':details,'accountCoverage':coverage,
            'eligiblePairCount':len(pairs),'candidateRosterComplete':'candidates' in value}


def client_disposition(plan_sha,pack_sha,route_path,route_sha):
    routes,raw=read(route_path)
    need(raw==route_sha and routes['planSha256']==plan_sha and routes['qualificationSha256']==pack_sha and
         routes.get('passed') is True and routes.get('paidApiModelCalls')==0,'native_client_benchmark_route_binding_changed')
    common={'contract':CONTRACT,'planSha256':plan_sha,'qualificationSha256':pack_sha,
            'routeEvidenceSha256':route_sha,'assignmentSha256':routes['assignmentSha256'],
            'assignedRoutes':routes['assignedRoutes'],'providerCalls':0,'paidApiModelCalls':0,
            'independentChecks':[],'assignmentDecision':'preserve_current','passed':True}
    return routes,common

def initial_client_only(plan_sha,pack_sha,route_path,route_sha):
    # Explicit initial gate is client-only, never a stronger-model verdict.
    # The release gate independently revalidates exact role canaries.
    routes,common=client_disposition(plan_sha,pack_sha,route_path,route_sha)
    need(routes['contract']=='rockingest.native-client-route-qualification.v1' and
         routes['productionWrites']==0 and isinstance(routes['assignedRoutes'],list) and bool(routes['assignedRoutes']),
         'native_client_benchmark_route_binding_changed')
    return {**common,'benchmarkStatus':'initial_client_only_no_model_comparison','reason':'initial_client_refresh_preserves_assignment'}

def qualify(root,plan_sha,pack_sha,route_path,route_sha,manifest_path,*,execute=invoke,expected_selection=None):
    routes,common=client_disposition(plan_sha,pack_sha,route_path,route_sha)
    # No independent installed runner = visible pending model comparison.
    # This cannot bar a verified client-only refresh; it cannot assign a model.
    if not manifest_path.is_file():
        return {**common,'benchmarkStatus':'runner_unavailable','reason':'registered_six_case_runner_missing'}
    manifest,manifest_sha=load_manifest(manifest_path)
    common['runnerManifestSha256']=manifest_sha
    # The release adapter requires fresh (<24h) candidate route canary
    # receipts. A larger registered experiment must run as a separate
    # model-only study and recommission before assignment, not stale them.
    if manifest['maxCaseSeconds']*len(CASES)*2>18*3600:
        return {**common,'benchmarkStatus':'runner_budget_exceeds_fresh_release_window','reason':'stronger_model_comparison_deferred'}
    directory=root/'six-case';directory.mkdir(mode=0o700)
    # Selection reads current authenticated catalog only; protected cases are
    # checker-held. A registered runner can abstain from proposing any switch.
    selection=execute(manifest['runner'],'select','--manifest',manifest_path,'--manifest-sha',manifest_sha,
        '--route-evidence',route_path,'--route-sha',route_sha,'--out',directory,timeout=300)
    need(selection.get('contract')=='rockingest.native-client-benchmark-selection.v1' and
         selection['assignmentSha256']==routes['assignmentSha256'] and selection['routeEvidenceSha256']==route_sha and
         selection['providerCalls']==0 and selection['paidApiModelCalls']==0,'native_client_benchmark_selection_invalid')
    if expected_selection is not None:
        expected,_=read(expected_selection)
        chosen={'old':expected.get('old'),'new':expected.get('new')}
        need(selection['decision']==expected['decision']=='benchmark' and
             selection['assignmentSha256']==expected.get('assignmentSha256') and
             chosen in candidate_pairs(selection),'native_client_model_discovery_changed')
        selection={**selection,**chosen}
    visibility=selection_visibility(selection)
    selection_sha=dump(directory/'selection.json',selection,immutable=True)
    common={**common,**visibility}
    if selection.get('decision')=='candidate_pending':
        return {**common,'benchmarkStatus':'candidate_pending','reason':'observed_model_comparison_not_commissionable',
                'selectionSha256':selection_sha,'candidateAssignment':None}
    if selection.get('decision')=='no_stronger_candidate':
        return {**common,'benchmarkStatus':'no_stronger_candidate','selectionSha256':selection_sha}
    need(selection.get('decision')=='benchmark' and isinstance(selection.get('old'),dict) and
         isinstance(selection.get('new'),dict) and selection['old']!=selection['new'],
         'native_client_benchmark_selection_invalid')
    # Commission the exact NEW candidate through the same candidate-image
    # stock vision+schema path before its first benchmark turn. No account
    # enrollment, provider API fallback, or model assertion by the runner.
    chosen=selection['new']
    old=selection['old']
    old_row=next((r for r in routes['assignedRoutes'] if r['routeKey']==chosen['oldRouteKey']),None)
    need(old_row and old=={k:old_row[k] for k in ('routeKey','accountRef','provider','model','reasoningSettings','tasks')},
         'native_client_benchmark_incumbent_unbound')
    need(set(chosen) in ({'oldRouteKey','new','tasks'},{'oldRouteKey','new','tasks','defaultEffortBasis'}) or chosen.get('comparisonKind')=='cross_provider_existing_routes' and set(chosen) in ({'oldRouteKey','new','tasks','comparisonKind','candidateRouteKey','targetOrder'},{'oldRouteKey','new','tasks','comparisonKind','candidateRouteKey','targetOrder','newerReleaseBasis'}),'native_client_benchmark_selection_invalid')
    # The independently registered runner proposes, but cannot authorize
    # a different account/provider/settings or an unqualified incumbent.
    try:comparison.validate_selection(routes,chosen,int(time.time()))
    except (ValueError,KeyError,TypeError) as error:
        code=str(error)
        return {**common,'benchmarkStatus':'candidate_pending','reason':'candidate_exact_route_or_quota_not_proven',
                'candidateBlocker':code if isinstance(error,ValueError) and re.fullmatch(r'native_[a-z0-9_]{1,120}',code) else 'native_comparison_receipt_unbound',
                'selectionSha256':selection_sha,'candidateAssignment':None}
    commissioning_count=len(routes['roles']) # at most one source-free canary per carried role
    if commissioning_count+2*len(CASES)*manifest['budget']['maxCallsPerCase']>manifest['budget']['maxProviderCalls']:
        return {**common,'benchmarkStatus':'candidate_pending','reason':'candidate_global_benchmark_budget_insufficient',
                'selectionSha256':selection_sha,'candidateAssignment':None}
    module_path=Path(__file__).with_name('route-qualify.py')
    spec=importlib.util.spec_from_file_location('native_benchmark_canary',module_path)
    canary=importlib.util.module_from_spec(spec);spec.loader.exec_module(canary)
    commission_dir=directory/'commission';commission_dir.mkdir(mode=0o700)
    try:
        commissioned=canary.stronger_candidate(commission_dir,routes,chosen)
        if chosen.get('comparisonKind')=='cross_provider_existing_routes':
            comparison.validate_cross_commission(routes,chosen,commissioned,int(time.time()))
        if 'defaultEffortBasis' in chosen:comparison.validate_default_commission(routes,chosen,commissioned,int(time.time()))
    except (ValueError,RuntimeError,OSError,subprocess.TimeoutExpired):
        # Optional stronger-model failure need not invalidate the already
        # qualified current assignments, but *only* when the exact native
        # attempt(s) are provably settled or none was admitted. Never
        # recycle ambiguous paid work as 'not attempted'.
        refusal=canary.settled_refusal(commission_dir,plan_sha,pack_sha)
        need(refusal is not None and refusal['allNativeDispatchSettled'] is True,
             'native_comparison_candidate_dispatch_unconfirmed')
        return {**common,'benchmarkStatus':'candidate_pending','reason':'candidate_canary_not_qualified',
                'selectionSha256':selection_sha,'candidateAssignment':None,'providerCalls':refusal['providerCalls'],
                'candidateRefusalSha256':sha256((commission_dir/'route-refusal.json').read_bytes()).hexdigest()}
    commission_sha=sha256((commission_dir/'new-route-commissioning.json').read_bytes()).hexdigest()
    # Each arm must use the very same assigned task/route opportunity and
    # independently pinned resource budget. The registered runner must own
    # actual per-call ledger, canaries, and no uncertain retries.
    records=[];calls=commissioned['providerCalls'];accepted=True;pending=[]
    for case in CASES:
        pair=[]
        for arm in ('old','new'):
            need(calls+manifest['budget']['maxCallsPerCase']<=manifest['budget']['maxProviderCalls'],
                 'native_client_benchmark_budget_exhausted')
            output=directory/(case+'-'+arm);output.mkdir(mode=0o700)
            intent={'case':case,'caseSha256':manifest['cases'][case],'arm':arm,'selectionSha256':selection_sha,
                    'budget':manifest['budget']}
            i_sha=dump(output/'intent.json',intent,immutable=True)
            receipt=execute(manifest['runner'],'run','--manifest',manifest_path,'--manifest-sha',manifest_sha,
                '--selection',directory/'selection.json','--selection-sha',selection_sha,'--intent',output/'intent.json',
                '--intent-sha',i_sha,'--out',output,timeout=manifest['maxCaseSeconds']+120)
            need(receipt.get('contract')=='rockingest.native-client-benchmark-run.v1' and receipt['intentSha256']==i_sha and
                 receipt['case']==case and receipt['arm']==arm and receipt['settled'] is True and receipt['paidApiModelCalls']==0 and
                 freeze.SHA.fullmatch(receipt.get('meterReceiptSha256','')) and
                 type(receipt['providerCalls']) is int and 0<receipt['providerCalls']<=manifest['budget']['maxCallsPerCase'],'native_client_benchmark_run_unconfirmed')
            calls+=receipt['providerCalls'];r_sha=dump(output/'run.json',receipt,immutable=True)
            # Independently registered checker alone sees protected original
            # measurement artifacts; native runner gets no checker scores.
            check=execute(manifest['checker'],'check','--manifest',manifest_path,'--manifest-sha',manifest_sha,
                '--run',output/'run.json','--run-sha',r_sha,'--out',output,'--mode','observe',timeout=1200)
            need(check['checkerSha256']==manifest['checker']['sha256'] and check['replaySha256']==receipt['replaySha256'],'native_client_benchmark_replay_changed')
            if check.get('complete') is not True:
                need(check.get('status')=='independent_replay_pending' and check.get('case')==case and
                     check.get('caseSha256')==manifest['cases'][case],'native_client_benchmark_pending_check_unbound')
                pending.append({'case':case,'arm':arm,'runSha256':r_sha,'replaySha256':receipt['replaySha256']})
            dump(output/'check.json',check,immutable=True);pair.append(check)
        same=compare(*pair,case,manifest['cases'][case]) if all(x.get('complete') is True for x in pair) else None
        accepted=accepted and same is True
        records.append({'case':case,'caseSha256':manifest['cases'][case],'old':pair[0],'new':pair[1],'notRegressed':same})
    cross=chosen.get('comparisonKind')=='cross_provider_existing_routes'
    # Different families have no objective generation ordering. Equal
    # outcomes can qualify both routes, but do not warrant reordering.
    eligible=accepted and (not cross or 'newerReleaseBasis' in chosen or any(r['new']['score']>r['old']['score'] for r in records))
    return {**common,'benchmarkStatus':'qualified' if accepted else 'independent_replay_pending' if pending else 'regressed','providerCalls':calls,
            'selectionSha256':selection_sha,'independentChecks':records,'pendingIndependentChecks':pending,
            # The candidate can later switch only through normal authenticated
            # settings CAS / commissioned route. This receipt is not that write.
            'assignmentDecision':'candidate_eligible' if eligible else 'preserve_current',
            'independentChecksPassed':accepted,
            'pairedCases':[{'caseId':r['case'],'passed':r['notRegressed'] is True,'receiptSha256':freeze.digest(r)} for r in records],
            'candidateAssignment':selection['new'] if eligible else None,
            **({'crossProviderComparisonEligible':eligible,'crossProviderSelection':chosen} if chosen.get('comparisonKind') else {}),
            'candidateCommissioning':commissioned,'candidateCommissioningSha256':commission_sha}

def recheck_only(root,manifest_path,*,execute=invoke,deadline_seconds=None,clock=time.monotonic):
    """Reopen already settled native runs; never invoke the native actor."""
    need(deadline_seconds is None or type(deadline_seconds) is int and 60<=deadline_seconds<=86400,
         'native_client_recheck_invalid_deadline')
    deadline=clock()+deadline_seconds if deadline_seconds is not None else None
    original,original_sha=read(root/'benchmark-qualification.json')
    need(original['benchmarkStatus']=='independent_replay_pending' and original['assignmentDecision']=='preserve_current',
         'native_client_recheck_not_pending')
    manifest,manifest_sha=load_manifest(manifest_path)
    need(original['runnerManifestSha256']==manifest_sha,'native_client_recheck_manifest_changed')
    directory=root/'six-case';rechecks=directory/'rechecks';rechecks.mkdir(mode=0o700,exist_ok=True)
    out=rechecks/str(__import__('time').time_ns());out.mkdir(mode=0o700)
    records=[];pending=[];accepted=True
    for case in CASES:
        pair=[]
        for arm in ('old','new'):
            source=directory/(case+'-'+arm)
            run,raw=read(source/'run.json');check,_=read(source/'check.json')
            need(run['settled'] is True and run['case']==case and run['arm']==arm and check['replaySha256']==run['replaySha256'],
                 'native_client_recheck_run_changed')
            remaining=int(deadline-clock()) if deadline is not None else None
            if check.get('complete') is not True and (remaining is None or remaining>=60):
                target=out/(case+'-'+arm);target.mkdir(mode=0o700)
                options=['--mode','observe'] if remaining is None else ['--mode','continue','--deadline-seconds',remaining]
                check=execute(manifest['checker'],'check','--manifest',manifest_path,'--manifest-sha',manifest_sha,
                              '--run',source/'run.json','--run-sha',raw,'--out',target,*options,
                              timeout=1200 if remaining is None else remaining+120)
                need(check['replaySha256']==run['replaySha256'] and check['checkerSha256']==manifest['checker']['sha256'],
                     'native_client_recheck_readback_changed')
                dump(target/'check.json',check,immutable=True)
            if check.get('complete') is not True:
                need(check.get('status')=='independent_replay_pending','native_client_recheck_untyped_pending')
                pending.append({'case':case,'arm':arm,'runSha256':raw})
            pair.append(check)
        same=compare(*pair,case,manifest['cases'][case]) if all(x.get('complete') is True for x in pair) else None
        accepted=accepted and same is True
        records.append({'case':case,'caseSha256':manifest['cases'][case],'old':pair[0],'new':pair[1],'notRegressed':same})
    value={'contract':'rockingest.native-client-benchmark-recheck.v1','originalBenchmarkSha256':original_sha,
           'runnerManifestSha256':manifest_sha,'independentChecks':records,'pendingIndependentChecks':pending,
           'benchmarkStatus':'qualified' if accepted else 'independent_replay_pending' if pending else 'regressed',
           'eligibleForFreshCommissioning':accepted,'assignmentDecision':'preserve_current','providerCalls':0}
    raw=dump(out/'recheck.json',value,immutable=True);return {**value,'receiptSha256':raw,'receiptPath':str(out/'recheck.json')}


def discover(catalogs,manifest_path,*,execute=invoke):
    if not manifest_path.is_file():return {'decision':'runner_unavailable'}
    manifest,manifest_sha=load_manifest(manifest_path)
    roster,catalog_sha=read(catalogs)
    value=execute(manifest['runner'],'select-discovery','--manifest',manifest_path,'--manifest-sha',manifest_sha,
                  '--catalogs',catalogs,'--catalogs-sha',catalog_sha,timeout=300)
    need(value['contract']=='rockingest.native-client-benchmark-discovery.v1' and value['catalogsSha256']==catalog_sha and
         value['assignmentSha256']==roster['assignmentSha256'] and value['providerCalls']==value['paidApiModelCalls']==0 and
         value['decision'] in ('benchmark','no_stronger_candidate','candidate_pending'),'native_client_model_discovery_invalid')
    selection_visibility(value)
    return value


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--discover',type=Path)
    p.add_argument('--recheck-only',type=Path)
    p.add_argument('--deadline-seconds',type=int)
    p.add_argument('--root',type=Path)
    p.add_argument('--plan-sha');p.add_argument('--qualification-sha')
    p.add_argument('--route-evidence',type=Path);p.add_argument('--route-sha');p.add_argument('--expected-selection',type=Path)
    p.add_argument('--manifest',type=Path);p.add_argument('--client-only-initial-release',action='store_true');a=p.parse_args()
    need(os.geteuid()==0,'native_client_benchmark_root_required')
    if a.client_only_initial_release:
        need(a.root and a.plan_sha and a.qualification_sha and a.route_evidence and a.route_sha and
             not any((a.discover,a.recheck_only,a.deadline_seconds,a.expected_selection,a.manifest)),
             'native_client_benchmark_input_missing')
        value=initial_client_only(a.plan_sha,a.qualification_sha,a.route_evidence,a.route_sha)
        dump(a.root/'benchmark-qualification.json',value,immutable=True)
        print(json.dumps(value,sort_keys=True));return
    need(a.manifest is not None,'native_client_benchmark_input_missing')
    if a.recheck_only:
        print(json.dumps(recheck_only(a.recheck_only,a.manifest,deadline_seconds=a.deadline_seconds),sort_keys=True));return
    need(a.deadline_seconds is None,'native_client_recheck_invalid_deadline')
    if a.discover:
        print(json.dumps(discover(a.discover,a.manifest),sort_keys=True));return
    need(a.root and a.plan_sha and a.qualification_sha and a.route_evidence and a.route_sha,'native_client_benchmark_input_missing')
    value=qualify(a.root,a.plan_sha,a.qualification_sha,a.route_evidence,a.route_sha,a.manifest,expected_selection=a.expected_selection)
    dump(a.root/'benchmark-qualification.json',value,immutable=True)
    print(json.dumps(value,sort_keys=True))
if __name__=='__main__':main()
