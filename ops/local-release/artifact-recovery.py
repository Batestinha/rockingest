#!/usr/bin/python3
"""Back up a signed release and its current providers to encrypted Restic storage."""
import datetime
from contextlib import contextmanager
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
SPEC = importlib.util.spec_from_file_location('escrow', Path(__file__).with_name('key-escrow.py'))
escrow = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(escrow)
SOURCE_SPEC = importlib.util.spec_from_file_location('source_evidence', Path(__file__).with_name('source-evidence-recovery.py'))
source_evidence = importlib.util.module_from_spec(SOURCE_SPEC)
SOURCE_SPEC.loader.exec_module(source_evidence)
REGISTRY_SPEC = importlib.util.spec_from_file_location('registry_recovery', Path(__file__).with_name('registry-recovery.py'))
registry_recovery = importlib.util.module_from_spec(REGISTRY_SPEC)
REGISTRY_SPEC.loader.exec_module(registry_recovery)
HOST_TOOL_SPEC = importlib.util.spec_from_file_location('host_tools', Path(__file__).with_name('host-tool-recovery.py'))
host_tools = importlib.util.module_from_spec(HOST_TOOL_SPEC)
HOST_TOOL_SPEC.loader.exec_module(host_tools)
ROOT = Path('/srv/topomare-data/release-authority')
CONFIG = Path('/etc/topomare/automated-recovery.json')
ROLES = {'database', 'api', 'web', 'gateway', 'ingestion', 'web-capture', 'automation'}
SERVICES = {'platform', 'rockdb', 'rockingest'}

def sha(file):
    with file.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()

def image_reference_matches(reference, repo_digests):
    assert re.fullmatch(r'[^\s]+@sha256:[a-f0-9]{64}', reference)
    accepted = {reference}
    if reference.startswith('docker.io/'):
        # Docker's local metadata omits the registry prefix for Docker Hub,
        # while the coordinated release keeps the explicit registry identity.
        accepted.add(reference.removeprefix('docker.io/'))
    return bool(accepted.intersection(repo_digests))

def run(args, *, data=None, env=None, pass_fds=(), timeout=7200):
    value = subprocess.run(args, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env=env or escrow.ENVIRONMENT, pass_fds=pass_fds, timeout=timeout)
    if value.returncode:
        raise RuntimeError(f'{Path(args[0]).name} failed ({value.returncode}); diagnostic sha256={escrow.digest(value.stderr)}')
    return value.stdout

def candidate(directory, profile):
    assert directory.parent == ROOT / 'artifacts'
    assert re.fullmatch(r'release-([a-f0-9]{40}|[a-f0-9-]{36})', directory.name)
    escrow.directory(directory)
    record = json.loads(escrow.private_file(directory / 'candidate-release.json'))
    inventory_file = directory / 'images/inventory.json'
    inventory_bytes = escrow.private_file(inventory_file, 2 * 1024 * 1024)
    inventory = json.loads(inventory_bytes)
    assert escrow.digest(inventory_bytes) == record['inventorySha256']
    assert inventory['schemaVersion'] == 'rockingest.oci-release-inventory.v4'
    assert inventory['source'] == record['source']
    assert {image['role'] for image in inventory['artifacts']} == ROLES and len(inventory['artifacts']) == 7
    signer = profile['security']['localReleaseSigner']
    assert signer['principal'] == escrow.PRINCIPAL and signer['namespace'] == escrow.NAMESPACE
    assert escrow.digest(escrow.private_file(Path(signer['allowedSignersFile']), public=True)) == signer['allowedSignersSha256']
    run(['ssh-keygen', '-Y', 'verify', '-f', signer['allowedSignersFile'], '-I', signer['principal'],
         '-n', signer['namespace'], '-s', str(directory / 'inventory.bundle')], data=inventory_bytes)
    return inventory, signer

