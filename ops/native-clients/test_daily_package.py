import base64,copy,hashlib,importlib.util,io,json,os,tarfile,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('pack',HERE/'daily-package.py');P=importlib.util.module_from_spec(s);s.loader.exec_module(P)
R=P.R
pins=json.loads((HERE/'pins.json').read_bytes())
class Response(io.BytesIO):
    status=200
    def __init__(self,b,url):super().__init__(b);self.url=url;self.headers={'Content-Length':str(len(b))}
    def geturl(self):return self.url
class Tests(unittest.TestCase):
    def test_real_official_roster(self):
        roster=P.units(pins);self.assertGreater(len(roster),4)
        self.assertEqual(len(roster),len({x['shasum'] for x in roster}))
        self.assertTrue(all(x['tarball'].startswith('https://registry.npmjs.org/') for x in roster))
        wrong=copy.deepcopy(pins);wrong['providers'][0]['tarball']='https://example.org/a'
        with self.assertRaisesRegex(ValueError,'official_pin_invalid'):P.units(wrong)
    def test_unit_derivative_preserves_ordinary_installer_and_refuses_stale_anchor(self):
        old=(HERE/'install.mjs').read_bytes();new=P.U.derive(old)
        self.assertNotEqual(old,new);self.assertIn(b'unitProvider===null',new)
        self.assertIn(b'native_client_command_failed:',new)
        self.assertIn(b"verify?verifyRuntime:install",new)
        self.assertNotIn(b'unitProvider',old)
        with self.assertRaisesRegex(ValueError,'anchor_changed'):P.U.derive(b'other source')
    def test_hash_checked_archive_retained_across_pressure(self):
        data=b'official fixture';url='https://registry.npmjs.org/@x/y/-/y-1.0.0.tgz'
        pin={'package':'@x/y','version':'1.0.0','tarball':url,'shasum':hashlib.sha1(data).hexdigest(),'integrity':'sha512-'+base64.b64encode(hashlib.sha512(data).digest()).decode(),'unpackedBytes':len(data)}
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            # Local tests run unprivileged; only this root check is adapted.
            with patch.object(R,'direct',side_effect=lambda p,**kw:Path(p).read_bytes()),patch.object(R,'write',side_effect=lambda p,b:Path(p).write_bytes(b)),patch.object(P,'stat',P.stat):
                count=[0]
                def cut():
                    count[0]+=1
                    if count[0]==2:raise ValueError('daily_package_pressure')
                with self.assertRaisesRegex(ValueError,'pressure'):
                    P.fetch(pin,root,cut,lambda req,timeout:Response(data,url),pace=False)
                self.assertEqual(list(root.iterdir()),[])
                proof=P.fetch(pin,root,lambda:None,lambda req,timeout:Response(data,url),pace=False)
                self.assertEqual(proof['sha256'],P.sha(data));self.assertTrue((root/(pin['shasum']+'.json')).exists())
                pin2={**pin,'integrity':'sha512-'+base64.b64encode(b'x'*64).decode()}
                with self.assertRaises(ValueError):P.fetch(pin2,root,lambda:None,lambda *a,**kw:self.fail('network replay'),pace=False)
    def test_concatenated_gzip_frames_are_one_tar_not_multiple_archives(self):
        def frame(name,raw):
            b=io.BytesIO();w=P.FrameWriter(b,lambda:None,False)
            w.member(P.entry(name,tarfile.REGTYPE,0o644,raw=raw),io.BytesIO(raw));w.close()
            return b.getvalue(),w.n
        a,an=frame('a',b'first');b,bn=frame('b',b'second')
        import gzip
        raw=a+b+gzip.compress(b'\0'*1024,mtime=0)
        with tarfile.open(fileobj=io.BytesIO(raw),mode='r:gz') as tf:
            self.assertEqual(tf.getnames(),['a','b']);self.assertEqual(tf.extractfile('b').read(),b'second')
        self.assertEqual(len(gzip.decompress(raw)),an+bn+1024)
    def test_old_compatible_automation_recipe_is_registry_base_not_full(self):
        base=R.AUTOMATION_REPO+'@sha256:'+'a'*64;raw=R.automation_thin_dockerfile(base,'b'*40).decode()
        self.assertTrue(raw.startswith('FROM '+base+'\n'));self.assertIn('git reset --hard FETCH_HEAD',raw)
        self.assertIn('ROCKINGEST_NATIVE_TARBALL_DIR=/native-tarballs',raw)
        self.assertIn('auto_patch /usr/local /app/native-client-pins.json',raw)
        self.assertNotIn('apt-get',raw);self.assertNotIn('npm ci',raw)
        self.assertNotIn('@xai-official',raw)
        with self.assertRaises(ValueError):R.automation_thin_dockerfile('other:latest','b'*40)
    def test_stock_guard_refusal_is_not_child_failure(self):
        raw=json.dumps({'schemaVersion':'topomare.build-admission.v1','admitted':False,'pressure':{'admitted':False}}).encode()
        self.assertTrue(R.admission_pressure_refusal(raw))
        self.assertFalse(R.admission_pressure_refusal(raw+b'\nchild dispatched'))
        self.assertFalse(R.admission_pressure_refusal(json.dumps({'schemaVersion':'topomare.build-admission.v1','admitted':False,'pressure':{'admitted':True}}).encode()))
    def test_older_automation_runtime_changes_never_relabelled(self):
        rev='a'*40;commit='b'*40
        x={'rollbackAutomation':{'mode':'immutable_prior_role','runnableImageProven':True,'sourceRevision':rev,'reference':R.AUTOMATION_REPO+'@sha256:'+'c'*64,'imageId':'sha256:'+'d'*64},'source':{'commit':commit}}
        recipe=b'RUN node install.mjs auto_patch /usr/local /app/native-client-pins.json && git reset --hard FETCH_HEAD'
        image={'Id':x['rollbackAutomation']['imageId'],'RepoDigests':[x['rollbackAutomation']['reference']],'Config':{'Labels':{'org.opencontainers.image.revision':rev},'WorkingDir':'/app','User':'0:0'}}
        with patch.object(R,'git',side_effect=[b'',b'ops/native-clients/pins.json\n']),patch.object(R,'git_file',return_value=recipe),patch.object(R,'image',return_value=image):
            self.assertEqual(R.compatible_automation_base(None,x,Path('/unused'))[1],image)
        with patch.object(R,'git',side_effect=[b'',b'workers/ingestion/src/climbing_ingest_worker/auto_patch.py\n']),patch.object(R,'image') as inspect:
            self.assertIsNone(R.compatible_automation_base(None,x,Path('/unused')));inspect.assert_not_called()
    def test_fresh_dispatch_uses_official_units_legacy_stays_distinct(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);a=SimpleNamespace(root=root)
            with patch.object(R,'official_engine_build',return_value='official') as new,patch.object(R,'legacy_stream_engine_build',return_value='legacy') as old:
                self.assertEqual(R.engine_build(a,{},None),'official');old.assert_not_called()
                (root/'engine-cache-seed.json').write_text('{}')
                self.assertEqual(R.engine_build(a,{},None),'legacy');self.assertEqual(new.call_count,1)

