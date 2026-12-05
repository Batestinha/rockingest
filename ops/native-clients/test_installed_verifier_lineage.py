"""Portable role-specific installed-verifier lineage and migration proof."""
import importlib.util,json,tempfile,unittest
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch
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
                def fake(argv,**kwargs):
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
                with patch.object(O,'command',side_effect=fake) as run:
                    proof=O.role_versions(current,{},role,'immutable-reference',commit)
                    self.assertEqual(proof['installedVerifierSha256'],installer)
                    self.assertEqual(sum(c.args[0][:2]==['docker','run'] for c in run.call_args_list),1)
if __name__=='__main__':unittest.main()