def archive_image(reference, folder):
    assert re.fullmatch(r'[^\s]+@sha256:[a-f0-9]{64}', reference)
    observed = json.loads(run(['docker', 'image', 'inspect', reference]))
    assert len(observed) == 1
    image = observed[0]
    assert image_reference_matches(reference, image['RepoDigests']) and image['Os'] == 'linux' and image['Architecture'] == 'amd64'
    identity = image['Id']; assert re.fullmatch(r'sha256:[a-f0-9]{64}', identity)
    file = folder / (identity[7:] + '.docker.tar')
    receipt = file.with_suffix('.json')
    if not file.exists():
        temporary = file.with_suffix('.partial')
        run(['docker', 'image', 'save', '--output', str(temporary), reference])
        temporary.chmod(0o400)
        temporary.replace(file)
    info = file.lstat()
    assert file.resolve() == file and stat.S_ISREG(info.st_mode) and info.st_uid == info.st_gid == 0 and not info.st_mode & 0o077
    value = {'imageId': identity, 'archive': str(file), 'archiveBytes': info.st_size, 'archiveSha256': sha(file), 'format': 'docker'}
    escrow.immutable(receipt, escrow.encoded(value))
    return value | {'reference': reference}

def compact_paths(paths):
    unique = sorted(set(paths), key=lambda item: (len(item.parts), str(item)))
    result = []
    for path in unique:
        assert path.is_absolute()
        if path == registry_recovery.DEPENDENCY: registry_recovery.dependency()
        elif path == host_tools.ALIAS: host_tools.managed_launcher()
        else: assert path.resolve() == path and path.exists()
        assert path.is_relative_to(ROOT) or path.is_relative_to('/etc/topomare') or path.is_relative_to('/opt/topomare') or path == Path('/var/lib/topomare/rockingest/restic-repository') or path in {*source_evidence.backup_paths(), *registry_recovery.backup_paths(), *host_tools.backup_paths()}
        assert path != ROOT and not path.is_relative_to(ROOT / 'artifacts/recovery-restores')
        if not any(path == parent or path.is_relative_to(parent) for parent in result): result.append(path)
    return sorted(result)

def restic(arguments):
    configuration = json.loads(escrow.private_file(CONFIG, public=True))
    assert configuration['repository'] == 'rest:https://192.168.8.251:8000/production-target/coordinated'
    assert configuration['upload_username'] == 'production-target' and configuration['restic'] == '/usr/local/bin/restic'
    assert configuration['certificate'] == '/etc/topomare/recovery-server.crt'
    escrow.private_file(Path(configuration['certificate']), public=True)
    values = {}
    for name in ('restic-repository', 'restic-upload'):
        file = Path('/etc/topomare/recovery-credentials') / (name + '.cred')
        escrow.private_file(file)
        values[name] = run(['systemd-creds', 'decrypt', '--name=' + name, str(file), '-'])
        assert len(values[name]) == 64 and all(33 <= value <= 126 for value in values[name])
    fd = escrow.memory_file('restic-repository', values['restic-repository'])
    environment = escrow.ENVIRONMENT | {'RESTIC_REST_USERNAME': configuration['upload_username'],
        'RESTIC_REST_PASSWORD': values['restic-upload'].decode(), 'RESTIC_PASSWORD_FILE': f'/proc/self/fd/{fd}',
        'GOMAXPROCS': '1', 'GOMEMLIMIT': '512MiB'}
    try:
        return run([configuration['restic'], '--repo', configuration['repository'], '--cacert', configuration['certificate'],
            '--no-cache', '--json', *arguments], env=environment, pass_fds=(fd,), timeout=14400)
    finally:
        environment.pop('RESTIC_REST_PASSWORD', None)
        os.close(fd)

@contextmanager
def restoration_directory(parent):
    # A failed cold-engine stop must retain its enclosing restored data too.
    # This encrypted scratch is counted by the authority's artifact quota.
    directory = Path(tempfile.mkdtemp(prefix='verify-', dir=parent))
    try:
        yield directory
    except BaseException:
        raise
    else:
        shutil.rmtree(directory)

def backup_paths(paths, commit, tag):
    paths = compact_paths(paths)
    with tempfile.TemporaryDirectory(prefix='rockingest-backup-', dir='/run') as temporary:
        path_list = Path(temporary) / 'paths'
        path_list.write_bytes(b''.join(os.fsencode(path) + b'\0' for path in paths))
        output = restic(['backup', '--quiet', '--host', 'strongsidecar', '--tag', tag,
            '--tag', commit, '--files-from-raw', str(path_list)])
    summaries = [json.loads(line) for line in output.splitlines() if line.startswith(b'{')]
    snapshots = [item['snapshot_id'] for item in summaries if item.get('message_type') == 'summary' and item.get('snapshot_id')]
    assert len(snapshots) == 1 and re.fullmatch(r'[a-f0-9]{64}', snapshots[0]), 'no exact artifact backup snapshot'
    return snapshots[0]

