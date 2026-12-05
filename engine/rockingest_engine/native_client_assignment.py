"""Trusted host-only settings owner operation for the daily native-client release.

No HTTP retirement bypass, provider inference, source/owner calls, grants, or
arbitrary configuration patches. The normal settings owner change_routing /
canonical choice keys are reused under one transaction and exact revision.
"""
import argparse
from copy import deepcopy
import json
import os
import re
import sys
from datetime import datetime,timezone
from hashlib import sha256

from .db import connect,audit,Jsonb,digest
from .connection_health import generation
from .import_settings import change_routing, choices,choice_key
from .model_policy import policy as adaptive_policy
from .model_roster import enrich_catalog

ACTOR='69d3ee30-6377-5c08-8a60-c9e7c17e29a6'
FENCE='864acdb8-cfb4-50c1-82a1-588a2972fe92'
CASES={'catalog-photo','source-number','grade-systems','approach-proof','legend-cliff','historical-sheet'}
HEX=re.compile(r'[a-f0-9]{64}\Z')
CONTRACT='rockingest.native-client-settings-apply.v1'

def need(ok,code):
    if not ok:raise ValueError(code)

def stable(value):
    return sha256(json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()).hexdigest()

def account_ref(account):return stable([account['id']])[:12]

def fresh(value):
    stamp=datetime.fromisoformat(value.replace('Z','+00:00'))
    age=(datetime.now(timezone.utc)-stamp).total_seconds()
    return -180<=age<=48*3600

def assert_fence(db):
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended('native-clients.freeze',0))")
    # The existing audit index bounds both reads. Never take the settings
    # update as permission to override a separately opened freeze.
    row=db.execute("""SELECT details,extract(epoch FROM clock_timestamp()) AS now
        FROM audit WHERE resource_id=%s AND action='native-clients.freeze'
        ORDER BY created_at DESC,id DESC LIMIT 1""",(FENCE,)).fetchone()
    if row is None:return
    d=row['details'];need(stable(d['manifest'])==d['manifestSha256'],'native_client_settings_fence_invalid')
    if row['now']>=d['untilAt']:return
    closed=db.execute("""SELECT details FROM audit WHERE resource_id=%s AND action='native-clients.freeze-closed'
         ORDER BY created_at DESC,id DESC LIMIT 1""",(FENCE,)).fetchone()
    need(closed and closed['details']['windowId']==d['manifest']['windowId'] and
         closed['details']['manifestSha256']==d['manifestSha256'] and
         d['manifest']['purpose']=='daily_native_client_qualification','native_client_settings_release_frozen')

def exact_catalogs(routes,accounts):
    # Every enabled account needs one genuine engine image catalog before
    # refreshing production model visibility. No cached fallback.
    evidence=routes['roles']['engine']['catalogs']
    by_ref={}
    for value in evidence:
        ref=value['accountRef'];a=accounts.get(ref)
        need(a is not None and ref not in by_ref and a['provider']==value['provider'] and
             a['access_type']==value['accessType'] and fresh(value['checkedAt']) and
             value['source']==('subscription_client' if a['access_type']=='subscription' else 'provider_api') and
             stable(value['models'])==value['catalogSha256'] and 0<len(value['models'])<=500 and
             all(isinstance(e,dict) and isinstance(e.get('model'),str) and 0<len(e['model'])<=160 for e in value['models']),
             'native_client_settings_catalog_unbound')
        by_ref[ref]=value
    need(set(by_ref)==set(accounts),'native_client_settings_catalog_incomplete')
    return by_ref

def qualified_candidate(routes,benchmark,accounts):
    if benchmark['assignmentDecision']=='preserve_current':return None
    need(benchmark['assignmentDecision']=='candidate_eligible' and benchmark['benchmarkStatus']=='qualified' and
         len(benchmark['independentChecks'])==6 and {x['case'] for x in benchmark['independentChecks']}==CASES and
         all(x['notRegressed'] is True and x['new']['score']>=x['old']['score'] and
             x['old']['complete'] is True and x['new']['complete'] is True and
             x['old']['independent'] is True and x['new']['independent'] is True and
             set(x['old']['passedChecks'])<=set(x['new']['passedChecks']) and
             set(x['new']['failedChecks'])<=set(x['old']['failedChecks']) and
             set(x['new']['heldChecks'])<=set(x['old']['heldChecks'])
             for x in benchmark['independentChecks']),'native_client_settings_benchmark_incomplete')
    candidate=benchmark['candidateAssignment'];commission=benchmark['candidateCommissioning'];r=commission['newRoute']
    a=accounts.get(r['accountRef'])
    need(a and a['provider']==r['provider'] and a['access_type']=='subscription' and
         commission['passed'] is True and commission['paidApiModelCalls']==0 and
         commission['assignmentSha256']==routes['assignmentSha256'] and
         {k:r[k] for k in ('accountRef','provider','model','reasoningSettings')}==candidate['new'] and
         candidate['oldRouteKey']==commission['oldRouteKey'] and r['tasks']==candidate['tasks'] and
         set(commission['roles'])==set(r['roles']) and
         (r['provider']!='xai' or not any(x['provider'] in ('anthropic','openai') for x in routes['assignedRoutes'])),
         'native_client_settings_stronger_route_unbound')
    for role,value in commission['roles'].items():
        need(value['imageId']==routes['roles'][role]['imageId'] and len(value['routes'])==1 and
             {k:value['routes'][0][k] for k in r}==r and value['routes'][0]['passed'] is True and
             fresh(value['routes'][0]['checkedAt']) and
             all(HEX.fullmatch(value['routes'][0][k]) for k in ('nativeResponseSha256','imageSha256','schemaSha256')),
             'native_client_settings_candidate_canary_unbound')
    old=next((x for x in routes['assignedRoutes'] if x['routeKey']==candidate['oldRouteKey']),None)
    need(old and old['tasks']==r['tasks'],'native_client_settings_prior_route_unbound')
    return a,old,r

