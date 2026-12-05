#!/usr/bin/env python3
"""Run a scoped encrypted backup; record and remove only this run's scratch."""
import datetime
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import uuid

BASE = Path('/var/lib/topomare/rockingest/engine-backups')
OWNER = 'rockingest-engine-backup-service'
SNAPSHOT_FAMILY = 'rockingest-engine-v1'
SNAPSHOT_PATHS = (
    '/work/engine.dump', '/work/counts.json', '/work/database.sha256',
    '/evidence/sha256', '/secrets/engine-database-url', '/secrets/engine-token',
    '/secrets/agent-connections', '/secrets/codex-subscription',
)
SHA256 = re.compile(r'[a-f0-9]{64}')


def backup_summary(work):
    summaries = []
    with (work / 'backup.jsonl').open() as rows:
        for line in rows:
            if line.strip():
                row = json.loads(line)
                if isinstance(row, dict) and row.get('message_type') == 'summary':
                    summaries.append(row)
    if len(summaries) != 1 or not isinstance(summaries[0].get('snapshot_id'), str) or not SHA256.fullmatch(summaries[0]['snapshot_id']):
        raise ValueError('backup_summary_invalid')
    return summaries[0]


def backup_lineage(work, summary, expected_paths=SNAPSHOT_PATHS):
    snapshot = json.loads((work / 'snapshot.json').read_text())
    parent = snapshot.get('parent')
    selected = json.loads((work / 'parent-selection.json').read_text())
    if not isinstance(selected, dict) or set(selected) != {'parentSnapshotId'} or selected['parentSnapshotId'] != parent:
        raise ValueError('backup_parent_readback_invalid')
    if (snapshot.get('hostname') != SNAPSHOT_FAMILY or snapshot.get('tags') != [SNAPSHOT_FAMILY] or
            sorted(snapshot.get('paths', [])) != sorted(expected_paths) or parent is not None and
            (not isinstance(parent, str) or not SHA256.fullmatch(parent) or parent == summary['snapshot_id'])):
        raise ValueError('backup_snapshot_scope_invalid')
    metrics = {}
    saved_summary = snapshot.get('summary', {})
    for key in ('files_new', 'files_changed', 'files_unmodified', 'total_files_processed', 'total_bytes_processed', 'data_added'):
        value = summary.get(key)
        if type(value) is not int or value < 0 or saved_summary.get(key) != value:
            raise ValueError('backup_snapshot_summary_invalid')
        metrics[key] = value
    if metrics['total_files_processed'] != sum(metrics[key] for key in ('files_new', 'files_changed', 'files_unmodified')):
        raise ValueError('backup_snapshot_counts_invalid')
    return {
        'family': SNAPSHOT_FAMILY, 'groupBy': ['paths', 'tags'], 'host': SNAPSHOT_FAMILY,
        'parentSnapshotId': parent, 'filesNew': metrics['files_new'], 'filesChanged': metrics['files_changed'],
        'filesUnmodified': metrics['files_unmodified'], 'totalFilesProcessed': metrics['total_files_processed'],
        'totalBytesProcessed': metrics['total_bytes_processed'], 'dataAddedBytes': metrics['data_added'],
    }


