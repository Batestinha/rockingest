"""Official Gemini CLI 0.72 model-options metadata; no entitlement inference."""
import json,re
from pathlib import Path
from hashlib import sha256
from native_quota import need
MAX=256*1024

def native_model_list_argv(executable):
    exe=Path(executable)
    need(exe.is_absolute() and exe.name=='gemini','gemini_metadata_client_identity')
    return [str(exe),'models','list','--output-format','json']

def oauth_profile_settings():
    # The exact v0.72.0 list command otherwise catches auth failures and
    # displays a default catalogue. Existing stock caller constructs this
    # in its *disposable* isolated HOME; never modify a user profile.
    return {'security':{'auth':{'selectedType':'oauth-personal','enforcedType':'oauth-personal'}},
            'telemetry':{'enabled':False,'logPrompts':False},'privacy':{'usageStatisticsEnabled':False},
            'billing':{'overageStrategy':'never'}}

def parse_model_options(raw):
    """Source schema only; actual same-account proof must be separate."""
    need(isinstance(raw,bytes) and 0<len(raw)<=MAX,'gemini_metadata_response_bound')
    try:items=json.loads(raw)
    except (ValueError,UnicodeError):raise ValueError('gemini_metadata_response_invalid') from None
    need(isinstance(items,list) and 0<len(items)<=128,'gemini_metadata_roster_invalid')
    seen=set();models=[];aliases=[]
    for item in items:
        need(isinstance(item,dict),'gemini_metadata_row_invalid')
        model=item.get('modelId');need(isinstance(model,str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,159}',model) and
                                      item.get('id')==model and model not in seen,'gemini_metadata_model_identity')
        seen.add(model);limits=item.get('contextLimits')
        need(isinstance(limits,dict) and type(limits.get('inputTokens')) is int and limits['inputTokens']>0 and
             ('outputTokens' not in limits or type(limits['outputTokens']) is int and limits['outputTokens']>0),
             'gemini_metadata_context_limits')
        # Auto/config aliases are not candidate exact provider model IDs.
        if re.fullmatch(r'(?:gemini|gemma)-[0-9][A-Za-z0-9._-]*',model) and not re.search(r'(?:^|-)auto(?:-|$)',model):
            models.append({'model':model,'contextWindow':limits['inputTokens'],**({'outputLimit':limits['outputTokens']} if 'outputTokens' in limits else {})})
        else:aliases.append(model)
    return {'provider':'google','source':'gemini_models_list','models':models,'aliases':aliases,
            'modelOptionsSha256':sha256(raw).hexdigest(),'complete':False,
            'accountBinding':'registered_profile_not_independently_entitled','providerModelEntitlementProven':False,
            'visionEffortProven':False,'eligibleForDispatch':False}
