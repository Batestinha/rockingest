import importlib.util,json,os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import sys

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
            obj={'imageId':img,'reference':ref,'commit':C,'tree':T,'activated':False,'buildReceipt':{'role':('engine' if role=='engine' else 'auto_patch'),'noNetwork':True,'uid':62005 if role=='engine' else 62010,'pinSha256':H,'providerPackages':{p:{'sha256':H,'nativePackageProofCount':1} for p in pkg}}}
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
    def test_native_automation_receipt_uses_stock_auto_patch_role(self):
        rows,_=self.validate()
        self.assertEqual(rows['automation'][0]['buildReceipt']['role'],'auto_patch')
        wrong=dict(self.roles['automation'])
        wrong['buildReceipt']={**wrong['buildReceipt'],'role':'automation'}
        raw={k:v for k,v in wrong.items() if k!='receiptSha256'}
        wrong['receiptSha256']=self.write(self.stage/'automation-qualified.json',raw)
        self.q['roles']['automation']=wrong
        self.qsha=self.write(self.stage/'qualification.json',self.q)
        self.active['qualificationSha256']=self.qsha
        self.asha=self.write(self.stage/'active.json',self.active)
        rows,_=self.validate()
        self.assertEqual(rows['automation'][0]['buildReceipt']['role'],'automation')
        wrong['buildReceipt']['role']='engine';raw={k:v for k,v in wrong.items() if k!='receiptSha256'}
        wrong['receiptSha256']=self.write(self.stage/'automation-qualified.json',raw)
        self.q['roles']['automation']=wrong;self.qsha=self.write(self.stage/'qualification.json',self.q)
        self.active['qualificationSha256']=self.qsha;self.asha=self.write(self.stage/'active.json',self.active)
        with self.assertRaisesRegex(ValueError,'role_build_proof_invalid'):self.validate()
        self.assertFalse(m.native_build_role_matches('engine','auto_patch'))
        self.assertFalse(m.native_build_role_matches('engine','automation'))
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

