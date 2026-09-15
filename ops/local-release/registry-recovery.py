"""Bind the exact host-local registry bootstrap files to encrypted recovery."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import stat

SPEC = importlib.util.spec_from_file_location('bound_files', Path(__file__).with_name('source-evidence-recovery.py'))
bound_files = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bound_files)

REGISTRY = '169.254.74.1:5055/topomare'
UNIT = Path('/etc/systemd/system/topomare-rockingest-registry-loopback.service')
DEPENDENCY = Path('/etc/systemd/system/docker.service.requires/topomare-rockingest-registry-loopback.service')
CLIENT_DIRECTORY = Path('/etc/docker/certs.d/169.254.74.1:5055')
CONFIGURATION = Path('/etc/topomare/rockingest/local-release.json')
CERTIFICATES = Path('/etc/topomare/rockingest/secrets/local-registry')

def required_files():
    return {CONFIGURATION: 0o600, UNIT: 0o644, CLIENT_DIRECTORY / 'ca.crt': 0o444,
            CLIENT_DIRECTORY / 'client.cert': 0o600, CLIENT_DIRECTORY / 'client.key': 0o400,
            CERTIFICATES / 'config.host-loopback.yml': 0o600, CERTIFICATES / 'server.host-loopback.crt': 0o600,
            CERTIFICATES / 'server.host-loopback.key': 0o400, CERTIFICATES / 'ca.crt': 0o600, CERTIFICATES / 'ca.key': 0o400}

def dependency(root=Path('/')):
    path = root / DEPENDENCY.relative_to('/')
    assert path.parent.resolve() == path.parent
    before = path.lstat()
    assert stat.S_ISLNK(before.st_mode) and before.st_uid == before.st_gid == 0 and before.st_nlink == 1
    target = os.readlink(path)
    assert target in {str(UNIT), '../' + UNIT.name}
    after = path.lstat()
    stable = lambda value: (value.st_dev, value.st_ino, value.st_mode, value.st_uid, value.st_gid,
                            value.st_nlink, value.st_size, value.st_mtime_ns, value.st_ctime_ns)
    assert stable(before) == stable(after)
    assert (root / UNIT.relative_to('/')).is_file()
    return {'path': str(DEPENDENCY), 'target': target, 'uid': 0, 'gid': 0,
            'mode': format(stat.S_IMODE(before.st_mode), '04o'),
            'sha256': hashlib.sha256(os.fsencode(target)).hexdigest()}

def client_directory(root):
    path = root / CLIENT_DIRECTORY.relative_to('/')
    info = path.lstat()
    assert path.resolve() == path and stat.S_ISDIR(info.st_mode)
    assert info.st_uid == info.st_gid == 0 and stat.S_IMODE(info.st_mode) == 0o700
    assert sorted(item.name for item in path.iterdir()) == ['ca.crt', 'client.cert', 'client.key']
    return {'path': str(CLIENT_DIRECTORY), 'uid': 0, 'gid': 0, 'mode': '0700'}

def capture(inventory, root=Path('/')):
    # Old signed releases retain their original registry and recovery closure.
    selected = [str(item.get('reference', '')) for item in inventory.get('artifacts', []) if str(item.get('reference', '')).startswith('169.254.74.1:')]
    if not selected: return None
    assert all(reference.startswith(REGISTRY + '/') for reference in selected)
    files = []
    def read(logical, mode, maximum=16384):
        data, receipt = bound_files.read_bound_file(Path(logical), root, mode=mode, maximum=maximum)
        files.append(receipt)
        return data
    configuration = json.loads(read(CONFIGURATION, 0o600, 65536))
    assert configuration['registry'] == REGISTRY
    unit = read(UNIT, 0o644)
    assert unit == Path(__file__).with_name(UNIT.name).read_bytes()
    directory = client_directory(root)
    link = dependency(root)
    ca = read(CLIENT_DIRECTORY / 'ca.crt', 0o444)
    read(CLIENT_DIRECTORY / 'client.cert', 0o600)
    read(CLIENT_DIRECTORY / 'client.key', 0o400)
    read(CERTIFICATES / 'config.host-loopback.yml', 0o600)
    read(CERTIFICATES / 'server.host-loopback.crt', 0o600)
    read(CERTIFICATES / 'server.host-loopback.key', 0o400)
    assert ca == read(CERTIFICATES / 'ca.crt', 0o600)
    read(CERTIFICATES / 'ca.key', 0o400)
    return {'schemaVersion': 'rockingest.registry-recovery.v1', 'registry': REGISTRY,
            'files': files, 'directories': [directory], 'symlinks': [link],
            'tlsCaMirrorVerified': True, 'networkUnitVerified': True}

def backup_paths():
    return [UNIT, DEPENDENCY, CLIENT_DIRECTORY]

def verify_restored(receipt, restored):
    assert receipt['schemaVersion'] == 'rockingest.registry-recovery.v1' and receipt['registry'] == REGISTRY
    assert receipt['tlsCaMirrorVerified'] and receipt['networkUnitVerified']
    assert receipt['directories'] == [client_directory(restored)]
    assert receipt['symlinks'] == [dependency(restored)]
    expected = required_files()
    assert len(receipt['files']) == len(expected) and {item['path'] for item in receipt['files']} == {str(path) for path in expected}
    for item in receipt['files']:
        _, observed = bound_files.read_bound_file(Path(item['path']), restored, mode=expected[Path(item['path'])], maximum=item['bytes'])
        assert observed == item
