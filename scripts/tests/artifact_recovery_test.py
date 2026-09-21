"""Validate the signed candidate boundary without production credentials."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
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

    def test_cold_recovery_waiver_is_exact_release_scoped_and_signed(self):
        closure = self.directory / 'recovery-closure.json'
        closure.write_bytes(b'fixture recovery closure\n')
        file = self.directory / 'cold-recovery-waiver.json'
        waiver = {
            'schemaVersion': 'rockingest.cold-image-recovery-waiver.v1',
            'status': 'waived',
            'source': self.inventory['source'],
            'closureSha256': recovery.sha(closure),
            'scope': 'cold-image-execution-only',
            'authorizedBy': 'operator',
            'reason': 'operator waived cold recovery for this release',
        }
        def signed(value):
            file.write_bytes(recovery.escrow.encoded(value))
            file.with_suffix('.sig').write_bytes(recovery.run(['ssh-keygen', '-Y', 'sign',
                '-f', str(self.key), '-n', self.signer['namespace']], data=file.read_bytes()))
        signed(waiver)
        self.assertEqual(recovery.signed_cold_recovery_waiver(
            self.directory, self.inventory, self.signer, closure), file.read_bytes())
        for changes in [
            {'source': {'commit': 'd' * 40, 'tree': 'b' * 40}},
            {'closureSha256': 'e' * 64},
            {'scope': 'all-recovery'},
            {'reason': 'anything else'},
        ]:
            signed(waiver | changes)
            with self.subTest(changes=changes), self.assertRaises(AssertionError):
                recovery.signed_cold_recovery_waiver(self.directory, self.inventory, self.signer, closure)
        signed(waiver)
        file.write_bytes(file.read_bytes() + b' ')
        with self.assertRaises(RuntimeError):
            recovery.signed_cold_recovery_waiver(self.directory, self.inventory, self.signer, closure)

    def test_backup_requires_one_full_snapshot_identity(self):
        source = self.root / 'git'; source.mkdir()
        for snapshots in [[], ['a' * 8], ['a' * 64, 'b' * 64]]:
            output = b'\n'.join(recovery.escrow.encoded({'message_type': 'summary', 'snapshot_id': item}) for item in snapshots)
            with patch.object(recovery, 'restic', return_value=output), self.assertRaises(AssertionError):
                recovery.backup_paths([source], 'a' * 40, 'fixture')
        output = recovery.escrow.encoded({'message_type': 'summary', 'snapshot_id': 'a' * 64})
        with patch.object(recovery, 'restic', return_value=output):
            self.assertEqual(recovery.backup_paths([source], 'a' * 40, 'fixture'), 'a' * 64)

    def test_image_identity_accepts_only_docker_hubs_exact_canonical_alias(self):
        digest = 'a' * 64
        explicit = f'docker.io/postgis/postgis@sha256:{digest}'
        canonical = f'postgis/postgis@sha256:{digest}'
        self.assertTrue(recovery.image_reference_matches(explicit, [canonical]))
        self.assertTrue(recovery.image_reference_matches(explicit, [explicit]))
        for rejected in [
            [f'postgis/postgis@sha256:{"b" * 64}'],
            [f'another/postgis@sha256:{digest}'],
            [f'ghcr.io/postgis/postgis@sha256:{digest}'],
        ]:
            self.assertFalse(recovery.image_reference_matches(explicit, rejected))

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
        write('/etc/topomare/rockingest/runtime.env', encode(producer))
        write('/etc/topomare/rockdb/runtime.env', encode(catalog))
        release_target = '/etc/topomare/release-sets/' + 'c' * 64 + '/environments/rockdb.env'
        write(release_target, 'ROCKDB_RELEASE_ID=fixture\n', mode=0o440)
        (root / 'etc/topomare/rockdb/release.env').symlink_to(release_target)
        for name, token, uid in [('evidence', 'e' * 40, 62006), ('source', 's' * 40, 62011)]:
            write('/etc/topomare/rockingest/secrets/' + name, token, gid=62005, mode=0o440)
            write('/etc/topomare/rockdb/secrets/' + name, token, uid=uid, gid=uid, mode=0o400)
        write(producer['ROCKINGEST_INTERNAL_MUTATION_TOKEN_FILE'], 'i' * 40, uid=62005, gid=62005, mode=0o400)
        for name in ['catalog-provider-tls-cert', 'catalog-provider-tls-key']:
            write('/etc/topomare/rockingest/secrets/' + name, 'isolated-' + name, gid=62005, mode=0o440)
        write('/etc/topomare/rockingest/secrets/catalog-provider-ca', 'isolated-public-ca', mode=0o444)
        write('/etc/topomare/rockdb/secrets/rockingest-provider-ca', 'isolated-public-ca', mode=0o444)
        write('/etc/topomare/rockingest/secrets/catalog-provider-ca-key', 'isolated-ca-private-key', mode=0o400)
        write(str(recovery.source_evidence.UNIT), '[Service]\nWorkingDirectory=/opt/topomare/rockdb/current\n')
        arguments = ('/usr/bin/docker compose --project-name rockdb --env-file /etc/topomare/rockdb/runtime.env --env-file /etc/topomare/rockdb/release.env '
            '--file ops/production/compose.yaml --file ops/production/compose.heavy.yaml '
            '--file ops/production/compose.source-evidence.yaml --file /etc/topomare/rockdb/compose.security.yaml --profile core ')
        verify = '/usr/local/libexec/topomare-host-portability/cli.mjs verify-containers --profile /etc/topomare/host-profile.json --service rockdb'
        def lifecycle(arguments, health=False):
            up = arguments + 'up -d --no-build --pull never --wait --wait-timeout 900'
            stop = arguments + 'stop --timeout 90'
            return ('[Service]\nExecStart=\nExecStart=' + up + '\n'
                + ('ExecStartPost=' + verify + '\n' if health else '')
                + 'ExecReload=\nExecReload=' + up + '\nExecReload=' + verify + '\n'
                + 'ExecStop=\nExecStop=' + stop + '\nExecStopPost=\nExecStopPost=-' + stop + '\n')
        write(str(recovery.source_evidence.DROPIN), lifecycle(arguments))
        health_arguments = arguments.replace('--profile core ', '--file /etc/topomare/rockdb/compose.health-compat.yaml --profile core ')
        write('/etc/systemd/system/topomare-rockdb.service.d/zz-health-compat.conf', lifecycle(health_arguments, True), mode=0o644)
        write('/etc/topomare/rockdb/compose.health-compat.yaml', 'services:\n  web:\n    healthcheck:\n      test: [CMD, curl, --fail, http://127.0.0.1:8080/]\n', mode=0o444)
        for name in ['compose.security.yaml', 'compose.heavy.security.yaml']: write('/etc/topomare/rockdb/' + name, 'services: {}\n')
        for name in ['compose.yaml', 'compose.heavy.yaml', 'compose.source-evidence.yaml']:
            write('/opt/topomare/rockdb/current/ops/production/' + name,
                '# ROCKDB_ROCKINGEST_EVIDENCE_TOKEN_SECRET_FILE ROCKDB_ROCKINGEST_SOURCE_TOKEN_SECRET_FILE\nservices: {}\n')
        inventory = self.inventory | {'cutoverPhase': 'evidence_review', 'migrationCeiling': '039_codex_account_login.sql',
            'providerContracts': {'catalogProposalVersion': 2}}
        return root, write, inventory

    def test_evidence_recovery_binds_both_provider_credentials_and_restores_exact_metadata(self):
        root, write, inventory = self.evidence_configuration()
        captured = recovery.source_evidence.capture(inventory, root)
        self.assertEqual(len(captured['files']), 22)
        mutation = next(item for item in captured['files']
            if item['path'] == '/etc/topomare/rockingest/secrets/internal')
        self.assertEqual((mutation['uid'], mutation['gid'], mutation['mode']), (62005, 62005, '0400'))
        recovery.source_evidence.verify_restored(captured, root)
        write('/etc/topomare/rockdb/secrets/source', 'x' * 40, uid=62011, gid=62011, mode=0o400)
        with self.assertRaises(AssertionError): recovery.source_evidence.capture(inventory, root)
        with self.assertRaises(AssertionError): recovery.source_evidence.verify_restored(captured, root)
        self.assertIsNone(recovery.source_evidence.capture(self.inventory, root))

    def test_evidence_recovery_requires_current_runtime_environment_without_legacy_fallback(self):
        root, write, inventory = self.evidence_configuration()
        runtime = root / 'etc/topomare/rockingest/runtime.env'
        captured = recovery.source_evidence.capture(inventory, root)
        self.assertIn('/etc/topomare/rockingest/runtime.env', [item['path'] for item in captured['files']])
        original = runtime.read_bytes()
        runtime.write_bytes(original + b'# altered runtime configuration\n')
        with self.assertRaises(AssertionError): recovery.source_evidence.verify_restored(captured, root)
        runtime.unlink()
        write('/etc/topomare/rockingest/static.env', original)
        with self.assertRaises(FileNotFoundError): recovery.source_evidence.capture(inventory, root)

    def test_release_environment_link_binds_only_an_immutable_target_inside_the_restore(self):
        root, write, inventory = self.evidence_configuration()
        captured = recovery.source_evidence.capture(inventory, root)
        link = root / 'etc/topomare/rockdb/release.env'
        target = os.readlink(link)
        self.assertEqual(captured['symlinks'][0]['target'], target)
        self.assertIn(Path(target), recovery.source_evidence.backup_paths(captured))
        recovery.source_evidence.verify_restored(captured, root)
        for invalid in ['/etc/passwd', '../runtime.env', '/etc/topomare/release-sets/' + 'c' * 64 + '/environments/rockingest.env']:
            link.unlink(); link.symlink_to(invalid)
            with self.subTest(target=invalid), self.assertRaises(AssertionError):
                recovery.source_evidence.capture(inventory, root)
        link.unlink(); link.symlink_to(target)
        os.lchown(link, 62005, 62005)
        with self.assertRaises(AssertionError): recovery.source_evidence.capture(inventory, root)
        os.lchown(link, 0, 0)
        file = root / Path(target).relative_to('/')
        file.chmod(0o600)
        with self.assertRaises(AssertionError): recovery.source_evidence.capture(inventory, root)
        file.chmod(0o440)
        file.write_bytes(b'ROCKDB_RELEASE_ID=changed\n')
        with self.assertRaises(AssertionError): recovery.source_evidence.verify_restored(captured, root)
        file.unlink()
        with self.assertRaises(FileNotFoundError): recovery.source_evidence.capture(inventory, root)

    def test_effective_health_override_is_bound_and_retained_for_recovery(self):
        root, write, inventory = self.evidence_configuration()
        captured = recovery.source_evidence.capture(inventory, root)
        dropin = Path('/etc/systemd/system/topomare-rockdb.service.d/zz-health-compat.conf')
        self.assertIn(dropin, recovery.source_evidence.backup_paths(captured))
        paths = {item['path'] for item in captured['files']}
        self.assertIn(str(dropin), paths)
        self.assertIn('/etc/topomare/rockdb/compose.health-compat.yaml', paths)
        overlay = root / 'etc/topomare/rockdb/compose.health-compat.yaml'
        overlay.write_text('services: {}\n')
        with self.assertRaises(AssertionError): recovery.source_evidence.verify_restored(captured, root)
        unit = root / dropin.relative_to('/')
        original = unit.read_bytes()
        for unsafe in [original.replace(b'--wait-timeout 900', b'--wait-timeout 0'),
                       original.replace(b'--timeout 90', b'--timeout 0'),
                       original.replace(b'--profile core', b'--file /tmp/unknown.yaml --profile core'),
                       original + b'  ExecCondition=/bin/true\n']:
            unit.write_bytes(unsafe)
            with self.assertRaises(AssertionError): recovery.source_evidence.capture(inventory, root)
        unit.unlink()
        with self.assertRaises(FileNotFoundError): recovery.source_evidence.capture(inventory, root)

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

@unittest.skipUnless(os.getuid() == 0, 'isolated root metadata fixtures required')
class RegistryRecoveryTest(unittest.TestCase):
    def setUp(self):
        os.umask(0o077)
        self.temporary = tempfile.TemporaryDirectory(prefix='rockingest-registry-recovery-', dir='/run')
        self.base = Path(self.temporary.name)
        self.root = self.base / 'original'; self.root.mkdir()
        self.registry = recovery.registry_recovery
        self.inventory = {'artifacts': [{'reference': self.registry.REGISTRY + '/rockingest-api@sha256:' + 'a' * 64}]}
        for logical, mode in self.registry.required_files().items():
            self.write(logical, 'isolated-' + logical.name, mode)
        self.write(self.registry.CONFIGURATION, json.dumps({'registry': self.registry.REGISTRY}), 0o600)
        self.write(self.registry.UNIT, (Path(recovery.__file__).parent / self.registry.UNIT.name).read_bytes(), 0o644)
        for logical, mode in [(self.registry.CLIENT_DIRECTORY / 'ca.crt', 0o444), (self.registry.CERTIFICATES / 'ca.crt', 0o600)]:
            self.write(logical, 'isolated-identical-public-ca', mode)
        self.link = self.root / self.registry.DEPENDENCY.relative_to('/')
        self.link.parent.mkdir(parents=True, exist_ok=True)
        self.link.symlink_to(self.registry.UNIT)

    def tearDown(self):
        self.temporary.cleanup()

    def write(self, logical, value, mode):
        file = self.root / logical.relative_to('/')
        file.parent.mkdir(parents=True, exist_ok=True)
        if file.exists() or file.is_symlink(): file.unlink()
        file.write_bytes(value if isinstance(value, bytes) else value.encode())
        file.chmod(mode)
        return file

    def test_exact_registry_bootstrap_survives_a_separate_restore(self):
        receipt = self.registry.capture(self.inventory, self.root)
        self.assertEqual(len(receipt['files']), 10)
        restored = self.base / 'restored'
        shutil.copytree(self.root, restored, symlinks=True)
        self.registry.verify_restored(receipt, restored)
        certificate = restored / (self.registry.CLIENT_DIRECTORY / 'client.cert').relative_to('/')
        certificate.write_bytes(b'another-client-certificate')
        with self.assertRaises(AssertionError): self.registry.verify_restored(receipt, restored)
        self.assertIsNone(self.registry.capture({'artifacts': [{'reference': '127.0.0.1:5055/topomare/old@sha256:' + 'a' * 64}]}, self.root))

    def test_registry_unit_and_startup_dependency_are_exact(self):
        receipt = self.registry.capture(self.inventory, self.root)
        unit = self.root / self.registry.UNIT.relative_to('/')
        original = unit.read_bytes()
        unit.write_bytes(original + b'ExecStart=/bin/true\n')
        with self.assertRaises(AssertionError): self.registry.capture(self.inventory, self.root)
        with self.assertRaises(AssertionError): self.registry.verify_restored(receipt, self.root)
        unit.write_bytes(original)
        self.link.unlink(); self.link.symlink_to('/etc/systemd/system/unreviewed.service')
        with self.assertRaises(AssertionError): self.registry.capture(self.inventory, self.root)
        with self.assertRaises(AssertionError): self.registry.verify_restored(receipt, self.root)
        self.link.unlink()
        with self.assertRaises(FileNotFoundError): self.registry.capture(self.inventory, self.root)
        self.link.write_text(str(self.registry.UNIT))
        with self.assertRaises(AssertionError): self.registry.capture(self.inventory, self.root)

    def test_registry_credentials_require_complete_exact_files_and_metadata(self):
        receipt = self.registry.capture(self.inventory, self.root)
        for item in receipt['files']:
            path = self.root / Path(item['path']).relative_to('/')
            previous = path.stat().st_mode
            path.chmod(0o666)
            with self.subTest(path=item['path']), self.assertRaises(AssertionError): self.registry.capture(self.inventory, self.root)
            path.chmod(previous)
        key = self.root / (self.registry.CLIENT_DIRECTORY / 'client.key').relative_to('/')
        key.unlink()
        with self.assertRaises(AssertionError): self.registry.capture(self.inventory, self.root)
        with self.assertRaises(AssertionError): self.registry.verify_restored(receipt, self.root)

    def test_registry_ca_mirror_and_complete_signed_closure_cannot_be_omitted(self):
        receipt = self.registry.capture(self.inventory, self.root)
        incomplete = dict(receipt, files=receipt['files'][:-1])
        with self.assertRaises(AssertionError): self.registry.verify_restored(incomplete, self.root)
        self.write(self.registry.CLIENT_DIRECTORY / 'ca.crt', 'another-ca', 0o444)
        with self.assertRaises(AssertionError): self.registry.capture(self.inventory, self.root)
        with self.assertRaises(AssertionError): self.registry.verify_restored(receipt, self.root)

    def test_registry_endpoint_directory_and_backup_link_allowlist_fail_closed(self):
        bad = {'artifacts': [{'reference': '169.254.74.1:5056/topomare/api@sha256:' + 'a' * 64}]}
        with self.assertRaises(AssertionError): self.registry.capture(bad, self.root)
        directory = self.root / self.registry.CLIENT_DIRECTORY.relative_to('/')
        directory.chmod(0o755)
        with self.assertRaises(AssertionError): self.registry.capture(self.inventory, self.root)
        directory.chmod(0o700)
        (directory / 'unexpected.key').write_text('unreviewed')
        with self.assertRaises(AssertionError): self.registry.capture(self.inventory, self.root)
        unit = self.base / 'unit'; unit.write_text('fixture')
        link = self.base / 'allowed'; link.symlink_to(unit)
        with patch.object(recovery, 'ROOT', self.base), patch.object(self.registry, 'UNIT', unit), patch.object(self.registry, 'DEPENDENCY', link):
            self.assertEqual(recovery.compact_paths([link]), [link])
            other = self.base / 'unapproved'; other.symlink_to(unit)
            with self.assertRaises(AssertionError): recovery.compact_paths([other])

@unittest.skipUnless(os.getuid() == 0, 'isolated root source and metadata fixtures required')
class HostToolRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='host-tool-recovery-', dir='/run')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / 'host'
        self.root.mkdir(mode=0o700)
        self.tools = recovery.host_tools
        self.source = self.root / self.tools.SOURCE_ROOT.relative_to('/')
        self.source.mkdir(parents=True, mode=0o700)
        self.tool_root = self.root / self.tools.TOOL_ROOT.relative_to('/')
        self.tool_root.mkdir(parents=True, mode=0o700)
        self.inventory = {'schemaVersion': 'rockingest.oci-release-inventory.v4', 'cutoverPhase': 'evidence_review',
                          'migrationCeiling': '039_codex_account_login.sql'}
        self.tools.git(self.source, ['init', '--quiet'])
        self.tools.git(self.source, ['config', 'user.name', 'Synthetic host tools'])
        self.tools.git(self.source, ['config', 'user.email', 'fixture@invalid'])
        self.tools.git(self.source, ['remote', 'add', 'origin', self.tools.REPOSITORY])
        bindings = []
        for filename in self.tools.FILES:
            body = ('// immutable synthetic host tool: ' + filename + '\n').encode()
            source_path = self.tools.source_path(filename)
            file = self.source / source_path
            file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            file.write_bytes(body)
            target = self.tool_root / filename
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            target.write_bytes(body)
            mode = self.tools.UPDATED_MODES.get(filename, '0644')
            target.chmod(int(mode, 8))
            bindings.append({'path': filename, 'sourcePath': source_path, 'sha256': recovery.sha(target),
                             'bytes': len(body), 'mode': mode, 'uid': 0, 'gid': 0})
        self.tools.git(self.source, ['add', '.'])
        self.tools.git(self.source, ['commit', '--quiet', '-m', 'Synthetic exact host-tool source'])
        self.provenance = {'schemaVersion': 'topomare.installed-host-tools.v1', 'sourceRepository': self.tools.REPOSITORY,
            'source': {'commit': self.tools.git(self.source, ['rev-parse', 'HEAD']).decode().strip(),
                       'tree': self.tools.git(self.source, ['rev-parse', 'HEAD^{tree}']).decode().strip()},
            'installedRoot': str(self.tools.TOOL_ROOT), 'files': bindings}
        self.write_provenance()
        alias = self.root / self.tools.ALIAS.relative_to('/')
        alias.write_text("#!/bin/sh\nexec /usr/bin/node '/usr/local/libexec/topomare-host-portability/release-manager.mjs' \"$@\"\n")
        alias.chmod(0o755)

    def write_provenance(self):
        file = self.root / self.tools.PROVENANCE.relative_to('/')
        if file.exists(): file.unlink()
        file.write_bytes(recovery.escrow.encoded(self.provenance))
        file.chmod(0o444)

    def test_exact_installed_tools_and_independent_source_restore_together(self):
        receipt = self.tools.capture(self.inventory, self.root)
        self.assertEqual(receipt['schemaVersion'], 'rockingest.host-tool-recovery.v2')
        self.assertEqual(receipt['provenance'], self.provenance)
        self.assertIn('service-sentinel.mjs', self.tools.FILES)
        self.assertEqual(self.tools.UPDATED_MODES['service-sentinel.mjs'], '0555')
        self.assertEqual(len(receipt['files']), len(self.tools.FILES) + 1)
        restored = Path(self.temporary.name) / 'restored'
        shutil.copytree(self.root, restored, symlinks=True)
        self.tools.verify_restored(receipt, restored)
        self.assertEqual(self.tools.capture(self.inventory, restored), receipt)
        file = restored / self.tools.TOOL_ROOT.relative_to('/') / 'release-manager.mjs'
        file.chmod(0o600)
        file.write_text('// substituted manager\n')
        file.chmod(0o555)
        with self.assertRaises(AssertionError): self.tools.verify_restored(receipt, restored)

    def test_historical_closures_require_no_new_tool_record(self):
        for phase in ['local_parser_releases', 'api_control_retirement']:
            self.assertIsNone(self.tools.capture({'cutoverPhase': phase}, Path('/missing-historical-host')))
        with self.assertRaises(AssertionError): self.tools.capture(self.inventory | {'migrationCeiling': '030_local_parser_releases.sql'}, self.root)

    def test_source_identity_and_exact_source_paths_cannot_be_relabelled(self):
        original = json.loads(json.dumps(self.provenance))
        for mutate in [lambda value: value['source'].update(commit='a' * 40),
                       lambda value: value['source'].update(tree='b' * 40),
                       lambda value: value['files'][0].update(sourcePath='another/repository/file'),
                       lambda value: value['files'].pop(),
                       lambda value: value.update(sourceRepository='https://github.com/another/owner')]:
            self.provenance = json.loads(json.dumps(original))
            mutate(self.provenance); self.write_provenance()
            with self.assertRaises(AssertionError): self.tools.capture(self.inventory, self.root)

    def test_installed_modes_file_set_and_alias_are_part_of_the_closure(self):
        file = self.tool_root / 'lib/contract.mjs'
        file.chmod(0o666)
        with self.assertRaises(AssertionError): self.tools.capture(self.inventory, self.root)
        file.chmod(0o444)
        extra = self.tool_root / 'unknown.mjs'; extra.write_text('unreviewed code\n')
        with self.assertRaises(AssertionError): self.tools.capture(self.inventory, self.root)
        extra.unlink()
        alias = self.root / self.tools.ALIAS.relative_to('/')
        original = alias.read_bytes()
        for substitute in [b'#!/bin/sh\nexec /bin/true "$@"\n', original + b'# changed\n']:
            alias.write_bytes(substitute); alias.chmod(0o755)
            with self.assertRaises(AssertionError): self.tools.capture(self.inventory, self.root)
        alias.write_bytes(original); alias.chmod(0o777)
        with self.assertRaises(AssertionError): self.tools.capture(self.inventory, self.root)
        alias.unlink(); alias.symlink_to(self.tools.TOOL_ROOT / 'release-manager.mjs')
        with self.assertRaises(AssertionError): self.tools.capture(self.inventory, self.root)

    def test_historical_symlink_receipt_remains_verifiable(self):
        alias = self.root / self.tools.ALIAS.relative_to('/')
        alias.unlink(); alias.symlink_to(self.tools.TOOL_ROOT / 'release-manager.mjs')
        receipt = self.tools.capture(self.inventory, self.root, legacy=True)
        self.assertEqual(receipt['schemaVersion'], 'rockingest.host-tool-recovery.v1')
        self.tools.verify_restored(receipt, self.root)

    def test_changed_source_checkout_or_missing_git_objects_cannot_pass_restore(self):
        receipt = self.tools.capture(self.inventory, self.root)
        changed = self.source / self.provenance['files'][0]['sourcePath']
        changed.write_text('uncommitted source substitution\n')
        with self.assertRaises(AssertionError): self.tools.capture(self.inventory, self.root)
        changed.write_bytes((self.tool_root / self.provenance['files'][0]['path']).read_bytes())
        self.tools.git(self.source, ['remote', 'set-url', 'origin', 'https://github.com/another/owner'])
        with self.assertRaises(AssertionError): self.tools.verify_restored(receipt, self.root)
        self.tools.git(self.source, ['remote', 'set-url', 'origin', self.tools.REPOSITORY])
        shutil.rmtree(self.source / '.git/objects')
        with self.assertRaises(AssertionError): self.tools.verify_restored(receipt, self.root)

if __name__ == '__main__':
    unittest.main()