def signed_deployment_receipt(directory, inventory, signer):
    file = directory / 'deployment-receipt.json'
    contents = escrow.private_file(file)
    receipt = json.loads(contents)
    assert receipt['sourceCommit'] == inventory['source']['commit'] and receipt['status'] == 'successful'
    assert receipt['inventorySha256'] == sha(directory / 'images/inventory.json')
    assert receipt['imageDigests'] == {image['runtimeKey']: image['reference'] for image in inventory['artifacts']}
    run(['ssh-keygen', '-Y', 'verify', '-f', signer['allowedSignersFile'], '-I', signer['principal'],
        '-n', signer['namespace'], '-s', str(file.with_suffix('.sig'))], data=contents)
    return contents

def signed_cold_recovery_waiver(directory, inventory, signer, closure):
    file = directory / 'cold-recovery-waiver.json'
    if not file.exists(): return None
    contents = escrow.private_file(file)
    waiver = json.loads(contents)
    assert waiver == {
        'schemaVersion': 'rockingest.cold-image-recovery-waiver.v1',
        'status': 'waived',
        'source': inventory['source'],
        'closureSha256': sha(closure),
        'scope': 'cold-image-execution-only',
        'authorizedBy': 'operator',
        'reason': 'operator waived cold recovery for this release',
    }
    run(['ssh-keygen', '-Y', 'verify', '-f', signer['allowedSignersFile'], '-I', signer['principal'],
        '-n', signer['namespace'], '-s', str(file.with_suffix('.sig'))], data=contents)
    return contents

def backup_receipts(directory):
    profile = json.loads(escrow.private_file(Path('/etc/topomare/host-profile.json'), public=True))
    inventory, signer = candidate(directory, profile)
    source_evidence.capture(inventory)
    registry_configuration = registry_recovery.capture(inventory)
    host_configuration = host_tools.capture(inventory)
    if registry_configuration:
        assert json.loads(escrow.private_file(directory / 'recovery-closure.json', 2 * 1024 * 1024))['registryAuthority'] == registry_configuration
    if host_configuration:
        assert json.loads(escrow.private_file(directory / 'recovery-closure.json', 2 * 1024 * 1024))['hostTools'] == host_configuration
    contents = signed_deployment_receipt(directory, inventory, signer)
    result_file = directory / 'receipt-backup.json'
    if result_file.exists():
        result = json.loads(escrow.private_file(result_file))
        assert result['source'] == inventory['source'] and result['deploymentReceiptSha256'] == escrow.digest(contents)
        assert result['status'] == 'verified'
        return result
    active_file = Path('/etc/topomare/enabled-release-set.json').resolve()
    active = json.loads(escrow.private_file(active_file, public=True))
    assert [{key: item['source'][key] for key in ('commit', 'tree')}
        for item in active['services'] if item['name'] == 'rockingest'] == [inventory['source']]
    closure = directory / 'recovery-closure.json'
    waiver = signed_cold_recovery_waiver(directory, inventory, signer, closure)
    recovery_files = ['cold-recovery-waiver.json', 'cold-recovery-waiver.sig'] if waiver else ['cold-recovery.json']
    files = [directory / name for name in ['deployment-receipt.json', 'deployment-receipt.sig',
        'artifact-backup.json', 'artifact-backup.sig', *recovery_files, 'release-set.json', 'activation.json']]
    expected = {str(file): escrow.private_file(file, 2 * 1024 * 1024) for file in files}
    snapshot = backup_paths(files + [Path('/etc/topomare/rockingest'), active_file.parent] + (registry_recovery.backup_paths() if registry_configuration else [])
        + (host_tools.backup_paths() if host_configuration else []),
        inventory['source']['commit'], 'rockingest-local-deployment-receipts')
    for filename, data in expected.items():
        assert restic(['dump', snapshot, filename]) == data, 'deployment evidence backup differs from signed local bytes'
    result = {'schemaVersion': 'rockingest.local-receipt-backup.v1', 'status': 'verified', 'source': inventory['source'],
        'snapshot': snapshot, 'deploymentReceiptSha256': escrow.digest(contents), 'verifiedFiles': len(files),
        'verifiedAt': datetime.datetime.now(datetime.timezone.utc).isoformat()}
    escrow.immutable(result_file, escrow.encoded(result))
    escrow.immutable(result_file.with_suffix('.sig'), run(['ssh-keygen', '-Y', 'sign', '-f', signer['privateKeyFile'],
        '-n', signer['namespace']], data=escrow.encoded(result)))
    return result

