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

    def test_restore_scratch_is_retained_when_recovery_fails(self):
        with self.assertRaisesRegex(RuntimeError, 'engine still running'):
            with recovery.restoration_directory(self.root) as failed:
                (failed / 'fixture').write_text('restored image')
                raise RuntimeError('engine still running')
        self.assertEqual((failed / 'fixture').read_text(), 'restored image')
        with recovery.restoration_directory(self.root) as successful:
            (successful / 'fixture').write_text('restored image')
        self.assertFalse(successful.exists())

    def test_deployment_evidence_requires_the_exact_signed_source_and_images(self):
        for image in self.inventory['artifacts']:
            image.update(runtimeKey=image['role'], reference='127.0.0.1:5055/fixture@sha256:' + 'c' * 64)
        self.prepare()
        receipt = {'sourceCommit': self.inventory['source']['commit'], 'status': 'successful',
            'inventorySha256': recovery.sha(self.directory / 'images/inventory.json'),
            'imageDigests': {image['runtimeKey']: image['reference'] for image in self.inventory['artifacts']}}
        file = self.directory / 'deployment-receipt.json'
        def signed(value):
            file.write_bytes(recovery.escrow.encoded(value))
            file.with_suffix('.sig').write_bytes(recovery.run(['ssh-keygen', '-Y', 'sign',
                '-f', str(self.key), '-n', self.signer['namespace']], data=file.read_bytes()))
        signed(receipt)
        self.assertEqual(recovery.signed_deployment_receipt(self.directory, self.inventory, self.signer), file.read_bytes())
        for changes in [{'sourceCommit': 'd' * 40}, {'status': 'failed'}, {'inventorySha256': 'e' * 64}, {'imageDigests': {}}]:
            signed(receipt | changes)
            with self.subTest(changes=changes), self.assertRaises(AssertionError):
                recovery.signed_deployment_receipt(self.directory, self.inventory, self.signer)
        signed(receipt)
        file.write_bytes(file.read_bytes() + b' ')
        with self.assertRaises(RuntimeError): recovery.signed_deployment_receipt(self.directory, self.inventory, self.signer)

    def test_backup_requires_one_full_snapshot_identity(self):
        source = self.root / 'git'; source.mkdir()
        for snapshots in [[], ['a' * 8], ['a' * 64, 'b' * 64]]:
            output = b'\n'.join(recovery.escrow.encoded({'message_type': 'summary', 'snapshot_id': item}) for item in snapshots)
            with patch.object(recovery, 'restic', return_value=output), self.assertRaises(AssertionError):
                recovery.backup_paths([source], 'a' * 40, 'fixture')
        output = recovery.escrow.encoded({'message_type': 'summary', 'snapshot_id': 'a' * 64})
        with patch.object(recovery, 'restic', return_value=output):
            self.assertEqual(recovery.backup_paths([source], 'a' * 40, 'fixture'), 'a' * 64)

