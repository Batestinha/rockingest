"""Same-account opportunities; observed model IDs are not capability proofs."""
from datetime import datetime,timezone,timedelta
import re
from native_comparison import need,digest,shortlist_catalogue,cross_order_plan,concrete_model_basis,same_account_comparison_basis,release_date_basis

# Recognizable product families are only comparison candidates, never model
# quality attestations. A newer cheaper/lower tier cannot replace a previous
# stronger tier simply by sorting on the version tuple.
FAMILIES={
    'openai':(re.compile(r'gpt-([1-9]\d*)(?:\.([0-9]+))?-(luna|sol|astra)\Z'),{'luna':0,'sol':1,'astra':2}),
    'anthropic':(re.compile(r'claude-(opus|sonnet|haiku)-([1-9]\d*)(?:[-.]([0-9]+))?\Z'),{'haiku':0,'sonnet':1,'opus':2}),
    'google':(re.compile(r'gemini-([1-9]\d*)(?:\.([0-9]+))?-(flash-lite|flash|pro)\Z'),{'flash-lite':0,'flash':1,'pro':2}),
    'xai':(re.compile(r'grok-([1-9]\d*)(?:\.([0-9]+))?\Z'),{'':0}),
}
# Actual current quota/canary/broker implementation. Do not put unsupported
# providers on the execution path merely because policy regards them as peers.
# Executability is an adapter admission, not a provider preference. The
# current registered runner has a real OpenAI account-rate-limit transport.
# Other providers' stock native UI observations have no actual same-account
# commissioned zero-turn fixture yet. Candidate parsers do NOT enable a
# route by themselves; the reviewed runner and meter must also implement it.
ADAPTER_BOUNDARY={
    'openai':{'quotaSurface':'account/rateLimits/read','quotaAdapter':'verified_stock','engineeringWire':'supported','executable':True,'blockers':[]},
    'anthropic':{'quotaSurface':'native /usage (not post-response statusline)','quotaAdapter':'native_usage_conditional','engineeringWire':'supported','executable':True,
        'blockers':['authenticated_no_turn_usage_fixture_unqualified','exact_account_catalogue_vision_effort_unqualified']},
    'google':{'quotaSurface':'native /model quota dialog (tier grouped)','quotaAdapter':'candidate_tui_unqualified','engineeringWire':'not_supported','executable':False,
        'blockers':['authenticated_no_turn_model_quota_fixture_unqualified','applicable_raw_quota_window_coverage_unproven','exact_account_catalogue_vision_effort_unqualified','engineering_settings_wire_unimplemented','registered_native_policy_meter_not_integrated']},
    'xai':{'quotaSurface':'native /usage included allowance (not grok usage history)','quotaAdapter':'candidate_tui_unqualified','engineeringWire':'supported','executable':False,
        'blockers':['authenticated_no_turn_usage_fixture_unqualified','exact_account_entitlement_unverified','registered_native_policy_meter_not_integrated']},
}
COMPARATOR_PROVIDERS=frozenset(p for p,r in ADAPTER_BOUNDARY.items() if r['executable'])
EFFORT_KEY={'openai':'reasoning.effort','anthropic':'effort','google':'thinkingConfig.thinkingLevel','xai':'reasoning_effort'}

def comparison_boundary(provider,access):
    if access!='subscription':return {'executable':False,'blockers':['paid_api_comparison_not_authorized']}
    value=ADAPTER_BOUNDARY.get(provider,{'executable':False,'blockers':['native_subscription_adapter_unavailable']})
    return {**value,'blockers':list(value['blockers'])}

ID=re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,159}\Z')

def model_generation(provider,model):
    family=FAMILIES.get(provider)
    m=family[0].fullmatch(model) if family else None
    if not m:return None
    if provider=='anthropic':tier,major,minor=m.groups()
    elif provider=='xai':major,minor=m.groups();tier=''
    else:major,minor,tier=m.groups()
    return (family[1][tier],int(major),int(minor or '0'))

def rough_generation(provider,model):
    """Numeric family prefix, not a proof of tier or capability."""
    patterns={'openai':r'gpt-(\d+)(?:\.(\d+))?(?:-|$)',
              'anthropic':r'claude-(?:[a-z]+-)?(\d+)(?:[-.](\d+))?(?:-|$)',
              'google':r'gemini-(\d+)(?:\.(\d+))?(?:-|$)',
              'xai':r'grok-(\d+)(?:\.(\d+))?(?:-|$)'}
    m=re.match(patterns.get(provider,r'(?!)'),model)
    return (int(m[1]),int(m[2] or '0')) if m else None

