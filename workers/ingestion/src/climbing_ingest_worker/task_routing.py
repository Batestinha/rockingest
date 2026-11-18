"""Exact task assignments, ordered fallbacks and independent quality exclusions."""
from __future__ import annotations
import hashlib
import json
from datetime import datetime,timezone
from typing import Any
from psycopg.types.json import Jsonb
from .agent_readiness import unavailable_reason
from .native_reasoning import registry,profile,settings_error,legacy_settings,legacy_fields,output_limit

TASK_ROLES={'topo_extraction':'extraction','topo_verification':'verification','topo_escalation':'verification','runtime_review':'verification',
    'candidate_review':'verification','fact_correction':'verification','parser_repair':'recovery','targeted_repair':'recovery'}

def configurations(policy):
    return [item for item in [policy.get('primary'),*policy.get('fallbacks',[])] if item]

def primary_count(policy):
    count=policy.get('primaryCount',1)
    if type(count) is not int or count<1 or count>max(1,len(configurations(policy))):
        raise ValueError('invalid_primary_configuration_count')
    return count

def subscriptions_first(choices):
    """A subscription is always tried before an API account, whatever order they were set in."""
    return sorted(choices,key=lambda choice:choice.get('accessType')!='subscription')

def ordered_choices(policy,work_key):
    choices=configurations(policy);count=primary_count(policy)
    if count<2:return subscriptions_first(choices)
    offset=int(hashlib.sha256(str(work_key).encode()).hexdigest()[:16],16)%count
    return subscriptions_first(choices[offset:count]+choices[:offset]+choices[count:])

def endpoint(row:dict[str,Any])->str|None:
    if row['access_type']=='subscription':return None
    return (row.get('endpoint') or registry()['providers'][row['provider']]['endpoint']).rstrip('/')

def configuration_key(row:dict[str,Any],model:str,settings:dict[str,Any])->str:
    value={'provider':row['provider'],'endpoint':endpoint(row),'access':row['access_type'],'model':model,
        'reasoningSettings':settings,'nativeContract':'2026-10-06.1','taskContract':'2026-10-05.1'}
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':')).encode()).hexdigest()

def legacy_key(row:dict[str,Any],model:str,settings:dict[str,Any])->str|None:
    effort,budget=legacy_fields(row['provider'],settings)
    if row['provider']=='google':effort=effort.lower()
    if legacy_settings(row['provider'],model,row['access_type'],effort,budget)!=settings:return None
    value={'provider':row['provider'],'endpoint':row.get('endpoint') or registry()['providers'][row['provider']]['endpoint'],
        'access':row['access_type'],'model':model,'effort':effort,'budget':budget,'registry':'2026-10-05.3','taskContract':'2026-10-05.1'}
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':')).encode()).hexdigest()

def access_checked(row:dict[str,Any],model:str,settings:dict[str,Any],vision:bool)->bool:
    caps=row.get('capabilities') or {}
    for item in caps.get('verifiedConfigurations',[]):
        if item.get('model')!=model or vision and item.get('vision') is False:continue
        if 'reasoningSettings' in item:
            if item.get('nativeContract')=='2026-10-06.1' and item['reasoningSettings']==settings:return True
        elif item.get('registryVersion') in {None,'2026-10-05.3'} and legacy_settings(row['provider'],model,row['access_type'],item.get('reasoningEffort'),item.get('reasoningBudget'))==settings:
            return True
    return not settings and model in caps.get('testedModels',[]) and not any(v.get('model')==model for v in caps.get('verifiedConfigurations',[]))

def evidence_stats(conn:Any,task:str)->dict[str,dict[str,bool]]:
    rows=conn.execute("""SELECT c.configuration_key,COALESCE(c.case_key,c.input_sha256) AS case_key,bool_and(a.verdict='passed') AS passed
      FROM agent_calls c JOIN agent_task_assessments a ON a.call_id=c.id
      WHERE c.task=%s AND c.configuration_key IS NOT NULL AND a.source_kind IN('task_check','human_review')
      GROUP BY c.configuration_key,COALESCE(c.case_key,c.input_sha256)""",[task]).fetchall()
    result:dict[str,dict[str,bool]]={}
    for row in rows:result.setdefault(row['configuration_key'],{})[row['case_key']]=row['passed']
    return result