def active_accounts(config,routes):
    active={account_ref(a):a for a in config['connections'] if a['enabled'] and not a.get('archived') and
            not a['capabilities'].get('archivedAt')}
    need(len(active)==len(routes['enabledAccounts']) and all(
        a['credentialGenerationSha256']==stable(generation(active[a['accountRef']])) and
        active[a['accountRef']]['provider']==a['provider'] and active[a['accountRef']]['access_type']==a['accessType']
        for a in routes['enabledAccounts']),'native_client_settings_generation_changed')
    return active

def refresh_catalogs(routes,active):
    catalogs=exact_catalogs(routes,active)
    for ref,value in catalogs.items():
        account=active[ref];entries=deepcopy(value["models"])
        # Same ordinary account catalogue shape; no login identity or
        # budget/health changes based on a model-list result.
        patch={'models':[e['model'] for e in entries],'entries':entries,'fetchedAt':value['checkedAt'],
               'stale':False,'errorCode':None,'source':value['source']}
        account['capabilities']['modelCatalog']=enrich_catalog(account['provider'],patch,account['capabilities'].get('modelCatalog'))
        account['capabilities']['models']=patch['models']
def build_change(config,routes,benchmark):
    active=active_accounts(config,routes)
    candidate=qualified_candidate(routes,benchmark,active)
    refresh_catalogs(routes,active)
    if candidate is None:return []
    a,old,new=candidate
    cap=a['capabilities'];record={'model':new['model'],'reasoningSettings':new['reasoningSettings'],
        'vision':True,'nativeContract':'2026-10-06.1','verifiedAt':benchmark['candidateCommissioning']['roles']['engine']['routes'][0]['checkedAt']}
    # Reuse normal account commissioning shape, only the exact new
    # multi-role vision/schema result and current credential generation.
    others=[v for v in cap.get('verifiedConfigurations',[]) if (v.get('model'),v.get('reasoningSettings',{}),bool(v.get('vision'))) !=
            (record['model'],record['reasoningSettings'],True)]
    cap['verifiedConfigurations']=others+[record]
    cap['testedModels']=sorted(set(cap.get('testedModels',[])+[new['model']]))
    selected={'model':new['model'],'provider':new['provider'],'accessType':'subscription',
              'endpoint':a.get('endpoint'),'reasoningSettings':new['reasoningSettings'],'accountPreferences':[a['id']]}
    key=choice_key(selected);need(choices(config).get(key)==selected,'native_client_settings_candidate_not_commissioned')
    changed=[]
    for task in new['tasks']:
        policy=config['routing']['tasks'][task]
        old_order=[policy['primary'],*policy.get('fallbacks',[])]
        matched=[i for i,c in enumerate(old_order) if c and c['provider']==old['provider'] and c['model']==old['model'] and
                 c['accessType']=='subscription' and c.get('reasoningSettings',{})==old['reasoningSettings']]
        need(len(matched)==1,'native_client_settings_existing_choice_changed')
        # Preserve all other provider choices and primary/fallback ordering;
        # an experiment cannot rewrite unrelated settings or accounts.
        ids=[choice_key(c) for c in old_order];ids[matched[0]]=key
        need(len(set(ids))==len(ids),'native_client_settings_candidate_duplicates_choice')
        n=policy.get('primaryCount',1)
        body={'task':task,'primary':ids[:n],'backups':ids[n:],
              'preferredAccountId':config['routing'].get('preferredAccountId'),'adaptive':adaptive_policy(policy)}
        if change_routing(config,body):changed.append(task)
    return changed

