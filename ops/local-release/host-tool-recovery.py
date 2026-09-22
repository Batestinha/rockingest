"""Bind installed host release tools to their independent exact source checkout."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import subprocess

SPEC = importlib.util.spec_from_file_location('host_bound_files', Path(__file__).with_name('source-evidence-recovery.py'))
bound_files = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bound_files)

TOOL_ROOT = Path('/usr/local/libexec/topomare-host-portability')
PROVENANCE = TOOL_ROOT / 'source-provenance.json'
ALIAS = Path('/usr/local/libexec/topomare-release-manager')
SOURCE_ROOT = Path('/srv/topomare-data/release-authority/providers/platform-host-tools')
REPOSITORY = 'https://github.com/Batestinha/topomare-platform'
# Restored source checkouts live on encrypted bulk storage and can be cold when
# recovery verification reaches them. Keep this bounded while allowing cold
# Git metadata traversal to finish under the recovery workload's disk queue.
GIT_TIMEOUT_SECONDS = 300
FILES = sorted(['build-release-set.mjs', 'cli.mjs', 'cutover-manager.mjs', 'gateway-manager.mjs', 'hardware-gates.mjs',
    'heavy-work-dispatch.mjs', 'heavy-work-runner.mjs', 'work-executor.mjs', 'work-scheduler.mjs',
    'host-inspect.mjs', 'platform-restore-contract.mjs',
    'platform-restore.mjs', 'pressure-guard.mjs', 'readiness-manager.mjs', 'recovery-manager.mjs', 'recovery-snapshot.mjs', 'security-gates.mjs',
    'rehearsal-manager.mjs', 'release-manager.mjs', 'service-sentinel.mjs', 'soak-manager.mjs', 'storage-guard.mjs', 'storage-monitor.mjs',
    'volume-manager.mjs', 'lib/container-policy.mjs', 'lib/contract.mjs', 'lib/gateway.mjs', 'lib/render.mjs',
    'lib/runtime-environment.mjs', 'schemas/host-profile.v1.schema.json', 'schemas/release-set.v1.schema.json',
    'schemas/release-input.v1.schema.json'])
UPDATED_MODES = {'release-manager.mjs': '0555', 'build-release-set.mjs': '0555', 'cli.mjs': '0555',
    'heavy-work-dispatch.mjs': '0444', 'heavy-work-runner.mjs': '0555', 'work-executor.mjs': '0555',
    'work-scheduler.mjs': '0555', 'pressure-guard.mjs': '0555', 'service-sentinel.mjs': '0555', 'storage-monitor.mjs': '0555',
    'lib/contract.mjs': '0444', 'lib/container-policy.mjs': '0444', 'lib/render.mjs': '0444',
    'schemas/host-profile.v1.schema.json': '0444', 'schemas/release-set.v1.schema.json': '0444',
    'schemas/release-input.v1.schema.json': '0444'}

def source_path(filename):
    prefix = 'ops/host-portability/installed-baselines/strongsidecar-20260915/' if filename in {
        'recovery-manager.mjs'} else 'ops/host-portability/'
    return prefix + filename

def directory(logical, root):
    physical = root / logical.relative_to('/')
    info = physical.lstat()
    assert stat.S_ISDIR(info.st_mode) and physical.resolve() == physical
    assert info.st_uid == info.st_gid == 0 and not info.st_mode & 0o022
    return {'path': str(logical), 'uid': 0, 'gid': 0, 'mode': format(stat.S_IMODE(info.st_mode), '04o')}

def legacy_alias(root=Path('/')):
    physical = root / ALIAS.relative_to('/')
    assert physical.parent.resolve() == physical.parent
    before = physical.lstat()
    assert stat.S_ISLNK(before.st_mode) and before.st_uid == before.st_gid == 0 and before.st_nlink == 1
    target = os.readlink(physical)
    assert target in {str(TOOL_ROOT / 'release-manager.mjs'), 'topomare-host-portability/release-manager.mjs'}
    after = physical.lstat()
    identity = lambda value: (value.st_dev, value.st_ino, value.st_uid, value.st_gid, value.st_mode,
                              value.st_nlink, value.st_size, value.st_mtime_ns, value.st_ctime_ns)
    assert identity(before) == identity(after)
    return {'path': str(ALIAS), 'target': target, 'uid': 0, 'gid': 0,
            'mode': format(stat.S_IMODE(before.st_mode), '04o'), 'sha256': hashlib.sha256(os.fsencode(target)).hexdigest()}

def managed_launcher(root=Path('/')):
    expected = ("#!/bin/sh\nexec /usr/bin/node '/usr/local/libexec/topomare-host-portability/"
                "release-manager.mjs' \"$@\"\n").encode()
    data, receipt = bound_files.read_bound_file(ALIAS, root, mode=0o755, maximum=1024)
    assert data == expected
    return receipt

def git(source, args):
    result = subprocess.run(['git', '--no-optional-locks', '-c', 'core.fsmonitor=false', '-c', 'safe.directory=' + str(source),
        '-C', str(source), *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=GIT_TIMEOUT_SECONDS,
        env={'PATH': '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8', 'GIT_TERMINAL_PROMPT': '0'})
    assert result.returncode == 0, 'host-tool source object verification failed'
    assert len(result.stdout) <= 512 * 1024
    return result.stdout

def capture(inventory, root=Path('/'), *, legacy=False):
    if inventory.get('cutoverPhase') != 'evidence_review': return None
    assert inventory['schemaVersion'] == 'rockingest.oci-release-inventory.v4'
    assert inventory['migrationCeiling'] in {'039_codex_account_login.sql', '043_required_document_review.sql', '044_ocr_processing_generations.sql'}
    raw, provenance_file = bound_files.read_bound_file(PROVENANCE, root, mode=0o444, maximum=262144)
    provenance = json.loads(raw)
    assert set(provenance) == {'schemaVersion', 'sourceRepository', 'source', 'installedRoot', 'files'}
    assert provenance['schemaVersion'] == 'topomare.installed-host-tools.v1'
    assert provenance['sourceRepository'] == REPOSITORY and provenance['installedRoot'] == str(TOOL_ROOT)
    assert set(provenance['source']) == {'commit', 'tree'}
    assert all(isinstance(value, str) and re.fullmatch(r'[a-f0-9]{40}', value) for value in provenance['source'].values())
    assert isinstance(provenance['files'], list) and len(provenance['files']) == len(FILES)
    assert [item['path'] for item in provenance['files']] == FILES
    directories = [directory(logical, root) for logical in [TOOL_ROOT, TOOL_ROOT / 'lib', TOOL_ROOT / 'schemas', SOURCE_ROOT]]
    actual = root / TOOL_ROOT.relative_to('/')
    observed_names = []
    for entry in actual.rglob('*'):
        assert not entry.is_symlink()
        relative = entry.relative_to(actual).as_posix()
        if entry.is_dir(): assert relative in {'lib', 'schemas'}
        else:
            assert entry.is_file()
            observed_names.append(relative)
        assert len(observed_names) <= len(FILES) + 1
    assert sorted(observed_names) == sorted(FILES + [PROVENANCE.name])
    source = root / SOURCE_ROOT.relative_to('/')
    selected = provenance['source']
    assert git(source, ['rev-parse', 'HEAD^{commit}']).decode().strip() == selected['commit']
    assert git(source, ['rev-parse', 'HEAD^{tree}']).decode().strip() == selected['tree']
    remote = git(source, ['remote', 'get-url', 'origin']).decode().strip().removesuffix('.git')
    remote = re.sub(r'^git@github\.com:', 'https://github.com/', remote)
    remote = re.sub(r'^ssh://git@github\.com/', 'https://github.com/', remote)
    assert remote.lower() == REPOSITORY.lower()
    assert git(source, ['status', '--porcelain=v1', '--untracked-files=all']).strip() == b''
    files = [provenance_file]
    for item in provenance['files']:
        assert set(item) == {'path', 'sourcePath', 'sha256', 'bytes', 'mode', 'uid', 'gid'}
        assert item['sourcePath'] == source_path(item['path']) and re.fullmatch(r'[a-f0-9]{64}', item['sha256'])
        assert item['mode'] in {'0444', '0555', '0644', '0755'} and item['uid'] == item['gid'] == 0
        assert type(item['bytes']) is int and 0 < item['bytes'] <= 512 * 1024
        if item['path'] in UPDATED_MODES: assert item['mode'] == UPDATED_MODES[item['path']]
        data, observed = bound_files.read_bound_file(TOOL_ROOT / item['path'], root, mode=int(item['mode'], 8), maximum=item['bytes'])
        assert hashlib.sha256(data).hexdigest() == item['sha256'] and len(data) == item['bytes']
        assert git(source, ['show', selected['commit'] + ':' + item['sourcePath']]) == data
        files.append(observed)
    assert git(source, ['rev-parse', 'HEAD^{commit}']).decode().strip() == selected['commit']
    assert git(source, ['status', '--porcelain=v1', '--untracked-files=all']).strip() == b''
    result = {'schemaVersion': 'rockingest.host-tool-recovery.v1' if legacy else 'rockingest.host-tool-recovery.v2',
              'provenance': provenance, 'files': files, 'directories': directories,
              'sourceObjectsVerified': True}
    if legacy: result['symlinks'] = [legacy_alias(root)]
    else: result['launchers'] = [managed_launcher(root)]
    return result

def backup_paths():
    return [TOOL_ROOT, ALIAS, SOURCE_ROOT]

def verify_restored(receipt, restored):
    assert receipt['schemaVersion'] in {'rockingest.host-tool-recovery.v1', 'rockingest.host-tool-recovery.v2'}
    assert receipt == capture({'schemaVersion': 'rockingest.oci-release-inventory.v4', 'cutoverPhase': 'evidence_review',
        'migrationCeiling': '039_codex_account_login.sql'}, restored,
        legacy=receipt['schemaVersion'] == 'rockingest.host-tool-recovery.v1')
    git(restored / SOURCE_ROOT.relative_to('/'), ['fsck', '--full'])