class FullPayload(unittest.TestCase):
    def test_complete_four_provider_framed_payload_stock_verifier_and_checkpoint(self):
        raw=(HERE/'pins.json').read_bytes();pinsha=P.sha(raw);installer=(HERE/'install.mjs').read_bytes();inst=P.sha(installer)
        spec={'planSha256':'a'*64,'sourceCommit':'b'*40,'pinsSha256':pinsha,'installerSha256':inst,'unitInstallerSha256':'c'*64,'prefix':'/opt/rockingest-native-clients-'+pinsha[:16],'sourcePath':str(HERE.parent.parent)}
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);store=root/'store';store.mkdir()
            def local_unit(spec,role,pv,stage,store,admit):
                p=next(r for r in pins['providers'] if r['provider']==pv);data=stage/'files';rel='lib/node_modules/'+p['package']+'/'+p['bin'];binary=('test '+p['command']).encode()
                if not data.exists():
                    (data/rel).parent.mkdir(parents=True);(data/rel).write_bytes(binary);(data/'bin').mkdir();(data/'bin'/p['command']).symlink_to('../'+rel)
                    (stage/'unit-closure.json').write_text('fixture independent closure')
                v={**{k:p[k] for k in ('provider','package','version','command')},'declaredBin':p['bin'],'actualBin':rel,'executableSha256':P.sha(binary)}
                return {'provider':v}
            def local_frame(stage,p,admit):return original(stage,p,admit,uid=os.getuid())
            original=P.make_provider_frame
            def direct(p,**kw):return Path(p).read_bytes()
            def localdir(p):p.mkdir(mode=0o700,exist_ok=True)
            def gitfile(src,commit,p):return raw if p==R.PINS else installer
            # Final stock verifier remains actual/unmodified; only the
            # installed binaries in fixture units and local uid are synthetic.
            with patch.object(P.R,'direct',side_effect=direct),patch.object(P.R,'write',side_effect=lambda p,b:Path(p).write_bytes(b)),patch.object(P.R,'git_file',side_effect=gitfile),patch.object(P,'safe_dir',side_effect=localdir),patch.object(P,'unit_action',side_effect=local_unit) as install,patch.object(P,'make_provider_frame',side_effect=local_frame),patch.object(P.time,'sleep',return_value=None):
                verify=P.N.verify_layer
                with patch.object(P.N,'verify_layer',side_effect=ValueError('daily_package_pressure')):
                    with self.assertRaisesRegex(ValueError,'pressure'):P.final_engine(root,spec,pins,store,lambda:None,uid=os.getuid())
                self.assertTrue((root/'assembled.json').exists());self.assertFalse((root/'payload.json').exists())
                previous=(root/'assembled.json').read_bytes()
                with patch.object(P.N,'verify_layer',side_effect=verify):
                    result=P.final_engine(root,spec,pins,store,lambda:None,uid=os.getuid())
                self.assertEqual((root/'assembled.json').read_bytes(),previous)
                self.assertEqual(result['contract'],'rockingest.native-client-daily-official-payload.v1')
                self.assertEqual(set(result['verifiedLayer']['executables']),{'codex','claude','gemini','grok'})
                self.assertEqual(install.call_count,8) # second pass reopens four unit receipts, not new installs
                self.assertEqual(P.final_engine(root,spec,pins,store,lambda:None,uid=os.getuid()),result)
                self.assertEqual(install.call_count,8)

if __name__=='__main__':unittest.main()
