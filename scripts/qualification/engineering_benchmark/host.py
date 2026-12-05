"""Parent-only guarded historical native benchmark host operator, one use."""
import argparse,datetime,fcntl,json,os,re,secrets,shutil,signal,stat,subprocess as sp,time
from pathlib import Path
import replay as r
import shared_meter as meter
IMAGE='sha256:1bf21e4d5ccceec9f68e77d323ba9576431631ef21853e4c03878ed0beffc994'
CLIENT='sha256:aedbacb75601976616be63c82b6c30b6d35aeb769109edb6384fa78e0c2c6146'
LEGACY='44c08bb5a232f6ea35785fae360f3e0c0d1a9b6efa73213213fb24feccf48864'
ACCOUNT=Path('/etc/topomare/rockingest/secrets/agent-connections')
HOST=Path('/srv/topomare-hot/staging')
PY='/payload/engine:/payload/workers/guide_observer/src:/payload/workers/ingestion/src:/payload/workers/web_capture/src:/payload/scripts/qualification:/app/adapters:/app/readers:/payload/operator'
def run(*a,seconds=20):return sp.check_output(list(map(str,a)),timeout=seconds,stderr=sp.DEVNULL).decode().strip()
def inspect(*ids):return json.loads(run('docker','inspect',*ids))
def pin(p,h):raw=r.safe_file(p);r.need(r.sha(raw)==h,'reviewed_pin_changed');return json.loads(raw)
def guard():
 p,b=[r.json_read(Path(x)) for x in ('/run/topomare/pressure-state.json','/run/topomare/workload-summary/background-throttle.json')]
 now=time.time()
 r.need(all(0<=now-datetime.datetime.fromisoformat(x['observedAt'].replace('Z','+00:00')).timestamp()<110 for x in (p,b)) and p['ioFullAvg10']<5 and not p['consecutiveIoSamples'] and not p['emergencyMode'] and not p['containerEngine']['stalled'] and not b['starving'] and not b['throttled'],'native_guard_closed')
 space=os.statvfs(HOST);r.need(space.f_bavail>space.f_blocks*.25,'native_storage_guard_closed')
def bind(src,dst,rw=False):return ['--mount',f'type=bind,src={src},dst={dst}'+('' if rw else ',readonly')]
def verify_broker_image(a):
 # The base's exact native account/environment provenance is still pinned.
 # A reviewed thin Git-enabled descendant must retain every layer and all
 # runtime settings (only image ID/rootfs layers may differ).
 base,=json.loads(run('docker','image','inspect',IMAGE))
 image,=json.loads(run('docker','image','inspect',a.broker_image))
 r.need(image['Id']==a.broker_image and base['Id']==IMAGE and image['Architecture']==base['Architecture']=='amd64','broker_image_pin_changed')
 if a.broker_image!=IMAGE:
  layers=base['RootFS']['Layers']
  r.need(image['RootFS']['Layers'][:len(layers)]==layers and len(image['RootFS']['Layers'])==len(layers)+1 and image['Config']==base['Config'],'broker_git_image_not_thin_identical_runtime')
 r.need(re.fullmatch('[a-f0-9]{64}',a.broker_git_sha),'broker_git_toolchain_pin_missing')
 supplied=None
 if a.broker_git_file is not None:
  path=Path('/srv/topomare-hot/staging/rk-benchmark-broker-git-20261205/git')
  r.need(a.broker_image==IMAGE and a.broker_git_file==path and path.resolve(strict=True)==path,'broker_git_bind_not_reviewed')
  st=path.lstat()
  r.need(stat.S_ISREG(st.st_mode) and st.st_uid==st.st_gid==0 and st.st_nlink==1 and not st.st_mode&0o222 and st.st_mode&0o111 and st.st_size==4082768 and
         r.sha(r.safe_file(path))=='356db14e102d68a1a37d8a1ac577dfd678d45d46e92f468bef8b7154e7bfdc60','broker_git_bind_changed')
  sup=r.sha(r.safe_file(path));supplied={'path':str(path),'sha256':sup}
 return {'baseImage':IMAGE,'brokerImage':a.broker_image,'toolchainSha256':a.broker_git_sha,'readOnlyGitSupply':supplied}
