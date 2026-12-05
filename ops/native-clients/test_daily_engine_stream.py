"""No host/registry/provider work: actual pure exporter, seed and daily guards."""
import base64,gzip,hashlib,importlib.util,io,json,os,tarfile,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import test_native_layer as fixture
HERE=Path(__file__).resolve().parent

def module(name):
    p=HERE/(name+'.py');s=importlib.util.spec_from_file_location(name,p);m=importlib.util.module_from_spec(s);s.loader.exec_module(m);return m
daily=module('daily-engine-stream');stream=module('stream-export');release=daily.R
S='a'*64;T='b'*64

class DailyStream(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.spec={'planSha256':S,'contextDockerfileSha256':T,'pinsSha256':fixture.pinsha,'installerSha256':T}
        stream.N.set_prefix('/opt/rockingest-native-clients-'+fixture.pinsha[:16],fixture.pinsha)
        self.direct=patch.object(release,'direct',side_effect=lambda p,**kwargs:p.read_bytes());self.direct.start();self.addCleanup(self.direct.stop)
    def event(self,**kw):
        return json.dumps({'vertexes':[{'name':'[2/2] RUN --mount ... /native-install/install.mjs engine /'+stream.N.PREFIX,'digest':'sha256:'+S,**kw}]}).encode()
    def log(self,cached=False):
        receipt={'contract':'rockingest.native-client-build.v1','role':'engine','pinSha256':fixture.pinsha}
        lines=[self.event(started='x')]
        if not cached:
            data=json.dumps(receipt).encode()+b'\n'
            for chunk in (data[:17],data[17:]):lines.append(json.dumps({'logs':[{'vertex':'sha256:'+S,'stream':1,'data':base64.b64encode(chunk).decode()}]}).encode())
        lines.append(self.event(completed='y',cached=cached))
        return b'\n'.join(lines)+b'\n',receipt
    def test_cold_guard_seed_uses_actual_rawjson_and_no_published_image(self):
        log,receipt=self.log();(self.root/'engine-build.log').write_bytes(log)
        (self.root/'engine-build-exit.json').write_bytes(release.canonical({'returncode':0,'cancelledByGuard':False,'maxKernelIoFullAvg10':3.1}))
        seed=daily.seed_receipt(self.root,self.spec,stream)
        self.assertEqual(seed['buildReceipt'],receipt);self.assertEqual(seed['cacheVertex'],'sha256:'+S)
        (self.root/'engine-cache-seed.json').write_bytes(release.canonical(seed))
        spec=daily.stream_receipt_spec(self.root,self.spec,seed)
        self.assertEqual(spec['priorNativeRunVertex'],seed['cacheVertex'])
        context=self.root/'engine-context';labels={'scope':'actual'}
        cache=stream.build_argv(context,'repo:tag',labels,'cacheonly');export=stream.build_argv(context,'repo:tag',labels)
        self.assertEqual([v for v in cache if v!='type=cacheonly'],[v for v in export if v!='type=tar,dest=-'])
        self.assertNotIn('--push',cache);self.assertNotIn('--push',export)
        # A cancelled cacheonly guard with actual complete RUN/stdout can
        # preserve that exact seed; no unproven cached-only result.
        (self.root/'engine-build-exit.json').write_bytes(release.canonical({'returncode':130,'cancelledByGuard':True,'maxKernelIoFullAvg10':8.9}))
        self.assertEqual(daily.seed_receipt(self.root,self.spec,stream)['buildReceipt'],receipt)
        (self.root/'engine-build.log').write_bytes(self.log(cached=True)[0])
        with self.assertRaisesRegex(ValueError,'missing_stock_stdout'):daily.seed_receipt(self.root,self.spec,stream)
        (self.root/'engine-build-exit.json').unlink()
        with self.assertRaises(FileNotFoundError):daily.seed_receipt(self.root,self.spec,stream)
    def test_exact_context_bytes_no_symlink_or_extra_leaf(self):
        p=self.root/'engine-context';(p/'ops/native-clients').mkdir(parents=True)
        spec={**self.spec,'context':str(p)}
        for n,k in [('Dockerfile','contextDockerfileSha256'),(release.INSTALLER,'installerSha256'),(release.PINS,'pinsSha256')]:
            (p/n).write_bytes(n.encode());spec[k]=release.sha(n.encode())
        self.assertEqual(daily.validate_context(self.root,spec),p)
        (p/'extra').mkdir()
        with self.assertRaisesRegex(ValueError,'roster_changed'):daily.validate_context(self.root,spec)
        (p/'extra').rmdir();(p/release.PINS).write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError,'bytes_changed'):daily.validate_context(self.root,spec)
    def test_stock_filtered_stream_independently_verifies_only_native(self):
        raw,desc,diff,files=fixture.synthetic()
        stream.N.set_prefix('/opt/rockingest-native-clients-'+files['app/native-client-pins.json'][:16],files['app/native-client-pins.json'])
        full=io.BytesIO()
        with tarfile.open(fileobj=io.BytesIO(gzip.decompress(raw))) as src,tarfile.open(fileobj=full,mode='w') as dst:
            base=tarfile.TarInfo('root/stock-home');base.size=3;dst.addfile(base,io.BytesIO(b'old'))
            stock=None
            for member in src:
                data=src.extractfile(member).read() if member.isfile() else None
                if member.name==stream.N.RECEIPT:stock=json.loads(data)
                dst.addfile(member,io.BytesIO(data) if data is not None else None)
        dest=io.BytesIO();result=stream.filter_rootfs(io.BytesIO(full.getvalue()),dest,files,fixture.pins,stock,pace=False)
        layer=stream.R.descriptor(stream.R.GZIP_LAYER[stream.R.OCI_MANIFEST],dest.getvalue())
        self.assertEqual(stream.N.verify_layer(io.BytesIO(dest.getvalue()),layer,result['filteredLayerDiffId'],files,fixture.pins,pace=False),result['verifiedLayer'])
        with tarfile.open(fileobj=io.BytesIO(gzip.decompress(dest.getvalue()))) as tar:self.assertNotIn('root/stock-home',tar.getnames())
        with self.assertRaises(ValueError):stream.filter_rootfs(io.BytesIO(full.getvalue()),io.BytesIO(),files,fixture.pins,{**stock,'pinSha256':S},pace=False)
    def test_checkpoint_binding_and_publication_exact_identity(self):
        log,_=self.log()
        (self.root/'engine-build.log').write_bytes(log)
        (self.root/'engine-build-exit.json').write_bytes(release.canonical({'returncode':0,'cancelledByGuard':False,'maxKernelIoFullAvg10':1.0}))
        seed=daily.seed_receipt(self.root,self.spec,stream)
        (self.root/'engine-cache-seed.json').write_bytes(release.canonical(seed))
        gzip_path=self.root/'native-layer.tar.gz';gzip_path.write_bytes(b'fixture')
        progress=self.root/'engine-stream-progress.jsonl';progress.write_bytes(b'fixture-progress')
        cp={'contract':'rockingest.streamed-native-layer-checkpoint.v1','gzipPath':str(gzip_path),'compressedSha256':'sha256:'+S,'diffId':'sha256:'+T,'size':7}
        rr={**daily.stream_receipt_spec(self.root,self.spec,seed),'contract':'rockingest.native-client-cache-stream.v1','cachedRunObserved':True,'cacheMiss':False,'buildExit':0,'cacheVertex':seed['cacheVertex'],
            'filteredLayerSha256':cp['compressedSha256'],'filteredLayerDiffId':cp['diffId'],'filteredLayerBytes':cp['size'],'guardPeakKernelFull':1.3,'buildProgressSha256':release.sha(progress.read_bytes()),'verifiedLayer':{'fixture':True}}
        receipt=self.root/'engine-stream-receipt.json';receipt.write_bytes(release.canonical(rr));cp['buildStreamReceiptSha256']=release.sha(receipt.read_bytes())
        (self.root/'native-layer-checkpoint.json').write_bytes(release.canonical(cp))
        (self.root/'engine-stream-exit.json').write_bytes(release.canonical({'contract':'rockingest.native-client-cache-stream-exit.v1','returncode':0,'cachedRunObserved':True,'cacheMiss':False,'cacheVertex':seed['cacheVertex'],'reason':None}))
        checked=daily.validate_checkpoint(self.root,self.spec,seed)
        publication={'contract':'rockingest.native-client-streamed-oci-publication.v1','provenance':'verified_streamed_oci_package','buildKitImageReceiptCreated':False,
                     'baseReference':'prior','baseImageId':'baseId','targetTag':'target','sourceCommit':'source','baseLayerCount':18,
                     'checkpointSha256':checked['checkpointSha256'],'buildStreamReceiptSha256':cp['buildStreamReceiptSha256'],'payloadLayerDigest':cp['compressedSha256'],
                     'payloadDiffId':cp['diffId'],'verified':rr['verifiedLayer'],'containerimage.digest':'sha256:'+S}
        bindings={**self.spec,'baseReference':'prior','baseImageId':'baseId','target':'target','sourceCommit':'source','baseLayerCount':18}
        daily.validate_publication(publication,bindings,checked)
        with self.assertRaises(ValueError):daily.validate_publication({**publication,'targetTag':'foreign'},bindings,checked)
        with self.assertRaises(ValueError):daily.validate_publication({**publication,'buildKitImageReceiptCreated':True},bindings,checked)
        progress.write_bytes(b'foreign')
        with self.assertRaises(ValueError):daily.validate_checkpoint(self.root,self.spec,seed)

    def test_actual_daily_engine_orchestration_cold_and_completed_publication_resume(self):
        # This is only an orchestration recorder. It cannot create source
        # attestations or a real registry receipt.
        m=module('release');root=self.root;src=HERE.parent.parent
        pin=release.sha((HERE/'pins.json').read_bytes())
        x={'source':{'commit':'1'*40,'tree':'2'*40,'nativePinsSha256':pin,'versions':{p['command']:p['version'] for p in fixture.pins['providers']}},
           'prior':{'commit':'3'*40,'tree':'4'*40,'engineReference':m.ENGINE_REPO+'@sha256:'+S,'engineImageId':'sha256:'+T,
                    'automationReference':m.AUTOMATION_REPO+'@sha256:'+T,'engineRuntimeCommit':'3'*40},
           'baseReference':m.ENGINE_REPO+'@sha256:'+S,'baseImageId':'sha256:'+T}
        m.set_runtime(x);args=SimpleNamespace(root=root,plan_sha=S)
        base={'RootFS':{'Layers':['sha256:'+S,'sha256:'+T]}}
        calls=[]
        def git_file(src,rev,name):return (src/name).read_bytes()
        def guard(a,role,tag,argv):
            calls.append(('seed',list(argv)))
            (root/'engine-build.log').write_bytes(b'controlled fixture log')
        def run(*argv,**kw):
            calls.append(('guarded',list(map(str,argv))))
            if 'stream' in argv:
                (root/'native-layer-checkpoint.json').write_bytes(b'checkpoint fixture')
                return json.dumps({'checkpointSha256':release.sha((root/'native-layer-checkpoint.json').read_bytes())}).encode()
            if 'publish' in argv:return json.dumps({'containerimage.digest':'sha256:'+T}).encode()
            raise AssertionError(argv)
        seed={'contract':'rockingest.native-client-daily-cache-seed.v1','fixture':True}
        with patch.object(m,'direct',side_effect=lambda p,**kw:p.read_bytes()),patch.object(m,'git_file',side_effect=git_file),patch.object(daily.R,'git_file',side_effect=git_file),patch.object(m,'stream_tool',side_effect=lambda name,*_:stream if name=='stream-export.py' else daily),patch.object(m,'engine_base',return_value=base),patch.object(m,'module',return_value=SimpleNamespace(pressure=lambda:None)),patch.object(m,'registry_lookup',return_value=None),patch.object(m,'registry_ref',return_value=m.ENGINE_REPO+'@sha256:'+T),patch.object(m,'guarded',side_effect=guard),patch.object(m,'cmd',side_effect=run),patch.object(daily,'seed_receipt',return_value=seed),patch.object(daily,'validate_checkpoint',return_value={}),patch.object(daily,'validate_publication',return_value=None):
            self.assertEqual(m.engine_build(args,x,src),m.ENGINE_REPO+'@sha256:'+T)
            self.assertEqual([c[0] for c in calls],['seed','guarded','guarded'])
            self.assertIn('type=cacheonly',calls[0][1]);self.assertNotIn('--push',calls[0][1])
            self.assertIn('stream',calls[1][1]);self.assertIn('publish',calls[2][1])
            self.assertIn('ROCKINGEST_NATIVE_PAYLOAD_SCOPE='+S,(root/'engine-context/Dockerfile').read_text())
            self.assertFalse((root/'engine-buildkit.json').exists())
            # Ordinary re-entry into the exact settled publication never
            # launches seed, exporter or publisher again.
            self.assertEqual(m.engine_build(args,x,src),m.ENGINE_REPO+'@sha256:'+T)
            self.assertEqual(len(calls),3)
            (root/'engine-context/Dockerfile').write_text('foreign')
            with self.assertRaisesRegex(ValueError,'context_bytes_changed'):m.engine_build(args,x,src)

if __name__=='__main__':unittest.main()
