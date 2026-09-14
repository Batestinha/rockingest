"""Validate the signed candidate boundary without production credentials."""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location('recovery', Path(__file__).resolve().parents[2] / 'ops/local-release/artifact-recovery.py')
recovery = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(recovery)

@unittest.skipUnless(os.getuid() == 0, 'isolated root fixtures required')
class ArtifactRecoveryTest(unittest.TestCase):
    def setUp(self):
        os.umask(0o077)
        self.temporary = tempfile.TemporaryDirectory(prefix='rockingest-artifact-test-', dir='/run')
        self.root = Path(self.temporary.name)
        self.root_patch = patch.object(recovery, 'ROOT', self.root)
        self.root_patch.start()
        (self.root / 'artifacts').mkdir(mode=0o700)
        self.directory = self.root / 'artifacts' / ('release-' + 'a' * 40)
        self.directory.mkdir(mode=0o700)
        (self.directory / 'images').mkdir(mode=0o700)
        self.key = self.root / 'key'
        recovery.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', str(self.key)])
        self.trust = self.root / 'allowed-signers'
        self.trust.write_bytes((recovery.escrow.PRINCIPAL + ' ').encode() + self.key.with_suffix('.pub').read_bytes())
        self.signer = {'principal': recovery.escrow.PRINCIPAL, 'namespace': recovery.escrow.NAMESPACE,
            'allowedSignersFile': str(self.trust), 'allowedSignersSha256': recovery.sha(self.trust)}
        self.profile = {'security': {'localReleaseSigner': self.signer}}
        self.inventory = {'schemaVersion': 'rockingest.oci-release-inventory.v4',
            'source': {'commit': 'a' * 40, 'tree': 'b' * 40}, 'artifacts': [{'role': role} for role in recovery.ROLES]}
        self.prepare()

    def tearDown(self):
        self.root_patch.stop()
        self.temporary.cleanup()

    def prepare(self):
        file = self.directory / 'images/inventory.json'
        file.write_bytes(recovery.escrow.encoded(self.inventory))
        (self.directory / 'candidate-release.json').write_bytes(recovery.escrow.encoded({
            'inventorySha256': recovery.sha(file), 'source': self.inventory['source']}))
        (self.directory / 'inventory.bundle').write_bytes(recovery.run(['ssh-keygen', '-Y', 'sign',
            '-f', str(self.key), '-n', self.signer['namespace']], data=file.read_bytes()))

    def test_exact_seven_role_signed_candidate_is_required(self):
        self.assertEqual(recovery.candidate(self.directory, self.profile)[0], self.inventory)
        self.inventory['artifacts'].pop()
        self.prepare()
        with self.assertRaises(AssertionError): recovery.candidate(self.directory, self.profile)

    def test_source_inventory_and_signature_tampering_are_rejected(self):
        file = self.directory / 'images/inventory.json'
        file.write_bytes(file.read_bytes() + b' ')
        with self.assertRaises(AssertionError): recovery.candidate(self.directory, self.profile)
        self.prepare()
        file = self.directory / 'inventory.bundle'
        file.write_bytes(file.read_bytes().replace(b'U1NI', b'U2NI'))
        with self.assertRaises(RuntimeError): recovery.candidate(self.directory, self.profile)

    def test_backup_cannot_expand_to_host_root_or_recursive_restore_storage(self):
        git = self.root / 'git'; git.mkdir()
        child = git / 'repository'; child.mkdir()
        self.assertEqual(recovery.compact_paths([git, child]), [git])
        for path in [Path('/'), self.root, Path('/etc'), Path('/var/lib')]:
            with self.assertRaises(AssertionError): recovery.compact_paths([path])
        restored = self.root / 'artifacts/recovery-restores'; restored.mkdir()
        with self.assertRaises(AssertionError): recovery.compact_paths([restored])
        link = self.root / 'symlink'; link.symlink_to(git)
        with self.assertRaises(AssertionError): recovery.compact_paths([link])

if __name__ == '__main__':
    unittest.main()