def verify(a):
 r.need(a.stage.parent==HOST and a.stage.resolve(strict=True)==a.stage and re.fullmatch('rk-historical-bench-[a-z0-9-]{6,60}',a.stage.name),'private_benchmark_stage_required')
 runtime=pin(a.stage/'runtime.json',a.runtime_sha);prepared=pin(a.stage/'prepared.json',a.prepared_sha)
 r.need(runtime['commit']==a.runtime_commit and runtime['contract']=='rockingest.historical-benchmark-runtime.v1' and prepared['providerCalls']==prepared['ownerWrites']==0,'scope_changed')
 for path,sha in runtime['files'].items():
  p=a.stage/'runtime'/path;r.need(p.resolve()==p and r.sha(r.safe_file(p))==sha,'runtime_file_changed')
 source=pin(a.stage/'source/index.json',prepared['sourceIndexSha256'])
 for e in source['entries']:
  f=a.stage/'source'/e['blobSha256'];r.need(r.sha(r.safe_file(f))==e['blobSha256'],'source_bytes_changed')
 row=pin(a.stage/'client/observation.json',prepared['clientObservationSha256'])
 if source.get('external'):
  r.need(source['externalFinding']==row['externalFinding'],'external_finding_marker_changed')
  for rel,sha in source['storeFiles'].items():
   path=a.stage/'source'/rel
   r.need(path.resolve()==path and path.is_relative_to(a.stage/'source/external-store') and r.sha(r.safe_file(path))==sha,'external_finding_store_changed')
 base=a.stage/'client/baseline.git'
 r.need(r.git(base,'for-each-ref','--format=%(refname):%(objectname)').decode()=='refs/heads/baseline:'+row['baseline'] and r.git(base,'rev-parse',row['baseline']+'^{tree}').decode()==row['baselineTree'] and not r.git(base,'remote'),'historical_base_changed')
 policy=pin(a.policy,a.policy_file_sha);task=policy['routing']['tasks']['parser_repair'];psha=r.sha(r.canonical(task))
 # Same commissioned account policy/credential paths as previously reviewed
 # native runtime; no file content is read, no ad-hoc account.
 old,=inspect(LEGACY);r.need(old['State']['Status'] in ('paused','exited') and old['Image']==IMAGE,'legacy_commissioned_mount_changed')
 allowed={Path(x['Source']) for x in old['Mounts'] if x['Type']=='bind' and x['RW'] and x['Destination']==x['Source']}
 accounts=set()
 for c in policy['connections']:
  f=Path(c['credential_file']);parent=f.parent;st=f.stat()
  r.need(c['enabled'] is True and c['access_type']=='subscription' and parent.parent==ACCOUNT and parent in allowed and f.resolve(strict=True)==f and stat.S_IMODE(st.st_mode)==0o400 and st.st_uid==st.st_gid==0,'commissioned_account_scope_changed')
  accounts.add(parent)
 r.need(0<len(accounts)<=5 and psha==a.policy_sha and 15<=a.call_seconds<=300 and 256<=a.output_tokens<=4096 and 90<=a.timeout<=1200 and (1 if a.shared_meter is not None else 2)<=a.max_attempts<=5 and 0<=a.diagnostic_turns<=a.max_attempts-2,'native_policy_or_attempt_bound')
 return runtime,prepared,row,policy,accounts
def shared_journal_mounts(stage,root):
 # Broker receives only stock journal state and read-only campaign authority.
 # The protected independent failure report and parent operation lock are
 # masked by task-owned empty, read-only nested mounts.
 allowed={'history.sqlite','history.sqlite-wal','history.sqlite-shm','history.sqlite.lock','campaign.json','independent-failures','operation.lock','paused'}
 r.need(set(x.name for x in root.iterdir())<=allowed,'shared_meter_unrelated_private_artifact')
 for name in ('campaign.json','independent-failures','operation.lock'):
  path=root/name;r.need(path.exists() and path.resolve(strict=True)==path,'shared_meter_protected_path_changed')
 mask=stage/'checker-mask';mask.mkdir(mode=0o500);lock_mask=stage/'operation-lock-mask';r.save(lock_mask,b'',0o400)
 r.need(not list(mask.iterdir()) and lock_mask.stat().st_size==0,'shared_meter_mask_not_empty')
 return [*bind(root,'/journal',True),*bind(root/'campaign.json','/journal/campaign.json'),
         *bind(mask,'/journal/independent-failures'),*bind(lock_mask,'/journal/operation.lock')]

