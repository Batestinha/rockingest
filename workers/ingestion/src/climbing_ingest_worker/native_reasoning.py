"""Provider-native controls. No shared effort scale, presets, or model ranking."""
from __future__ import annotations
import copy
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

@lru_cache(maxsize=1)
def registry() -> dict[str,Any]:
    parents = Path(__file__).resolve().parents
    paths = [Path('/app/providerRegistry.json'), Path('/app/packages/core/src/providerRegistry.json')]
    if len(parents) > 4:
        paths.append(parents[4] / 'packages/core/src/providerRegistry.json')
    for path in paths:
        if path.is_file():return json.loads(path.read_text())
    raise RuntimeError('Provider registry is missing')

def profile(provider:str,model:str)->dict[str,Any]:
    return next((p for p in registry()['profiles'] if p['provider']==provider and re.search(p['pattern'],model,re.I)),{})

def controls(provider:str,model:str,access:str,entry:dict[str,Any])->list[dict[str,Any]]:
    result=copy.deepcopy(profile(provider,model).get('controls',{}).get(access,[]))
    key='reasoning.effort' if provider=='openai' else ('output_config.effort' if access=='api' else 'effort') if provider=='anthropic' else 'thinkingConfig.thinkingLevel' if provider=='google' else 'reasoning_effort'
    if isinstance(entry.get('reasoningEfforts'),list):
        values=[v for v in entry['reasoningEfforts'] if isinstance(v,str) and re.fullmatch(r'[A-Za-z0-9_.-]{1,80}',v)]
        result=[v for v in result if v['key']!=key]
        if values:result.insert(0,{'key':key,'label':'Thinking level' if provider=='google' else 'Reasoning effort','kind':'enum','options':values})
    return result

def settings_error(provider:str,model:str,access:str,entry:dict[str,Any],settings:Any)->str|None:
    if not isinstance(settings,dict) or len(settings)>16:return 'Invalid provider reasoning settings.'
    descriptors={item['key']:item for item in controls(provider,model,access,entry)}
    for key,value in settings.items():
        control=descriptors.get(key)
        if not control:return 'This access method does not support the requested reasoning setting.'
        kind=control['kind']
        if kind=='enum' and (not isinstance(value,str) or value not in control['options']) or kind=='boolean' and type(value)!=bool:
            return 'Unsupported provider reasoning value.'
        if kind=='integer' and (type(value)!=int or value not in control.get('specialValues',[]) and not control.get('min',0)<=value<=control.get('max',2147483647)):
            return 'Thinking budget is outside the provider’s supported range.'
        if any(k in settings for k in control.get('excludes',[])):return 'These provider reasoning settings cannot be combined.'
        if any(settings.get(k) not in values for k,values in control.get('requires',{}).items()):return 'A required provider reasoning setting is missing.'
    for rule in profile(provider,model).get('rules',{}).get(access,[]):
        if all(settings.get(k) in values for k,values in rule['when'].items()):
            if rule.get('reject') or any(k not in settings for k in rule.get('required',[])) or any(k in settings for k in rule.get('forbidden',[])):
                return 'These provider reasoning settings cannot be combined.'
    return None

def expand(settings:dict[str,Any])->dict[str,Any]:
    """Expand already validated native parameter paths without changing values."""
    result:dict[str,Any]={}
    for key,value in settings.items():
        target=result;parts=key.split('.')
        for part in parts[:-1]:target=target.setdefault(part,{})
        target[parts[-1]]=value
    return result

def legacy_settings(provider:str,model:str,access:str,effort:str|None,budget:int|None)->dict[str,Any]:
    """Decode historical settings into the parameters the old adapter actually sent."""
    effort=None if effort in {None,'model_default'} else effort
    result:dict[str,Any]={}
    if provider=='openai' and effort:result['reasoning.effort']=effort
    elif provider=='anthropic':
        if effort:result['output_config.effort' if access=='api' else 'effort']=effort
        if budget is not None:
            if access=='api':result.update({'thinking.type':'enabled','thinking.budget_tokens':budget})
            else:result['MAX_THINKING_TOKENS']=budget
        elif effort and access=='api' and not model.startswith('claude-opus-4-5'):result['thinking.type']='adaptive'
    elif provider=='google':
        if budget is not None:result['thinkingConfig.thinkingBudget']=budget
        elif effort:result['thinkingConfig.thinkingLevel']=effort.upper()
    elif provider=='cohere' and budget is not None:result.update({'thinking.type':'enabled','thinking.token_budget':budget})
    elif effort:
        result['reasoning_effort']=effort
        if provider in {'deepseek','zai'}:result['thinking.type']='enabled'
        if provider=='qwen':result['enable_thinking']=effort!='none'
    return result

def legacy_fields(provider:str,settings:dict[str,Any])->tuple[str,int|None]:
    """Historical receipt columns are display-only; the native object is authoritative."""
    effort=next((settings[k] for k in ('reasoning.effort','output_config.effort','effort','thinkingConfig.thinkingLevel','reasoning_effort') if k in settings),'model_default')
    budget=next((settings[k] for k in ('thinking.budget_tokens','MAX_THINKING_TOKENS','thinkingConfig.thinkingBudget','thinking.token_budget','thinking_budget') if k in settings),None)
    return str(effort),budget

def output_limit(provider:str,settings:dict[str,Any],requested:int)->int:
    budget=settings.get('thinking.budget_tokens') if provider=='anthropic' else None
    if budget is None and provider=='anthropic':budget=settings.get('MAX_THINKING_TOKENS')
    if provider=='cohere':budget=settings.get('thinking.token_budget')
    if provider=='google':budget=settings.get('thinkingConfig.thinkingBudget')
    return max(requested,budget+1024) if type(budget)==int and budget>0 else requested