@unittest.skipUnless(os.getuid() == 0, 'isolated root metadata fixtures required')
class SourceEvidenceRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='rockingest-source-recovery-', dir='/run')
        self.root = Path(self.temporary.name)
        self.inventory = {'schemaVersion': 'rockingest.oci-release-inventory.v4', 'cutoverPhase': 'local_parser_releases'}

    def tearDown(self):
        self.temporary.cleanup()

    def evidence_configuration(self):
        root = self.root / 'source-evidence'; root.mkdir()
        def write(logical, value, uid=0, gid=0, mode=0o600):
            file = root / Path(logical).relative_to('/')
            file.parent.mkdir(parents=True, exist_ok=True)
            if file.exists(): file.unlink()
            file.write_bytes(value if isinstance(value, bytes) else value.encode())
            file.chmod(mode); os.chown(file, uid, gid)
            return file
        producer = {'ROCKINGEST_CATALOG_EVIDENCE_TOKEN_FILE': '/etc/topomare/rockingest/secrets/evidence',
            'ROCKINGEST_CATALOG_SOURCE_TOKEN_FILE': '/etc/topomare/rockingest/secrets/source',
            'ROCKINGEST_INTERNAL_MUTATION_TOKEN_FILE': '/etc/topomare/rockingest/secrets/internal',
            'ROCKINGEST_CATALOG_PROVIDER_TLS_CERT_FILE': '/etc/topomare/rockingest/secrets/catalog-provider-tls-cert',
            'ROCKINGEST_CATALOG_PROVIDER_TLS_KEY_FILE': '/etc/topomare/rockingest/secrets/catalog-provider-tls-key'}
        catalog = {'ROCKDB_SOURCE_EVIDENCE_ENABLED': 'true',
            'ROCKDB_ROCKINGEST_EVIDENCE_TOKEN_SECRET_FILE': '/etc/topomare/rockdb/secrets/evidence',
            'ROCKDB_ROCKINGEST_SOURCE_TOKEN_SECRET_FILE': '/etc/topomare/rockdb/secrets/source',
            'ROCKDB_ROCKINGEST_EVIDENCE_ORIGIN': 'https://rockingest-provider:4103',
            'ROCKDB_MEDIA_ROCKINGEST_SOURCE_ORIGIN': 'https://rockingest-provider:4103',
            'ROCKDB_ROCKINGEST_PROVIDER_CA_FILE': '/etc/topomare/rockdb/secrets/rockingest-provider-ca'}
        for name in ['ROCKINGEST_TOPO', 'ACCESS_FEATURE', 'ACCESS_MAP', 'PLACE_CONTEXT']: catalog['ROCKDB_ENABLE_' + name] = 'true'
        encode = lambda values: ''.join(key + '=' + value + '\n' for key, value in values.items())
        write('/etc/topomare/rockingest/static.env', encode(producer))
        write('/etc/topomare/rockdb/runtime.env', encode(catalog))
        write('/etc/topomare/rockdb/release.env', 'ROCKDB_RELEASE_ID=fixture\n')
        for name, token, uid in [('evidence', 'e' * 40, 62006), ('source', 's' * 40, 62011)]:
            write('/etc/topomare/rockingest/secrets/' + name, token, gid=62005, mode=0o440)
            write('/etc/topomare/rockdb/secrets/' + name, token, uid=uid, gid=uid, mode=0o400)
        write(producer['ROCKINGEST_INTERNAL_MUTATION_TOKEN_FILE'], 'i' * 40, gid=62005, mode=0o440)
        for name in ['catalog-provider-tls-cert', 'catalog-provider-tls-key']:
            write('/etc/topomare/rockingest/secrets/' + name, 'isolated-' + name, gid=62005, mode=0o440)
        write('/etc/topomare/rockingest/secrets/catalog-provider-ca', 'isolated-public-ca', mode=0o444)
        write('/etc/topomare/rockdb/secrets/rockingest-provider-ca', 'isolated-public-ca', mode=0o444)
        write('/etc/topomare/rockingest/secrets/catalog-provider-ca-key', 'isolated-ca-private-key', mode=0o400)
        write(str(recovery.source_evidence.UNIT), '[Service]\nWorkingDirectory=/opt/topomare/rockdb/current\n')
        arguments = ('/usr/bin/docker compose --project-name rockdb --env-file /etc/topomare/rockdb/runtime.env --env-file /etc/topomare/rockdb/release.env '
            '--file ops/production/compose.yaml --file ops/production/compose.heavy.yaml '
            '--file ops/production/compose.source-evidence.yaml --file /etc/topomare/rockdb/compose.security.yaml --profile core ')
        write(str(recovery.source_evidence.DROPIN), '[Service]\nExecStart=\nExecStart=' + arguments + 'up -d --no-build --pull never\nExecStop=\nExecStop=' + arguments + 'stop\n')
        for name in ['compose.security.yaml', 'compose.heavy.security.yaml']: write('/etc/topomare/rockdb/' + name, 'services: {}\n')
        for name in ['compose.yaml', 'compose.heavy.yaml', 'compose.source-evidence.yaml']:
            write('/opt/topomare/rockdb/current/ops/production/' + name,
                '# ROCKDB_ROCKINGEST_EVIDENCE_TOKEN_SECRET_FILE ROCKDB_ROCKINGEST_SOURCE_TOKEN_SECRET_FILE\nservices: {}\n')
        inventory = self.inventory | {'cutoverPhase': 'evidence_review', 'migrationCeiling': '037_qr_capture_requests.sql',
            'providerContracts': {'catalogProposalVersion': 2}}
        return root, write, inventory

    def test_evidence_recovery_binds_both_provider_credentials_and_restores_exact_metadata(self):
        root, write, inventory = self.evidence_configuration()
        captured = recovery.source_evidence.capture(inventory, root)
        self.assertEqual(len(captured['files']), 20)
        recovery.source_evidence.verify_restored(captured, root)
        write('/etc/topomare/rockdb/secrets/source', 'x' * 40, uid=62011, gid=62011, mode=0o400)
        with self.assertRaises(AssertionError): recovery.source_evidence.capture(inventory, root)
        with self.assertRaises(AssertionError): recovery.source_evidence.verify_restored(captured, root)
        self.assertIsNone(recovery.source_evidence.capture(self.inventory, root))

    def test_evidence_recovery_requires_exact_tls_ca_mirror_and_retains_private_keys(self):
        root, write, inventory = self.evidence_configuration()
        captured = recovery.source_evidence.capture(inventory, root)
        self.assertTrue(captured['providerTlsCaMirrorVerified'])
        write('/etc/topomare/rockdb/secrets/rockingest-provider-ca', 'wrong-public-ca', mode=0o444)
        with self.assertRaises(AssertionError): recovery.source_evidence.capture(inventory, root)
        with self.assertRaises(AssertionError): recovery.source_evidence.verify_restored(captured, root)
        write('/etc/topomare/rockdb/secrets/rockingest-provider-ca', 'isolated-public-ca', mode=0o444)
        (root / 'etc/topomare/rockingest/secrets/catalog-provider-ca-key').unlink()
        with self.assertRaises(FileNotFoundError): recovery.source_evidence.capture(inventory, root)

    def test_evidence_recovery_rejects_missing_or_public_tokens_and_an_omitted_overlay(self):
        root, write, inventory = self.evidence_configuration()
        secret = root / 'etc/topomare/rockingest/secrets/source'
        secret.chmod(0o444)
        with self.assertRaises(AssertionError): recovery.source_evidence.capture(inventory, root)
        secret.chmod(0o440)
        dropin = root / recovery.source_evidence.DROPIN.relative_to('/')
        previous = dropin.read_bytes()
        dropin.write_bytes(previous.replace(b'--file ops/production/compose.source-evidence.yaml ', b''))
        with self.assertRaises(AssertionError): recovery.source_evidence.capture(inventory, root)
        dropin.write_bytes(previous.replace(b'--profile core', b'--file /tmp/unreviewed.yaml --profile core'))
        with self.assertRaises(AssertionError): recovery.source_evidence.capture(inventory, root)
        dropin.write_bytes(previous)
        secret.unlink()
        with self.assertRaises(FileNotFoundError): recovery.source_evidence.capture(inventory, root)

if __name__ == '__main__':
    unittest.main()