class FollowOnControls(Controls):
    def setUp(self):
        super().setUp()
        self.prior=self.stages/'rockingest-native-release-bba46bfd-v10';self.stage.rename(self.prior)
        self.target='1'*40;self.target_tree='2'*40
        self.pins_body=b'actual-shaped native pins\n';self.pins=m.digest(self.pins_body)
        for role,old in self.roles.items():
            old['buildReceipt'].update(pinSha256=self.pins,buildReceiptSha256=H)
            obj={k:v for k,v in old.items() if k!='receiptSha256'}
            old['receiptSha256']=self.write(self.prior/(role+'-qualified.json'),obj)
            self.images[old['reference']]['Config']['Labels']['de.topomare.rockingest.native-client-pins-sha256']=self.pins
        self.qsha=self.write(self.prior/'qualification.json',self.q)
        before=self.active['after'];before['live'].update(schema={'schema':75},retired=['unit'])
        self.active['qualificationSha256']=self.qsha
        self.asha=self.write(self.prior/'active.json',self.active)
        old_engine=self.roles['engine']
        self.native_diff='sha256:'+'1'*64;self.native_layer='sha256:'+'2'*64
        measured={'compressedBytes':123,'buildReceiptSha256':old_engine['buildReceipt']['buildReceiptSha256'],
                  'executables':{k:v['sha256'] for k,v in old_engine['buildReceipt']['providerPackages'].items()}}
        stream={'contract':'rockingest.native-client-cache-stream.v1','priorStage':str(m.V9_CACHE_STAGE),'cachedRunObserved':True,'cacheMiss':False,
                'buildExit':0,'pinsSha256':self.pins,'filteredLayerSha256':self.native_layer,'filteredLayerDiffId':self.native_diff,
                'filteredLayerBytes':123,'verifiedLayer':measured}
        rsha=self.write(self.prior/'engine-stream-receipt.json',stream)
        cp={'contract':'rockingest.streamed-native-layer-checkpoint.v1','gzipPath':str(self.prior/'native-layer.tar.gz'),'compressedSha256':self.native_layer,
            'diffId':self.native_diff,'size':123,'buildStreamReceiptSha256':rsha}
        csha=self.write(self.prior/'native-layer-checkpoint.json',cp)
        publication={'contract':'rockingest.native-client-streamed-oci-publication.v1','provenance':'verified_streamed_oci_package',
                     'buildKitImageReceiptCreated':False,'sourceCommit':C,'containerimage.digest':old_engine['reference'].rsplit('@',1)[1],
                     'runtimeConfigDigest':old_engine['imageId'],'targetTag':'169.254.74.1:5055/topomare/rockingest-engine-qualified:native-clients-'+C[:16],
                     'baseLayerCount':15,'payloadLayerDigest':self.native_layer,'payloadDiffId':self.native_diff,'verified':measured,
                     'checkpointSha256':csha,'buildStreamReceiptSha256':rsha}
        psha=self.write(self.prior/'engine-stream-publication.json',publication)
        self.publication_pins={'initialStreamPublicationSha256':psha,'initialCheckpointSha256':csha,'initialStreamReceiptSha256':rsha}
        self.stage=self.stages/'rockingest-native-daily-runtime-target';self.stage.mkdir(mode=0o700)
        self.capsule=self.base/'capsule';self.capsule.mkdir()
        self.material={'contract':'rockingest.native-client-daily-runtime-materialization.v1','baseCommit':C,'targetCommit':self.target,'targetTree':self.target_tree,
                       'nativePinsSha256':self.pins,'schema':75,'automationRoleRuntimeUnchangedAndRetired':True,'engineDelta':{'file':{}}}
        self.material_sha=self.write(self.capsule/'manifest.json',self.material)
        self.plan={'contract':'rockingest.native-client-daily-runtime-plan.v1','capsule':str(self.capsule),'manifestSha256':self.material_sha,
                   'target':self.target,'tree':self.target_tree,'nativePinsSha256':self.pins,'priorTree':T,'initialQualificationSha256':self.qsha,
                   'initialActiveSha256':self.asha,'engine':self.roles['engine'],'automation':self.roles['automation'],**self.publication_pins}
        self.plan_sha=self.write(self.stage/'plan.json',self.plan)
        parent=self.roles['engine'];old_image=self.images[parent['reference']]
        self.prior_layers=['layer-base-'+str(i) for i in range(15)]+[self.native_diff];old_image['RootFS']={'Layers':self.prior_layers.copy()};old_image['Config'].update(Env=['X=1','ROCKINGEST_ENGINE_REVISION='+C],User='62005:62005')
        self.followroles={};self.followrefs={};self.followcontainers={}
        for role,char in [('engine','f'),('api','9')]:
            ref='169.254.74.1:5055/topomare/rockingest-'+role+'-qualified@sha256:'+char*64;img='sha256:'+char*64
            base_ref=parent['reference'] if role=='engine' else 'api-base'
            base_img=parent['imageId'] if role=='engine' else 'sha256:'+'7'*64
            probe={'verifiedInheritedNativeClientBytesByLayerLineage':True,'nativePinsSha256':self.pins,'nativeBuildReceiptSha256':H,'schema':75,'uid':62005,'verifiedEngineDelta':1}
            runtime=(dict(probe,candidateImports=True) if role=='engine' else {'verifiedExactRuntime':True,'mountedStatusFixture':True,'uid':62005})
            obj={'contract':'rockingest.native-client-daily-runtime-role.v1','planSha256':self.plan_sha,'role':role,'commit':self.target,'tree':self.target_tree,
                 'baseReference':base_ref,'baseImageId':base_img,'reference':ref,'imageId':img,'baseRuntime':dict(probe,candidateImports=False),
                 'candidateRuntime':runtime,'activated':False}
            self.followroles[role]={**obj,'receiptSha256':self.write(self.stage/(role+'-qualified.json'),obj)}
            original_labels=old_image['Config']['Labels'] if role=='engine' else {}
            labels={**original_labels,'org.opencontainers.image.revision':self.target,'de.topomare.source.tree':self.target_tree,'de.topomare.daily-runtime.base':base_ref,
                    'de.topomare.daily-runtime.materialization-sha256':self.material_sha}
            self.images[ref]={'Id':img,'RepoDigests':[ref],'Config':{'Labels':labels,'Env':['X=1','ROCKINGEST_ENGINE_REVISION='+self.target],'User':'62005:62005'},
                              'RootFS':{'Layers':self.prior_layers+['layer-runtime']}}
            self.followrefs[role]=ref;self.followcontainers[role]={'State':{'Running':True},'Image':img}
        self.follow_q={'contract':'rockingest.native-client-daily-runtime-qualification.v1','planSha256':self.plan_sha,'manifestSha256':self.material_sha,
                       'providerCalls':0,'schemaMigration':False,'roles':self.followroles,
                       'automation':{'reference':self.roles['automation']['reference'],'imageId':self.roles['automation']['imageId'],'sourceRevision':C},
                       'promotion':{'commit':self.target,'tree':self.target_tree,'build':[],'reuse':self.followrefs,'runtimeBases':{},'migrate':False}}
        self.follow_qsha=self.write(self.stage/'qualification.json',self.follow_q)
        (self.stock/self.target).mkdir();stock=self.write(self.stock/self.target/'active.json',{'commit':self.target,'tree':self.target_tree,'images':self.followrefs})
        live={'commit':self.target,'schema':{'schema':75},'retired':['unit'],'services':{r:{'imageId':self.followroles[r]['imageId']} for r in ('engine','api')}}
        self.follow_active={'contract':'rockingest.native-client-daily-runtime-transition.v1','planSha256':self.plan_sha,'qualificationSha256':self.follow_qsha,
                            'automaticImportsResumed':False,'schemaMigration':False,'retiredAutomaticUnits':['unit'],'stockActiveReceiptSha256':stock,
                            'after':{'live':live,'automationReference':self.roles['automation']['reference'],'automationImageId':self.roles['automation']['imageId'],'apiReference':self.followrefs['api']}}
        self.follow_asha=self.write(self.stage/'active.json',self.follow_active)
        new=self.base/self.target;new.mkdir();self.current.unlink();self.current.symlink_to(new)
        self.write(new/'.direct-source.json',{'commit':self.target,'tree':self.target_tree})
        (new/'ops/native-clients').mkdir(parents=True);(new/'ops/native-clients/pins.json').write_bytes(self.pins_body)
        self.env.write_text('ROCKINGEST_RELEASE_COMMIT='+self.target+'\nROCKINGEST_RELEASE_TREE='+self.target_tree+'\nROCKINGEST_ENGINE_IMAGE='+self.followrefs['engine']+'\nROCKINGEST_API_IMAGE='+self.followrefs['api']+'\nROCKINGEST_AUTOMATION_IMAGE='+self.roles['automation']['reference']+'\n')
    def inspect_followon(self,kind,value):
        if kind=='image':return self.images[value]
        return self.followcontainers[value.removeprefix('rockingest-').removesuffix('-1')]
    def validate_followon(self):
        return m.validate_followon(self.stage,self.follow_qsha,self.follow_asha,self.prior,stage_root=self.stages,current=self.current,envfile=self.env,
                                   stock_root=self.stock,uid=self.uid,inspect_runtime=self.inspect_followon,prior_commit=C)
    def test_followon_inherited_engine_admission_retains_original_automation(self):
        rows,meta=self.validate_followon();engine,raw=rows['engine']
        self.assertTrue(meta['inheritedNativeRoleProof']);self.assertEqual(engine['contract'],'rockingest.native-client-inherited-role-index.v1')
        self.assertEqual(engine['buildReceipt'],self.roles['engine']['buildReceipt'])
        self.assertEqual(engine['imageId'],self.followroles['engine']['imageId']);self.assertEqual(engine['commit'],self.target)
        self.assertEqual(engine['inheritedProof']['followOnRoleReceiptSha256'],self.followroles['engine']['receiptSha256'])
        self.assertEqual(rows['automation'][1],(self.prior/'automation-qualified.json').read_bytes())
        self.assertEqual(set(m.preserve(self.index,rows,uid=self.uid)),set(m.ROLES))
        self.assertEqual((self.index/(engine['imageId'][7:]+'.json')).read_bytes(),raw)
    @unittest.skipUnless(os.environ.get('ROCKINGEST_REGISTERED_V3_SOURCE'),'requires independent exact registered runner checkout')
    def test_actual_registered_v3_role_admission_reaches_git_boundary(self):
        # Use the actual independently pinned checker/runner. The local test
        # supplies synthetic inspect output and stops at the real Git-toolchain
        # boundary; it does not claim the runtime subprocess was exercised.
        root=Path(os.environ['ROCKINGEST_REGISTERED_V3_SOURCE'])
        source=root/'registered_run.py'
        self.assertEqual(m.digest(source.read_bytes()),'6a0488ac07f2491596535258fb4a8181a219a33645dfd5d3ffd7ef52a2aed67e')
        sys.path.insert(0,str(root))
        try:
            import registered_run as runner
            rows,_=self.validate_followon();m.preserve(self.index,rows,uid=self.uid)
            engine=rows['engine'][0];r={'imageId':engine['imageId'],'reference':engine['reference']}
            model=self.base/'model-study';model.mkdir();out=model/'pair';out.mkdir()
            witness=self.write(model/'current-role-witness.json',{'contract':'rockingest.native-client-current-image-study.v1','roles':{'engine':r}})
            evidence={'roles':{'engine':r},'qualificationSha256':witness}
            git=Path('/srv/topomare-hot/staging/rk-benchmark-broker-git-20261205/git')
            orig=Path.lstat
            def stop(path):
                if path==git:raise RuntimeError('independent_git_supply_boundary')
                return orig(path)
            def inspect(argv,timeout):
                self.assertEqual(argv,['docker','image','inspect',engine['imageId']])
                return json.dumps([self.images[engine['reference']]]).encode()
            with patch.object(Path,'lstat',stop),patch.object(runner.subprocess,'check_output',side_effect=inspect):
                with self.assertRaisesRegex(RuntimeError,'independent_git_supply_boundary'):
                    runner.actual_image_admission({'qualifiedImagesRoot':str(self.index)},evidence,out)
        finally:sys.path.remove(str(root))
    def test_followon_refuses_changed_layer_live_api_and_native_pins(self):
        layer=self.images[self.followrefs['engine']]['RootFS']['Layers'];layer[1]='different-native'
        with self.assertRaisesRegex(ValueError,'lineage_changed'):self.validate_followon()
        layer[1]=self.prior_layers[1]
        self.followcontainers['api']['State']['Running']=False
        with self.assertRaisesRegex(ValueError,'live_role_changed'):self.validate_followon()
        self.followcontainers['api']['State']['Running']=True
        (self.current.resolve()/'ops/native-clients/pins.json').write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError,'current_source_changed'):self.validate_followon()
    def test_followon_refuses_v9_predecessor_and_tampered_v10_publication(self):
        self.assertEqual(m.FIRST_STAGE.name,'rockingest-native-release-bba46bfd-v10')
        rows,_=self.validate_followon()
        self.assertEqual(rows['engine'][0]['inheritedProof']['initialStreamPublicationSha256'],self.publication_pins['initialStreamPublicationSha256'])
        original=self.prior/'engine-stream-publication.json';raw=original.read_bytes()
        original.write_bytes(b'{}')
        with self.assertRaisesRegex(ValueError,'receipt_changed'):self.validate_followon()
        original.write_bytes(raw);bad=self.prior.with_name('rockingest-native-release-bba46bfd-v9');self.prior.rename(bad)
        with self.assertRaisesRegex(ValueError,'followon_stage_scope'):
            m.validate_followon(self.stage,self.follow_qsha,self.follow_asha,bad,stage_root=self.stages,current=self.current,
                                envfile=self.env,stock_root=self.stock,uid=self.uid,inspect_runtime=self.inspect_followon,prior_commit=C)
    def test_followon_refuses_replaced_actual_old_receipt(self):
        (self.prior/'engine-qualified.json').write_bytes(b'{}')
        with self.assertRaisesRegex(ValueError,'receipt_changed'):self.validate_followon()
    # Inherited baseline controls run only in Controls, not against the
    # deliberately distinct follow-on receiver contract.
    test_exact_original_role_bytes_and_future_reuse_no_overwrite=None
    test_native_automation_receipt_uses_stock_auto_patch_role=None
    test_actual_current_image_both_roles_and_none_if_wrong=None
    test_changed_activation_stock_receipt_or_registered_corpus_refused=None

if __name__=='__main__':unittest.main()
