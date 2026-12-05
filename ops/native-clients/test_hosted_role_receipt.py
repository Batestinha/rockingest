"""Portable explicit hosted role lineage controls; no production evidence fixture."""
import hashlib,importlib.util,json,os,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
p=Path(__file__).with_name('register-role-receipt.py')
spec=importlib.util.spec_from_file_location('role_index',p);R=importlib.util.module_from_spec(spec);spec.loader.exec_module(R)
def canonical(v):return (json.dumps(v,sort_keys=True,separators=(',',':'))+'\n').encode()
def digest(b):return hashlib.sha256(b).hexdigest()
class Binding(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.root=Path(t.name)/R.FIRST_STAGE.name;self.root.mkdir(mode=0o700);self.scope=self.root/'hosted-native-package';self.scope.mkdir(mode=0o700);self.uid=os.geteuid()
        # Test custody is deterministic; only the private fixed historical
        # hash constants are patched under this local fixture.
        fail={n:digest(('fixture-failed:'+n).encode()) for n in R.HOSTED_FAILED}
        for n,pin in fail.items():(self.root/n).write_bytes(('fixture-failed:'+n).encode())
        origin=b'fixture-origin';(self.root/'recovery-origin.json').write_bytes(origin)
        patcher=patch.multiple(R,HOSTED_FAILED=fail,HOSTED_ORIGIN=digest(origin))
        patcher.start();self.addCleanup(patcher.stop)
        self.layer={'mediaType':'application/vnd.oci.image.layer.v1.tar+gzip','digest':'sha256:'+'a'*64,'size':42,'uncompressedBytes':100,'diffId':'sha256:'+'b'*64,
                    'verifiedLayer':{'compressedBytes':42,'uncompressedBytes':100,'members':5,'buildReceiptSha256':'c'*64,'executables':{k:q*64 for k,q in zip(('codex','claude','gemini','grok'),'defa')}},
                    'memberSha256':'e'*64}
        self.m={'contract':'rockingest.hosted-native-client-payload.v1','role':'engine',
            'source':{'repository':'Batestinha/rockingest','commit':R.HOSTED_SOURCE,'tree':R.HOSTED_TREE,'installerSha256':R.HOSTED_INSTALLER,'pinsSha256':R.HOSTED_PIN},
            'node':{'reference':'docker.io/library/node@sha256:a05717adfe7289e2a0fa36a694dc430a510adab6467c7036e51551198935abef','imageId':'sha256:37d261af2f28c985300159907b3575517a8d9f1f2f59a64d9c35d61dab65d030','platform':'linux/amd64'},
            'runner':{'runId':100,'runAttempt':1,'job':'engine-payload','workflow':'Native client hosted payload (engine)','workflowRef':R.HOSTED_WORKFLOW_REF,'runnerOS':'Linux','runnerArch':'X64'},
            'stock':{'stdoutSha256':R.HOSTED_STOCK_STDOUT,'receiptFileSha256':'c'*64,'runtimeSha256':'a'*64},'layer':self.layer}
        self.a={'contract':'rockingest.hosted-native-client-artifact-admission.v1','status':'success','repository':'Batestinha/rockingest','headSha':R.HOSTED_SOURCE,
            **{k:self.m['runner'][k] for k in ('runId','runAttempt','job','workflow','workflowRef')},'artifactId':101,'artifactName':'native-client-engine-payload-100-1','artifactDigest':'sha256:'+'c'*64}
        self.v={'contract':'rockingest.hosted-native-independent-verification.v1','provenance':'hosted_stock_package','descriptor':{k:self.layer[k] for k in ('mediaType','digest','size')},
            'diffId':self.layer['diffId'],'verifiedLayer':self.layer['verifiedLayer'],'stockStdoutSha256':R.HOSTED_STOCK_STDOUT,
            'stockReceiptSha256':'c'*64,'stockRuntimeSha256':'a'*64,'stockVerifierSha256':'44c6228003e408b4ccda7f3e23cfeb26bedb7bad541707b0a510d1dcfd3412aa','memberRosterSha256':'e'*64,
            'buildKitImageReceiptCreated':False,'priorFailureSha256':R.HOSTED_FAILED,'priorRecoveryOriginSha256':R.HOSTED_ORIGIN}
        self.p={'contract':'rockingest.native-client-hosted-oci-publication.v1','provenance':'hosted_stock_package','buildKitImageReceiptCreated':False,
            'priorRecoveryOriginSha256':R.HOSTED_ORIGIN,'priorFailureSha256':R.HOSTED_FAILED,'sourceCommit':R.FIRST_COMMIT,
            'containerimage.digest':'sha256:'+'d'*64,'runtimeConfigDigest':'sha256:'+'e'*64,
            'targetTag':'169.254.74.1:5055/topomare/rockingest-engine-qualified:native-clients-'+R.FIRST_COMMIT[:16],
            'baseLayerCount':15,'payloadLayerDigest':self.layer['digest'],'payloadDiffId':self.layer['diffId'],'verified':self.layer['verifiedLayer']}
        self.role={'commit':R.FIRST_COMMIT,'imageId':self.p['runtimeConfigDigest'],'reference':'169.254.74.1:5055/topomare/rockingest-engine-qualified@'+self.p['containerimage.digest'],
            'provenance':'hosted_stock_package','buildReceipt':{'pinSha256':R.HOSTED_PIN,'buildReceiptSha256':'c'*64,'providerPackages':{k:{'sha256':v} for k,v in self.layer['verifiedLayer']['executables'].items()}}}
        self.image={'Id':self.role['imageId'],'RootFS':{'Layers':['sha256:'+'f'*64]*15+[self.layer['diffId']]}}
    def save(self,path,obj):raw=canonical(obj);path.write_bytes(raw);return digest(raw)
    def refresh(self):
        m=self.save(self.scope/'native-client-payload.json',self.m);self.a['manifestSha256']=m
        a=self.save(self.scope/'artifact-admission.json',self.a);self.v.update(manifestSha256=m,artifactAdmissionSha256=a)
        v=self.save(self.scope/'independent-verification.json',self.v);self.p.update(hostedManifestSha256=m,artifactAdmissionSha256=a,independentVerificationSha256=v)
        p=self.save(self.root/'engine-hosted-publication.json',self.p);self.role.update(hostedPublicationSha256=p,hostedManifestSha256=m,artifactAdmissionSha256=a,independentVerificationSha256=v)
    def run_binding(self,expected=None):
        return R.v10_publication(self.root,{'engine':self.role},uid=self.uid,engine_image=self.image,expected=expected)
    def test_explicit_alternative_and_failure_bytes(self):
        self.refresh();p=self.run_binding();self.assertEqual(len(p),4);self.assertEqual(self.run_binding(p),p)
        with self.assertRaisesRegex(ValueError,'hosted_prior_pin_changed'):self.run_binding({**p,'initialHostedManifestSha256':'f'*64})
        self.role['cacheVertex']='sha256:'+'f'*64
        with self.assertRaises(ValueError):self.run_binding()
    def test_resealed_wrong_source_or_stock_rejected(self):
        for obj,k,val in ((self.m['source'],'commit','f'*40),(self.v,'stockStdoutSha256','f'*64),(self.p,'buildKitImageReceiptCreated',True)):
            before=obj[k];obj[k]=val;self.refresh()
            with self.assertRaises(ValueError):self.run_binding()
            obj[k]=before
    def test_wrong_workflow_or_positive_ids_rejected_even_if_resealed(self):
        for k,v in [('workflowRef','wrong'),('job','other'),('runId',0),('runAttempt',False)]:
            old=self.m['runner'][k];self.m['runner'][k]=v;self.a[k]=v
            self.a['artifactName']=f"native-client-engine-payload-{self.m['runner']['runId']}-{self.m['runner']['runAttempt']}"
            self.refresh()
            with self.assertRaises(ValueError):self.run_binding()
            self.m['runner'][k]=old;self.a[k]=old
            self.a['artifactName']='native-client-engine-payload-100-1'
        self.a['artifactId']=False;self.refresh()
        with self.assertRaises(ValueError):self.run_binding()

if __name__=='__main__':unittest.main()
