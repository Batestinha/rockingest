import datetime,fcntl,os,subprocess,sys,time
import importlib.util
import json
import pathlib
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace
here=pathlib.Path(__file__).parent
spec=importlib.util.spec_from_file_location('native_release',here/'release.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
raw=(here/'pins.json').read_bytes()
class NativeReleaseTest(unittest.TestCase):
 def setUp(self):
  self.prior={'commit':'1'*40,'tree':'2'*40,'engineReference':m.ENGINE_REPO+'@sha256:'+'3'*64,'engineImageId':'sha256:'+'4'*64,'automationReference':m.AUTOMATION_REPO+'@sha256:'+'5'*64,'engineRuntimeCommit':'6'*40}
  self.plan={'prior':self.prior,'source':{'commit':'7'*40,'tree':'8'*40,'nativePinsSha256':'a'*64,'versions':{'codex':'9.1.2','claude':'8.1.2','gemini':'7.1.2','grok':'6.1.2'}}}
  m.set_runtime(self.plan)
 def test_manifest_is_not_fixed_to_today_versions_or_base(self):
  x=json.loads(raw);x['providers'][0]['version']='99.4.2'
  self.assertEqual(m.parse_pins(json.dumps(x).encode())['providers'][0]['version'],'99.4.2')
  x['providers'][0]['roles']=['engine']
  with self.assertRaises(ValueError):m.parse_pins(json.dumps(x).encode())
  self.assertEqual(m.BASE_REF,self.prior['engineReference'])
  self.assertEqual(m.PREFIX,'/opt/rockingest-native-clients-'+'a'*16)
 def test_stock_exact_pins_only_scope(self):
  def g(src,*args):
   if args[:2]==('diff','--name-status'):return ('M\t'+m.PINS+'\n').encode()
   if args[0]=='rev-parse':return (self.prior['tree']+'\n').encode()
   if args[0]=='merge-base':return b''
   raise AssertionError(args)
  with patch.object(m,'git',side_effect=g),patch.object(m,'git_file',return_value=(m.PINS+' '+m.INSTALLER).encode()):
   self.assertEqual(m.changes(here,'7'*40),[m.PINS])
  with patch.object(m,'git',return_value=b'M\tengine/rockingest_engine/db.py\n'):
   with self.assertRaisesRegex(ValueError,'unrelated_or_unmapped'):m.changes(here,'7'*40)
 def test_ops_only_active_source_transition(self):
  def g(src,*args):
   return b'' if args[0]=='merge-base' else b'ops/native-clients/release.py\nops/direct-release/deploy.py\ndocs/DIRECT_RELEASES.md\n'
  with patch.object(m,'git',side_effect=g):
   self.assertEqual(len(m.immutable_runtime_lineage(here,'1'*40,'2'*40)),3)
  for bad in (b'ops/native-clients/pins.json\n',b'engine/rockingest_engine/db.py\n',b'workers/auto_patch/Dockerfile\n'):
   with patch.object(m,'git',side_effect=lambda src,*a:b'' if a[0]=='merge-base' else bad):
    with self.assertRaises(ValueError):m.immutable_runtime_lineage(here,'1'*40,'2'*40)
 def test_dynamic_engine_descriptor_and_preserved_config(self):
  with patch.object(m,'git_file',return_value=(here.parent.parent/'engine/Dockerfile').read_bytes()):
   x=m.engine_dockerfile(here,self.plan['source']).decode()
  self.assertNotIn(self.prior['engineReference'],x);self.assertIn('FROM node@'+m.NODE_TOOLCHAIN,x)
  self.assertIn('install.mjs engine '+m.PREFIX,x)
  self.assertNotIn('COPY ',x)
  self.assertEqual(x.count('\nRUN '),1)
  for n in m.VERSIONS:self.assertIn(m.PREFIX+'/bin/'+n+' /usr/local/bin/'+n,x)
  a={'RootFS':{'Layers':['prior']},'Config':{'Env':['PATH=x','ROCKINGEST_ENGINE_REVISION=old'],'Labels':{'old':'old'},'User':'62005','Cmd':['python']}}
  b={'RootFS':{'Layers':['prior','new']},'Config':{'Env':['PATH=x','ROCKINGEST_ENGINE_REVISION='+'7'*40],'Labels':{**a['Config']['Labels'],**m.engine_labels(self.plan)},'User':'62005','Cmd':['python']}}
  m.verify_engine_config(a,b,self.plan)
  b['Config']['User']='0'
  with self.assertRaises(ValueError):m.verify_engine_config(a,b,self.plan)
 def test_publication_reconcile_immutable_exact(self):
  with tempfile.TemporaryDirectory() as root:
   p=pathlib.Path(root);e=p/'automation-publish-intent.json';tag=m.role_tag('automation',self.plan['source']['commit'])
   i={'Id':'sha256:'+'d'*64};stock={'stock':'exact'};ref=m.AUTOMATION_REPO+'@sha256:'+'e'*64
   e.write_bytes(m.canonical({'tag':tag,'imageId':i['Id'],'stockPlan':stock}))
   with patch.object(m,'module',return_value=SimpleNamespace(pressure=lambda:None)),patch.object(m,'direct',side_effect=lambda p:p.read_bytes()),patch.object(m,'registry_ref',return_value=ref),patch.object(m,'cmd',return_value=b'') as command,patch.object(m,'guarded_pull',return_value={'Id':i['Id'],'RepoDigests':[ref]}) as pull:
    self.assertEqual(m.automation_publish(SimpleNamespace(root=p),self.plan,i,stock),ref)
    pull.assert_called_once_with('automation',ref);command.assert_not_called()
    self.assertFalse(any('push' in a.args for a in command.call_args_list))
   (p/'automation-registry-publish.json').unlink()
   with patch.object(m,'module',return_value=SimpleNamespace(pressure=lambda:None)),patch.object(m,'direct',side_effect=lambda p:p.read_bytes()),patch.object(m,'registry_ref',return_value=ref),patch.object(m,'cmd',return_value=b''),patch.object(m,'guarded_pull',return_value={'Id':'other','RepoDigests':[ref]}):
    with self.assertRaisesRegex(ValueError,'not_exact'):m.automation_publish(SimpleNamespace(root=p),self.plan,i,stock)
 def route(self):
  q={'roles':{r:{'imageId':'sha256:'+c*64,'reference':r+'@sha256:'+c*64} for r,c in [('engine','a'),('automation','b')]}}
  now=datetime.datetime.now(datetime.timezone.utc)
  base={'routeKey':'openai subscription','accountRef':'account1','provider':'openai','model':'actual','reasoningSettings':{'effort':'high'},'tasks':['topo'],'roles':['engine','automation']}
  xai={**base,'routeKey':'xai subscription','accountRef':'account2','provider':'xai','model':'grok','roles':['engine']}
  def row(b,r):
   return {**b,'attemptId':r+b['accountRef'],'nativeResponseSha256':'a'*64,'imageSha256':'b'*64,'schemaSha256':'c'*64,'checkedAt':now.isoformat(),'passed':True}
  def catalog(b):
   return {'accountRef':b['accountRef'],'provider':b['provider'],'catalogSha256':'d'*64,'checkedAt':now.isoformat(),'models':[b['model']]}
  routes={'engine':[base,xai],'automation':[base]}
  a={'contract':'rockingest.native-client-route-qualification.v1','planSha256':'p','qualificationSha256':'q','passed':True,'assignmentSha256':'e'*64,'settingsRevision':'1','paidApiModelCalls':0,'productionWrites':0,'providerCalls':3,'assignedRoutes':[base,xai],'roles':{r:{**q['roles'][r],'routes':[row(b,r) for b in rows],'catalogs':[catalog(b) for b in rows]} for r,rows in routes.items()}}
  return a,q,now
 def test_current_assignment_route_and_wrong_roles_model_or_charge(self):
  a,q,now=self.route();m.validate_route_evidence(a,'p','q',q,now)
  for mut in range(5):
   b=json.loads(json.dumps(a))
   if mut==0:b['roles']['engine']['routes'][0]['reasoningSettings']['effort']='low'
   if mut==1:b['roles']['engine']['routes'].pop()
   if mut==2:b['roles']['automation']['reference']='wrong'
   if mut==3:b['paidApiModelCalls']=1
   if mut==4:b['roles']['automation']['routes'][0]['attemptId']=b['roles']['engine']['routes'][0]['attemptId']
   with self.assertRaises(ValueError):m.validate_route_evidence(b,'p','q',q,now)
 def test_stronger_scope_is_same_actual_account_provider_and_reasoning(self):
  a={'accountRef':'a','provider':'openai','reasoningSettings':{'effort':'high'},'model':'old'}
  self.assertTrue(m.same_model_route_scope(a,{**a,'model':'new'}))
  for change in ({'accountRef':'b'},{'provider':'anthropic'},{'reasoningSettings':{'effort':'low'}},{'model':'old'}):
   self.assertFalse(m.same_model_route_scope(a,{**a,'model':'new',**change}))
 def test_preserving_current_does_not_require_or_claim_benchmark(self):
  b={'contract':'rockingest.native-client-benchmark-qualification.v1','planSha256':'p','qualificationSha256':'q','routeEvidenceSha256':'r','passed':True,'assignmentDecision':'preserve_current'}
  m.validate_benchmark_evidence(b,'r','p','q',{})
  b['assignmentDecision']='assign_stronger'
  with self.assertRaises(ValueError):m.validate_benchmark_evidence(b,'r','p','q',{})
 def test_stronger_paired_case_preserves_every_prior_check(self):
  def arm(replay,passed,held):
   return {'contract':'rockingest.native-client-independent-case-check.v1','case':'catalog-photo','caseSha256':'a'*64,'complete':True,'checkPassed':True,'independent':True,'newFailures':0,'replaySha256':replay*64,'checkerSha256':'c'*64,'inputSha256':'d'*64,'scopeSha256':'e'*64,'score':len(passed),'maximum':2,'passedChecks':passed,'failedChecks':[],'heldChecks':held}
  r={'case':'catalog-photo','caseSha256':'a'*64,'old':arm('1',['a'],['b']),'new':arm('2',['a','b'],[]),'notRegressed':True}
  r['old']['newFailures']=1;m.checked_pair(r)
  for key in ('held','input','replay','oldpass','newfail'):
   x=json.loads(json.dumps(r))
   if key=='held':x['new']['passedChecks']=['b'];x['new']['heldChecks']=['a'];x['new']['score']=1
   if key=='input':x['new']['inputSha256']='f'*64
   if key=='replay':x['new']['replaySha256']=x['old']['replaySha256']
   if key=='oldpass':x['old']['checkPassed']=False
   if key=='newfail':x['new']['newFailures']=1
   with self.assertRaises(ValueError):m.checked_pair(x)
 def test_signed_wabp_only_rebase_preserves_actual_reader_scope(self):
  original={'live':{'schema':75,'services':{'engine':'id'}},'automationReference':'old','signedReaders':{'observedSignedSetSha256':'a'*64,'roles':{'rockdb-api':{'imageId':'same','containerId':'old-id'}},'toolSha256':{'release-manager':'same'},'relevantSignedServicesSha256':{'rockdb':'same','rockdev':'same'}}}
  next_set=json.loads(json.dumps(original));next_set['signedReaders']['observedSignedSetSha256']='b'*64;next_set['signedReaders']['roles']['rockdb-api']['containerId']='new-healthy-id'
  self.assertTrue(m.same_baseline(original,next_set))
  for mutation in ('roles','toolSha256','relevantSignedServicesSha256'):
   altered=json.loads(json.dumps(next_set));altered['signedReaders'][mutation]={'changed':{'imageId':'not same'}} if mutation=='roles' else {'changed':'not same'}
   self.assertFalse(m.same_baseline(original,altered))
 def test_release_transition_receipt_replay_not_overwritten(self):
  import contextlib,io
  with tempfile.TemporaryDirectory() as directory:
   root=pathlib.Path(directory);args=SimpleNamespace(root=root,plan_sha='p',qualify_sha='q',approval_sha='a')
   old={'live':{'schema':{},'retired':[],'services':{r:{'imageId':'old'} for r in ('engine','database','archive','api','web','gateway')}},'signedReaders':{'roles':{},'toolSha256':{},'relevantSignedServicesSha256':{}}}
   after=json.loads(json.dumps(old));after['live']['services']['engine']['imageId']='new'
   with contextlib.redirect_stdout(io.StringIO()),patch.object(m,'direct',side_effect=lambda p:p.read_bytes()):
    m.write_transition(args,'active',old,after,'stock',False)
    saved=(root/'active.json').read_bytes()
    m.write_transition(args,'active',old,after,'stock',True)
    self.assertEqual((root/'active.json').read_bytes(),saved)
    with self.assertRaises(ValueError):m.write_transition(args,'active',old,after,'other',True)
 def test_actual_isolation_binds_package_bytes_and_all_checks(self):
  q={'roles':{}};r={'contract':'rockingest.native-client-isolation-qualification.v1','planSha256':'p','qualificationSha256':'q','network':'none','productionCredentialsMounted':False,'providerCalls':0,'passed':True,'roles':{}}
  for role,c in (('engine','a'),('automation','b')):
   pk={n:{'version':v,'sha256':c*64} for n,v in m.declared_versions(role).items()}
   runtime={p:'d'*64 for p in m.isolation_runtime_paths(role)};runtime_sha=m.sha(json.dumps(runtime,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode())
   q['roles'][role]={'imageId':'sha256:'+c*64,'reference':role+'@sha256:'+c*64,'buildReceipt':{'providerPackages':pk}}
   checks={name:{'passed':True} for name in m.ISOLATION_CHECKS}
   checks['provider_refresh_identity_bound']['providers']={n:True for n in (('anthropic','google','xai') if role=='engine' else ('anthropic','google'))}
   r['roles'][role]={'contract':'rockingest.native-client-isolation-role.v1','imageId':q['roles'][role]['imageId'],'reference':q['roles'][role]['reference'],'sourceSha256':'c'*64,'runtimeSha256':runtime_sha,'runtimeFiles':runtime,'passed':True,'checks':checks,'clients':{n:{'version':v['version'],'executableSha256':v['sha256']} for n,v in pk.items()}}
  m.validate_isolation(r,'p','q',q,'c'*64)
  for mutation in ('package','provider','check','network','runtime'):
   x=json.loads(json.dumps(r))
   if mutation=='package':x['roles']['engine']['clients']['codex']['executableSha256']='e'*64
   if mutation=='provider':x['roles']['engine']['checks']['provider_refresh_identity_bound']['providers'].pop('xai')
   if mutation=='check':x['roles']['automation']['checks'].pop('real_child_uid_reaped')
   if mutation=='network':x['productionCredentialsMounted']=True
   if mutation=='runtime':x['roles']['engine']['runtimeFiles']['engine/rockingest_engine/subscription_client.py']='e'*64
   with self.assertRaises(ValueError):m.validate_isolation(x,'p','q',q,'c'*64)
 def test_guarded_pull_exact_local_no_duplicate_network_copy(self):
  ref=m.ENGINE_REPO+'@sha256:'+'a'*64;x={'Id':'sha256:'+'b'*64,'RepoDigests':[ref]}
  with patch.object(m,'module',return_value=SimpleNamespace(pressure=lambda:None)),patch.object(m,'maybe_image',return_value=x),patch.object(m,'monitor_guarded_pull') as run:
   self.assertEqual(m.guarded_pull('engine',ref),x);run.assert_not_called()
  with patch.object(m,'module',return_value=SimpleNamespace(pressure=lambda:None)),patch.object(m,'maybe_image',return_value=None),patch.object(m,'image',return_value=x),patch.object(m,'monitor_guarded_pull') as run:
   self.assertEqual(m.guarded_pull('engine',ref),x);run.assert_called_once_with('engine',ref)
 def test_monitored_pull_stops_only_exact_owned_cli_on_inflight_pressure(self):
  ref=m.ENGINE_REPO+'@sha256:'+'a'*64;state={'closed':False}
  child=SimpleNamespace(pid=100,returncode=None)
  child.poll=lambda:child.returncode
  def pressure(running=False):
   if running:raise ValueError('kernel_io_pressure_refused')
  def stop(guard,argv):
   self.assertIs(guard,child);self.assertEqual(argv,['docker','pull','--platform','linux/amd64',ref])
   child.returncode=130;return True
  with patch.object(m,'module',return_value=SimpleNamespace(pressure=pressure)),patch.object(m,'inherited_heavy_fd',return_value=9),patch.object(m.sp,'Popen',return_value=child) as spawn,patch.object(m,'interrupt_owned_pull',side_effect=stop) as cancel,patch.object(m.time,'sleep'):
   with self.assertRaisesRegex(ValueError,'kernel_io_pressure_refused'):m.monitor_guarded_pull('engine',ref)
   args=spawn.call_args.args[0];self.assertEqual(args[0],m.GUARD)
   self.assertEqual(args[-5:],['docker','pull','--platform','linux/amd64',ref])
   self.assertEqual(spawn.call_args.kwargs['pass_fds'],(9,));cancel.assert_called_once()
 def test_pull_process_identity_requires_exact_immutable_arguments_and_executable(self):
  ref=m.ENGINE_REPO+'@sha256:'+'a'*64;argv=['docker','pull','--platform','linux/amd64',ref]
  stat='123 (docker) '+' '.join(['S']+['0']*18+['917'])
  binary=pathlib.Path('/usr/bin/docker')
  with patch.object(m.Path,'read_bytes',return_value=('\0'.join(argv)+'\0').encode()),patch.object(m.Path,'read_text',return_value=stat),patch.object(m.Path,'resolve',return_value=binary):
   self.assertEqual(m.pull_child_identity(123,argv),'917')
   self.assertIsNone(m.pull_child_identity(123,[*argv[:-1],m.ENGINE_REPO+'@sha256:'+'b'*64]))
  with patch.object(m.Path,'read_bytes',return_value=('\0'.join(argv)+'\0').encode()),patch.object(m.Path,'read_text',return_value=stat),patch.object(m.Path,'resolve',side_effect=[pathlib.Path('/usr/bin/dockerd'),binary]):
   self.assertIsNone(m.pull_child_identity(123,argv))
 def test_pull_interrupt_rechecks_pid_and_never_signals_foreign_or_reused_child(self):
  ref=m.ENGINE_REPO+'@sha256:'+'a'*64;argv=['docker','pull','--platform','linux/amd64',ref]
  guard=SimpleNamespace(pid=100,poll=lambda:None)
  with patch.object(m,'descendants',return_value={101,102}),patch.object(m,'pull_child_identity',side_effect=lambda p,a:'start' if p==101 else None),patch.object(m.os,'pidfd_open',return_value=9) as openfd,patch.object(m.os,'close') as closed,patch.object(m.signal,'pidfd_send_signal') as send:
   self.assertTrue(m.interrupt_owned_pull(guard,argv));openfd.assert_called_once_with(101);send.assert_called_once_with(9,m.signal.SIGINT);closed.assert_called_once_with(9)
  with patch.object(m,'descendants',return_value={101}),patch.object(m,'pull_child_identity',side_effect=['old','reused']),patch.object(m.os,'pidfd_open',return_value=9),patch.object(m.os,'close'),patch.object(m.signal,'pidfd_send_signal') as send:
   self.assertFalse(m.interrupt_owned_pull(guard,argv));send.assert_not_called()
  with patch.object(m,'descendants',return_value={101,102}),patch.object(m,'pull_child_identity',return_value='start'),patch.object(m.os,'pidfd_open') as openfd:
   self.assertFalse(m.interrupt_owned_pull(guard,argv));openfd.assert_not_called()
 def test_unresolved_guard_retains_exact_child_and_never_claims_cancel(self):
  ref=m.ENGINE_REPO+'@sha256:'+'a'*64;child=SimpleNamespace(pid=100,poll=lambda:None)
  def pressure(running=False):
   if running:raise ValueError('wabp_refused')
  with patch.object(m,'module',return_value=SimpleNamespace(pressure=pressure)),patch.object(m,'inherited_heavy_fd',return_value=9),patch.object(m.sp,'Popen',return_value=child),patch.object(m,'interrupt_owned_pull',return_value=False),patch.object(m.time,'sleep'),patch.object(m,'_PENDING_GUARDS',[]) as retained:
   with self.assertRaisesRegex(RuntimeError,'pending_leave_lease'):m.monitor_guarded_pull('engine',ref,settle=0)
   self.assertEqual(retained,[child])
 def test_probe_compile(self):compile(m.PROBE,'<offline-probe>','exec')
 def test_inherited_lock_is_exact_exclusive_and_survives_parent_close(self):
  with tempfile.TemporaryDirectory() as directory:
   lock=pathlib.Path(directory)/'heavy.lock';lock.touch();other=pathlib.Path(directory)/'wrong.lock';other.touch()
   fd=os.open(lock,os.O_WRONLY);wrong=os.open(other,os.O_WRONLY);nextfd=os.open(lock,os.O_WRONLY)
   try:
    with patch.dict(os.environ,{m.HEAVY_FD_ENV:str(fd)}):
     with self.assertRaisesRegex(ValueError,'not_exclusively_locked'):m.inherited_heavy_fd(required=True,lock_path=lock,expected_uid=os.getuid())
     fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
     self.assertEqual(m.inherited_heavy_fd(required=True,lock_path=lock,expected_uid=os.getuid()),fd)
     with self.assertRaisesRegex(ValueError,'wrong_file'):m.inherited_heavy_fd(required=True,lock_path=other,expected_uid=os.getuid())
     with patch.object(m,'inherited_heavy_fd',return_value=fd):
      child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(.5)'],**m.guarded_inheritance())
     os.close(fd);fd=None
     with self.assertRaises(BlockingIOError):fcntl.flock(nextfd,fcntl.LOCK_EX|fcntl.LOCK_NB)
     child.wait(timeout=3);fcntl.flock(nextfd,fcntl.LOCK_EX|fcntl.LOCK_NB)
    with patch.dict(os.environ,{m.HEAVY_FD_ENV:str(wrong)}):
     with self.assertRaisesRegex(ValueError,'wrong_file'):m.inherited_heavy_fd(required=True,lock_path=lock,expected_uid=os.getuid())
   finally:
    for i in (fd,wrong,nextfd):
     if i is not None:os.close(i)
 def test_guard_timeout_leaves_inherited_lock_held_until_exact_child_finishes(self):
  with tempfile.TemporaryDirectory() as directory:
   lock=pathlib.Path(directory)/'heavy.lock';lock.touch()
   fd=os.open(lock,os.O_WRONLY);other=os.open(lock,os.O_WRONLY);fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
   original=m.inherited_heavy_fd
   with patch.dict(os.environ,{m.HEAVY_FD_ENV:str(fd)}),patch.object(m,'GUARD',sys.executable),patch.object(m,'inherited_heavy_fd',side_effect=lambda:original(lock_path=lock,expected_uid=os.getuid())):
    with self.assertRaisesRegex(RuntimeError,'guarded_build_cancel_is_pending_leave_lease'):
     m.cmd(sys.executable,'-c','import time; time.sleep(.5)',timeout=.05)
   os.close(fd)
   try:
    with self.assertRaises(BlockingIOError):fcntl.flock(other,fcntl.LOCK_EX|fcntl.LOCK_NB)
    deadline=time.monotonic()+3
    while True:
     try:fcntl.flock(other,fcntl.LOCK_EX|fcntl.LOCK_NB);break
     except BlockingIOError:
      if time.monotonic()>deadline:self.fail('guard child did not release retained lock')
      time.sleep(.05)
   finally:
    os.close(other)
    for child in m._PENDING_GUARDS:child.wait(timeout=3)
    m._PENDING_GUARDS.clear()
 def test_activation_contended_lock_is_pre_dispatch_only(self):
  with tempfile.TemporaryDirectory() as directory:
   root=pathlib.Path(directory);lock=root/'heavy.lock';lock.touch()
   fd=os.open(lock,os.O_WRONLY);fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
   a=SimpleNamespace(root=root,qualify_sha='q',plan_sha='p',approval=root/'approval.json',approval_sha='a')
   q={'contract':'rockingest.native-client-packaging-qualification.v1','planSha256':'p'}
   try:
    with patch.object(m,'HEAVY_LOCK',lock),patch.object(m,'plan_open',return_value=({},root)),patch.object(m,'pinned',return_value=q),patch.object(m,'read_intent',return_value=None),patch.object(m,'approve'),patch.object(m,'module') as runtime:
     with self.assertRaisesRegex(m.HeavyLaneDeferred,'heavy_work_lane_busy'):m.activate(a)
     runtime.return_value.pressure.assert_not_called()
     self.assertFalse((root/'active-intent.json').exists())
   finally:os.close(fd)
if __name__=='__main__':unittest.main()
