import importlib.util,json,os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

here=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('role_receipt',here/'register-role-receipt.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
H='a'*64;C='b'*40;T='c'*40
CASES=('catalog-photo','source-number','grade-systems','approach-proof','legend-cliff','historical-sheet')

class Controls(unittest.TestCase):
    def setUp(self):
        self.tmp=self.enterContext(TemporaryDirectory());self.base=Path(self.tmp)
        self.stages=self.base/'staging';self.stages.mkdir(mode=0o700)
        self.stage=self.stages/'rockingest-native-release-test';self.stage.mkdir(mode=0o700)
        self.root=self.base/'registration';self.root.mkdir(mode=0o700)
        self.bundle=self.root/'registered-daily-v3';self.bundle.mkdir(mode=0o700)
        self.reg=self.bundle/'registered';self.reg.mkdir(mode=0o700)
        self.index=self.root/'qualified-images';self.index.mkdir(mode=0o700)
        self.stock=self.base/'stock';(self.stock/C).mkdir(parents=True)
        self.release=self.base/C;self.release.mkdir()
        self.current=self.base/'direct-current';self.current.symlink_to(self.release)
        self.manifest=self.reg/'manifest.json';self.env=self.base/'current.env'
        self.uid=os.geteuid()
        cases={name:H for name in CASES}
        r=self.write(self.reg/'corpus-registration.json',{'contract':'rockingest.registered-engineering-corpus.v1','cases':{k:{'caseSha256':v} for k,v in cases.items()},'qualifiedImagesRoot':str(self.index)})
        self.write(self.manifest,{'contract':'rockingest.native-client-benchmark-runner.v1','cases':cases,'corpus':r})
        self.roles={};self.images={};self.refs={}
        for role,char in [('engine','d'),('automation','e')]:
            ref='169.254.74.1:5055/topomare/rockingest-'+role+'-qualified@sha256:'+char*64
            img='sha256:'+char*64;self.refs[role]=ref
            pkg=['codex','claude','gemini']+(['grok'] if role=='engine' else [])
            obj={'imageId':img,'reference':ref,'commit':C,'tree':T,'activated':False,'buildReceipt':{'role':role,'noNetwork':True,'uid':62005 if role=='engine' else 62010,'pinSha256':H,'providerPackages':{p:{'sha256':H,'nativePackageProofCount':1} for p in pkg}}}
            pin=self.write(self.stage/(role+'-qualified.json'),obj)
            self.roles[role]={**obj,'receiptSha256':pin}
            self.images[ref]={'Id':img,'RepoDigests':[ref],'Config':{'Labels':{'org.opencontainers.image.revision':C,'de.topomare.rockingest.native-client-pins-sha256':H}}}
        self.write(self.release/'.direct-source.json',{'commit':C,'tree':T})
        stock=self.write(self.stock/C/'active.json',{'commit':C,'tree':T,'images':self.refs})
        self.env.write_text('ROCKINGEST_RELEASE_COMMIT='+C+'\nROCKINGEST_RELEASE_TREE='+T+'\nROCKINGEST_ENGINE_IMAGE='+self.refs['engine']+'\nROCKINGEST_AUTOMATION_IMAGE='+self.refs['automation']+'\n')
        self.q={'contract':'rockingest.native-client-packaging-qualification.v1','planSha256':H,'retiredProcessingRemainOff':True,'roles':self.roles}
        self.qsha=self.write(self.stage/'qualification.json',self.q)
        self.active={'contract':'rockingest.native-client-direct-release.v1','planSha256':H,'qualificationSha256':self.qsha,'schemaMigration':False,'automaticImportResumed':False,'automaticUnitsRemainRetired':True,'stockActiveReceiptSha256':stock,'after':{'live':{'commit':C,'services':{'engine':{'imageId':self.roles['engine']['imageId']}}},'automationReference':self.refs['automation']}}
        self.asha=self.write(self.stage/'active.json',self.active)
        self.container={'State':{'Running':True},'Image':self.roles['engine']['imageId']}
    def write(self,path,value):
        raw=json.dumps(value,sort_keys=True).encode()+b'\n';path.write_bytes(raw);return m.digest(raw)
    def inspect(self,kind,value):
        if kind=='image':return self.images[value]
        self.assertEqual((kind,value),('container','rockingest-engine-1'));return self.container
    def validate(self):
        return m.validate_stage(self.stage,self.qsha,self.asha,stage_root=self.stages,current=self.current,envfile=self.env,stock_root=self.stock,uid=self.uid,inspect_runtime=self.inspect)
    def test_exact_original_role_bytes_and_future_reuse_no_overwrite(self):
        root=m.index_directory(self.manifest,self.root,self.uid);self.assertEqual(root,self.index)
        rows,metadata=self.validate();self.assertEqual(metadata['commit'],C)
        first=m.preserve(root,rows,uid=self.uid)
        self.assertEqual(set(first),{'engine','automation'})
        for role,obj in self.roles.items():
            path=root/(obj['imageId'][7:]+'.json')
            self.assertEqual(path.read_bytes(),(self.stage/(role+'-qualified.json')).read_bytes())
            self.assertEqual(path.stat().st_mode&0o777,0o400)
        self.assertEqual(m.preserve(root,rows,uid=self.uid),first)
        obj,raw=rows['engine']
        with self.assertRaisesRegex(ValueError,'existing_receipt_conflict'):m.preserve(root,{'engine':(obj,raw+b' ')},uid=self.uid)
    def test_actual_current_image_both_roles_and_none_if_wrong(self):
        self.container['Image']=self.roles['automation']['imageId']
        with self.assertRaisesRegex(ValueError,'live_engine_changed'):self.validate()
        self.container['Image']=self.roles['engine']['imageId']
        self.images[self.refs['automation']]['RepoDigests']=[]
        with self.assertRaisesRegex(ValueError,'image_provenance_changed'):self.validate()
        self.assertEqual(list(self.index.iterdir()),[])
    def test_changed_activation_stock_receipt_or_registered_corpus_refused(self):
        with self.assertRaisesRegex(ValueError,'receipt_changed'):
            m.validate_stage(self.stage,self.qsha,'f'*64,stage_root=self.stages,current=self.current,envfile=self.env,stock_root=self.stock,uid=self.uid,inspect_runtime=self.inspect)
        self.write(self.stock/C/'active.json',{'commit':C,'tree':T,'images':{}})
        with self.assertRaisesRegex(ValueError,'receipt_changed'):self.validate()
        self.write(self.reg/'corpus-registration.json',{})
        with self.assertRaisesRegex(ValueError,'receipt_changed'):m.index_directory(self.manifest,self.root,self.uid)

if __name__=='__main__':unittest.main()