def main():
    BASE.mkdir(mode=0o700, parents=True, exist_ok=True)
    identifier = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ-') + uuid.uuid4().hex[:12]
    name = 'rockingest-engine-backup-' + identifier
    work = BASE / identifier
    receipt_file = BASE / (identifier + '.json')
    receipt = {'owner': OWNER, 'id': identifier, 'container': name, 'scratch': str(work), 'state': 'started',
               'retention': 'Encrypted backup and receipt retained for recovery; native retention policy applies'}
    receipt_file.write_text(json.dumps(receipt)); work.mkdir(mode=0o700)
    print(json.dumps({'state':'started','receipt':str(receipt_file),'container':name,'scratch':str(work)}),flush=True)
    env = {}
    for filename in ('/etc/topomare/rockingest/runtime.env', '/etc/topomare/rockingest/direct-releases/current.env'):
        for line in Path(filename).read_text().splitlines():
            if line and not line.startswith('#') and '=' in line:
                key, value = line.split('=', 1); env[key] = value.strip('"\'')
    command = ['/usr/local/libexec/topomare-guarded-build', 'run', '--profile', '/etc/topomare/host-profile.json', '--expected-growth-gib', '8',
        '--label', name, '--', '/usr/bin/docker', 'run', '--rm', '--name', name, '--label', 'owner=' + OWNER,
        '--read-only', '--memory', '512m', '--cpus', '0.5', '--network', env['ROCKINGEST_DATABASE_NETWORK'],
        '--tmpfs', '/tmp:rw,nosuid,nodev,size=64m',
        '--mount', f'type=bind,source={work},target=/work',
        '--mount', 'type=bind,source=/srv/topomare-data/apps/rockingest/evidence/engine-v1,target=/evidence,readonly',
        '--mount', 'type=bind,source=/etc/topomare/rockingest/secrets,target=/secrets,readonly',
        '--mount', 'type=bind,source=/etc/topomare/rockingest/secrets/engine-database-url,target=/run/secrets/engine-database-url,readonly',
        '--mount', f"type=volume,source={env['ROCKINGEST_BACKUP_REPOSITORY_VOLUME']},target=/repo",
        '--mount', f'type=bind,source={Path(__file__).resolve().with_name("backup.sh")},target=/program/backup.sh,readonly',
        '--env', 'RESTIC_REPOSITORY=/repo', '--env', 'RESTIC_PASSWORD_FILE=/secrets/rockingest-restic-password',
        '--entrypoint', '/bin/bash', env['ROCKINGEST_DATABASE_IMAGE'], '/program/backup.sh']
    try:
        completed = subprocess.run(command, capture_output=True, text=True)
        if completed.returncode:
            receipt['commandExitCode'] = completed.returncode
            receipt['errorCode'] = ('backup_temporary_storage_full' if 'no space left on device' in completed.stderr.lower()
                                    else 'backup_host_admission_deferred' if completed.returncode == 75 else 'backup_command_failed')
            raise RuntimeError('backup_command_failed')
        summary = backup_summary(work)
        try:
            lineage = backup_lineage(work, summary)
        except (OSError, ValueError, TypeError, KeyError):
            receipt['errorCode'] = 'backup_lineage_invalid'
            raise
        receipt.update(state='complete', snapshotId=summary['snapshot_id'], snapshotLineage=lineage,
                       counts=json.loads((work / 'counts.json').read_text()),
                       databaseSha256=(work / 'database.sha256').read_text().split()[0], completedAt=datetime.datetime.now(datetime.timezone.utc).isoformat())
        statement = "INSERT INTO engine_backups(id,receipt) VALUES ('%s','%s'::jsonb) ON CONFLICT DO NOTHING;" % (identifier, json.dumps(receipt).replace("'", "''"))
        subprocess.run(['docker', 'exec', '-i', '-u', 'postgres', 'rockingest-database-1', 'psql', '-Xq', '-v', 'ON_ERROR_STOP=1',
                        '-U', 'climbing', '-d', 'rockingest_engine_v1'], input=statement, text=True, check=True, capture_output=True)
    except Exception:
        # A failed readback can follow a successfully created encrypted snapshot.
        # Preserve any exact reported address without claiming a complete backup.
        if 'snapshotId' not in receipt and (work / 'backup.jsonl').is_file():
            try:
                receipt['unconfirmedSnapshotId'] = backup_summary(work)['snapshot_id']
                if receipt.get('errorCode') == 'backup_command_failed':
                    receipt['errorCode'] = 'backup_snapshot_unconfirmed'
            except (OSError, ValueError, TypeError, KeyError):
                pass
        receipt['state'] = 'failed'
        receipt.setdefault('errorCode', 'backup_failed')
        raise RuntimeError('Engine backup failed; see private run receipt') from None
    finally:
        receipt_file.write_text(json.dumps(receipt, indent=2)); receipt_file.chmod(0o600)
        subprocess.run(['docker', 'rm', '-f', name], capture_output=True)
        shutil.rmtree(work)
    print(json.dumps({'snapshotId': receipt['snapshotId'], 'snapshotLineage': receipt['snapshotLineage'], 'receipt': str(receipt_file)}))


if __name__ == '__main__':
    main()
