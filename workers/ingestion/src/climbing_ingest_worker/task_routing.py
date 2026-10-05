"""Shared provider metadata, bounded task selection, and attributable outcomes.

Request completion is never a quality assessment. Only independently recorded
task checks or human decisions can move a configuration ahead of its prior.
"""
from __future__ import annotations
import hashlib
import json
import re
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any
from psycopg.types.json import Jsonb

TASK_ROLES = {"topo_extraction":"extraction", "topo_verification":"verification",
    "runtime_review":"verification", "candidate_review":"verification", "fact_correction":"verification",
    "parser_repair":"recovery", "targeted_repair":"recovery"}

@lru_cache(maxsize=1)
def registry() -> dict[str, Any]:
    paths = [Path('/app/providerRegistry.json'),
        Path(__file__).resolve().parents[4]/'packages/core/src/providerRegistry.json',
        Path('/app/packages/core/src/providerRegistry.json')]
    for path in paths:
        if path.is_file():
            return json.loads(path.read_text())
    raise RuntimeError('Provider registry is missing')

def profile(provider: str, model: str) -> dict[str, Any]:
    return next((p for p in registry()['profiles'] if p['provider']==provider and
                 re.search(p['pattern'], model, re.I)), {})

def category(provider: str, model: str, capabilities: dict[str, Any]) -> str | None:
    custom=capabilities.get('modelCategories',{}).get(model)
    if custom in {'efficient','balanced','frontier'}:
        return custom
    p=profile(provider,model)
    return next((value for key,value in p.get('categories',{}).items() if key in model.lower()),p.get('category'))

def controls(provider: str, model: str, entry: dict[str, Any]) -> dict[str, Any]:
    p=profile(provider,model)
    return {'efforts':entry.get('reasoningEfforts',p.get('efforts',[])),
            'budget':entry.get('reasoningBudget',p.get('budget'))}

def starting_configuration(provider: str, model: str, entry: dict[str, Any], preference: str) -> tuple[str,int|None]:
    supported=controls(provider,model,entry)
    if preference=='model_default':
        return 'model_default',None
    if supported['budget']:
        limits=supported['budget']
        return 'model_default',min(limits['max'],max(limits['min'],{'low':1024,'medium':8192,'high':16384}[preference]))
    efforts=supported['efforts']
    if preference in efforts:
        return preference,None
    if preference=='low' and 'none' in efforts:
        return 'none',None
    if preference=='medium' and 'high' in efforts:
        return 'high',None
    if preference=='high' and 'xhigh' in efforts:
        return 'xhigh',None
    # A fixed-reasoning model is eligible on its actual behavior; there is no
    # fabricated medium/high setting to send or label as verified.
    return 'model_default',None

def configuration_key(row: dict[str,Any], model: str, effort: str, budget: int|None) -> str:
    p=registry()['providers'][row['provider']]
    value={'provider':row['provider'],'endpoint':row.get('endpoint') or p['endpoint'],
        'access':row['access_type'],'model':model,'effort':effort,'budget':budget,
        'registry':registry()['version'],'taskContract':'2026-10-05.1'}
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':')).encode()).hexdigest()

def access_checked(row:dict[str,Any],model:str,effort:str,budget:int|None,vision:bool)->bool:
    caps=row.get('capabilities') or {}
    for item in caps.get('verifiedConfigurations',[]):
        if item.get('model')!=model or item.get('reasoningEffort','model_default')!=effort or item.get('reasoningBudget')!=budget:
            continue
        if item.get('registryVersion') not in {None,registry()['version']}:
            continue
        if vision and item.get('vision') is False:
            continue
        return True
    return (not any(v.get('model')==model and v.get('registryVersion') for v in caps.get('verifiedConfigurations',[]))
        and budget is None and effort=='model_default' and model in caps.get('testedModels',[]))

def evidence_stats(conn:Any,task:str)->dict[str,dict[str,int]]:
    rows=conn.execute("""
      WITH assessed AS (
        SELECT c.configuration_key,COALESCE(c.case_key,c.input_sha256) AS case_key,bool_and(a.verdict='passed') AS passed
        FROM agent_calls c JOIN agent_task_assessments a ON a.call_id=c.id
        WHERE c.task=%s AND c.configuration_key IS NOT NULL
          AND a.source_kind IN('task_check','human_review')
        GROUP BY c.configuration_key,COALESCE(c.case_key,c.input_sha256)
      ) SELECT configuration_key,count(*)::int AS assessed,
        count(*) FILTER(WHERE passed)::int AS passed,
        count(*) FILTER(WHERE NOT passed)::int AS failed
        FROM assessed GROUP BY configuration_key
      """,[task]).fetchall()
    return {row['configuration_key']:dict(row) for row in rows}

