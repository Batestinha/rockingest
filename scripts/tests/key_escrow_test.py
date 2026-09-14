"""Root-only native cryptography tests using disposable /run fixtures."""
import importlib.util
import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location('escrow', Path(__file__).resolve().parents[2] / 'ops/local-release/key-escrow.py')
escrow = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(escrow)


@unittest.skipUnless(os.getuid() == 0, 'isolated root fixtures required')
class KeyEscrowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.umask(0o077)
        cls.temporary = tempfile.TemporaryDirectory(prefix='rockingest-escrow-test-', dir='/run')
        cls.root = Path(cls.temporary.name)
        cls.signer = cls.root / 'signer'
        escrow.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', str(cls.signer)])
        cls.identity = escrow.run(['age-keygen'])
        fd = escrow.memory_file('fixture-identity', cls.identity)
        try:
            cls.recipient = escrow.run(['age-keygen', '-y', f'/proc/self/fd/{fd}'], pass_fds=(fd,))
        finally:
            os.close(fd)
        cls.values = {'host-signing-key': cls.signer.read_bytes(), 'restic-repository': b'a' * 64, 'restic-upload': b'b' * 64}
        cls.repository = str(cls.root / 'repository')
        fd = escrow.memory_file('fixture-repository', cls.values['restic-repository'])
        try:
            escrow.run([escrow.RESTIC, '--no-cache', '--repo', cls.repository, '--password-file', f'/proc/self/fd/{fd}', 'init'], pass_fds=(fd,))
        finally:
            os.close(fd)
        cls.password_file = str(cls.root / 'upload.htpasswd')
        escrow.run(['htpasswd', '-Bci', cls.password_file, 'production-target'], data=cls.values['restic-upload'] + b'\n')

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def setUp(self):
        self.case = tempfile.TemporaryDirectory(dir=self.root)
        self.folder = Path(self.case.name)
        for name in ('receiver', 'vault', 'incoming'):
            escrow.directory(self.folder / name, create=True)
        self.patches = patch.multiple(escrow, RECEIVER=self.folder / 'receiver', VAULT=self.folder / 'vault',
            INCOMING=self.folder / 'incoming', TRUST=self.folder / 'allowed-signers',
            REPOSITORY=self.repository, UPLOAD_PASSWORD_FILE=self.password_file)
        self.patches.start()
        escrow.immutable(escrow.TRUST, (escrow.PRINCIPAL + ' ').encode() + self.signer.with_suffix('.pub').read_bytes(), 0o444)
        escrow.immutable(escrow.RECEIVER / 'recipient.txt', self.recipient, 0o444)
        escrow.immutable(escrow.RECEIVER / 'identity.cred', b'disposable sealed identity placeholder')

    def tearDown(self):
        self.patches.stop()
        self.case.cleanup()

    def pack(self, values=None, extra=None):
        output = io.BytesIO()
        with tarfile.open(fileobj=output, mode='w', format=tarfile.USTAR_FORMAT) as archive:
            for name, data in sorted((values or self.values).items()):
                member = tarfile.TarInfo(name)
                member.mode = 0o400
                member.size = len(data)
                archive.addfile(member, io.BytesIO(data))
            if extra:
                archive.addfile(extra)
        return output.getvalue()

    def prepare(self, changes=None):
        ciphertext = escrow.run(['age', '--encrypt', '--recipient', self.recipient.decode().strip()], data=self.pack())
        manifest = {'schemaVersion': 'rockingest.authority-key-escrow.v1', 'ciphertextSha256': escrow.digest(ciphertext),
            'recipient': self.recipient.decode().strip(), 'principal': escrow.PRINCIPAL, 'namespace': escrow.NAMESPACE,
            'trustSha256': escrow.digest(escrow.TRUST.read_bytes()), 'sourceBindings': {},
            'createdAt': '2026-09-14T00:00:00+00:00', 'members': sorted(escrow.MEMBERS)}
        manifest.update(changes or {})
        for name, data in [('keys.age', ciphertext), ('manifest.json', escrow.encoded(manifest)),
            ('manifest.sig', escrow.run(['ssh-keygen', '-Y', 'sign', '-f', str(self.signer), '-n', escrow.NAMESPACE], data=escrow.encoded(manifest)))]:
            escrow.immutable(escrow.INCOMING / name, data)
        return manifest

    def fake_unseal(self, args, **kwargs):
        if args[0] == 'systemd-creds':
            self.assertEqual(args, ['systemd-creds', 'decrypt', '--name=' + escrow.CREDENTIAL, str(escrow.RECEIVER / 'identity.cred'), '-'])
            return self.identity
        return self.native_run(args, **kwargs)

    def test_recovered_keys_sign_open_restic_and_verify_upload_without_plaintext_files(self):
        manifest = self.prepare()
        self.native_run = escrow.run
        with patch.object(escrow, 'run', self.fake_unseal):
            report = escrow.import_keys()
            self.assertEqual(escrow.import_keys(), report)
        self.assertTrue(report['hostSignerVerified'] and report['repositoryKeyVerified'] and report['uploadKeyVerified'])
        self.assertFalse(report['networkRequired'])
        self.assertEqual(report['plaintextFilesWritten'], 0)
        retained = escrow.VAULT / manifest['ciphertextSha256']
        self.assertEqual({p.name for p in retained.iterdir()}, {'keys.age', 'manifest.json', 'manifest.sig', 'verification.json'})
        for file in retained.iterdir():
            self.assertEqual(file.stat().st_mode & 0o777, 0o400)
            self.assertNotIn(b'OPENSSH PRIVATE KEY', file.read_bytes())

    def test_manifest_tamper_fails_before_unsealing(self):
        self.prepare()
        manifest = escrow.INCOMING / 'manifest.json'
        manifest.chmod(0o600)
        value = json.loads(manifest.read_bytes())
        value['createdAt'] = '2027-01-01T00:00:00+00:00'
        manifest.write_bytes(escrow.encoded(value))
        with self.assertRaisesRegex(RuntimeError, 'ssh-keygen failed'):
            escrow.verify_folder(escrow.INCOMING)

    def test_ciphertext_tamper_and_wrong_recipient_fail_before_unsealing(self):
        self.prepare()
        ciphertext = escrow.INCOMING / 'keys.age'
        ciphertext.chmod(0o600)
        ciphertext.write_bytes(ciphertext.read_bytes()[:-1] + b'!')
        with self.assertRaises(AssertionError):
            escrow.verify_folder(escrow.INCOMING)
        for file in escrow.INCOMING.iterdir():
            file.unlink()
        self.prepare({'recipient': 'age1' + 'x' * 58})
        with self.assertRaises(AssertionError):
            escrow.verify_folder(escrow.INCOMING)

    def test_unknown_tar_members_links_duplicate_keys_and_trailing_payload_are_rejected(self):
        self.assertEqual(escrow.unpack_keys(self.pack()), self.values)
        link = tarfile.TarInfo('host-signing-key'); link.type = tarfile.SYMTYPE; link.linkname = '/etc/shadow'
        extra = tarfile.TarInfo('../escape')
        for data in (self.pack(extra=link), self.pack(extra=extra), self.pack() + b'x' * 512,
                     self.pack(self.values | {'restic-upload': b'bad'}), self.pack()[:1024]):
            with self.subTest(length=len(data)), self.assertRaises((AssertionError, tarfile.TarError)):
                escrow.unpack_keys(data)

    def test_storage_rejects_symlinks_public_keys_hardlinks_and_unknown_files(self):
        file = self.folder / 'private'
        escrow.immutable(file, b'fixture')
        self.assertEqual(escrow.private_file(file), b'fixture')
        file.chmod(0o644)
        with self.assertRaises(AssertionError): escrow.private_file(file)
        file.chmod(0o400)
        link = self.folder / 'link'; link.symlink_to(file)
        with self.assertRaises(AssertionError): escrow.private_file(link)
        link.unlink(); os.link(file, link)
        with self.assertRaises(AssertionError): escrow.private_file(file)
        escrow.immutable(escrow.INCOMING / 'undeclared', b'fixture')
        with self.assertRaises(AssertionError): escrow.import_keys()

    def test_version_capacity_fails_closed(self):
        self.prepare()
        for value in range(10): escrow.directory(escrow.VAULT / f'{value:064x}', create=True)
        self.native_run = escrow.run
        with patch.object(escrow, 'run', self.fake_unseal), self.assertRaisesRegex(AssertionError, 'version capacity'):
            escrow.import_keys()

if __name__ == '__main__':
    unittest.main()
