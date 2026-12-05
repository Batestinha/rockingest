import hashlib,importlib.util,io,json,os,subprocess,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
HERE=Path(__file__).resolve().parent
def load(name):
 s=importlib.util.spec_from_file_location(name,HERE/(name+'.py'));m=importlib.util.module_from_spec(s);s.loader.exec_module(m);return m
cold=load('automation-cold');remote=load('automation-remote-inputs')
import update
class Response(io.BytesIO):
 status=200
 def __init__(self,body):
  super().__init__(body);self.headers={'Content-Length':str(len(body)),'Last-Modified':'Wed, 21 Oct 2015 07:28:00 GMT'}
class TestCold(unittest.TestCase):
 @classmethod
 def setUpClass(cls):
  cls.raw=(HERE.parent.parent/'workers/auto_patch/Dockerfile').read_bytes()
 def test_stock_graph_and_exact_local_equivalent(self):
  phases=cold.phases(self.raw);pins=remote.artifacts(self.raw)
  self.assertEqual(len(pins),9);self.assertEqual(len(phases),20)
  self.assertEqual(phases[-1],('publish',self.raw,False))
  for n,data,is_seed in phases:
   self.assertTrue(data.split(b'\n',1)[1] in self.raw if is_seed else self.raw.startswith(data))
  derived=remote.derived(self.raw)
  self.assertEqual(len(cold.phases(derived,local=True)),11)
  self.assertEqual(derived.count(b'COPY --from=rockingest-remote-adds'),9)
  for pin in pins:
   self.assertIn(f" --chown=0:0 --chmod=0600 {pin['sha256']} {pin['destination']}".encode(),derived)
  self.assertEqual(remote.ADD.sub(b'',self.raw),b'\n'.join(l for l in derived.split(b'\n') if not l.startswith(b'COPY --from=rockingest-remote-adds')))
  with self.assertRaisesRegex(ValueError,'not_stock_kind'):
   remote.derived(self.raw.replace(b'https://huggingface.co/',b'https://untrusted.test/',1))
 def test_guarded_outputs_no_load(self):
  for name,_,seed in cold.phases(self.raw):
   tag,argv=cold.guard_argv(name,Path('/recipe'),seed,Path('/root'),Path('/attempt'),'repo:tag',Path('/source'),Path('/bundle/source.bundle'),'a'*40)
   self.assertIn('topomare-guarded',argv);self.assertNotIn('--load',argv)
   self.assertIn('--output=type=oci,tar=false,dest=/attempt/oci' if name=='publish' else '--output=type=cacheonly',argv)
   self.assertEqual(cold.growth(name),1 if seed else cold.growth(name))
  self.assertGreater(cold.growth('python-dependencies'),cold.growth('http-01'))
 def test_slow_fetch_verified_and_idempotent_pressure_resume(self):
  data=b'exact source bytes';pin={'sha256':hashlib.sha256(data).hexdigest(),'url':'https://registry.npmjs.org/npm/-/npm-12.0.2.tgz','destination':'/tmp/npm.tgz'}
  with tempfile.TemporaryDirectory() as t:
   p=Path(t);calls=[]
   def opener(*args,**kw):calls.append(1);return Response(data)
   def stop():raise ValueError('kernel_io_pressure_refused')
   with self.assertRaisesRegex(ValueError,'pressure'):remote.fetch(pin,p,stop,opener,False,uid=os.getuid())
   proof=remote.fetch(pin,p,lambda:None,opener,False,uid=os.getuid())
   self.assertEqual(proof['sha256'],pin['sha256']);self.assertEqual((p/pin['sha256']).read_bytes(),data)
   self.assertEqual(remote.fetch(pin,p,lambda:None,opener,False,uid=os.getuid()),proof)
   self.assertEqual(len(calls),1)
  with tempfile.TemporaryDirectory() as t:
   with self.assertRaisesRegex(ValueError,'checksum_invalid'):remote.fetch(pin,Path(t),lambda:None,lambda *a,**k:Response(b'not source'),False,uid=os.getuid())
 def test_oci_manifest_metadata_and_source_identity(self):
  stock=load('registry-base');commit='a'*40
  with tempfile.TemporaryDirectory() as t:
   root=Path(t);blobs=root/'blobs'/'sha256';blobs.mkdir(parents=True)
   def stored(kind,raw):
    d=stock.descriptor(kind,raw);(blobs/d['digest'][7:]).write_bytes(raw);return d
   layer=stored(stock.GZIP_LAYER[stock.OCI_MANIFEST],b'synthetic compressed bytes')
   config=stored(stock.CONFIG[stock.OCI_MANIFEST],stock.encoded({'os':'linux','architecture':'amd64','config':{'Labels':{'org.opencontainers.image.revision':commit},'WorkingDir':'/app'},'rootfs':{'diff_ids':['sha256:'+'b'*64]}}))
   manifest=stored(stock.OCI_MANIFEST,stock.encoded({'schemaVersion':2,'mediaType':stock.OCI_MANIFEST,'config':config,'layers':[layer]}))
   index=stock.encoded({'schemaVersion':2,'mediaType':stock.OCI_INDEX,'manifests':[manifest]})
   (root/'index.json').write_bytes(index);(root/'oci-layout').write_text('{"imageLayoutVersion":"1.0.0"}')
   with patch.object(cold,'secure_open',side_effect=lambda p,cap:(p.open('rb'),p.stat())):
    for target in (manifest['digest'],stock.digest(index)):
     layers,cfg,raw,manifests,_=cold.opened_layout(stock,root,target,commit)
     self.assertEqual(layers,[layer]);self.assertEqual(cfg,config);self.assertEqual(manifests[-1][0]['digest'],target)
    with self.assertRaisesRegex(ValueError,'wrong_source'):cold.opened_layout(stock,root,manifest['digest'],'c'*40)
    (blobs/config['digest'][7:]).write_bytes(b'x'*config['size'])
    with self.assertRaisesRegex(ValueError,'metadata_digest_changed'):cold.opened_layout(stock,root,manifest['digest'],commit)
 def test_dispatched_final_export_never_retries_from_output_absence(self):
  with tempfile.TemporaryDirectory() as t:
   p=Path(t);log=p/'automation-build.log'
   R=SimpleNamespace(direct=lambda q:q.read_bytes(),admission_pressure_refusal=lambda raw:raw==b'exact no dispatch')
   canceled={'returncode':130,'cancelledByGuard':True}
   log.write_bytes(b'stock client canceled, output not created')
   self.assertTrue(cold.retryable_attempt(R,'http-03',p,canceled))
   self.assertFalse(cold.retryable_attempt(R,'publish',p,canceled))
   log.write_bytes(b'exact no dispatch')
   refused={'returncode':1,'cancelledByGuard':False}
   self.assertTrue(cold.retryable_attempt(R,'publish',p,refused))
   (p/'oci').mkdir()
   self.assertFalse(cold.retryable_attempt(R,'publish',p,refused))
 def test_genuine_terminal_seed_pressure_selects_distinct_recovery(self):
  with tempfile.TemporaryDirectory() as t:
   root=Path(t);stage=root/'attempt';stage.mkdir();src=HERE.parent.parent
   source=root/'staged';(source/'workers/auto_patch').mkdir(parents=True)
   (source/'workers/auto_patch/Dockerfile').write_bytes(self.raw)
   commit='a'*40;tree='b'*40;bundle=root/'source.bundle';bundle.write_bytes(b'fixture source bundle')
   (source/'.direct-source.json').write_text(json.dumps({'commit':commit,'tree':tree}))
   stock_plan={'build':['automation']};plan_sha='c'*64;rootfs=[]
   def canon(v):return (json.dumps(v,sort_keys=True,separators=(',',':'))+'\n').encode()
   def write(p,v):
    data=v if isinstance(v,bytes) else canon(v)
    with p.open('xb') as f:f.write(data)
   def guarded(a,role,tag,argv,*,growth_gib):
    rootfs.append((tag,argv,growth_gib));write(a.root/'automation-build.log',b'stock seed stopped')
    write(a.root/'automation-build-exit.json',{'returncode':130,'cancelledByGuard':True,'maxKernelIoFullAvg10':8.1})
    raise ValueError('guarded_build_incomplete_requires_reconcile')
   class Deferred(Exception):
    pass
   def source_stage(args,argv,contracts,timeout,checkpoint):
    if 'source-stage' in argv:
     q=Path(argv[argv.index('source-stage')+1])
     return {'contract':'rockingest.automation-cold-source-receipt.v1','specSha256':hashlib.sha256(q.read_bytes()).hexdigest(),'source':str(source),'bundle':str(bundle),'bundleIdentity':cold.identity(bundle.stat()),'bundleSha256':hashlib.sha256(bundle.read_bytes()).hexdigest()}
    self.assertIn('remote-input',argv)
    request=json.loads(Path(argv[argv.index('remote-input')+1]).read_bytes())
    self.assertEqual(request['pins'],remote.artifacts(self.raw))
    return {'contract':'rockingest.native-client-automation-cold-deferred.v1','reason':'kernel_io_pressure_refused'}
   R=SimpleNamespace(git_file=lambda src,rev,n:(src/n).read_bytes(),direct=lambda p:p.read_bytes(),canonical=canon,
       write=write,write_package_marker=write,module=lambda:SimpleNamespace(pressure=lambda:None),EngineCheckpointDeferred=Deferred,
       guarded_package_child=source_stage,cmd=lambda *a:(commit+' refs/heads/main\n').encode(),role_tag=lambda *a:'repo:target',
       registry_lookup=lambda *a,**kw:None,guarded=guarded,GUARD='/guard',HOST_PROFILE='/profile')
   x={'source':{'commit':commit,'tree':tree,'nativePinsSha256':'d'*64,'stockDeploySha256':hashlib.sha256((src/'ops/direct-release/deploy.py').read_bytes()).hexdigest()}}
   args=SimpleNamespace(root=stage,plan_sha=plan_sha)
   with patch.object(cold,'secure_open',side_effect=lambda p,cap:(p.open('rb'),p.stat())),patch.object(cold,'dir_private',side_effect=lambda p:p.mkdir(exist_ok=True,parents=True)):
    with self.assertRaises(Deferred):cold.build(R,args,x,src,stock_plan)
    marker=stage/'automation-cold/remote-fallback.json'
    self.assertTrue(marker.exists());self.assertEqual(rootfs[0][2],1)
    self.assertIn('http-01',rootfs[0][0])
    with self.assertRaises(Deferred):cold.build(R,args,x,src,stock_plan)
    self.assertEqual(len(rootfs),1)
    self.assertTrue((stage/'automation-cold/remote-inputs-spec.json').exists())
 def test_updater_same_cold_checkpoint_not_legacy_or_engine(self):
  with tempfile.TemporaryDirectory() as t:
   p=Path(t);S='a'*64;source={'commit':'b'*40,'tree':'c'*40,'nativePinsSha256':'d'*64}
   plan={'source':source};plan_raw=json.dumps(plan).encode();(p/'plan.json').write_bytes(plan_raw)
   cp={'contract':'rockingest.native-client-automation-cold-checkpoint.v1','planSha256':hashlib.sha256(plan_raw).hexdigest(),'sourceCommit':source['commit'],'sourceTree':source['tree'],'pinsSha256':source['nativePinsSha256'],'recipeSha256':S}
   path=p/'automation-cold-checkpoint.json';raw=json.dumps(cp).encode();path.write_bytes(raw)
   def read(q):
    b=q.read_bytes();return json.loads(b),hashlib.sha256(b).hexdigest()
   r={'engineCheckpoint':{'path':str(path),'sha256':hashlib.sha256(raw).hexdigest()}}
   (p/'build-automation.intent.json').write_text('{}')
   with patch.object(update,'read',read):
    self.assertTrue(update.checked_engine_deferral(p,r,'build-automation'))
    self.assertEqual(update.packaging_restart_key(p),'build-automation')
    with self.assertRaisesRegex(ValueError,'checkpoint_changed'):update.checked_engine_deferral(p,r,'build-engine')
    (p/'automation-build.log').write_text('legacy')
    with self.assertRaisesRegex(ValueError,'checkpoint_changed'):update.packaging_restart_key(p)
if __name__=='__main__':unittest.main()