def backup(directory):
    profile = json.loads(escrow.private_file(Path('/etc/topomare/host-profile.json'), public=True))
    inventory, signer = candidate(directory, profile)
    provider_configuration = source_evidence.capture(inventory)
    registry_configuration = registry_recovery.capture(inventory)
    host_configuration = host_tools.capture(inventory)
    assert run(['lsblk', '-ndo', 'TYPE', run(['findmnt', '-T', str(ROOT), '-no', 'SOURCE']).decode().strip()]).strip() == b'crypt'
    assert shutil.disk_usage(ROOT).free > 100 * 1024**3
    closure = directory / 'recovery-closure.json'
    if not closure.exists():
        active_file = Path('/etc/topomare/enabled-release-set.json').resolve()
        active = json.loads(escrow.private_file(active_file, public=True))
        selected = [service for service in active['services'] if service['name'] in SERVICES]
        assert {service['name'] for service in selected} == SERVICES
        folder = ROOT / 'artifacts/provider-image-archives'
        escrow.directory(folder, create=True)
        images = []
        for service in selected:
            for image in service['images']:
                images.append(archive_image(image['reference'], folder) | {'service': service['name'], 'source': service['source']})
        for image in inventory['artifacts']:
            receipt = json.loads(escrow.private_file(directory / 'publication' / (image['role'] + '.publication.json')))
            assert receipt['source'] == inventory['source'] and receipt['immutableReference'] == image['reference']
            file = directory / 'images' / image['archive']
            assert file.parent == directory / 'images' and file.resolve() == file and sha(file) == image['archiveSha256']
            images.append({'service': 'rockingest-candidate', 'role': image['role'], 'source': inventory['source'],
                'reference': image['reference'], 'imageId': receipt['imageId'], 'format': 'oci',
                'archive': str(file), 'archiveBytes': image['archiveBytes'], 'archiveSha256': image['archiveSha256']})
        roots = [ROOT / 'git', ROOT / 'providers', ROOT / 'inputs', ROOT / 'scanner-cache',
            Path('/usr/local/libexec/topomare-rockingest-release').resolve(), directory,
            Path('/etc/topomare/host-profile.json'), Path('/etc/topomare/trust'), active_file.parent,
            Path('/etc/topomare/release-signing'), Path('/etc/topomare/recovery-server.crt'),
            Path('/var/lib/topomare/rockingest/restic-repository')]
        for name in SERVICES:
            roots.extend([Path('/etc/topomare') / name, (Path('/opt/topomare') / name / 'current').resolve()])
        roots.extend(Path(image['archive']) for image in images)
        if provider_configuration:
            roots.extend(source_evidence.backup_paths(provider_configuration))
        if registry_configuration: roots.extend(registry_recovery.backup_paths())
        if host_configuration: roots.extend(host_tools.backup_paths())
        value = {'schemaVersion': 'rockingest.local-recovery-closure.v1', 'source': inventory['source'],
            'previousReleaseSha256': sha(active_file), 'inventorySha256': sha(directory / 'images/inventory.json'),
            'services': sorted(SERVICES), 'images': images, 'backupPaths': [str(path) for path in compact_paths(roots)],
            'retention': {'verifiedReleases': 10, 'minimumDays': 30, 'atCapacity': 'defer; never remove signed evidence automatically'},
            'createdAt': datetime.datetime.now(datetime.timezone.utc).isoformat()}
        if provider_configuration: value['sourceEvidence'] = provider_configuration
        if registry_configuration: value['registryAuthority'] = registry_configuration
        if host_configuration: value['hostTools'] = host_configuration
        escrow.immutable(closure, escrow.encoded(value))
        escrow.immutable(closure.with_suffix('.sig'), run(['ssh-keygen', '-Y', 'sign', '-f', signer['privateKeyFile'],
            '-n', signer['namespace']], data=escrow.encoded(value)))
    value = json.loads(escrow.private_file(closure, 2 * 1024 * 1024))
    assert value['source'] == inventory['source'] and value['inventorySha256'] == sha(directory / 'images/inventory.json')
    if provider_configuration: assert value.get('sourceEvidence') == provider_configuration
    if registry_configuration: assert value.get('registryAuthority') == registry_configuration
    if host_configuration: assert value.get('hostTools') == host_configuration
    run(['ssh-keygen', '-Y', 'verify', '-f', signer['allowedSignersFile'], '-I', signer['principal'], '-n', signer['namespace'],
        '-s', str(closure.with_suffix('.sig'))], data=escrow.encoded(value))
    waiver = signed_cold_recovery_waiver(directory, inventory, signer, closure)
    receipt_file = directory / 'artifact-backup.json'
    if receipt_file.exists():
        receipt = json.loads(escrow.private_file(receipt_file))
        assert receipt['closureSha256'] == sha(closure) and receipt['status'] == 'verified'
        return receipt
    # The path list is public metadata. Credentials remain in sealed memfds
    # and the Restic child environment, never command arguments or log output.
    snapshot = backup_paths([Path(path) for path in value['backupPaths']], inventory['source']['commit'], 'rockingest-local-authority')
    restores = ROOT / 'artifacts/recovery-restores'
    escrow.directory(restores, create=True)
    with restoration_directory(restores) as restored:
        restic(['restore', snapshot, '--verify', '--target', str(restored)])
        copy = restored / closure.relative_to('/')
        assert sha(copy) == sha(closure)
        if provider_configuration: source_evidence.verify_restored(value['sourceEvidence'], restored)
        if registry_configuration: registry_recovery.verify_restored(value['registryAuthority'], restored)
        if host_configuration: host_tools.verify_restored(value['hostTools'], restored)
        for image in value['images']:
            file = restored / Path(image['archive']).relative_to('/')
            assert file.stat().st_size == image['archiveBytes'] and sha(file) == image['archiveSha256']
        for repository in [ROOT / 'git/rockingest.git', ROOT / 'providers/platform', ROOT / 'providers/rockdb']:
            run(['git', '-C', str(restored / repository.relative_to('/')), '-c', 'safe.directory=*', 'fsck', '--full'])
        cold_file = directory / 'cold-recovery.json'
        if waiver:
            assert not cold_file.exists()
            for name in ('cold-recovery-waiver.json', 'cold-recovery-waiver.sig'):
                original = directory / name
                copy = restored / original.relative_to('/')
                assert escrow.private_file(copy) == escrow.private_file(original)
        else:
            cold = json.loads(escrow.private_file(cold_file, 2 * 1024 * 1024)) if cold_file.exists() else json.loads(
                run(['python3', str(Path(__file__).with_name('cold-images.py')), str(directory), str(restored)], timeout=14400))
            assert cold['status'] == 'passed' and cold['source'] == inventory['source'] and cold['productionEngineUnchanged']
            assert cold['closureSha256'] == sha(closure)
            assert cold['emptyEngineVerified'] and cold['networkNamespaceIsolated'] and cold['networkRoutes'] == 0
            escrow.immutable(cold_file, escrow.encoded(cold))
    receipt = {'schemaVersion': 'rockingest.local-artifact-backup.v2', 'status': 'verified', 'source': inventory['source'],
        'snapshot': snapshot, 'closureSha256': sha(closure), 'restoredArchiveCount': len(value['images']),
        'resticRestoreVerified': True, 'sourceHistoryVerified': True, 'coldImagesVerified': not bool(waiver),
        'coldImagesWaived': bool(waiver),
        'verifiedAt': datetime.datetime.now(datetime.timezone.utc).isoformat()}
    if waiver: receipt['coldRecoveryWaiverSha256'] = escrow.digest(waiver)
    escrow.immutable(receipt_file, escrow.encoded(receipt))
    escrow.immutable(receipt_file.with_suffix('.sig'), run(['ssh-keygen', '-Y', 'sign', '-f', signer['privateKeyFile'],
        '-n', signer['namespace']], data=escrow.encoded(receipt)))
    return receipt

if __name__ == '__main__':
    try:
        assert os.getuid() == 0 and len(sys.argv) == 3 and sys.argv[1] in ('backup', 'receipts')
        os.umask(0o077)
        action = backup if sys.argv[1] == 'backup' else backup_receipts
        print(json.dumps(action(Path(sys.argv[2])), sort_keys=True))
    except Exception as error:
        import traceback
        frame = traceback.extract_tb(error.__traceback__)[-1]
        print(f'artifact recovery refused at {frame.name}:{frame.lineno}: {type(error).__name__}: {error}', file=sys.stderr)
        raise SystemExit(1)
