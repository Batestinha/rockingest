#!/usr/bin/python3
"""Independent recovery of the host signer and Restic keys; plaintext stays in RAM."""
import datetime
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
import traceback

RECEIVER = Path('/etc/topomare/recovery-node/rockingest-authority-escrow')
VAULT = Path('/srv/topomare-recovery/rockingest-authority-escrow')
INCOMING = Path('/run/topomare-rockingest-key-escrow-input')
EXPORT = Path('/srv/topomare-data/release-authority/artifacts/key-escrow')
RECIPIENT = Path('/etc/topomare/rockingest/authority-recovery-recipient')
TRUST = Path('/etc/topomare/recovery-executor-local/allowed-signers')
RESTIC = '/usr/local/libexec/topomare-recovery-tools/restic'
REPOSITORY = '/srv/topomare-recovery/repositories/production-target/coordinated'
UPLOAD_PASSWORD_FILE = '/etc/topomare/recovery-node/upload.htpasswd'
NAMESPACE = 'topomare-local-release-v1'
PRINCIPAL = 'production-host-release'
CREDENTIAL = 'rockingest-authority-age'
MEMBERS = {'host-signing-key', 'restic-repository', 'restic-upload'}
ENVIRONMENT = {'PATH': '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin'}

def digest(data):
    return hashlib.sha256(data).hexdigest()

def encoded(value):
    return (json.dumps(value, sort_keys=True, separators=(',', ':')) + '\n').encode()

def run(args, *, data=None, pass_fds=(), env=None):
    result = subprocess.run(args, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            pass_fds=pass_fds, env=env or ENVIRONMENT, timeout=120)
    if result.returncode:
        raise RuntimeError(f'{Path(args[0]).name} failed; diagnostic sha256={digest(result.stderr)}')
    return result.stdout

def directory(path, create=False):
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    assert path.resolve() == path and stat.S_ISDIR(info.st_mode)
    assert info.st_uid == info.st_gid == 0 and stat.S_IMODE(info.st_mode) == 0o700

def private_file(path, maximum=65536, public=False):
    info = path.lstat()
    assert path.resolve() == path and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    assert info.st_uid == info.st_gid == 0 and info.st_size in range(1, maximum + 1)
    assert not info.st_mode & (0o022 if public else 0o077)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC), 'rb') as handle:
        before = os.fstat(handle.fileno())
        data = handle.read(maximum + 1)
        after = os.fstat(handle.fileno())
    stable = lambda value: (value.st_dev, value.st_ino, value.st_mode, value.st_uid,
                            value.st_gid, value.st_nlink, value.st_size, value.st_mtime_ns, value.st_ctime_ns)
    assert stable(info) == stable(before) == stable(after) and len(data) == info.st_size
    return data

def immutable(path, data, mode=0o400):
    if path.exists():
        assert private_file(path, max(len(data), 1), public=mode == 0o444) == data
        return
    with path.open('xb') as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    path.chmod(mode)

def memory_file(name, data):
    fd = os.memfd_create(name, os.MFD_ALLOW_SEALING)
    os.fchmod(fd, 0o600)
    with os.fdopen(os.dup(fd), 'wb') as handle:
        handle.write(data)
        handle.flush()
    os.lseek(fd, 0, os.SEEK_SET)
    fcntl.fcntl(fd, fcntl.F_ADD_SEALS, fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL)
    return fd

