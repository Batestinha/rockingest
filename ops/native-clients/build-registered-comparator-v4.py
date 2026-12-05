#!/usr/bin/env python3
"""Build add-only V4 registered daily comparator from exact V3 source bundle."""
from pathlib import Path
from hashlib import sha256
import argparse, io, json, re, tarfile, gzip, subprocess
from native_comparison import need
V3='e326480195f8edd9219c7fb0cc45327c5b8f9615097ee95e69235634f0f5265e'
RT='44d5ef103e85cd480775295f41dd93a50f2d3f7ad549d86ff4b5213ae108c379'
FILES=('native_comparison.py','native_quota.py','native_quota_pty.py','native_quota_live.py','gemini_models.py')
P=Path(__file__).resolve().parent
def sha(b):return sha256(b).hexdigest()
def build(original,output,source_commit):
    need(re.fullmatch('[a-f0-9]{40}',source_commit) and sha(original.read_bytes())==V3,'registered_v3_bundle_changed')
    members={}
    total=0
    with tarfile.open(original,'r:gz') as t:
        for m in t:
            need(m.name not in members and not Path(m.name).is_absolute() and '..' not in Path(m.name).parts and (m.isdir() or m.isfile()),'registered_bundle_member_invalid')
            data=t.extractfile(m).read() if m.isfile() else None
            if data is not None:
                total+=len(data);need(total<=64*1024**2,'registered_bundle_limit')
            members[m.name]=(m,data)
    def body(name):return members[name][1].decode()
    def setbody(name,s):
        b=s.encode() if isinstance(s,str) else s
        m=members[name][0] if name in members else tarfile.TarInfo(name)
        if name not in members:m.mode=0o400
        m.size=len(b);members[name]=(m,b)
    def patch(name,old,new):
        s=body(name);need(s.count(old)==1,'registered_source_anchor_changed:'+name+':'+old[:40]);setbody(name,s.replace(old,new))
    runtime='daily-runtime/runtime/'
    old_meta=members['daily-runtime/runtime.json'][1];need(sha(old_meta)==RT,'registered_v3_runtime_changed')
    meta=json.loads(old_meta);prior=dict(meta['files'])
    for n in FILES:setbody(runtime+'operator/'+n,(P/n).read_bytes())
    setbody('registered/native_comparison.py',(P/'native_comparison.py').read_bytes())
    setbody('registered/registered_select.py',(P/'registered_select.py').read_bytes())
    r='registered/registered_run.py'
    patch(r,'from registered_select import selection,COMPARATOR_PROVIDERS','from registered_select import selection,COMPARATOR_PROVIDERS\nimport native_comparison as comparison')
    s=body(r);a=s.index('    need(account[\'accountRef\']==route');b=s.index('    proof=',a)
    s=s[:a]+'''    public=comparison.account_binding(account); now=int(time.time())
    need(public['accountRef']==route['accountRef'] and public['provider']==route['provider'] and route['provider'] in COMPARATOR_PROVIDERS
        and canary['passed'] is True and all(canary.get(k)==route[k] for k in ('model','accountRef','provider','reasoningSettings','routeKey')),
        'registered_model_commission_changed')
    entry=comparison.shortlist_catalogue(cat,public,now,model=route['model'])
    comparison.model_effort(entry,route['provider'],route['reasoningSettings'],explicit=True)
    start=int(datetime.fromisoformat(canary['attemptStartedAt'].replace('Z','+00:00')).timestamp())
    need(-180<=now-start<=24*3600 and comparison.digest(canary['quotaBefore'])==canary['quotaBeforeSha256'],'registered_model_commission_stale')
    comparison.verify_quota(canary['quotaBefore'],comparison.route_binding(account,route,'engine',cat['profileAccountSha256']),start)
    if not route['reasoningSettings']:
        proof=canary['defaultEffortObservation']
        need(comparison.digest(proof)==canary['defaultEffortObservationSha256'],'registered_default_effort_receipt_changed')
        comparison.verify_default_effort(proof,public,route,'engine',cat,start,max_age=90)
    c={k:account[k] for k in ('id','provider','access_type','credential_file','endpoint','capabilities','enabled') if k in account}
    caps=dict(c['capabilities']);caps['nativeComparisonProfileSha256']=cat['profileAccountSha256']
    caps['modelCatalog']={'source':'subscription_client','stale':False,'fetchedAt':cat['checkedAt'],'models':[v['model'] for v in cat['models']],'entries':cat['models'],
        'catalogSha256':cat['catalogSha256'],'profileAccountSha256':cat['profileAccountSha256'],'providerAccountBound':True}
'''+s[b:];setbody(r,s)
    patch(r,"choice={'provider':'openai'","choice={'provider':route['provider']")
    patch(r,"old['provider']==new['provider']=='openai'","old['provider']==new['provider'] and old['provider'] in COMPARATOR_PROVIDERS")
    patch(r,"    need(old['accountRef']==new['accountRef'] and old['provider']==new['provider'] and old['provider'] in COMPARATOR_PROVIDERS and old['reasoningSettings']==new['reasoningSettings'],'registered_pair_account_or_effort_changed')\n    account=next(x for x in private['accounts'] if x['accountRef']==old['accountRef'])",
        """    comparison.validate_selection(evidence,sel['new'],int(time.time()))
    if 'defaultEffortBasis' in sel['new']:comparison.validate_default_commission(evidence,sel['new'],commission,int(time.time()))
    cross=sel['new'].get('comparisonKind')=='cross_provider_existing_routes'
    if cross:
        comparison.validate_cross_commission(evidence,sel['new'],commission,int(time.time()))
        private,psha=read(directory/'commission/cross-route-private.json')
        need(private['assignmentSha256']==sel['assignmentSha256'] and private['assignedRoutes']==[new] and new['routeKey']==sel['new']['candidateRouteKey'] and len(private['accounts'])==2,'registered_cross_pair_scope_changed')
    else:need(old['accountRef']==new['accountRef'] and old['provider']==new['provider'] and old['reasoningSettings']==new['reasoningSettings'],'registered_pair_account_or_effort_changed')
    accounts={r['accountRef']:next(x for x in private['accounts'] if x['accountRef']==r['accountRef']) for r in (old,new)}""")
    patch(r,"policies[arm]=policy(account,route,c,canary)","policies[arm]=policy(accounts[route['accountRef']],route,c,canary)")
    patch(r,"budget=daily_budget(arm_id,m,route,account)","budget=daily_budget(arm_id,m,route,accounts[route['accountRef']])")
    patch(r,"'operation.lock','history.sqlite.lock'","'operation.lock','history.sqlite.lock','native-quota.lock'")
    patch(r,"'quotaBlockCalls':4","'quotaBlockCalls':1")
    patch(r,"rockingest.registered-native-client-comparison.v1","rockingest.registered-native-client-comparison.v2")
    patch(r,"'rk-historical-bench-meter-daily-'","'rk-historical-bench-meter-daily-v4-'")
    patch(r,"'rk-historical-bench-daily-'","'rk-historical-bench-daily-v4-'")
    m=runtime+'operator/controlled_meter.py'
    patch(m,"rockingest.registered-native-client-comparison.v1","rockingest.registered-native-client-comparison.v2")
    patch(m," observed_at INTEGER NOT NULL, receipt TEXT NOT NULL, PRIMARY KEY(arm_id,call_count));",
        " observed_at INTEGER NOT NULL, receipt TEXT NOT NULL, observation_id INTEGER PRIMARY KEY);")
    s=body(m);a=s.index('def quota_before_reservation(');b=s.index('\ndef settle(',a)
    s=s[:a]+'''def quota_before_reservation(db,authority,permit,route,job,*,read_quota,now):
    import native_comparison as comparison
    arm=next(x for x in authority['arms'] if x['armId']==permit['armId'])
    pin=arm['budget']['modelPin']
    r.need((route['provider'],route['model'],route['connectionId'],route['settings'])==
           (pin['provider'],pin['model'],pin['connectionId'],pin['reasoningSettings']) and arm['quotaBlockCalls']==1,'controlled_quota_route_changed')
    n=db.execute('SELECT count(*) FROM calls WHERE job=?',(job,)).fetchone()[0]
    try:
        account=route['credential']
        binding=comparison.route_binding(account,route,'engine')
        receipt=read_quota(account,route,'engine',require_reserve=False)
        observed=int(time.time())
        comparison.verify_quota(receipt,binding,observed,reserve=False)
        allowed=receipt['reserveSatisfied'] and all(w['resetsAt']>observed and w['usedPercent']<arm['quotaPercentCeiling'] for w in receipt['windows'])
    except (ValueError,OSError,RuntimeError,KeyError,TypeError):
        with db:db.execute('INSERT INTO controlled_quota_checks(arm_id,call_count,observed_at,receipt) VALUES(?,?,?,?)',
            (arm['armId'],n,int(time.time()),r.canonical({'outcome':'quota_unavailable','allowed':False}).decode()))
        raise ValueError('historical_controlled_quota_unavailable') from None
    result={**receipt,'armId':arm['armId'],'callCount':n,'allowed':allowed,'ceilingPercent':arm['quotaPercentCeiling']}
    with db:db.execute('INSERT INTO controlled_quota_checks(arm_id,call_count,observed_at,receipt) VALUES(?,?,?,?)',
        (arm['armId'],n,observed,r.canonical(result).decode()))
    if not allowed:raise ValueError('historical_controlled_quota_bound')
    return result
'''+s[b:];setbody(m,s)
    patch(m,'ORDER BY call_count','ORDER BY call_count,observation_id')
    p=runtime+'operator/peer.py'
    patch(p,'    from climbing_ingest_worker.agent_catalog import openai_subscription_rate_limits','    from native_quota_live import read_bound_quota\n    import fcntl,stat')
    patch(p,'    def limited(*args,**kwargs):','    def bounded(*args,**kwargs):')
    patch(p,'read_quota=openai_subscription_rate_limits','read_quota=read_bound_quota')
    patch(p,'    runtime.call=limited','''    def limited(*args,**kwargs):
        if not shared:return bounded(*args,**kwargs)
        fd=os.open('/journal/native-quota.lock',os.O_RDONLY|os.O_NOFOLLOW)
        try:
            st=os.fstat(fd)
            replay.need(stat.S_ISREG(st.st_mode) and st.st_uid==0 and st.st_nlink==1 and st.st_size==0,'native_comparison_lock_changed')
            try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:raise runtime.Refusal(429,'historical_controlled_quota_unavailable') from None
            return bounded(*args,**kwargs)
        finally:os.close(fd)
    runtime.call=limited''')
    patch(runtime+'operator/host.py',"'paused','bootstrap.json'","'paused','bootstrap.json','native-quota.lock'")
    b=runtime+'engine/rockingest_engine/guide_engineering_broker.py'
    patch(b,"catalog.get('source')!=('subscription_client' if engineer['provider']=='openai' else 'provider_documentation')","catalog.get('source')!='subscription_client' or catalog.get('providerAccountBound') is not True or\n            catalog.get('profileAccountSha256')!=route['credential']['capabilities'].get('nativeComparisonProfileSha256')")
    patch(b,"if engineer['provider']=='openai' and (not isinstance(efforts,list) or engineer['effort'] not in efforts):","if engineer['provider'] in ('openai','anthropic') and (not isinstance(efforts,list) or engineer['effort'] not in efforts):")
    patch(b,"not isinstance(entries,list) or not 1<=len(entries)<=500):","not isinstance(entries,list) or not 1<=len(entries)<=500 or catalog.get('catalogSha256')!=wire.digest(entries)):")
    ob=runtime+'engine/rockingest_engine/guide_proposal_broker.py'
    patch(ob,"    usage = {}\n    pending = b''","    usage = {}\n    metadata=[]\n    pending = b''")
    patch(ob,"output_schema=schema,require_image_inspection=bool(images))","output_schema=schema,require_image_inspection=bool(images),client_metadata_observer=metadata.append)")
    patch(ob,"    usage.update(consumed or {})\n    return content,usage","    usage.update(consumed or {})\n    if route['provider']!='openai':usage['_nativeModelEcho']=[k for m in metadata for k in m.get('modelUsage',{})]\n    return content,usage")
    patch(ob,"    with db:\n        db.execute('UPDATE calls SET spend=?,receipt=? WHERE id=?',","    unconfirmed=route['provider']!='openai' and set(usage.get('_nativeModelEcho',[]))!={route['model']}\n    if unconfirmed:meta.update(outcome='native_model_identity_unconfirmed',dispatch='settled')\n    with db:\n        db.execute('UPDATE calls SET spend=?,receipt=? WHERE id=?',")
    patch(ob,"    return answer,meta\n","    if unconfirmed:raise NativeAttemptFailed('native_model_identity_unconfirmed',False)\n    return answer,meta\n")
    changed={}
    for name,(member,data) in members.items():
        if not name.startswith(runtime) or data is None:continue
        rel=name[len(runtime):];actual=sha(data)
        if prior.get(rel)!=actual:
            changed[rel]={'priorSha256':prior.get(rel),'newSha256':actual}
            meta['files'][rel]=actual
    meta['qualificationOverlays']={'baseRuntimeSha256':RT,'sourceCommit':source_commit,'files':changed}
    setbody('daily-runtime/runtime.json',json.dumps(meta,sort_keys=True,separators=(',',':'))+'\n')
    # The original V3 archive remains immutable. Adapt only the
    # successor's unmounted test fixture to the intentional account-bound
    # selector changes; all original checker/meter/custody tests stay.
    test='registered/test_registered.py';previous=body(test)
    start=previous.index('class Select(unittest.TestCase):')
    end=previous.index('class Checker(unittest.TestCase):',start)
    current=previous[:start]+(P/'registered_v4_select_tests.py').read_text()+'\n\n'+previous[end:]
    current=current.replace(RT,sha(members['daily-runtime/runtime.json'][1]))
    old="        with self.assertRaises(ValueError):daily_budget(S,m,{**route,'provider':'anthropic'},{**acct,'provider':'anthropic'})"
    need(current.count(old)==1,'registered_v3_budget_control_changed')
    current=current.replace(old,"        self.assertEqual(daily_budget(S,m,{**route,'provider':'anthropic','reasoningSettings':{'effort':'high'}},{**acct,'provider':'anthropic'})['maxAttempts'],25)")
    setbody(test,current)
    registration='registered/register.py'
    patch(registration,RT,sha(members['daily-runtime/runtime.json'][1]))
    patch(registration,"len(runtime_data['files'])==726","len(runtime_data['files'])==731 and runtime_data['qualificationOverlays']['baseRuntimeSha256']=='"+RT+"'")
    for f in (registration,'registered/registered_bootstrap.py'):
        patch(f,"'registered_replay.py'","'registered_replay.py','native_comparison.py'")
    for name,(member,data) in members.items():
        if data is not None and name.endswith('.py') and (name.startswith('registered/') or name[len(runtime):] in changed):
            compile(data,name,'exec')
    with output.open('xb') as raw,gzip.GzipFile(fileobj=raw,mode='wb',mtime=0,filename='') as gz,tarfile.open(fileobj=gz,mode='w|') as t:
        for n,(m,data) in sorted(members.items()):
            t.addfile(m,io.BytesIO(data) if data is not None else None)
    return {'archiveSha256':sha(output.read_bytes()),'runtimeSha256':sha(members['daily-runtime/runtime.json'][1]),'sourceCommit':source_commit,'overlays':changed,'providerCalls':0}
if __name__=='__main__':
    a=argparse.ArgumentParser(description=__doc__);a.add_argument('original',type=Path);a.add_argument('output',type=Path);a.add_argument('--source-commit',required=True);n=a.parse_args()
    repo=P.parents[1]
    for f in (*FILES,'registered_select.py','registered_v4_select_tests.py',Path(__file__).name):
        path='ops/native-clients/'+f
        raw=subprocess.check_output(['git','-C',str(repo),'show',n.source_commit+':'+path],timeout=10)
        need(raw==(P/f).read_bytes(),'registered_v4_source_commit_bytes_changed:'+f)
    print(json.dumps(build(n.original,n.output,n.source_commit),sort_keys=True))