def enumerate_candidates(routing:dict[str,Any],rows:list[dict[str,Any]],task:str,
                         stats:dict[str,Any],*,needs_vision:bool|None=None,
                         output_tokens:int=0,input_bytes:int=0)->dict[str,Any]:
    role=TASK_ROLES.get(task,task)
    policy=routing['tasks'][role]
    needs_vision=role!='recovery' if needs_vision is None else needs_vision
    override=policy.get('override')
    preferred=routing.get('preferredAccountId')
    candidates=[];excluded=[];now=datetime.now(timezone.utc)
    for raw in rows:
        row=dict(raw);cid=str(row['id']);caps=row.get('capabilities') or {}
        if not row.get('enabled') or caps.get('archivedAt'):
            continue
        local=local_account(row)
        if not row.get('credential_file') and not row.get('hasCredential') and not local:
            continue
        catalog=caps.get('modelCatalog') or {}
        entries={v['model']:v for v in catalog.get('entries',[])}
        models=list(dict.fromkeys(catalog.get('models',caps.get('models',[]))+caps.get('testedModels',[])))
        if override and override['provider']==row['provider'] and override['model'] not in models:
            models.append(override['model'])
        cooldown=row.get('cooldown_until')
        if isinstance(cooldown,str):
            cooldown=datetime.fromisoformat(cooldown.replace('Z','+00:00'))
        available=not cooldown or cooldown<=now
        for model in models[:500]:
            entry=entries.get(model,{})
            model_category=category(row['provider'],model,caps)
            p=profile(row['provider'],model)
            vision=entry.get('inputModalities')
            reason=None
            if needs_vision and (vision is not None and 'image' not in vision or vision is None and p.get('vision') is False):
                reason='This task requires image input.'
            if entry.get('outputLimit') and output_tokens>entry['outputLimit']:
                reason='The required output exceeds this model’s output limit.'
            if entry.get('contextWindow') and input_bytes+output_tokens>entry['contextWindow']:
                reason='The input may exceed this model’s context window.'
            if reason:
                excluded.append({'connectionId':cid,'model':model,'reason':reason});continue
            configurations=[]
            if override and override['provider']==row['provider'] and override['model']==model:
                configurations.append((override.get('reasoningEffort','model_default'),override.get('reasoningBudget'),True))
            if model_category and model_category in policy['allowedCategories']:
                initial=starting_configuration(row['provider'],model,entry,policy['startingEffort'])
                configurations.extend([(initial[0],initial[1],False),('model_default',None,False)])
                for item in caps.get('verifiedConfigurations',[]):
                    if item.get('model')==model:
                        configurations.append((item.get('reasoningEffort','model_default'),item.get('reasoningBudget'),False))
            if not configurations:
                excluded.append({'connectionId':cid,'model':model,'reason':'Needs a category.' if not model_category else 'Outside the allowed automatic categories.'})
            seen=set()
            for effort,budget,explicit in configurations:
                identity=(effort,budget)
                if identity in seen:continue
                seen.add(identity)
                options=controls(row['provider'],model,entry)
                checked=access_checked(row,model,effort,budget,needs_vision)
                if effort!='model_default' and effort not in options['efforts'] and not checked:
                    excluded.append({'connectionId':cid,'model':model,'reason':'This access method does not support the requested reasoning setting.'});continue
                if budget is not None and (not options['budget'] or not options['budget']['min']<=budget<=min(options['budget']['max'],64512)):
                    continue
                effective_output=max(output_tokens,(budget or 0)+1024)
                if (entry.get('outputLimit') and effective_output>entry['outputLimit'] or
                    entry.get('contextWindow') and input_bytes+effective_output>entry['contextWindow']):
                    excluded.append({'connectionId':cid,'model':model,'reason':'The thinking budget and required output exceed this model’s limits.'});continue
                key=configuration_key(row,model,effort,budget)
                observations=stats.get(key,{})
                assessed=int(observations.get('assessed',0));passed=int(observations.get('passed',0));failed=int(observations.get('failed',0))
                # Three distinct inputs are the minimum to influence a prior;
                # beta smoothing avoids treating a tiny run as certainty.
                measured=assessed>=3
                score=(passed+2)/(assessed+3)
                if measured and score<0.5:
                    excluded.append({'connectionId':cid,'model':model,'reason':'Independent task results indicate this configuration is unsuitable.'});continue
                basis='override' if explicit else 'observed_results' if measured else 'starting_recommendation'
                accounts=(override.get('accountPreferences',[]) if explicit else []) + ([preferred] if preferred else [])
                preference=accounts.index(cid) if cid in accounts else len(accounts)+1
                initial=starting_configuration(row['provider'],model,entry,policy['startingEffort'])
                rank=(0 if explicit else 1,0 if measured and score>=0.8 else 1,
                    -score if measured and score>=0.8 else 0,0 if model_category==policy['startingCategory'] else 1,
                    preference,0 if identity==initial else 1,p.get('rank',100),row.get('active_calls',0),model,cid)
                reason=('Preferred configuration.' if explicit else
                    f'Based on {assessed} independently assessed inputs.' if measured else
                    'Built-in starting recommendation; task quality has not yet been established.')
                if not available:reason='Account is temporarily unavailable. '+reason
                elif not checked:reason='Access check required. '+reason
                candidates.append({'connectionId':cid,'provider':row['provider'],'model':model,
                    'reasoningEffort':effort,'reasoningBudget':budget,'category':model_category,
                    'accessChecked':checked,'available':available,'preferred':cid in accounts,
                    'basis':basis,'assessed':assessed,'passed':passed,'failed':failed,'reason':reason,
                    'configurationKey':key,'_rank':rank})
    candidates.sort(key=lambda item:item['_rank'])
    for item in candidates:item.pop('_rank')
    return {'task':task,'asOf':now.isoformat(),'candidates':candidates,
        'excluded':excluded[:500],'next':next((item for item in candidates if item['available'] and item['accessChecked']),None)}