def verify_shared_mounts(peer,stage,root):
 expected={'/journal':(str(root),True),'/journal/campaign.json':(str(root/'campaign.json'),False),
           '/journal/independent-failures':(str(stage/'checker-mask'),False),
           '/journal/operation.lock':(str(stage/'operation-lock-mask'),False)}
 actual={m['Destination']:(m['Source'],m['RW']) for m in peer['Mounts'] if m['Destination']=='/journal' or m['Destination'].startswith('/journal/')}
 r.need(actual==expected and all(m['Type']=='bind' for m in peer['Mounts'] if m['Destination'] in expected),'shared_meter_actual_mounts_changed')
 return actual

def verify_shared_inside(cid,stage,root,a):
 peer,=inspect(cid);actual=verify_shared_mounts(peer,stage,root)
 probe="""import hashlib,json,os,stat
paths=['/journal/campaign.json','/journal/independent-failures','/journal/operation.lock']
assert all(os.statvfs(p).f_flag & os.ST_RDONLY for p in paths)
assert os.listdir(paths[1])==[] and os.stat(paths[2]).st_size==0
assert not os.statvfs('/journal').f_flag & os.ST_RDONLY
with open(paths[0],'rb') as f:sha=hashlib.file_digest(f,'sha256').hexdigest()
with open('/scope/engineering.json','rb') as f:config=json.load(f)
assert config['pauseFile']=='/journal/paused' and config['state']=='/journal/history.sqlite'
print(json.dumps({'campaignSha256':sha,'checkerMaskEmpty':True,'operationLockMasked':True,'protectedMountsReadOnly':True,'stockJournalWritable':True,'pauseFile':config['pauseFile']}))
"""
 result=json.loads(run('docker','exec',cid,'python','-B','-c',probe,seconds=18))
 r.need(result['campaignSha256']==a.shared_campaign_sha,'shared_meter_inside_campaign_changed')
 r.save(stage/'shared-meter-mount-proof.json',{'mounts':{key:{'readWrite':v[1]} for key,v in actual.items()},**result})

def launch(stage,role,image,argv,created):
 guard();name=stage.name+'-'+role
 r.need(not run('docker','ps','-aq','--filter','name=^/'+name+'$'),'private_peer_name_in_use')
 common=['docker','run','-d','--name',name,'--pull=never','--label','de.topomare.task='+stage.name,'--label','de.topomare.private-role='+role,
         '--cap-drop','ALL','--security-opt','no-new-privileges','--cgroup-parent','topomare-work-light.slice','--read-only',
         '--cpu-shares','100','--pids-limit','120','--log-driver','local','--log-opt','max-size=2m','--log-opt','max-file=1','--log-opt','compress=false',
         '--env','PYTHONDONTWRITEBYTECODE=1','--env','PYTHONPATH='+PY,*bind(stage/'runtime','/payload')]
 try:cid=run(*common,*argv,'--entrypoint','timeout',image,'1500','/usr/bin/python3' if role=='client' else 'python','-Bu','/payload/operator/peer.py',role,seconds=35)
 except sp.SubprocessError:
  raw=sp.run(['docker','inspect',name],capture_output=True,timeout=8)
  if raw.returncode==0:
   p,=json.loads(raw.stdout);r.need(p['Image']==image and p['Config']['Labels']['de.topomare.task']==stage.name,'failed_creation_foreign');created[role]=p['Id']
  raise
 created[role]=cid;p,=inspect(cid);r.need(p['Id']==cid and p['Image']==image and p['Config']['Labels']['de.topomare.task']==stage.name and not p['HostConfig']['PortBindings'],'native_peer_identity')
 created[role]=cid;return cid
def socket_ready(path):
 for _ in range(40):
  guard()
  if path.exists() and stat.S_ISSOCK(path.stat().st_mode):return
  time.sleep(.5)
 raise ValueError('native_peer_socket_not_ready')