def concrete_age(provider,model,entry):
    return concrete_model_basis(provider,entry)[0] if isinstance(entry,dict) and entry.get('model')==model else None

def catalogue(account,rows,now):
    selected=[c for c in rows if c.get('accountRef')==account['accountRef'] and c.get('provider')==account['provider'] and c.get('accessType')==account['accessType']]
    if len(selected)!=1:return None,'catalogue_missing_or_conflicting'
    row=selected[0]
    try:
        at=datetime.fromisoformat(row['checkedAt'].replace('Z','+00:00'))
        fresh=timedelta(minutes=-3)<=now-at<=timedelta(hours=24)
    except (ValueError,TypeError,KeyError):fresh=False
    if not fresh:return None,'catalogue_stale'
    models=row.get('models')
    if not isinstance(models,list) or len(models)>500 or any(not isinstance(m,dict) or not ID.fullmatch(str(m.get('model',''))) for m in models) or len({m['model'] for m in models})!=len(models):
        return None,'catalogue_model_identity_invalid'
    provider=account['provider'];access=account['accessType']
    allowed_sources={'openai':{'subscription_client'},'anthropic':{'claude_control_initialize'},'xai':{'grok_models_profile'},'google':{'gemini_models_list','subscription_client'}}
    if row.get('source') not in ({'provider_api'} if access=='api' else allowed_sources.get(provider,{'subscription_client'})):
        return None,'catalogue_source_not_authoritative'
    if access=='subscription' and provider in COMPARATOR_PROVIDERS:
        try:
            shortlist_catalogue(row,account,int(now.timestamp()))
            bound=row.get('complete') is True
            if provider=='anthropic':bound=bound and row.get('aliasesSha256')==digest(row.get('aliases'))
        except (ValueError,TypeError,KeyError):bound=False
    elif access=='subscription' and provider=='xai':
        bound=row.get('source')=='grok_models_profile' and row.get('accountBinding')=='registered_credential_login_confirmed' and row.get('complete') is True and row.get('catalogSha256')==digest(models)
    elif access=='subscription' and provider=='google':
        # Official CLI exposes a selectable/options roster, but the JSON
        # does not by itself carry account identity/entitlement. A future
        # independently verified stock provider-specific proof can admit it.
        bound=(row.get('source')=='subscription_client' and row.get('accountBinding')=='registered_credential_login_confirmed'
               and row.get('complete') is True and row.get('catalogSha256')==digest(models))
    elif access=='api':
        bound=row.get('source')=='provider_api' and row.get('complete') is True
    else:
        # Future native catalogues must explicitly bind account and completeness.
        bound=row.get('source')=='subscription_client' and row.get('accountBinding')=='registered_credential_login_confirmed' and row.get('complete') is True
    if not bound:return row,'catalogue_not_fully_account_bound'
    return row,None