def apply(db,request):
    need(set(request)=={'contract','releaseCommit','approvalSha256','routeEvidence','benchmarkEvidence'} and
         request['contract']==CONTRACT and request['releaseCommit']==os.environ.get('ROCKINGEST_ENGINE_REVISION') and
         HEX.fullmatch(request['approvalSha256']),'native_client_settings_release_unbound')
    routes=request['routeEvidence'];benchmark=request['benchmarkEvidence']
    need(routes['contract']=='rockingest.native-client-route-qualification.v1' and routes['passed'] is True and
         benchmark['contract']=='rockingest.native-client-benchmark-qualification.v1' and benchmark['passed'] is True and
         routes['paidApiModelCalls']==benchmark['paidApiModelCalls']==0 and
         benchmark['assignmentSha256']==routes['assignmentSha256'] and
         benchmark['planSha256']==routes['planSha256'] and benchmark['qualificationSha256']==routes['qualificationSha256'],
         'native_client_settings_qualification_unbound')
    assert_fence(db)
    related=db.execute("""SELECT details FROM audit WHERE resource_id=%s AND action='native-clients.settings-applied'
         ORDER BY created_at DESC,id DESC LIMIT 1""",(ACTOR,)).fetchone()
    if related and related['details']['approvalSha256']==request['approvalSha256']:return related['details']
    row=db.execute('SELECT revision,configuration FROM settings WHERE id=1 FOR UPDATE').fetchone()
    need(row and row['revision']==routes['settingsRevision'],'native_client_settings_revision_changed')
    config=row['configuration'];changed=build_change(config,routes,benchmark)
    revision=row['revision']+1
    # One ordinary settings owner transaction, not an account task (which
    # can redeem quota). This does not enable processing or owner writes.
    db.execute('UPDATE settings SET revision=%s,configuration=%s,updated_at=now() WHERE id=1',(revision,Jsonb(config)))
    provisioned=db.execute("SELECT 1 FROM audit WHERE resource_id=%s AND action='native-clients.actor-provisioned' LIMIT 1",(ACTOR,)).fetchone()
    if not provisioned:audit(db,ACTOR,'native-clients.actor-provisioned',ACTOR,{'name':'Rockingest native-client updater','role':'release-settings-owner'})
    receipt={'contract':'rockingest.native-client-settings-applied.v1','approvalSha256':request['approvalSha256'],
             'settingsRevision':revision,'changedTasks':changed,'catalogAccounts':len(routes['enabledAccounts']),
             'actor':ACTOR,'automaticAdmissionsChanged':False}
    audit(db,ACTOR,'native-clients.settings-applied',ACTOR,receipt)
    return receipt

def apply_catalogs(db,request):
    need(set(request)=={'contract','releaseCommit','observationSha256','catalogs'} and
         request['contract']=='rockingest.native-client-catalog-refresh.v1' and
         request['releaseCommit']==os.environ.get('ROCKINGEST_ENGINE_REVISION') and
         HEX.fullmatch(request['observationSha256']),'native_client_catalog_release_unbound')
    assert_fence(db)
    rows=request['catalogs']
    prior=db.execute("""SELECT details FROM audit WHERE resource_id=%s AND action='native-clients.catalog-refreshed'
         ORDER BY created_at DESC,id DESC LIMIT 1""",(ACTOR,)).fetchone()
    if prior and prior['details']['observationSha256']==request['observationSha256']:return prior['details']
    row=db.execute('SELECT revision,configuration FROM settings WHERE id=1 FOR UPDATE').fetchone()
    need(row and row['revision']==rows['settingsRevision'],'native_client_settings_revision_changed')
    config=row['configuration'];active=active_accounts(config,rows)
    # Reuse the exact catalog validator, never construct a synthetic
    # qualification or add a verifiedConfiguration from metadata alone.
    refresh_catalogs({'roles':{'engine':{'catalogs':rows['catalogs']['engine']}}},active)
    revision=row['revision']+1
    db.execute('UPDATE settings SET revision=%s,configuration=%s,updated_at=now() WHERE id=1',(revision,Jsonb(config)))
    provisioned=db.execute("SELECT 1 FROM audit WHERE resource_id=%s AND action='native-clients.actor-provisioned' LIMIT 1",(ACTOR,)).fetchone()
    if not provisioned:audit(db,ACTOR,'native-clients.actor-provisioned',ACTOR,{'name':'Rockingest native-client updater','role':'release-settings-owner'})
    receipt={'contract':'rockingest.native-client-catalog-refreshed.v1','observationSha256':request['observationSha256'],
             'settingsRevision':revision,'catalogAccounts':len(active),'changedTasks':[],'actor':ACTOR,
             'automaticAdmissionsChanged':False}
    audit(db,ACTOR,'native-clients.catalog-refreshed',ACTOR,receipt);return receipt


def main():
    p=argparse.ArgumentParser(description=__doc__);p.parse_args()
    need(os.geteuid()==0,'native_client_settings_trusted_host_required')
    raw=sys.stdin.buffer.read(2*1024*1024+1)
    need(0<len(raw)<=2*1024*1024,'native_client_settings_request_invalid')
    request=json.loads(raw)
    with connect() as db:
        result=apply_catalogs(db,request) if request.get('contract')=='rockingest.native-client-catalog-refresh.v1' else apply(db,request)
    print(json.dumps(result,sort_keys=True))
if __name__=='__main__':main()