def unpack_keys(data):
    assert 0 < len(data) <= 32768 and len(data) % 512 == 0
    values = {}
    end = 0
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:') as archive:
        for member in archive:
            assert member.name in MEMBERS and member.name not in values and member.isfile() and not member.pax_headers
            assert member.uid == member.gid == 0 and member.mode == 0o400 and 0 < member.size <= 16384
            values[member.name] = archive.extractfile(member).read()
            end = max(end, member.offset_data + ((member.size + 511) // 512) * 512)
    assert set(values) == MEMBERS and len(data[end:]) >= 1024 and not any(data[end:])
    for name in ('restic-repository', 'restic-upload'):
        assert len(values[name]) == 64 and all(33 <= value <= 126 for value in values[name])
    assert values['host-signing-key'].startswith(b'-----BEGIN OPENSSH PRIVATE KEY-----\n')
    return values

def provision_receiver():
    profile = json.loads(private_file(Path('/etc/topomare/recovery-node/profile.json'), public=True))
    assert profile['storage']['mountPoint'] == '/srv/topomare-recovery'
    assert run(['findmnt', '-T', str(VAULT.parent), '-no', 'UUID']).decode().strip() == profile['storage']['filesystemUuid']
    run(['systemd-analyze', 'has-tpm2'])
    directory(RECEIVER, create=True)
    directory(VAULT, create=True)
    identity_file = RECEIVER / 'identity.cred'
    if not identity_file.exists():
        identity = run(['age-keygen'])
        run(['systemd-creds', 'encrypt', '--with-key=host+tpm2', '--tpm2-pcrs=7',
             '--name=' + CREDENTIAL, '-', str(identity_file)], data=identity)
        identity_file.chmod(0o400)
        assert run(['systemd-creds', 'decrypt', '--name=' + CREDENTIAL, str(identity_file), '-']) == identity
    private_file(identity_file)
    identity = run(['systemd-creds', 'decrypt', '--name=' + CREDENTIAL, str(identity_file), '-'])
    fd = memory_file('age-identity', identity)
    try:
        immutable(RECEIVER / 'recipient.txt', run(['age-keygen', '-y', f'/proc/self/fd/{fd}'], pass_fds=(fd,)), 0o444)
    finally:
        os.close(fd)
    recipient = private_file(RECEIVER / 'recipient.txt', public=True).decode().strip()
    assert re.fullmatch(r'age1[0-9a-z]{58}', recipient)
    policy = {'schemaVersion': 'rockingest.authority-escrow-storage.v1', 'path': str(VAULT),
              'ownerUid': 0, 'ownerGid': 0, 'mode': '0700', 'maximumBytes': 16 * 1024 * 1024,
              'maximumVersions': 10, 'retention': 'retain all key versions; fail closed at capacity',
              'encryption': ['age-X25519', 'identity sealed with host+TPM2, PCR7'], 'recipient': recipient}
    immutable(RECEIVER / 'policy.json', encoded(policy))
    return {'status': 'provisioned', 'recipientFile': str(RECEIVER / 'recipient.txt')}

def export_keys():
    directory(EXPORT, create=True)
    recipient = private_file(RECIPIENT, public=True).decode().strip()
    assert re.fullmatch(r'age1[0-9a-z]{58}', recipient)
    profile = json.loads(private_file(Path('/etc/topomare/host-profile.json'), public=True))
    signer = profile['security']['localReleaseSigner']
    assert signer['principal'] == PRINCIPAL and signer['namespace'] == NAMESPACE
    assert digest(private_file(Path(signer['allowedSignersFile']), public=True)) == signer['allowedSignersSha256']
    key = Path(signer['privateKeyFile'])
    assert key == Path('/etc/topomare/release-signing/host-ed25519')
    source_files = [key, Path('/etc/topomare/recovery-credentials/restic-repository.cred'),
                    Path('/etc/topomare/recovery-credentials/restic-upload.cred')]
    bindings = {str(p): digest(private_file(p)) for p in source_files}
    state_file = EXPORT / 'export-state.json'
    if state_file.exists():
        previous = json.loads(private_file(state_file))
        if previous['sourceBindings'] == bindings and previous['recipient'] == recipient:
            folder = EXPORT / previous['ciphertextSha256']
            assert digest(private_file(folder / 'keys.age')) == previous['ciphertextSha256']
            return {'status': 'exported', 'directory': str(folder)}
    values = {'host-signing-key': private_file(key)}
    for name in ('restic-repository', 'restic-upload'):
        values[name] = run(['systemd-creds', 'decrypt', '--name=' + name,
                           '/etc/topomare/recovery-credentials/' + name + '.cred', '-'])
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w', format=tarfile.USTAR_FORMAT) as archive:
        for name, data in sorted(values.items()):
            member = tarfile.TarInfo(name)
            member.mode = 0o400
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
    unpack_keys(buffer.getvalue())
    ciphertext = run(['age', '--encrypt', '--recipient', recipient], data=buffer.getvalue())
    manifest = {'schemaVersion': 'rockingest.authority-key-escrow.v1', 'ciphertextSha256': digest(ciphertext),
                'recipient': recipient, 'principal': PRINCIPAL, 'namespace': NAMESPACE,
                'trustSha256': signer['allowedSignersSha256'], 'sourceBindings': bindings,
                'createdAt': datetime.datetime.now(datetime.timezone.utc).isoformat(), 'members': sorted(MEMBERS)}
    folder = EXPORT / manifest['ciphertextSha256']
    directory(folder, create=True)
    immutable(folder / 'keys.age', ciphertext)
    immutable(folder / 'manifest.json', encoded(manifest))
    immutable(folder / 'manifest.sig', run(['ssh-keygen', '-Y', 'sign', '-f', str(key), '-n', NAMESPACE], data=encoded(manifest)))
    temporary = EXPORT / 'export-state.pending'
    immutable(temporary, encoded(manifest))
    temporary.replace(state_file)
    return {'status': 'exported', 'directory': str(folder)}

def verify_folder(folder):
    directory(RECEIVER)
    directory(VAULT)
    directory(folder)
    manifest_bytes = private_file(folder / 'manifest.json')
    manifest = json.loads(manifest_bytes)
    assert set(manifest) == {'schemaVersion','ciphertextSha256','recipient','principal','namespace',
                             'trustSha256','sourceBindings','createdAt','members'}
    assert encoded(manifest) == manifest_bytes and manifest['schemaVersion'] == 'rockingest.authority-key-escrow.v1'
    assert manifest['principal'] == PRINCIPAL and manifest['namespace'] == NAMESPACE and manifest['members'] == sorted(MEMBERS)
    assert manifest['recipient'] == private_file(RECEIVER / 'recipient.txt', public=True).decode().strip()
    assert digest(private_file(TRUST, public=True)) == manifest['trustSha256']
    private_file(folder / 'manifest.sig')
    run(['ssh-keygen','-Y','verify','-f',str(TRUST),'-I',PRINCIPAL,'-n',NAMESPACE,
         '-s',str(folder / 'manifest.sig')], data=manifest_bytes)
    ciphertext = private_file(folder / 'keys.age')
    assert digest(ciphertext) == manifest['ciphertextSha256']
    identity_file = RECEIVER / 'identity.cred'
    private_file(identity_file)
    identity = run(['systemd-creds','decrypt','--name='+CREDENTIAL,str(identity_file),'-'])
    identity_fd = memory_file('age-identity',identity)
    descriptors = [identity_fd]
    try:
        cleartext = run(['age','--decrypt','--identity',f'/proc/self/fd/{identity_fd}'],
                        data=ciphertext,pass_fds=(identity_fd,))
        values = unpack_keys(cleartext)
        signer_fd = memory_file('host-signer',values['host-signing-key']); descriptors.append(signer_fd)
        challenge = b'Rockingest independent key recovery verification v1\n'
        signature = run(['ssh-keygen','-Y','sign','-f',f'/proc/self/fd/{signer_fd}','-n',NAMESPACE],
                        data=challenge,pass_fds=(signer_fd,))
        with tempfile.TemporaryDirectory(prefix='rockingest-escrow-',dir='/run') as temporary:
            sig = Path(temporary) / 'signature'; sig.write_bytes(signature)
            run(['ssh-keygen','-Y','verify','-f',str(TRUST),'-I',PRINCIPAL,'-n',NAMESPACE,'-s',str(sig)],data=challenge)
        password_fd = memory_file('restic-repository',values['restic-repository']); descriptors.append(password_fd)
        config = json.loads(run([RESTIC,'--no-cache','--repo',REPOSITORY,
                                 '--password-file',f'/proc/self/fd/{password_fd}','cat','config'],pass_fds=(password_fd,)))
        assert re.fullmatch(r'[a-f0-9]{64}',config['id'])
        run(['htpasswd','-vi',UPLOAD_PASSWORD_FILE,'production-target'],data=values['restic-upload']+b'\n')
        return {'schemaVersion':'rockingest.authority-key-recovery.v1','ciphertextSha256':digest(ciphertext),
                'hostSignerVerified':True,'repositoryKeyVerified':True,'uploadKeyVerified':True,
                'repositoryId':config['id'],'plaintextFilesWritten':0,'networkRequired':False}
    finally:
        for fd in descriptors: os.close(fd)

def import_keys():
    directory(INCOMING)
    assert {p.name for p in INCOMING.iterdir()} == {'keys.age','manifest.json','manifest.sig'}
    report = verify_folder(INCOMING)
    key = report['ciphertextSha256']
    folder = VAULT / key
    existing = list(VAULT.iterdir())
    assert all(p.is_dir() and re.fullmatch(r'[a-f0-9]{64}',p.name) for p in existing)
    assert folder.exists() or len(existing) < 10, 'escrow version capacity reached'
    for entry in existing:
        directory(entry)
        assert {p.name for p in entry.iterdir()} <= {'keys.age','manifest.json','manifest.sig','verification.json'}
    retained_bytes = sum(len(private_file(p)) for entry in existing for p in entry.iterdir())
    addition = sum(len(private_file(INCOMING / name)) for name in ('keys.age','manifest.json','manifest.sig')) + len(encoded(report))
    assert retained_bytes + (0 if folder.exists() else addition) <= 16 * 1024 * 1024
    directory(folder,create=True)
    for name in ('keys.age','manifest.json','manifest.sig'):
        immutable(folder / name,private_file(INCOMING / name))
    immutable(folder / 'verification.json',encoded(report))
    return report

def main():
    assert os.getuid() == 0 and len(sys.argv) == 2
    os.umask(0o077)
    operation = sys.argv[1]
    assert operation in ('provision-receiver','export','import')
    result = {'provision-receiver':provision_receiver,'export':export_keys,'import':import_keys}[operation]()
    print(json.dumps(result,sort_keys=True))

if __name__ == '__main__':
    try: main()
    except Exception as error:
        frame = traceback.extract_tb(error.__traceback__)[-1]
        print(f'key escrow refused at {frame.name}:{frame.lineno}: {type(error).__name__}: {error}',file=sys.stderr)
        raise SystemExit(1)
