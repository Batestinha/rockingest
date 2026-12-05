"""No host/provider activity; exercise real phased driver and R5 source hook."""
from contextlib import contextmanager,nullcontext
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch,Mock

import bootstrap_followon as follow
from test_bootstrap_update import b
import update as u
import freeze
import work_lane

def read(path):
    raw=Path(path).read_bytes();return json.loads(raw),sha256(raw).hexdigest()

class Successor(unittest.TestCase):
    def test_old_to_real_shaped_bba_then_r5_same_invocation(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);source=root/'source';source.mkdir();stock=root/'first';stock.mkdir();staging=root/'staging';staging.mkdir()
            target='9'*40;tree='8'*40;grant={'targetCommit':target,'targetTree':tree,'source':str(source),'operatorDir':'fixture',
                 'capsule':'fixture-cap','manifestSha256':'a'*64,'benchmarkManifestSha256':'b'*64}
            stage=staging/('rockingest-native-daily-runtime-'+target[:12]);config={'controlDir':str(root)}
            grant_manifest={'followOn':grant,'stockConfigSha256':'c'*64,'engineRoleSha256':'d'*64}
            live={'commit':b.OLD,'engineImageId':b.BASE_ID};events=[];observations=[];current=[b.BBA];freeze_depth=[0]
            signature=root/'signature';signature.write_text('{}')
            @contextmanager
            def lease():
                freeze_depth[0]+=1
                try:yield
                finally:freeze_depth[0]-=1
            def first_advance(*args):
                self.assertGreater(freeze_depth[0],0)
                events.append('actual_BBA_qualification')
                q={'roles':{'engine':{},'automation':{}}}
                qh=u.dump(stock/'qualification.json',q,immutable=True)
                u.dump(stock/'active.json',{'after':{'live':{'commit':b.BBA}},'qualificationSha256':qh,
                     'automaticImportResumed':False,'automaticUnitsRemainRetired':True},immutable=True)
                live['commit']=b.BBA
                return 'bootstrap_clients_active_followon_controller_pending'
            def publish(src,t,intent):
                self.assertIn('qualify',events)
                self.assertEqual(current[0],b.BBA)
                events.append('cas_BBA_to_reviewed_source')
                intent.write_text('{}');current[0]=target
            def invoke(g,phase,*args,fd=None,timeout=3600):
                argv=list(map(str,args));p=Path(argv[argv.index('--root')+1]);self.assertEqual(p,stage)
                events.append(phase)
                if phase=='plan':
                    self.assertEqual(live['commit'],b.BBA)
                    p.mkdir()
                    q={'target':target,'tree':tree,'initialActiveSha256':read(stock/'active.json')[1],
                        'initialQualificationSha256':read(stock/'qualification.json')[1],'manifestSha256':grant['manifestSha256']}
                    u.dump(p/'plan.json',q,immutable=True)
                elif phase=='publish-prior-api':u.dump(p/'prior-api-publication.json',{'actualPrior':'pinned'},immutable=True)
                elif phase=='build':
                    self.assertIsNotNone(fd)
                    role=argv[argv.index('--role')+1];events.append(role)
                    u.dump(p/(role+'-qualified.json'),{'role':role,'immutable':'verified'},immutable=True)
                elif phase=='qualify':
                    u.dump(p/'qualification.json',{'contract':'rockingest.native-client-daily-runtime-qualification.v1',
                        'planSha256':read(p/'plan.json')[1],'manifestSha256':grant['manifestSha256'],'roles':{'engine':{},'api':{}},
                        'providerCalls':0,'schemaMigration':False},immutable=True)
                elif phase=='activate':
                    self.assertEqual(freeze_depth[0],0);self.assertEqual(current[0],target)
                    live['commit']=target
                    u.dump(p/'active.json',{'contract':'rockingest.native-client-daily-runtime-transition.v1',
                        'qualificationSha256':read(p/'qualification.json')[1],'after':{'live':{'commit':target}},
                        'automaticImportsResumed':False,'schemaMigration':False},immutable=True)
                elif phase=='status':
                    return {'live':{'live':{'commit':live['commit']}},'monitor':{'actualMountedStatus':True}}
                elif phase=='install-timer':
                    u.dump(p/'daily-installed.json',{'contract':'rockingest.native-client-daily-installed.v1',
                        'activeSha256':read(p/'active.json')[1],'automaticImportsResumed':False,
                        'qualifiedRoleIndexSha256':'f'*64},immutable=True)
                else:raise AssertionError(phase)
                return {}
            ctrl=Mock(side_effect=lambda *args,**kw:observations.append(args[1]))
            held={'reserveAvailable':False,'pressure':True,'candidateCatalogSha256':'a'*64,'candidateNativeCliVersion':'0.174',
                  'candidateModelIds':['gpt-6.2-astra']}
            ready={**held,'reserveAvailable':True}
            with patch.multiple(b,STAGE=stock,live_identity=Mock(side_effect=lambda:(root,dict(live))),
                     file_pin=Mock(return_value=json.dumps({'sourcePath':str(source)}).encode()),directory=Mock(side_effect=lambda p:p.mkdir()),
                     fresh_official=Mock(return_value=['openai']),observe_quota=Mock(side_effect=[held,ready]),
                     read_prior_catalogue=Mock(return_value={'activeCatalogStatus':'observed_authenticated_same_registered_generation','missingCandidateModels':['gpt-6.2-astra']}),
                     advance=Mock(side_effect=first_advance),state=ctrl), \
                 patch.multiple(follow,FIRST=stock,validate_grant=Mock(return_value=grant),actual_main=Mock(side_effect=lambda s:current[0]),
                     trusted_publish=Mock(side_effect=publish),invoke=Mock(side_effect=invoke),_prior_source=Mock(return_value=source)), \
                 patch.multiple(u,STAGING=staging,SIGNATURE=signature,checkout=Mock(return_value=(b.BBA,b.TREE)),
                     git=Mock(side_effect=lambda _,*args:u.PUBLIC_ORIGIN if args[0]=='remote' else b.BBA+'\trefs/heads/main'),
                     control_clear=Mock(),board=Mock(side_effect=lambda *args:nullcontext()),read=Mock(side_effect=read),
                     run=Mock(return_value={'state':'observed','observation':{'host':'fedora','accountIdentityBinding':'not_proven'}})), \
                 patch.multiple(freeze,status=Mock(return_value={'state':'clear'}),host_lock=Mock(side_effect=lease),database_lease=Mock(side_effect=lease)), \
                 patch.multiple(work_lane,preflight=Mock(),heavy_slot=Mock(side_effect=lambda:nullcontext(19))):
                self.assertIsNone(b.tick(root,grant_manifest,config))
                self.assertEqual(live['commit'],b.OLD);self.assertEqual(events,[])
                self.assertTrue(b.tick(root,grant_manifest,config))
            self.assertEqual(events,['actual_BBA_qualification','plan','publish-prior-api','build','engine','build','api','qualify','status','cas_BBA_to_reviewed_source','activate','status','install-timer'])
            self.assertEqual(observations[0],'bootstrap_candidate_quota_reserve_held')
            self.assertEqual(observations[-1],'bootstrap_successor_active_latest_pin_refresh_pending')
            self.assertTrue((root/('followon-'+target[:12])/'complete.json').is_file())
            self.assertEqual(current[0],target)
    def test_unrelated_main_or_unknown_phase_never_runs(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);target='9'*40;g={'targetCommit':target,'manifestSha256':'c'*64}
            stage=root/('followon-'+target[:12]);stage.mkdir();(stage/'activate-intent.json').write_text('{}')
            fn=Mock()
            with self.assertRaisesRegex(ValueError,'unconfirmed_phase_activate'):
                follow.phase(root,{},g,'activate',root/'missing.json',fn)
            fn.assert_not_called()
    def test_exact_r5_hook_when_real_operator_supplied(self):
        import os
        folder=os.environ.get('ROCKINGEST_R5_OPERATOR_FIXTURE')
        if not folder:return
        folder=Path(folder)
        path=Path(__file__).with_name('bootstrap-successor.py')
        spec=importlib.util.spec_from_file_location('bs',path);bs=importlib.util.module_from_spec(spec);spec.loader.exec_module(bs)
        spec=importlib.util.spec_from_file_location('r5',folder/'follow-on-runtime-dynamic.py')
        r5=importlib.util.module_from_spec(spec);spec.loader.exec_module(r5)
        raw=(folder/'follow-on-r4.py').read_text()
        changed=bs.transform_source(raw,r5.transform)
        compile(changed,'stock-reviewed-r5','exec')
        self.assertIn("need(bootstrap_service_owned(),'unexpected_daily_timer_already_active')",changed)
        self.assertIn('pass_fds=bootstrap_guard_fds()',changed)
        self.assertNotIn("cmd('systemctl','disable','--now',TIMER",changed)
