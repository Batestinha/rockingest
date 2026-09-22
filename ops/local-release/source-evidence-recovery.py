"""Bind the commissioned private provider configuration to encrypted cold recovery."""
import hashlib
import os
from pathlib import Path
import re
import stat

UNIT = Path('/etc/systemd/system/topomare-rockdb.service')
DROPIN = Path('/etc/systemd/system/topomare-rockdb.service.d/source-evidence.conf')
HEALTH_DROPIN = Path('/etc/systemd/system/topomare-rockdb.service.d/zz-health-compat.conf')
HEALTH_OVERLAY = Path('/etc/topomare/rockdb/compose.health-compat.yaml')
RELEASE_ENVIRONMENT = Path('/etc/topomare/rockdb/release.env')

def read_bound_file(logical, root, *, uid=0, gid=0, mode=None, maximum=65536):
    path = root / logical.relative_to('/')
    info = path.lstat()
    assert path.resolve() == path and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    assert info.st_uid == uid and info.st_gid == gid and 0 < info.st_size <= maximum
    if mode is None: assert not info.st_mode & 0o022
    else: assert stat.S_IMODE(info.st_mode) == mode
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC), 'rb') as handle:
        before = os.fstat(handle.fileno())
        data = handle.read(maximum + 1)
        after = os.fstat(handle.fileno())
    stable = lambda value: (value.st_dev, value.st_ino, value.st_uid, value.st_gid, value.st_mode,
                            value.st_nlink, value.st_size, value.st_mtime_ns, value.st_ctime_ns)
    assert stable(info) == stable(before) == stable(after) and len(data) == info.st_size
    return data, {'path': str(logical), 'uid': uid, 'gid': gid, 'mode': format(stat.S_IMODE(info.st_mode), '04o'),
                  'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}

def environment(data):
    result = {}
    for line in data.decode().splitlines():
        if not line or line.startswith('#'): continue
        key, separator, value = line.partition('=')
        assert separator and re.fullmatch(r'[A-Z][A-Z0-9_]*', key) and key not in result
        assert value == value.strip()
        result[key] = value
    return result

def read_release_environment(root):
    link = root / RELEASE_ENVIRONMENT.relative_to('/')
    assert link.parent.resolve() == link.parent
    before = link.lstat()
    assert stat.S_ISLNK(before.st_mode) and before.st_uid == before.st_gid == 0 and before.st_nlink == 1
    target = os.readlink(link)
    assert re.fullmatch(r'/etc/topomare/release-sets/[a-f0-9]{64}/environments/rockdb\.env', target)
    # Resolve the literal target within the supplied restore root, never through
    # an absolute restored symlink that could lead back into the live host.
    data, receipt = read_bound_file(Path(target), root, mode=0o440)
    after = link.lstat()
    identity = lambda value: (value.st_dev, value.st_ino, value.st_uid, value.st_gid, value.st_mode,
                              value.st_nlink, value.st_size, value.st_mtime_ns, value.st_ctime_ns)
    assert identity(before) == identity(after)
    return data, receipt, {'path': str(RELEASE_ENVIRONMENT), 'target': target, 'uid': 0, 'gid': 0,
                           'mode': format(stat.S_IMODE(before.st_mode), '04o')}

def validate_source_unit(data, *, health_compat=False):
    lines = [line.strip() for line in data.decode().splitlines()]
    arguments = ('/usr/bin/docker compose --project-name rockdb '
                 '--env-file /etc/topomare/rockdb/runtime.env --env-file /etc/topomare/rockdb/release.env '
                 '--file ops/production/compose.yaml --file ops/production/compose.heavy.yaml '
                 '--file ops/production/compose.source-evidence.yaml --file /etc/topomare/rockdb/compose.security.yaml ')
    if health_compat: arguments += '--file /etc/topomare/rockdb/compose.health-compat.yaml '
    arguments += '--profile core '
    up = arguments + 'up -d --no-build --pull never --wait --wait-timeout 900'
    stop = arguments + 'stop --timeout 90'
    verify = '/usr/local/libexec/topomare-host-portability/cli.mjs verify-containers --profile /etc/topomare/host-profile.json --service rockdb'
    expected = {'ExecStart': ['', up], 'ExecReload': ['', up, verify], 'ExecStop': ['', stop],
                'ExecStopPost': ['', '-' + stop], 'ExecStartPost': [verify] if health_compat else []}
    for verb, values in expected.items():
        commands = [line for line in lines if line.startswith(verb + '=')]
        assert commands == [verb + '=' + value for value in values]
    assert all(line.partition('=')[0] in expected for line in lines if line.startswith('Exec'))

def capture(inventory, root=Path('/')):
    if inventory.get('cutoverPhase') != 'evidence_review': return None
    assert inventory['migrationCeiling'] in {'039_codex_account_login.sql', '043_required_document_review.sql', '044_ocr_processing_generations.sql'}
    assert inventory['providerContracts']['catalogProposalVersion'] == 2
    files = []
    def read(logical, **options):
        data, receipt = read_bound_file(Path(logical), root, **options)
        files.append(receipt)
        return data
    producer = environment(read('/etc/topomare/rockingest/runtime.env', mode=0o600))
    catalog = environment(read('/etc/topomare/rockdb/runtime.env', mode=0o600))
    release_environment, release_file, release_link = read_release_environment(root)
    files.append(release_file)
    catalog.update(environment(release_environment))
    assert catalog.get('ROCKDB_SOURCE_EVIDENCE_ENABLED') == 'true'
    for flag in ['ROCKDB_ENABLE_ROCKINGEST_TOPO', 'ROCKDB_ENABLE_ACCESS_FEATURE', 'ROCKDB_ENABLE_ACCESS_MAP', 'ROCKDB_ENABLE_PLACE_CONTEXT']:
        assert catalog.get(flag) == 'true'
    values = []
    paths = set()
    for producer_key, catalog_key, catalog_uid in [
        ('ROCKINGEST_CATALOG_EVIDENCE_TOKEN_FILE', 'ROCKDB_ROCKINGEST_EVIDENCE_TOKEN_SECRET_FILE', 62006),
        ('ROCKINGEST_CATALOG_SOURCE_TOKEN_FILE', 'ROCKDB_ROCKINGEST_SOURCE_TOKEN_SECRET_FILE', 62011),
    ]:
        producer_path, catalog_path = Path(producer[producer_key]), Path(catalog[catalog_key])
        assert producer_path.parent == Path('/etc/topomare/rockingest/secrets')
        assert catalog_path.parent == Path('/etc/topomare/rockdb/secrets')
        assert producer_path not in paths and catalog_path not in paths
        paths.update([producer_path, catalog_path])
        source = read(producer_path, uid=0, gid=62005, mode=0o440, maximum=513)
        target = read(catalog_path, uid=catalog_uid, gid=catalog_uid, mode=0o400, maximum=513)
        token = source.removesuffix(b'\n')
        assert re.fullmatch(rb'[A-Za-z0-9_-]{32,512}', token) and not token.startswith(b'replace-')
        assert token == target.removesuffix(b'\n')
        values.append(token)
    mutation_path = Path(producer['ROCKINGEST_INTERNAL_MUTATION_TOKEN_FILE'])
    assert mutation_path.parent == Path('/etc/topomare/rockingest/secrets') and mutation_path not in paths
    mutation = read(mutation_path, uid=62005, gid=62005, mode=0o400, maximum=16384).removesuffix(b'\n')
    assert len(set([*values, mutation])) == 3
    for key in ['ROCKDB_ROCKINGEST_EVIDENCE_ORIGIN', 'ROCKDB_MEDIA_ROCKINGEST_SOURCE_ORIGIN']:
        assert catalog[key] == 'https://rockingest-provider:4103'
    for key in ['ROCKINGEST_CATALOG_PROVIDER_TLS_CERT_FILE', 'ROCKINGEST_CATALOG_PROVIDER_TLS_KEY_FILE']:
        logical = Path(producer[key])
        assert logical.parent == Path('/etc/topomare/rockingest/secrets') and logical not in paths and logical != mutation_path
        paths.add(logical)
        read(logical, uid=0, gid=62005, mode=0o440, maximum=16384)
    ca = read('/etc/topomare/rockingest/secrets/catalog-provider-ca', mode=0o444, maximum=16384)
    read('/etc/topomare/rockingest/secrets/catalog-provider-ca-key', mode=0o400, maximum=16384)
    assert catalog['ROCKDB_ROCKINGEST_PROVIDER_CA_FILE'] == '/etc/topomare/rockdb/secrets/rockingest-provider-ca'
    assert ca == read(catalog['ROCKDB_ROCKINGEST_PROVIDER_CA_FILE'], mode=0o444, maximum=16384)
    assert b'WorkingDirectory=/opt/topomare/rockdb/current' in read(UNIT).splitlines()
    validate_source_unit(read(DROPIN))
    validate_source_unit(read(HEALTH_DROPIN, mode=0o644), health_compat=True)
    read(HEALTH_OVERLAY, mode=0o444)
    read('/etc/topomare/rockdb/compose.security.yaml')
    read('/etc/topomare/rockdb/compose.heavy.security.yaml')
    # Capture the resolved, immutable selected release rather than a mutable current symlink.
    selected = (root / 'opt/topomare/rockdb/current').resolve()
    assert selected.is_relative_to(root / 'opt/topomare/rockdb')
    for name in ['compose.yaml', 'compose.heavy.yaml', 'compose.source-evidence.yaml']:
        logical = Path('/') / (selected / 'ops/production' / name).relative_to(root)
        data = read(logical)
        if name == 'compose.source-evidence.yaml':
            assert b'ROCKDB_ROCKINGEST_EVIDENCE_TOKEN_SECRET_FILE' in data and b'ROCKDB_ROCKINGEST_SOURCE_TOKEN_SECRET_FILE' in data
    return {'schemaVersion': 'rockingest.source-evidence-recovery.v2', 'files': files, 'symlinks': [release_link],
            'credentialPairsVerified': True, 'sourceUnitVerified': True, 'providerTlsCaMirrorVerified': True}

def backup_paths(receipt=None):
    paths = [UNIT, DROPIN, HEALTH_DROPIN]
    if receipt is not None:
        assert receipt['schemaVersion'] == 'rockingest.source-evidence-recovery.v2'
        assert len(receipt['symlinks']) == 1
        link = receipt['symlinks'][0]
        assert link['path'] == str(RELEASE_ENVIRONMENT)
        assert re.fullmatch(r'/etc/topomare/release-sets/[a-f0-9]{64}/environments/rockdb\.env', link['target'])
        paths.append(Path(link['target']))
    return paths

def verify_restored(receipt, restored):
    assert receipt['schemaVersion'] in {'rockingest.source-evidence-recovery.v1', 'rockingest.source-evidence-recovery.v2'}
    assert receipt['credentialPairsVerified'] and receipt['sourceUnitVerified'] and receipt['providerTlsCaMirrorVerified']
    if receipt['schemaVersion'] == 'rockingest.source-evidence-recovery.v2':
        _, target, link = read_release_environment(restored)
        assert receipt['symlinks'] == [link]
        assert [item for item in receipt['files'] if item['path'] == target['path']] == [target]
    for item in receipt['files']:
        _, observed = read_bound_file(Path(item['path']), restored, uid=item['uid'], gid=item['gid'],
                                      mode=int(item['mode'], 8), maximum=item['bytes'])
        assert observed == item