def selection(conn:Any,routing:dict[str,Any],task:str,**requirements:Any)->dict[str,Any]:
    rows=conn.execute("""SELECT c.*,count(a.id) FILTER(WHERE a.state='running' AND a.lease_expires_at>now())::int AS active_calls
        FROM agent_connections c LEFT JOIN agent_calls a ON a.connection_id=c.id
        WHERE c.enabled GROUP BY c.id ORDER BY c.created_at,c.id""").fetchall()
    return enumerate_candidates(routing,rows,task,evidence_stats(conn,task),**requirements)

def queue_access_check(conn:Any,candidate:dict[str,Any],*,needs_vision:bool)->bool:
    # Failed checks are not retried on every view/attempt. A changed registry or
    # credential revision permits another check; operators may explicitly retry.
    result=conn.execute("""INSERT INTO agent_connection_tests(connection_id,model,reasoning_effort,reasoning_budget,registry_version,needs_vision,connection_revision)
      SELECT c.id,%s,%s,%s,%s,%s,c.configuration_revision FROM agent_connections c
      WHERE c.id=%s AND c.enabled AND NOT EXISTS(
        SELECT 1 FROM agent_connection_tests t WHERE t.connection_id=c.id AND t.model=%s
        AND COALESCE(t.reasoning_effort,'model_default')=%s AND COALESCE(t.reasoning_budget,-1)=COALESCE(%s,-1)
        AND t.registry_version=%s AND t.needs_vision=%s AND t.connection_revision=c.configuration_revision
        AND (t.state<>'failed' OR t.finished_at>now()-interval '24 hours'))
      ON CONFLICT DO NOTHING""",[candidate['model'],None if candidate['reasoningEffort']=='model_default' else candidate['reasoningEffort'],
        candidate['reasoningBudget'],registry()['version'],needs_vision,candidate['connectionId'],candidate['model'],
        candidate['reasoningEffort'],candidate['reasoningBudget'],registry()['version'],needs_vision])
    return result.rowcount>0

def record_assessment(conn:Any,call_id:str,source_id:str,passed:bool,detail:str,*,kind:str='task_check')->None:
    conn.execute("""INSERT INTO agent_task_assessments(call_id,source_kind,source_id,verdict,detail)
      SELECT id,%s,%s,%s,%s FROM agent_calls WHERE id=%s AND state='succeeded' AND configuration_key IS NOT NULL
      ON CONFLICT DO NOTHING""",[kind,source_id[:240],'passed' if passed else 'failed',detail[:400],call_id])


def local_account(row:dict[str,Any])->bool:
    return row['provider']=='compatible' and (row.get('endpoint') or '').rstrip('/')=='http://rockingest-local-model:8000/v1'

def queue_recommendations(conn:Any,preview:dict[str,Any],*,needs_vision:bool)->None:
    outstanding=conn.execute("SELECT count(*) AS count FROM agent_connection_tests WHERE state IN('queued','running')").fetchone()['count']
    allowance=min(2,max(0,6-outstanding))
    if not allowance:return
    for candidate in preview['candidates']:
        if candidate['accessChecked'] or not candidate['available']:continue
        if queue_access_check(conn,candidate,needs_vision=needs_vision):
            allowance-=1
            if not allowance:break
