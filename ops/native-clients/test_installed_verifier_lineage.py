"""Portable role-specific installed-verifier lineage and migration proof."""
import importlib.util,json,tempfile,unittest
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch
from contextlib import contextmanager
import observe as O
p=Path(__file__).with_name('register-role-receipt.py')
s=importlib.util.spec_from_file_location('role_index',p);R=importlib.util.module_from_spec(s);s.loader.exec_module(R)
OLD='3cd2120c442e46e9675ca5b4f6ce9de6e6f08fe9b5337f2eefed1b39fdf4f9a2'
NEW='0110c001cab515f0601141f001a83cf37ece106c81b98e20b438f2e7ec37c0be'
class Controls(unittest.TestCase):
    def test_exact_overlay_proof_and_old_compatible_shape(self):
        R.verify_installed_verifier_overlay({'engineDelta':{}},{})
        m={'engineDelta':{'/app/native-client-install.mjs':{'beforeSha256':OLD,'afterSha256':NEW}},
           'changedSource':{'ops/native-clients/install.mjs':{'sha256':NEW}}}
        e={'baseRuntime':{'installedVerifierSha256':OLD,'installedVerifierCompatibleWithRetainedNativePackage':None},
           'candidateRuntime':{'installedVerifierSha256':NEW,'installedVerifierCompatibleWithRetainedNativePackage':True}}
        R.verify_installed_verifier_overlay(m,e)
        e['candidateRuntime']['installedVerifierCompatibleWithRetainedNativePackage']=False
        with self.assertRaisesRegex(ValueError,'unqualified'):R.verify_installed_verifier_overlay(m,e)
        e['candidateRuntime']['installedVerifierCompatibleWithRetainedNativePackage']=True;e['candidateRuntime']['installedVerifierSha256']=OLD
        with self.assertRaisesRegex(ValueError,'unqualified'):R.verify_installed_verifier_overlay(m,e)
    def test_automation_actual_old_source_only_and_current_engine(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);d=p/'ops/native-clients';d.mkdir(parents=True)
            old=sha256(b'old fixture').hexdigest();new=sha256(b'current fixture').hexdigest()
            (d/'install.mjs').write_bytes(b'current fixture')
            lineage={'contract':'rockingest.native-client-installer-unit-lineage.v1','priorInstallerSha256':old,
                     'controllerInstallerSha256':new,'normalCLI':'unchanged','receiptContract':'rockingest.native-client-build.v1',
                     'unitContract':'rockingest.native-client-build-unit.v1','pinsChangeAllowed':False}
            (d/'installer-lineage.json').write_text(json.dumps(lineage))
            with patch.multiple(O,BBA_INSTALLER=old,UNIT_INSTALLER=new):
                current='a'*40
                self.assertEqual(O.installed_verifier_lineage(p,'engine',current,current,new)['installedVerifierStatus'],'current_source_bytes')
                observed=O.installed_verifier_lineage(p,'auto_patch',O.BBA_NATIVE_ROLE_SOURCE,current,old)
                self.assertEqual(observed['installedVerifierStatus'],'retained_bba_automation_source_bytes')
                self.assertEqual(observed['installedVerifierRoleSourceRevision'],O.BBA_NATIVE_ROLE_SOURCE)
                for role,release,observed in [('engine',current,old),('auto_patch','b'*40,old),('auto_patch',O.BBA_NATIVE_ROLE_SOURCE,'f'*64)]:
                    with self.assertRaises(ValueError):O.installed_verifier_lineage(p,role,release,current,observed)
                lineage['pinsChangeAllowed']=True;(d/'installer-lineage.json').write_text(json.dumps(lineage))
                with self.assertRaises(ValueError):O.installed_verifier_lineage(p,'auto_patch',O.BBA_NATIVE_ROLE_SOURCE,current,old)
    def test_actual_role_versions_probe_uses_light_slice_and_bounded_cpu_shares(self):
        current=Path(__file__).resolve().parents[2]
        commit='a'*40;identity='sha256:'+'b'*64;pin='c'*64;receipt='d'*64
        for role,revision,installer in (('engine',commit,NEW),('auto_patch',O.BBA_NATIVE_ROLE_SOURCE,OLD)):
            with self.subTest(role=role):
                image={'Id':identity,'Config':{'Labels':{'org.opencontainers.image.revision':revision,
                    'de.topomare.rockingest.native-client-pins-sha256':pin}}}
                result={'providers':{},'embeddedPinSha256':pin,'embeddedReceiptSha256':receipt,
                    'embeddedRolePinsSha256':pin,'embeddedInstallerSha256':installer}
                events=[]
                @contextmanager
                def slot():
                    events.append('lock');yield
                def pressure():
                    events.append('pressure')
                def fake(argv,**kwargs):
                    events.append('docker')
                    if argv[:2]==['docker','run']:
                        self.assertEqual(kwargs['timeout'],60)
                        for flag,value in (('--cgroup-parent','topomare-work-light.slice'),('--cpu-shares','128'),
                             ('--network','none'),('--memory','384m'),('--pids-limit','32')):
                            self.assertEqual(argv[argv.index(flag)+1],value)
                        self.assertIn('--read-only',argv);self.assertIn('--rm',argv)
                        self.assertIn(identity,argv);return json.dumps(result).encode()
                    if argv[:3]==['docker','image','inspect']:return json.dumps(image).encode()
                    if argv[:2]==['docker','inspect'] and role=='engine':return identity.encode()
                    self.fail('unexpected command')
                with patch.object(O,'command',side_effect=fake) as run,patch.object(O.work_lane,'heavy_slot',side_effect=slot) as admitted,patch.object(O.release_runtime,'pressure',side_effect=pressure) as guard:
                    proof=O.role_versions(current,{},role,'immutable-reference',commit)
                    self.assertEqual(proof['installedVerifierSha256'],installer)
                    self.assertEqual(sum(c.args[0][:2]==['docker','run'] for c in run.call_args_list),1)
                    admitted.assert_called_once_with();guard.assert_called_once_with()
                    self.assertEqual(events[:3],['lock','pressure','docker'])
    def test_role_versions_stock_kernel_pressure_defers_before_any_docker_metadata(self):
        @contextmanager
        def slot():yield
        # Actual shared pressure() parses kernel PSI. No other host state
        # is needed because the existing start threshold refuses at 5.
        with patch.object(O.work_lane,'heavy_slot',side_effect=slot) as admitted,patch.object(Path,'read_text',return_value='full avg10=5.00 avg60=0.00 avg300=0.00 total=1\n'),patch.object(O,'command') as run:
            for role in ('engine','auto_patch'):
                with self.subTest(role=role):
                    with self.assertRaises(O.work_lane.LaneDeferred) as error:
                        O.role_versions(Path('/unused'),{},role,'immutable-reference','a'*40)
                    self.assertEqual(error.exception.receipt,{'contract':O.work_lane.CONTRACT,'reason':'kernel_io_pressure_refused','started':False})
            self.assertEqual(admitted.call_count,2);run.assert_not_called()
    def test_role_versions_slot_busy_or_missing_pressure_starts_nothing(self):
        @contextmanager
        def slot():yield
        with patch.object(O.work_lane,'heavy_slot',side_effect=O.work_lane.LaneDeferred()) as admitted,patch.object(O.release_runtime,'pressure') as guard,patch.object(O,'command') as run:
            with self.assertRaises(O.work_lane.LaneDeferred):
                O.role_versions(Path('/unused'),{},'engine','immutable-reference','a'*40)
            admitted.assert_called_once_with();guard.assert_not_called();run.assert_not_called()
        with patch.object(O.work_lane,'heavy_slot',side_effect=slot),patch.object(O.release_runtime,'pressure',side_effect=FileNotFoundError),patch.object(O,'command') as run:
            with self.assertRaises(O.work_lane.LaneDeferred) as error:
                O.role_versions(Path('/unused'),{},'engine','immutable-reference','a'*40)
            self.assertEqual(error.exception.receipt['reason'],'native_client_guard_unavailable');run.assert_not_called()
    def test_unattended_seal_emits_same_preprobe_deferral_without_manifest(self):
        import sys,io
        from contextlib import redirect_stdout
        path=Path(__file__).with_name('seal-unattended.py')
        spec=importlib.util.spec_from_file_location('seal_control',path)
        seal=importlib.util.module_from_spec(spec);spec.loader.exec_module(seal)
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);commit='a'*40;tree='b'*40
            manifest={'status':'qualified_run','deadlineHours':48,'sources':[{}, {}, {}],'completeSourceGoldSha256':'c'*64}
            env={'ROCKINGEST_RELEASE_COMMIT':commit,'ROCKINGEST_RELEASE_TREE':tree,'ROCKINGEST_ENGINE_IMAGE':'immutable'}
            @contextmanager
            def slot():yield
            with patch.object(seal,'CURRENT',root),patch.object(seal.freeze,'read_pin',return_value=manifest),patch.object(seal,'active_identity',return_value=(commit,tree)),patch.object(seal,'read',return_value=({},'d'*64)),patch.object(O,'env_current',return_value=env),patch.object(O.work_lane,'heavy_slot',side_effect=slot) as admitted,patch.object(O.release_runtime,'pressure',side_effect=ValueError('wabp_refused')),patch.object(O,'command') as run,patch.object(seal,'dump') as dump,patch.object(seal.os,'geteuid',return_value=0),patch.object(sys,'argv',['seal','--manifest',str(root/'input.json'),'--manifest-sha256','e'*64,'--output',str(root/'output.json')]),redirect_stdout(io.StringIO()) as out:
                with self.assertRaises(SystemExit) as stopped:seal.main()
                self.assertEqual(stopped.exception.code,75)
                self.assertEqual(json.loads(out.getvalue()),{'contract':O.work_lane.CONTRACT,'reason':'wabp_refused','started':False})
                admitted.assert_called_once_with();run.assert_not_called();dump.assert_not_called()
if __name__=='__main__':unittest.main()