def enumerate_candidates(routing:dict[str,Any],rows:list[dict[str,Any]],task:str,stats:dict[str,dict[str,bool]],*,needs_vision:bool|None=None,output_tokens:int=0,input_bytes:int=0)->dict[str,Any]:
    if routing.get('version')!=3:raise ValueError('Exact task assignments have not been migrated')
    policy=routing['tasks'][task];needs_vision=TASK_ROLES[task]!='recovery' if needs_vision is None else needs_vision
    choices=configurations(policy);primaries=primary_count(policy)
    candidates=[];excluded=[];now=datetime.now(timezone.utc);seen=set()
    for index,configuration in enumerate(choices):
        position=max(0,index-primaries+1)
        model=configuration['model'];settings=configuration['reasoningSettings'];accounts=list(configuration['accountPreferences'])
        preferred=routing.get('preferredAccountId')
        if preferred and preferred not in accounts:accounts.append(preferred)
        matched=False
        for raw in rows:
            row=dict(raw);cid=str(row['id']);caps=row.get('capabilities') or {}
            if row['provider']!=configuration['provider'] or row['access_type']!=configuration['accessType']:continue
            target=configuration.get('endpoint') or registry()['providers'][row['provider']]['endpoint']
            if row['access_type']=='api' and endpoint(row)!=target.rstrip('/'):continue
            matched=True
            reason=None
            if not row.get('enabled') or caps.get('archivedAt') or not (row.get('credential_file') or row.get('hasCredential') or local_account(row)):
                reason='Account is disconnected.'
            entry=next((v for v in caps.get('modelCatalog',{}).get('entries',[]) if v['model']==model),{})
            reason=reason or settings_error(row['provider'],model,row['access_type'],entry,settings)
            modalities=entry.get('inputModalities');p=profile(row['provider'],model)
            if needs_vision and (modalities is not None and 'image' not in modalities or modalities is None and p.get('vision') is False):reason='This task requires image input.'
            effective_output=output_limit(row['provider'],settings,output_tokens)
            if effective_output>65536:reason='This configuration exceeds the task execution output limit.'
            if entry.get('outputLimit') and effective_output>entry['outputLimit']:reason='The required output exceeds this model’s output limit.'
            if entry.get('contextWindow') and input_bytes+effective_output>entry['contextWindow']:reason='The input may exceed this model’s context window.'
            key=configuration_key(row,model,settings);cases=dict(stats.get(key,{}))
            old_key=legacy_key(row,model,settings)
            for case,passed in stats.get(old_key,{}).items():cases[case]=cases.get(case,True) and passed
            assessed=len(cases);passed=sum(cases.values());failed=assessed-passed
            if assessed>=3 and (passed+2)/(assessed+3)<0.5:reason='Independent task results indicate this configuration is unsuitable.'
            if reason:
                excluded.append({'connectionId':cid,'model':model,'position':position,'reason':reason});continue
            identity=(cid,key)
            if identity in seen:continue
            seen.add(identity)
            available=unavailable_reason(row,now) is None;checked=access_checked(row,model,settings,needs_vision)
            reason='Primary configuration.' if position==0 else f'Fallback {position}.'
            if not available:reason='Account is temporarily unavailable. '+reason
            elif not checked:reason='Access check required. '+reason
            candidates.append({'connectionId':cid,'provider':row['provider'],'model':model,'accessType':row['access_type'],'endpoint':endpoint(row),
                'reasoningSettings':settings,'accessChecked':checked,'available':available,'preferred':cid in accounts,
                'basis':'primary' if position==0 else 'fallback','position':position,'assessed':assessed,'passed':passed,'failed':failed,'reason':reason,'configurationKey':key,
                '_rank':(row['access_type']!='subscription',position,accounts.index(cid) if cid in accounts else len(accounts),row.get('active_calls',0),cid)})
        if not matched:excluded.append({'connectionId':'','model':model,'position':position,'reason':'No account supports this provider and access method.'})
    candidates.sort(key=lambda item:item.pop('_rank'))
    return {'task':task,'asOf':now.isoformat(),'candidates':candidates,'excluded':excluded[:500],
        'next':next((item for item in candidates if item['available'] and item['accessChecked']),None)}

def selection(conn:Any,routing:dict[str,Any],task:str,**requirements:Any)->dict[str,Any]:
    rows=conn.execute("""SELECT c.*,count(a.id) FILTER(WHERE a.state='running' AND a.lease_expires_at>now())::int AS active_calls
      FROM agent_connections c LEFT JOIN agent_calls a ON a.connection_id=c.id GROUP BY c.id ORDER BY c.created_at,c.id""").fetchall()
    return enumerate_candidates(routing,rows,task,evidence_stats(conn,task),**requirements)

def queue_access_check(conn:Any,candidate:dict[str,Any],*,needs_vision:bool)->bool:
    result=conn.execute("""INSERT INTO agent_connection_tests(connection_id,model,reasoning_settings,registry_version,needs_vision,connection_revision)
      SELECT c.id,%s,%s,%s,%s,c.configuration_revision FROM agent_connections c WHERE c.id=%s AND c.enabled AND NOT EXISTS(
        SELECT 1 FROM agent_connection_tests t WHERE t.connection_id=c.id AND t.model=%s AND t.reasoning_settings=%s
        AND t.registry_version=%s AND t.needs_vision=%s AND t.connection_revision=c.configuration_revision
        AND (t.state<>'failed' OR t.error_code<>'agent_check_superseded')) ON CONFLICT DO NOTHING""",
      [candidate['model'],Jsonb(candidate['reasoningSettings']),registry()['version'],needs_vision,candidate['connectionId'],
       candidate['model'],Jsonb(candidate['reasoningSettings']),registry()['version'],needs_vision])
    return result.rowcount>0

def record_assessment(conn:Any,call_id:str,source_id:str,passed:bool,detail:str,*,kind:str='task_check')->None:
    conn.execute("""INSERT INTO agent_task_assessments(call_id,source_kind,source_id,verdict,detail)
      SELECT id,%s,%s,%s,%s FROM agent_calls WHERE id=%s AND state='succeeded' AND configuration_key IS NOT NULL ON CONFLICT DO NOTHING""",
      [kind,source_id[:240],'passed' if passed else 'failed',detail[:400],call_id])

def local_account(row:dict[str,Any])->bool:
    return row['provider']=='compatible' and (row.get('endpoint') or '').rstrip('/')=='http://rockingest-local-model:8000/v1'

def queue_configured_checks(conn:Any,preview:dict[str,Any],*,needs_vision:bool)->None:
    outstanding=conn.execute("SELECT count(*) AS count FROM agent_connection_tests WHERE state IN('queued','running')").fetchone()['count']
    allowance=min(2,max(0,6-outstanding))
    if not allowance:return
    for candidate in preview['candidates']:
        if candidate['accessChecked'] or not candidate['available']:continue
        if queue_access_check(conn,candidate,needs_vision=needs_vision):
            allowance-=1
            if not allowance:break