def client_exec(cid,mode,a,gate):
 command=['docker','exec',cid,'python3','-Bu','/payload/operator/replay.py',mode,'--client','/client','--gate','/payload/workers/guide_observer/engineering_gate.py','--gate-sha',gate,
          '--broker-origin','http://127.0.0.1:4118','--broker-token','/scope/broker-token','--policy-sha',a.policy_sha,'--timeout',str(a.timeout)]
 if a.profile:command+=['--access-profile','reader-source-mapping-v1']
 if a.context_mode:command+=['--context-mode',a.context_mode]
 if mode=='native':command+=['--approval','/scope/approved-request.json','--approval-sha',r.sha(r.safe_file(a.stage/'client-scope/approved-request.json'))]
 deadline=time.monotonic()+(a.timeout+30 if mode=='native' else 90)
 child=sp.Popen(command)
 try:
  while child.poll() is None:
   guard()
   if time.monotonic()>=deadline:raise TimeoutError('native_client_wait_exceeded')
   time.sleep(.5)
  if child.returncode:raise sp.CalledProcessError(child.returncode,['docker','exec','<private-benchmark-client>'])
 finally:
  if child.poll() is None:
   child.terminate()
   try:child.wait(5)
   except sp.TimeoutExpired:child.kill();child.wait(5)