def selection(assignment,catalogues,*,now=None):
    now=now or datetime.now(timezone.utc)
    proposed=[];opportunities=[];coverage=[];pending=False
    accounts={a['accountRef']:a for a in assignment['enabledAccounts']}
    need(len(accounts)==len(assignment['enabledAccounts'])<=32 and len(assignment['assignedRoutes'])<=32,'registered_selection_roster_invalid')
    # Preserve every account's catalogue visibility separately from whether an
    # actual commissioned task has a same-account incumbent. Unassigned or
    # deliberately disabled families do not cause permanent blocked notices.
    current={}
    assigned_refs={r['accountRef'] for r in assignment['assignedRoutes']}
    for ref,account in sorted(accounts.items()):
        row,reason=catalogue(account,catalogues,now)
        current[ref]=(row,reason)
        coverage.append({'accountRef':ref,'provider':account['provider'],'accessType':account['accessType'],
                         'assigned':ref in assigned_refs,'catalogueStatus':reason or 'observed',
                         'catalogueSha256':row.get('catalogSha256') if row else None,
                         'comparisonAdapter':comparison_boundary(account['provider'],account['accessType'])})
    for unavailable in assignment.get('unavailableConfigured',[]):
        # Explicit configured but unavailable routes are a different case from
        # dormant account offers. No actual entitlement or API funding assumed.
        pending=True
        opportunities.append({'provider':unavailable['provider'],'incumbent':unavailable['model'],
                              'task':unavailable['task'],'status':'pending','reason':unavailable.get('reason','configured_route_unavailable')})
    for old in assignment['assignedRoutes']:
        ref=old['accountRef'];acct=accounts.get(ref)
        info={'accountRef':ref,'provider':old['provider'],'routeKey':old['routeKey'],'incumbent':old['model']}
        if not acct or acct['provider']!=old['provider']:
            pending=True;opportunities.append({**info,'status':'pending','reason':'incumbent_account_unbound'});continue
        row,reason=current[ref]
        if reason:
            pending=True;opportunities.append({**info,'status':'pending','reason':reason})
        if not row:continue
        provider=old['provider'];generation=model_generation(provider,old['model'])
        old_entry=next((x for x in row['models'] if x['model']==old['model']),{})
        old_age=concrete_age(provider,old['model'],old_entry)
        for model in row['models']:
            name=model['model']
            if name==old['model']:continue
            newgen=model_generation(provider,name);new_age=concrete_age(provider,name,model)
            if new_age is None:
                if name in ('latest','default') or name.endswith(('-latest','-default','-preview')):
                    opportunities.append({**info,'model':name,'status':'ineligible','reason':'native_model_alias_not_concrete'});continue
                # An actual authenticated concrete ID can be unfamiliar
                # without having an inferable release generation. Preserve
                # this unknown instead of reporting all models current.
                if isinstance(model.get('inputModalities'),list) and 'image' not in model['inputModalities']:
                    opportunities.append({**info,'model':name,'status':'ineligible','reason':'vision_not_offered'});continue
                pending=True;opportunities.append({**info,'model':name,'status':'pending','reason':'new_model_identity_not_comparable'});continue
            if old_age is None:
                pending=True;opportunities.append({**info,'model':name,'status':'pending','reason':'incumbent_model_identity_not_comparable'});continue
            if new_age<old_age:continue
            if new_age==old_age:
                if newgen is None or generation is None:
                    pending=True;opportunities.append({**info,'model':name,'status':'pending','reason':'equal_generation_tier_unknown'});continue
                if newgen[0]<=generation[0]:continue
            if not same_account_comparison_basis(provider,old_entry,model):continue
            # Newer concrete generations are comparison opportunities even
            # if a tier is unknown or nominally lower. Only case evidence
            # decides whether the new route is at least as good.
            rank=(new_age[0],new_age[1],newgen[0] if newgen else -1)
            # A missing field is not an affirmative capability refusal.
            modalities=model.get('inputModalities')
            effort=old['reasoningSettings'].get(EFFORT_KEY.get(provider))
            supported=model.get('reasoningEfforts')
            choices={i if isinstance(i,str) else i.get('reasoningEffort',i.get('effort')) for i in (supported or []) if isinstance(i,(str,dict))}
            if isinstance(modalities,list) and 'image' not in modalities or effort is not None and isinstance(supported,list) and effort not in choices:
                opportunities.append({**info,'model':name,'status':'ineligible','reason':'vision_or_incumbent_effort_not_offered'});continue
            if reason:why='catalogue_not_fully_account_bound'
            elif acct['accessType']!='subscription':why='paid_api_comparison_not_authorized'
            elif provider not in COMPARATOR_PROVIDERS:why='subscription_comparison_adapter_unqualified'
            elif (not isinstance(modalities,list) and provider!='anthropic') or not isinstance(supported,list):why='vision_or_effort_evidence_missing'
            else:
                try:
                    from native_comparison import model_effort
                    old_effective=model_effort(old_entry,provider,old['reasoningSettings'],explicit=True)
                    new_effective=model_effort(model,provider,old['reasoningSettings'],explicit=True)
                    why=None
                except (ValueError,TypeError):why='vision_or_effort_evidence_missing'
            if why:
                pending=True
                blocked=comparison_boundary(provider,acct['accessType'])['blockers']
                opportunities.append({**info,'model':name,'status':'pending','reason':why,
                                      **({'blockedBy':blocked} if blocked else {})});continue
            old_pub={k:old[k] for k in ('routeKey','accountRef','provider','model','reasoningSettings','tasks')}
            new={'oldRouteKey':old['routeKey'],'new':{'accountRef':ref,'provider':provider,'model':name,'reasoningSettings':old['reasoningSettings']},'tasks':old['tasks']}
            if not old['reasoningSettings']:
                new['defaultEffortBasis']={'old':old_effective,'new':new_effective}
            opportunities.append({**info,'model':name,'status':'eligible','reason':'same_account_comparison_canary_required',
                                  'newerGeneration':new_age>old_age})
            # Policy order applies only among actually executable comparable
            # subscriptions. Claude and OpenAI are peers; xAI last; no API
            # or cross-account choice can silently enter this arm.
            priority=2 if provider=='xai' else 0 if provider in ('openai','anthropic') else 1
            proposed.append((priority,ref,old['routeKey'],rank,new,old_pub))
    for old in assignment['assignedRoutes']:
        for other in assignment['assignedRoutes']:
            if (other['routeKey']==old['routeKey'] or {other['provider'],old['provider']}!={'openai','anthropic'}
                    or other['tasks']!=old['tasks'] or other['roles']!=old['roles']):continue
            # The actual current commissioned primary/backup order determines direction.
            info={'accountRef':other['accountRef'],'provider':other['provider'],'routeKey':old['routeKey'],
                'candidateRouteKey':other['routeKey'],'incumbent':old['model'],'model':other['model']}
            try:target=cross_order_plan(assignment,old,other)
            except (ValueError,KeyError,TypeError):
                pending=True;opportunities.append({**info,'status':'pending','reason':'cross_provider_task_order_unbound_or_not_promotable'});continue
            oldcat,oldwhy=current[old['accountRef']];newcat,newwhy=current[other['accountRef']]
            if oldwhy or newwhy:
                pending=True;opportunities.append({**info,'status':'pending','reason':'cross_provider_catalogue_unbound'});continue
            try:
                from native_comparison import model_effort
                for r,cat in ((old,oldcat),(other,newcat)):
                    need(bool(r['reasoningSettings']),'cross_provider_explicit_effort_required')
                    model_effort(next(m for m in cat['models'] if m['model']==r['model']),r['provider'],r['reasoningSettings'],explicit=True)
            except (ValueError,TypeError,StopIteration):
                pending=True;opportunities.append({**info,'status':'pending','reason':'cross_provider_exact_effort_unbound'});continue
            old_pub={k:old[k] for k in ('routeKey','accountRef','provider','model','reasoningSettings','tasks')}
            selected={'oldRouteKey':old['routeKey'],'new':{k:other[k] for k in ('accountRef','provider','model','reasoningSettings')},
                'tasks':old['tasks'],'comparisonKind':'cross_provider_existing_routes','candidateRouteKey':other['routeKey'],'targetOrder':target}
            newer=release_date_basis(next(m for m in oldcat['models'] if m['model']==old['model']),
                                     next(m for m in newcat['models'] if m['model']==other['model']))
            if newer:selected['newerReleaseBasis']=newer
            opportunities.append({**info,'status':'eligible','reason':'two_independent_commissioned_route_comparison_required'})
            proposed.append((0,old['accountRef'],old['routeKey'],(0,0,0),selected,old_pub))
    # Include all opportunities under the normal response envelope; fail
    # closed visibly rather than silently drop a large unknown roster.
    need(len(opportunities)<=4096,'registered_model_opportunity_roster_exceeds_bound')
    result={'decision':'candidate_pending' if pending else 'no_stronger_candidate','old':None,'new':None,
            'opportunities':opportunities,'accountCoverage':coverage,
            'pendingOpportunityCount':sum(x['status']=='pending' for x in opportunities)}
    if proposed:
        # Within one exact route, compare tiers before generation. Across
        # providers use stable route identity, not false numeric equivalence.
        # Expose the full deterministic distinct opportunity roster so the
        # scheduler can progress past already measured/waiting pairs.
        candidates=[];seen=set()
        for _,_,_,_,new,old in sorted(proposed,key=lambda r:(r[0],r[1],r[2],-r[3][0],-r[3][1],-r[3][2],r[4]['new']['model'])):
            pair={'old':old,'new':new};key=digest(pair)
            if key in seen:continue
            seen.add(key);candidates.append(pair)
        need(len(candidates)<=4096,'registered_model_candidate_roster_exceeds_bound')
        result.update(decision='benchmark',**candidates[0],candidates=candidates)
    else:result['candidates']=[]
    return result
