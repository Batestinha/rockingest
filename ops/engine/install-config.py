#!/usr/bin/env python3
"""State-host provisioning. Run as root; never logs credential contents.

Only configuration is copied. Source data and workflow history stay in the
read-only archive. This script executes application code inside its container.
"""
import datetime
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
from urllib.parse import urlsplit, unquote

OWNER = 'rockingest-engine-redesign-20261013'
DATABASE = 'rockingest_engine_v1'
ROOT = Path('/var/lib/topomare/rockingest/redesign-20261013')
SECRET_ROOT = Path('/etc/topomare/rockingest/secrets')


def sql(statement, database='postgres'):
    result = subprocess.run(['docker', 'exec', '-i', '-u', 'postgres', 'rockingest-database-1', 'psql', '-X',
                             '-q', '-At', '-U', 'climbing', '-d', database, '-v', 'ON_ERROR_STOP=1'],
                            input=statement, text=True, capture_output=True)
    if result.returncode:
        raise RuntimeError('Database provisioning command failed; no credential output retained')
    return result.stdout.strip()


def atomic(path, data, uid=0, mode=0o600):
    temp = path.with_name(path.name + '.engine-staging')
    with temp.open('wb') as stream:
        os.fchmod(stream.fileno(), mode)
        os.fchown(stream.fileno(), uid, uid)
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, path)


def main():
    if os.geteuid() != 0:
        raise RuntimeError('Root provisioning is required')
    url_file = SECRET_ROOT / 'engine-database-url'
    password = unquote(urlsplit(url_file.read_text().strip()).password) if url_file.exists() else secrets.token_urlsafe(36)
    exists = sql(f"SELECT coalesce(shobj_description(oid,'pg_authid'),'unowned') FROM pg_roles WHERE rolname='{DATABASE}'")
    if exists and exists != OWNER:
        raise RuntimeError('Existing database role belongs to another owner')
    if not exists:
        sql(f"CREATE ROLE {DATABASE} LOGIN PASSWORD '{password}'; COMMENT ON ROLE {DATABASE} IS '{OWNER}';")
    else:
        sql(f"ALTER ROLE {DATABASE} PASSWORD '{password}';")
    exists = sql(f"SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname='{DATABASE}'")
    if exists and exists != DATABASE:
        raise RuntimeError('Existing database belongs to another owner')
    if not exists:
        sql(f'CREATE DATABASE {DATABASE} OWNER {DATABASE};')
    sql(f'REVOKE ALL ON DATABASE {DATABASE} FROM PUBLIC; GRANT CONNECT,TEMPORARY ON DATABASE {DATABASE} TO {DATABASE};')
    if not url_file.exists():
        atomic(url_file, f'postgresql://{DATABASE}:{password}@database:5432/{DATABASE}\n'.encode(), 62005, 0o400)
    token_file = SECRET_ROOT / 'engine-token'
    if not token_file.exists():
        atomic(token_file, (secrets.token_urlsafe(48) + '\n').encode(), 62005, 0o400)
    evidence = Path('/srv/topomare-data/apps/rockingest/evidence/engine-v1')
    evidence.mkdir(mode=0o750, exist_ok=True)
    os.chown(evidence, 62005, 62005)
    snapshot_file = ROOT / 'provider-configuration.json'
    if not snapshot_file.exists():
        program = '''
import {readFile} from 'node:fs/promises';
process.env.DATABASE_URL=(await readFile('/run/secrets/api-database-url','utf8')).trim();
const {pool}=await import('/app/apps/api/dist/db.js');
const {modelSettings}=await import('/app/apps/api/dist/processingSettings.js');
try {
 const settings=(await pool.query('SELECT revision,routing,source_defaults FROM processing_settings WHERE singleton')).rows[0];
 const connections=(await pool.query('SELECT id,name,provider,access_type,endpoint,credential_file,capabilities,enabled FROM agent_connections ORDER BY created_at,id')).rows;
 const modelView=await modelSettings(pool);
 process.stdout.write(JSON.stringify({revision:settings.revision,configuration:{routing:settings.routing,sourceDefaults:settings.source_defaults,connections,modelView}}));
} finally { await pool.end(); }
'''
        result = subprocess.run(['docker', 'exec', '-i', 'rockingest-api-1', 'node', '--input-type=module'],
                                input=program, text=True, capture_output=True)
        if result.returncode:
            raise RuntimeError('Configuration export failed; no private output retained')
        snapshot = json.loads(result.stdout)
        if not snapshot['configuration']['connections']:
            raise RuntimeError('Existing provider connections are missing')
        atomic(snapshot_file, json.dumps(snapshot, ensure_ascii=False).encode())
    receipt = {'owner': OWNER, 'installedAt': datetime.datetime.now(datetime.timezone.utc).isoformat(),
               'database': DATABASE, 'credentialFiles': [str(url_file), str(token_file)], 'evidencePath': str(evidence),
               'configurationSnapshot': str(snapshot_file),
               'configurationSha256': hashlib.sha256(snapshot_file.read_bytes()).hexdigest(),
               'retention': 'Active engine service configuration and data; retain through engine retirement'}
    atomic(ROOT / 'engine-provisioning.json', json.dumps(receipt, indent=2).encode())
    print(json.dumps({'database': DATABASE, 'configurationPreserved': True}))


if __name__ == '__main__':
    main()