def operate(a):
 guard();runtime,prepared,row,policy,accounts=verify(a);toolchain=verify_broker_image(a);stage=a.stage
 shared=None;shared_active=False;request_key=None
 if a.shared_meter is not None:
  r.need(a.shared_meter.parent==HOST and a.shared_meter.resolve(strict=True)==a.shared_meter and a.shared_meter.name.startswith('rk-historical-bench-meter-') and
     a.shared_campaign_sha is not None,'shared_meter_scope_invalid')
  shared=meter.campaign(a.shared_meter,a.shared_campaign_sha)
  r.need(shared['policySha256']==a.policy_sha,'shared_meter_policy_changed');r.need(not (a.shared_meter/'paused').exists(),'shared_meter_paused')
 elif a.context_mode is not None:
  raise ValueError('changed_profile_requires_shared_meter')
 r.need(not (stage/'started.json').exists() and not (stage/'scope').exists(),'historical_case_already_attempted')
 r.save(stage/'started.json',{'runtimeSha256':a.runtime_sha,'preparedSha256':a.prepared_sha,'at':time.time(),'providerCalls':0,**toolchain})
 for n in ('scope','client-scope','feed-socket','broker-socket','journal','permit'):
  (stage/n).mkdir(mode=0o700)
 token=secrets.token_urlsafe(48);r.save(stage/'scope/broker-token',token.encode());r.save(stage/'client-scope/broker-token',token.encode());r.save(stage/'scope/feed-token',r.safe_file(stage/'feed-token',256))
 r.save(stage/'scope/commissioned.json',policy)
 cfg={'tokenFile':'/scope/broker-token','feedOrigin':'http://127.0.0.1:4117','feedTokenFile':'/scope/feed-token','state':'/journal/history.sqlite','commissionedFile':'/scope/commissioned.json','credentialDirectory':str(ACCOUNT),'callSeconds':a.call_seconds,'outputTokens':a.output_tokens,'dailyAttempts':shared['maxCumulativeAttempts'] if shared else a.max_attempts,'gateFile':'/payload/workers/guide_observer/engineering_gate.py','gateSha256':runtime['gateSha256'],'pauseFile':'/journal/paused','policySha256':a.policy_sha}
 if a.profile:
  cfg.update(accessProfile='reader-source-mapping-v1',readRepository='/baseline-read.git',readBaseline=row['baseline'],diagnosticTurns=a.diagnostic_turns)
  shutil.copytree(stage/'client/baseline.git',stage/'baseline-read.git')
 if row.get('externalFinding'):cfg['externalFindings']=True
 r.save(stage/'scope/engineering.json',cfg)
 created={};removed={};failure=None;phase='source';dispatch=False
 def stop(*_):raise KeyboardInterrupt
 for s in (signal.SIGTERM,signal.SIGINT):signal.signal(s,stop)
 try:
  source=launch(stage,'source',IMAGE,['--network','none','--user','0:0','--cpus','.30','--memory','220m','--memory-swap','220m','--tmpfs','/tmp:rw,nosuid,nodev,size=24m',*bind(stage/'source','/case/source'),*bind(stage/'feed-token','/case/feed-token'),*bind(stage/'feed-socket','/feed',True)],created)
  socket_ready(stage/'feed-socket/feed.sock');phase='broker'
  options=['--network','bridge','--user','0:0','--cpus','.75','--memory','864m','--memory-swap','864m','--tmpfs','/tmp:rw,nosuid,nodev,size=160m','--env','GUIDE_ENGINEERING_BROKER_CONFIG_FILE=/scope/engineering.json',*[v for cap in ('CHOWN','DAC_OVERRIDE','SETGID','SETUID','KILL') for v in ('--cap-add',cap)],*bind(stage/'scope','/scope'),*bind(stage/'feed-socket','/feed'),*bind(stage/'broker-socket','/broker',True),*(shared_journal_mounts(stage,a.shared_meter) if shared else bind(stage/'journal','/journal',True))]
  if shared:options+=['--env','GUIDE_HISTORICAL_SHARED_CAMPAIGN_SHA='+a.shared_campaign_sha,*bind(stage/'permit','/permit')]
  if a.profile:options+=bind(stage/'baseline-read.git','/baseline-read.git')
  if a.broker_git_file is not None:options+=bind(a.broker_git_file,'/usr/bin/git')
  for p in sorted(accounts):options+=bind(p,p,True)
  broker=launch(stage,'broker',a.broker_image,options,created);socket_ready(stage/'broker-socket/broker.sock')
  if shared:verify_shared_inside(broker,stage,a.shared_meter,a)
  phase='client'
  client=launch(stage,'client',CLIENT,['--network','none','--user','0:0','--cpus','.30','--memory','260m','--memory-swap','260m','--tmpfs','/tmp:rw,nosuid,nodev,size=40m',*bind(stage/'client-scope','/scope'),*bind(stage/'broker-socket','/broker'),*bind(stage/'client','/client',True)],created)
  # Exact current historical feed read through stock broker's local source
  # relay before native route planning; no actual native call.
  raw=r.safe_file(stage/'client/observation.json')
  probe="""import json,sys;from pathlib import Path;from rockingest_guide_observer.__main__ import Feed
v=json.load(sys.stdin);h=v['hold'];f=Feed('http://127.0.0.1:4117',Path('/scope/feed-token'),8)
for x in v['refs']:
 b,p=f.evidence(h['sourceId'],h['editionId'],h['inventoryId'],x['itemKey'],x['evidenceId'],x['snapshot'],x['capability']);assert p['X-Evidence-Edition-Sha256']==h['originalSha256'];print(x['evidenceId'],len(b))
"""
  if not row.get('externalFinding'):sp.run(['docker','exec','-i',broker,'python3','-B','-c',probe],input=raw,check=True,timeout=40)
  phase='no_spend_plan';client_exec(client,'plan',a,runtime['gateSha256'])
  report=r.json_read(stage/'client/plan.json')
  request_key=report['requestKey']
  if shared:r.save(stage/'shared-meter-plan.json',meter.preview(a.shared_meter,shared,prepared,a.prepared_sha,row,report,a.max_attempts))
  phase='actual_broker_pre_dispatch_git'
  raw=r.safe_file(stage/'client/request.json')
  result=sp.run(['docker','exec','-i',broker,'python','-Bu','/payload/operator/broker_git_probe.py','--toolchain-sha',a.broker_git_sha],input=raw,capture_output=True,timeout=70)
  if result.returncode:
   r.save(stage/'broker-pre-dispatch-refusal.json',{'status':'refused_before_authorization','returncode':result.returncode,
        'stdoutSha256':r.sha(result.stdout),'stderrSha256':r.sha(result.stderr),'providerCalls':0})
   raise ValueError('actual_broker_git_or_source_pre_dispatch_unavailable')
  witness=json.loads(result.stdout);r.need(witness['requestKey']==report['requestKey'] and witness['providerCalls']==0 and witness['toolchainSha256']==a.broker_git_sha and witness['responseContract']==report['responseContract'],'actual_broker_pre_dispatch_binding')
  r.save(stage/'broker-pre-dispatch.json',witness)
  print(json.dumps({'status':'historical_plan_ready','requestKey':report['requestKey'],'planSha256':r.sha(r.safe_file(stage/'client/plan.json')),'nativeCalls':0,'stage':str(stage)},sort_keys=True),flush=True)
  if a.await_native:
   phase='parent_native_approval';until=time.monotonic()+240;permit=stage/'client-scope/approved-request.json'
   while not permit.is_file() and time.monotonic()<until:guard();time.sleep(2)
   p=r.json_read(permit);r.need(p['requestKey']==report['requestKey'] and p['planSha256']==r.sha(r.safe_file(stage/'client/plan.json')) and p['maxNativeAttempts']==a.max_attempts and p['expiresAt']>time.time()+a.timeout,'parent_permit_changed')
   if shared:
    r.need(not (a.shared_meter/'paused').exists(),'shared_meter_paused')
    r.need(p.get('campaignSha256')==a.shared_campaign_sha and p['expiresAt']<=shared['expiresAt'],'shared_parent_permit_changed')
    authorization=meter.admit(a.shared_meter,shared,prepared,a.prepared_sha,row,report,a.max_attempts)
    shared_active=True;r.save(stage/'shared-meter-admission.json',authorization)
    r.save(stage/'permit/approved-request.json',p)
   else:r.save(stage/'journal/approved-request.json',p)
   dispatch=True;phase='native'
   guard();client_exec(client,'native',a,runtime['gateSha256'])
 except BaseException as e:
  failure={'type':type(e).__name__,'reason':str(e) if isinstance(e,ValueError) and re.fullmatch('[a-z0-9_]+',str(e)) else None}
  raise
 finally:
  # Always remove exactly task-owned transient peers. Preserve the full
  # broker and client journal/possible candidate, never erase reservation.
  for role in ('client','broker','source'):
   if role not in created:continue
   cid=created[role]
   try:
    created[role]=cid;p,=inspect(cid);r.need(p['Id']==cid and p['Config']['Labels']['de.topomare.task']==stage.name,'cleanup_identity')
    if p['State']['Running']:run('docker','stop','-t','10',cid,seconds=18)
    run('docker','rm','-v',cid,seconds=18);removed[role]=cid
   except BaseException:pass
  closure={'phase':phase,'created':created,'removed':removed,'allPeersRemoved':created==removed,'nativeDispatchMayHaveStarted':dispatch,'ownerWrites':0,'failure':failure}
  r.save(stage/'closure.json',closure)
  if shared_active:
   result=meter.settle(a.shared_meter,request_key,stage,closure)
   r.need(result is not None,'shared_meter_closure_missing');r.save(stage/'shared-meter-readback.json',result)
