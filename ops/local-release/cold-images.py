#!/usr/bin/python3
"""Execute restored image bytes in an empty Docker engine without network access."""
import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True
SPEC = importlib.util.spec_from_file_location('artifacts', Path(__file__).with_name('artifact-recovery.py'))
artifacts = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(artifacts)

def restored_image(image, restored):
    assert re.fullmatch(r'sha256:[a-f0-9]{64}', image['imageId'])
    assert image['format'] in ('oci', 'docker')
    original = Path(image['archive'])
    assert original.is_absolute() and original.is_relative_to(artifacts.ROOT / 'artifacts') and '..' not in original.parts
    file = restored / original.relative_to('/')
    assert file.resolve() == file and file.is_file() and file.stat().st_uid == 0
    assert file.stat().st_size == image['archiveBytes'] and artifacts.sha(file) == image['archiveSha256']
    return file

def wait_for_engine(docker, attempts=60):
    for attempt in range(attempts):
        try:
            return json.loads(artifacts.run(docker + ['info', '--format', '{{json .}}'], timeout=5))
        except (RuntimeError, subprocess.TimeoutExpired):
            time.sleep(1)
    raise RuntimeError('offline engine did not become ready')

def verify(directory, restored):
    inventory, signer = artifacts.candidate(directory, json.loads(artifacts.escrow.private_file(Path('/etc/topomare/host-profile.json'), public=True)))
    assert restored.parent == artifacts.ROOT / 'artifacts/recovery-restores' and restored.name.startswith('verify-')
    artifacts.escrow.directory(restored)
    manifest_file = restored / (directory / 'recovery-closure.json').relative_to('/')
    manifest_bytes = artifacts.escrow.private_file(manifest_file, 2 * 1024 * 1024)
    manifest = json.loads(manifest_bytes)
    assert manifest['source'] == inventory['source'] and manifest['services'] == sorted(artifacts.SERVICES)
    artifacts.run(['ssh-keygen', '-Y', 'verify', '-f', signer['allowedSignersFile'], '-I', signer['principal'], '-n', signer['namespace'],
        '-s', str(manifest_file.with_suffix('.sig'))], data=manifest_bytes)
    assert artifacts.run(['lsblk', '-ndo', 'TYPE', artifacts.run(['findmnt', '-T', str(restored), '-no', 'SOURCE']).decode().strip()]).strip() == b'crypt'
    assert shutil.disk_usage(restored).free > 80 * 1024**3
    # No automatic finalizer: retain scratch if the engine cannot be confirmed
    # stopped. Removing a live engine's data would corrupt the recovery run.
    engine = Path(tempfile.mkdtemp(prefix='cold-engine-', dir=restored))
    token = hashlib.sha256(str(engine).encode()).hexdigest()[:16]
    unit = 'topomare-rockingest-cold-' + token + '.service'
    runroot = Path('/run/topomare') / ('rockingest-cold-' + token)
    runroot.mkdir(mode=0o700)
    host = 'unix://' + str(runroot / 'docker.sock')
    configuration = {'data-root': str(engine / 'data'), 'exec-root': str(runroot / 'exec'),
        'pidfile': str(runroot / 'daemon.pid'), 'hosts': [host], 'group': 'root', 'bridge': 'none',
        'iptables': False, 'ip6tables': False, 'ip-forward': False, 'ip-masq': False, 'userland-proxy': False,
        'storage-driver': 'overlay2', 'features': {'containerd-snapshotter': False},
        'containerd-namespace': 'rockingest-cold-' + token, 'containerd-plugins-namespace': 'rockingest-cold-plugins-' + token,
        'log-level': 'warn', 'log-driver': 'none', 'exec-opts': ['native.cgroupdriver=cgroupfs'],
        'cgroup-parent': '/system.slice/' + unit + '/containers'}
    configuration_file = engine / 'daemon.json'
    configuration_file.write_bytes(artifacts.escrow.encoded(configuration))
    artifacts.run(['/usr/bin/dockerd', '--validate', '--config-file=' + str(configuration_file)], timeout=30)
    production_id = artifacts.run(['docker', 'info', '--format', '{{.ID}}']).strip()
    docker = ['docker', '--host', host]
    owner = None
    try:
        artifacts.run(['systemd-run', '--unit=' + unit, '--collect', '--property=Type=exec', '--property=Delegate=yes',
            '--property=DelegateSubgroup=supervisor', '--property=KillMode=mixed', '--property=MemoryMax=1536M',
            '--property=MemorySwapMax=0', '--property=CPUQuota=100%', '--property=IOWeight=10', '--property=Nice=10',
            '--property=RuntimeMaxSec=14400', '--property=TimeoutStopSec=180',
            '--property=Environment=GOMAXPROCS=1 GOMEMLIMIT=256MiB',
            '/usr/bin/unshare', '--net', '/usr/bin/dockerd', '--config-file=' + str(configuration_file)], timeout=30)
        properties = dict(line.split('=', 1) for line in artifacts.run(['systemctl', 'show', unit, '-p', 'MainPID', '-p', 'InvocationID']).decode().splitlines())
        owner = properties['InvocationID']
        assert re.fullmatch('[a-f0-9]{32}', owner)
        pid = int(properties['MainPID']); assert pid > 1
        assert Path(f'/proc/{pid}/ns/net').stat().st_ino != Path('/proc/self/ns/net').stat().st_ino
        group = Path('/sys/fs/cgroup/system.slice') / unit
        assert group.resolve() == group and not (group / 'cgroup.procs').read_text().strip()
        controllers = set((group / 'cgroup.controllers').read_text().split())
        assert {'cpu', 'memory', 'io'} <= controllers
        (group / 'cgroup.subtree_control').write_text(' '.join('+' + name for name in sorted(controllers & {'cpu','cpuset','memory','io','pids'})))
        info = wait_for_engine(docker)
        assert info['ID'].encode() != production_id and info['DockerRootDir'] == configuration['data-root']
        assert not artifacts.run(docker + ['image', 'ls', '-q']).strip() and not artifacts.run(docker + ['ps', '-aq']).strip()
        assert artifacts.run(['nsenter', '-t', str(pid), '-n', 'ip', '-j', 'route', 'show']).strip() == b'[]'
        results = []
        for image in manifest['images']:
            file = restored_image(image, restored)
            archive = file
            if image['format'] == 'oci':
                raw = artifacts.run(['skopeo', 'inspect', '--raw', 'oci-archive:' + str(file)])
                assert 'sha256:' + hashlib.sha256(raw).hexdigest() == image['reference'].rsplit('@', 1)[1]
                archive = engine / 'candidate.docker.tar'
                artifacts.run(['skopeo', 'copy', '--override-os', 'linux', '--override-arch', 'amd64',
                    'oci-archive:' + str(file), 'docker-archive:' + str(archive) + ':rockingest-cold:verified'])
            artifacts.run(docker + ['image', 'load', '--input', str(archive)])
            observed = json.loads(artifacts.run(docker + ['image', 'inspect', image['imageId']]))
            assert len(observed) == 1 and observed[0]['Id'] == image['imageId'] and observed[0]['Os'] == 'linux' and observed[0]['Architecture'] == 'amd64'
            artifacts.run(docker + ['run', '--rm', '--pull=never', '--network', 'none', '--read-only', '--cap-drop', 'ALL',
                '--security-opt', 'no-new-privileges', '--memory', '128m', '--cpus', '0.5', '--pids-limit', '32',
                '--entrypoint', '/bin/true', image['imageId']], timeout=120)
            results.append({'reference': image['reference'], 'imageId': image['imageId'], 'service': image['service'], 'executed': True})
            if archive != file: archive.unlink()
        return {'schemaVersion': 'rockingest.cold-image-recovery.v1', 'status': 'passed', 'source': inventory['source'],
            'emptyEngineVerified': True, 'networkNamespaceIsolated': True, 'networkRoutes': 0,
            'productionEngineUnchanged': production_id == artifacts.run(['docker', 'info', '--format', '{{.ID}}']).strip(),
            'closureSha256': hashlib.sha256(manifest_bytes).hexdigest(),
            'images': results, 'completedAt': datetime.datetime.now(datetime.timezone.utc).isoformat()}
    finally:
        stop_owned_engine(unit, owner)
        shutil.rmtree(engine)
        shutil.rmtree(runroot)

def stop_owned_engine(unit, owner):
    def state():
        return dict(line.split('=', 1) for line in artifacts.run(['systemctl', 'show', unit,
            '-p', 'InvocationID', '-p', 'ActiveState', '-p', 'MainPID']).decode().splitlines())
    observed = state()
    current = observed.get('InvocationID', '')
    assert not current or owner and current == owner, 'recovery engine ownership uncertain; retaining encrypted scratch'
    if current:
        artifacts.run(['systemctl', 'stop', unit], timeout=240)
        observed = state()
    assert observed.get('ActiveState') in ('inactive', 'failed') and observed.get('MainPID') == '0', \
        'recovery engine may still be running; retaining encrypted scratch'

if __name__ == '__main__':
    try:
        assert os.getuid() == 0 and len(sys.argv) == 3
        os.umask(0o077)
        print(json.dumps(verify(Path(sys.argv[1]), Path(sys.argv[2])), sort_keys=True))
    except Exception as error:
        import traceback
        frame = traceback.extract_tb(error.__traceback__)[-1]
        print(f'cold recovery refused at {frame.name}:{frame.lineno}: {type(error).__name__}: {error}', file=sys.stderr)
        raise SystemExit(1)
