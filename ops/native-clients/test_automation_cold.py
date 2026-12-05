import hashlib,importlib.util,io,json,os,subprocess,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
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
