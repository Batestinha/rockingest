"""Deterministic account/route/catalogue/quota evidence for scheduled comparison.

No source/owner data, model invocation, credential values or billing APIs.
The real native quota transport is owned by native_quota_live.
"""
from __future__ import annotations
from datetime import datetime,timezone
import hashlib,json,math,re
from uuid import UUID

EFFORT={'openai':'reasoning.effort','anthropic':'effort','google':'thinkingConfig.thinkingLevel','xai':'reasoning_effort'}
# Historical engineering wire supports three; Gemini requires its own native
# settings contract before this frozen comparison runner can execute it.
ENGINEERING_WIRE={'openai','anthropic','xai'}
SHA=re.compile(r'[0-9a-f]{64}\Z')
REF=re.compile(r'[0-9a-f]{12}\Z')
MODEL=re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,159}\Z')

def need(ok,code):
    if not ok:raise ValueError(code)
def canonical(v):return json.dumps(v,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()
def digest(v):return hashlib.sha256(canonical(v)).hexdigest()
def generation(account):
    cap=account.get('capabilities',{})
    return cap.get('credentialGeneration') or 'legacy:'+str(cap.get('credentialFingerprintSuffix') or account.get('credential_file') or 'uncommissioned')

def account_binding(account):
    need(isinstance(account,dict) and account.get('enabled') is True and account.get('access_type')=='subscription' and
         account.get('provider') in EFFORT and isinstance(account.get('id'),str) and
         str(UUID(account['id']))==account['id'],'native_quota_account_uncommissioned')
    ref=digest([account['id']])[:12]
    need(account.get('accountRef',ref)==ref,'native_quota_account_ref_mismatch')
    return {'accountRef':ref,'provider':account['provider'],'accessType':'subscription',
            'credentialGenerationSha256':digest(generation(account))}

def route_binding(account,route,role,profile_sha=None):
    a=account_binding(account)
    model=route.get('model');settings=route.get('reasoningSettings',route.get('settings'))
    need(role in ('engine','automation') and (a['provider']!='xai' or role=='engine') and
         route.get('provider')==a['provider'] and route.get('accountRef',a['accountRef'])==a['accountRef'] and
         route.get('connectionId',account['id'])==account['id'] and
         route.get('access','subscription')=='subscription' and isinstance(model,str) and MODEL.fullmatch(model) and
         isinstance(settings,dict) and len(settings)<=16,'native_quota_route_binding_changed')
    if profile_sha is None:profile_sha=account.get('capabilities',{}).get('nativeComparisonProfileSha256')
    need(isinstance(profile_sha,str) and SHA.fullmatch(profile_sha),'native_quota_profile_identity_unproven')
    return {**a,'role':role,'model':model,'reasoningSettingsSha256':digest(settings),'profileAccountSha256':profile_sha}

def normalize_openai(raw,now):
    """All explicit official account rate-limit windows, including default.

    Do not silently skip a malformed second bucket or turn absence into zero.
    The primary copy often exactly duplicates one keyed bucket.
    """
    need(isinstance(raw,dict),'native_client_subscription_quota_unavailable')
    by=raw.get('rateLimitsByLimitId');primary=raw.get('rateLimits')
    need(by is None or isinstance(by,dict) and len(by)<=32,'native_client_subscription_quota_bucket_invalid')
    candidates=dict(by or {})
    def parse_bucket(key,bucket):
        need(isinstance(key,str) and re.fullmatch(r'[A-Za-z0-9_.-]{1,80}',key) and isinstance(bucket,dict),
             'native_client_subscription_quota_bucket_invalid')
        windows=[]
        for name in ('primary','secondary'):
            value=bucket.get(name)
            if value is None:continue
            need(isinstance(value,dict),'native_client_subscription_quota_window_invalid')
            used,reset,duration=(value.get(k) for k in ('usedPercent','resetsAt','windowDurationMins'))
            need(type(used) in (int,float) and math.isfinite(used) and 0<=used<=100 and
                 type(reset) in (int,float) and math.isfinite(reset) and now-60<=reset<=now+32*86400 and
                 (duration is None or type(duration) is int and 1<=duration<=32*1440),
                 'native_client_subscription_quota_window_invalid')
            windows.append({'window':name,'usedPercent':used,'resetsAt':int(reset),'windowDurationMins':duration})
        need(bool(windows),'native_client_subscription_quota_bucket_empty')
        return windows
    parsed={key:parse_bucket(key,bucket) for key,bucket in candidates.items()}
    if primary is not None:
        candidate=parse_bucket('default',primary)
        matches=[k for k,w in parsed.items() if w==candidate]
        # Explicit ID is an independently bound key; incompatible duplicate
        # copies are not a new, extra quota or a missing window.
        ident=primary.get('limitId')
        if ident is not None:
            need(isinstance(ident,str) and re.fullmatch(r'[A-Za-z0-9_.-]{1,80}',ident),'native_client_subscription_quota_bucket_invalid')
            if ident in parsed:need(parsed[ident]==candidate,'native_client_subscription_quota_conflicting_bucket')
            elif not matches:parsed[ident]=candidate
        elif not matches:
            need('default' not in parsed,'native_client_subscription_quota_conflicting_bucket')
            parsed['default']=candidate
    out=[{'bucket':key,**row} for key in sorted(parsed) for row in parsed[key]]
    need(0<len(out)<=64,'native_client_subscription_quota_unavailable')
    return out

def normalized_receipt(binding,source,windows,observed_at,*,complete=True):
    need(source in ('official-account-rateLimits-read','native-claude-usage') and complete is True and
         ((binding.get('provider')=='openai' and source=='official-account-rateLimits-read') or
          (binding.get('provider')=='anthropic' and source=='native-claude-usage')),
         'native_quota_source_unqualified')
    now=int(observed_at);need(0<len(windows)<=64 and len({(w['bucket'],w['window']) for w in windows})==len(windows),'native_quota_roster_invalid')
    if source=='native-claude-usage':
        need({('claude-plan','five_hour'),('claude-plan','weekly:all_models')}<={(w['bucket'],w['window']) for w in windows},'native_quota_claude_windows_incomplete')
    for w in windows:
        need(type(w['usedPercent']) in (int,float) and math.isfinite(w['usedPercent']) and 0<=w['usedPercent']<=100 and
             type(w['resetsAt']) is int and now-60<=w['resetsAt']<=now+32*86400,'native_quota_window_invalid')
    return {'contract':'rockingest.native-subscription-quota.v1',**binding,'source':source,'observedAt':now,'windows':windows,
            'accountBound':True,'completeAccountQuotaProven':True,'reserveSatisfied':all(w['usedPercent']<70 and w['resetsAt']>now for w in windows),
            'resetRedeemed':False,'modelPromptSubmitted':False,'paidApiModelCalls':0}

def verify_quota(receipt,binding,now,*,reserve=True,max_age=90):
    keys=('accountRef','provider','accessType','credentialGenerationSha256','role','model','reasoningSettingsSha256','profileAccountSha256')
    need(isinstance(receipt,dict) and all(receipt.get(k)==binding.get(k) for k in keys) and
         receipt.get('contract')=='rockingest.native-subscription-quota.v1' and
         receipt.get('accountBound') is True and receipt.get('completeAccountQuotaProven') is True and
         receipt.get('resetRedeemed') is False and receipt.get('modelPromptSubmitted') is False and
         receipt.get('paidApiModelCalls')==0 and type(receipt.get('observedAt')) is int and
         0<=now-receipt['observedAt']<=max_age,'native_quota_evidence_unbound_or_stale')
    expected=normalized_receipt(binding,receipt['source'],receipt['windows'],receipt['observedAt'])
    need(all(receipt.get(k)==v for k,v in expected.items()),'native_quota_receipt_changed')
    if reserve:
        need(expected['reserveSatisfied'] and all(w['resetsAt']>now for w in expected['windows']),
             'native_client_subscription_quota_reserve')
    return expected

def model_effort(model,provider,settings,*,explicit=False):
    need(isinstance(model,dict) and isinstance(settings,dict),'native_model_settings_unbound')
    key=EFFORT.get(provider)
    if explicit:
        need(key and set(settings)=={key} and isinstance(settings[key],str) and settings[key]!='model_default',
             'native_comparison_exact_effort_required')
    if key in settings:
        efforts=model.get('reasoningEfforts')
        need(isinstance(efforts,list) and settings[key] in efforts,'native_comparison_effort_not_offered')
    modalities=model.get('inputModalities')
    need(modalities is None or isinstance(modalities,list) and 'image' in modalities,'native_comparison_vision_not_offered')

def shortlist_catalogue(value,account,now,*,model=None):
    need(isinstance(value,dict) and value.get('accountRef')==account['accountRef'] and value.get('provider')==account['provider'] and
         value.get('accessType')=='subscription' and value.get('complete') is True and value.get('accountBinding')=='registered_credential_login_confirmed' and
         value.get('credentialGenerationSha256')==account['credentialGenerationSha256'] and
         isinstance(value.get('profileAccountSha256'),str) and SHA.fullmatch(value['profileAccountSha256']),'native_comparison_catalogue_unbound')
    try:at=datetime.fromisoformat(value['checkedAt'].replace('Z','+00:00')).timestamp()
    except (ValueError,TypeError,KeyError):raise ValueError('native_comparison_catalogue_stale') from None
    need(-180<=now-at<=24*3600,'native_comparison_catalogue_stale')
    rows=value.get('models')
    need(isinstance(rows,list) and 0<len(rows)<=500 and all(isinstance(r,dict) and isinstance(r.get('model'),str) and MODEL.fullmatch(r['model']) for r in rows) and
         len({r['model'] for r in rows})==len(rows) and value.get('catalogSha256')==digest(rows),'native_comparison_catalogue_roster_invalid')
    need((account['provider']=='openai' and value.get('source')=='subscription_client') or
         (account['provider']=='anthropic' and value.get('source')=='claude_control_initialize' and value.get('concreteIdsAccountBound') is True),
         'native_comparison_catalogue_adapter_unqualified')
    if model is None:return rows
    matches=[r for r in rows if r['model']==model]
    need(len(matches)==1,'native_comparison_model_not_offered')
    return matches[0]

def validate_current_route(base,route,now):
    accounts=[a for a in base['enabledAccounts'] if a['accountRef']==route['accountRef']]
    need(len(accounts)==1 and accounts[0]['provider']==route['provider'] and accounts[0]['accessType']=='subscription',
         'native_comparison_account_unbound')
    a=accounts[0];profiles=set();catalogs=[]
    for role in route['roles']:
        role_data=base['roles'][role];matches=[r for r in role_data['routes'] if r['routeKey']==route['routeKey']]
        need(len(matches)==1 and matches[0]['passed'] is True and all(matches[0].get(k)==route[k] for k in
             ('accountRef','provider','model','reasoningSettings','tasks','roles')),'native_comparison_incumbent_canary_unbound')
        cats=[c for c in role_data['catalogs'] if c['accountRef']==a['accountRef']]
        need(len(cats)==1,'native_comparison_catalogue_unbound')
        profiles.add(cats[0].get('profileAccountSha256'));catalogs.append(cats[0])
        model_effort(shortlist_catalogue(cats[0],a,now,model=route['model']),route['provider'],route['reasoningSettings'],explicit=True)
        quota=matches[0].get('quotaBefore')
        b={**a,'role':role,'model':route['model'],'reasoningSettingsSha256':digest(route['reasoningSettings']),
           'profileAccountSha256':cats[0]['profileAccountSha256']}
        try:started=int(datetime.fromisoformat(matches[0]['attemptStartedAt'].replace('Z','+00:00')).timestamp())
        except (ValueError,TypeError,KeyError):raise ValueError('native_comparison_incumbent_quota_unbound') from None
        need(-180<=now-started<=24*3600 and digest(quota)==matches[0].get('quotaBeforeSha256'),'native_comparison_incumbent_quota_unbound')
        verify_quota(quota,b,started)
    need(len(profiles)==1,'native_comparison_incumbent_profile_changed_between_roles')
    return a,catalogs

def cross_order_plan(base,old,new):
    """Bind exact primary -> existing backup across every matched task."""
    keys=('settingsRevision','taskOrder','assignedRoutes','enabledAccounts','unavailableConfigured')
    need(all(k in base for k in keys) and base.get('assignmentSha256')==digest({k:base[k] for k in keys}),
         'native_comparison_task_order_evidence_missing_or_changed')
    orders=base['taskOrder']
    need(isinstance(orders,dict) and len(orders)<=32 and old['tasks']==new['tasks'] and bool(old['tasks']),
         'native_comparison_task_order_unbound')
    plan=[]
    for task in old['tasks']:
        p=orders.get(task)
        need(isinstance(p,dict) and set(p)=={'policySha256','primaryCount','choices'} and
             isinstance(p['policySha256'],str) and SHA.fullmatch(p['policySha256']) and
             isinstance(p['choices'],list) and type(p['primaryCount']) is int and 1<=p['primaryCount']<=len(p['choices'])<=12,
             'native_comparison_task_order_unbound')
        rows=p['choices']
        need(all(isinstance(x,dict) and set(x)=={'choiceSha256','routeKey'} and
                 isinstance(x['choiceSha256'],str) and SHA.fullmatch(x['choiceSha256']) and
                 (x['routeKey'] is None or isinstance(x['routeKey'],str) and SHA.fullmatch(x['routeKey'])) for x in rows)
             and len({x['choiceSha256'] for x in rows})==len(rows),'native_comparison_task_order_ambiguous')
        x=[i for i,r in enumerate(rows) if r['routeKey']==old['routeKey']]
        y=[i for i,r in enumerate(rows) if r['routeKey']==new['routeKey']]
        need(len(x)==len(y)==1 and x[0]<p['primaryCount']<=y[0],'native_comparison_cross_provider_not_primary_to_backup')
        before=[r['choiceSha256'] for r in rows];after=list(before);after[x[0]],after[y[0]]=after[y[0]],after[x[0]]
        plan.append({'task':task,'policySha256':p['policySha256'],'primaryCount':p['primaryCount'],
                     'oldIndex':x[0],'newIndex':y[0],'before':before,'after':after})
    return plan

def validate_selection(base,selected,now):
    """Independently constrain both arms; a selector is never authority."""
    kind=selected.get('comparisonKind') if isinstance(selected,dict) else None
    scope={'oldRouteKey','new','tasks'}
    need(isinstance(selected,dict) and (set(selected)==scope if kind is None else
         kind=='cross_provider_existing_routes' and set(selected)==scope|{'comparisonKind','candidateRouteKey','targetOrder'}),
         'native_client_candidate_selection_unbound')
    olds=[r for r in base['assignedRoutes'] if r['routeKey']==selected['oldRouteKey']]
    need(len(olds)==1,'native_client_candidate_incumbent_unbound')
    old=olds[0];new=selected['new']
    need(isinstance(new,dict) and set(new)=={'accountRef','provider','model','reasoningSettings'} and
         selected['tasks']==old['tasks'],'native_comparison_task_scope_changed')
    incumbent,catalogs=validate_current_route(base,old,now)
    if kind:
        # This is a comparison of TWO independently authorized existing
        # subscription routes. It cannot rebind an incumbent credential,
        # create a new account, or derive a cross-family strength ranking.
        candidates=[r for r in base['assignedRoutes'] if r['routeKey']==selected['candidateRouteKey']]
        need(len(candidates)==1,'native_comparison_cross_route_not_commissioned')
        candidate=candidates[0]
        need({old['provider'],candidate['provider']}=={'openai','anthropic'} and
             old['accountRef']!=candidate['accountRef'] and candidate['roles']==old['roles'] and candidate['tasks']==old['tasks'] and
             all(candidate[k]==new[k] for k in new),'native_comparison_cross_route_scope_changed')
        need(selected['targetOrder']==cross_order_plan(base,old,candidate),'native_comparison_target_order_changed')
        account,_=validate_current_route(base,candidate,now)
        attempts=set()
        for r in (old,candidate):
            for role in r['roles']:
                row=next(x for x in base['roles'][role]['routes'] if x['routeKey']==r['routeKey'])
                need(HEXLIKE(row.get('attemptId')) and row['attemptId'] not in attempts and
                     all(isinstance(row.get(k),str) and SHA.fullmatch(row[k]) for k in ('nativeResponseSha256','schemaSha256','imageSha256')) and
                     row.get('nativeRequestBinding')==native_binding(r,role),'native_comparison_cross_prior_native_binding_unbound')
                attempts.add(row['attemptId'])

        return old,account
    need(all(new[k]==old[k] for k in ('accountRef','provider','reasoningSettings')) and
         new['model']!=old['model'] and new['provider'] in ENGINEERING_WIRE,
         'native_comparison_same_account_provider_settings_required')
    for cat in catalogs:
        model_effort(shortlist_catalogue(cat,incumbent,now,model=new['model']),new['provider'],new['reasoningSettings'],explicit=True)
    return old,incumbent


def validate_cross_commission(base,selected,commission,now):
    old,account=validate_selection(base,selected,now)
    new=commission['newRoute']
    need(new==next(r for r in base['assignedRoutes'] if r['routeKey']==selected['candidateRouteKey']) and
         commission['oldRouteKey']==old['routeKey'] and commission.get('assignmentSha256')==base['assignmentSha256'] and
         set(commission['roles'])==set(new['roles']),'native_comparison_cross_commission_scope_changed')
    # The pre-benchmark fresh canary must independently prove the same
    # current account/profile/model; no reused incumbent attempt.
    earlier={r['attemptId'] for v in base['roles'].values() for r in v['routes']}
    attempts=set()
    for role in new['roles']:
        value=commission['roles'][role];prior=base['roles'][role]
        need((value['imageId'],value['reference'])==(prior['imageId'],prior['reference']) and
             len(value['routes'])==1 and not value.get('unavailableRoutes'),'native_comparison_cross_candidate_role_changed')
        r=value['routes'][0]
        need(r['attemptId'] not in earlier|attempts and HEXLIKE(r.get('attemptId')) and
             all(x==r.get(k) for k,x in new.items()) and r['passed'] is True,
             'native_comparison_cross_candidate_attempt_changed')
        attempts.add(r['attemptId'])
        cats=[v for v in value['catalogs'] if v['accountRef']==account['accountRef']]
        oldcats=[v for v in prior['catalogs'] if v['accountRef']==account['accountRef']]
        need(len(cats)==len(oldcats)==1 and cats[0]['profileAccountSha256']==oldcats[0]['profileAccountSha256'],
             'native_comparison_cross_candidate_profile_changed')
        model_effort(shortlist_catalogue(cats[0],account,now,model=new['model']),new['provider'],new['reasoningSettings'],explicit=True)
        quota=r['quotaBefore']
        binding={**account,'role':role,'model':new['model'],'reasoningSettingsSha256':digest(new['reasoningSettings']),
                 'profileAccountSha256':cats[0]['profileAccountSha256']}
        started=int(datetime.fromisoformat(r['attemptStartedAt'].replace('Z','+00:00')).timestamp())
        need(-180<=now-started<=24*3600 and digest(quota)==r['quotaBeforeSha256'],'native_comparison_cross_candidate_quota_changed')
        verify_quota(quota,binding,started)
        expected=native_binding(new,role)
        need(r.get('nativeRequestBinding')==expected,'native_comparison_cross_candidate_native_binding_changed')
    return True

def HEXLIKE(value):
    return isinstance(value,str) and 0<len(value)<=128


def native_binding(route,role):
    return {'provider':route['provider'],'accessType':'subscription','accountRef':route['accountRef'],'model':route['model'],
            'reasoningSettings':route['reasoningSettings'],'fallbacks':[],'stockAdapter':role,
            'providerModelEcho':'exact_model_reported' if route['provider']=='anthropic' else 'not_reported_by_stock_exec'}