def main():
 p=argparse.ArgumentParser(description=__doc__)
 for k in ('stage','policy'):p.add_argument('--'+k,type=Path,required=True)
 for k in ('runtime-sha','prepared-sha','runtime-commit','policy-file-sha','policy-sha'):p.add_argument('--'+k,required=True)
 p.add_argument('--shared-meter',type=Path);p.add_argument('--shared-campaign-sha');p.add_argument('--context-mode');p.add_argument('--broker-image',required=True);p.add_argument('--broker-git-sha',required=True);p.add_argument('--broker-git-file',type=Path);p.add_argument('--profile',action='store_true');p.add_argument('--await-native',action='store_true')
 for k,d in [('max-attempts',2),('diagnostic-turns',0),('call-seconds',180),('output-tokens',4096),('timeout',760)]:p.add_argument('--'+k,type=int,default=d)
 a=p.parse_args();r.need(os.geteuid()==0,'protected_root_operator_required')
 with open('/run/topomare/heavy-work.lock','a') as lock:
  fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
  if a.shared_meter is not None:
   r.need(a.shared_meter.parent==HOST and a.shared_meter.resolve(strict=True)==a.shared_meter and a.shared_meter.name.startswith('rk-historical-bench-meter-'),'shared_meter_scope_invalid')
   with (a.shared_meter/'operation.lock').open('ab') as meter_lock:
    fcntl.flock(meter_lock,fcntl.LOCK_EX|fcntl.LOCK_NB);operate(a)
  else:operate(a)
if __name__=='__main__':main()
