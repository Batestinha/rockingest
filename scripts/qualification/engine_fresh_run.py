#!/usr/bin/env python3
"""Isolated engine qualification runs on the production host.

Each run gets its own Postgres (restored from a dump), its own copy-on-write
evidence overlay on top of the live content-addressed evidence, and its own
engine/inference containers. Nothing is delivered: the delivery queue is never
listened to and RockDB origins point nowhere.

Usage (on the host, as a sudo-capable user):
  engine_fresh_run.py up    --run ID --dump FILE [--slot 0-15]
  engine_fresh_run.py reset --run ID            # remove every AI-derived row
  engine_fresh_run.py start --run ID --image IMAGE [--engine-src DIR]
  engine_fresh_run.py sql   --run ID "SELECT ..."
  engine_fresh_run.py metrics --run ID --image IMAGE  # run_metrics.py, read-only
  engine_fresh_run.py gold  --run ID --image IMAGE FILE.jsonl...  # gold_eval.py, read-only
  engine_fresh_run.py script --run ID --image IMAGE FILE.py [ARG...]  # any read-only analysis script
  engine_fresh_run.py bench --run ID --image IMAGE --label NAME FILE.py [ARG...]  # model bench, writes runs/ID/bench/NAME
  engine_fresh_run.py stop  --run ID
  engine_fresh_run.py down  --run ID [--purge]
"""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import time

BASE = Path('/srv/topomare-data/rockingest-redesign-20261019/runs')
LIVE_EVIDENCE = Path('/srv/topomare-data/apps/rockingest/evidence/engine-v1')
DATABASE_IMAGE = 'rockingest-direct/database:564b7c2382b49cdbe4245c4c0bbeafbc9a3c75ed'
AGENT_EGRESS = 'topomare-rockingest-agent-egress-v1'
SECRETS = Path('/etc/topomare/rockingest/secrets')
OWNER = 'rockingest-redesign-20261019'

# Rows derived from AI calls or from interpretation of them. Captures, pages,
# rendered documents and web blocks are deterministic and stay.
AI_TABLES = ['inference_events', 'agent_attempts', 'interpretation_publications', 'interpretation_checks',
             'interpretation_findings', 'interpretation_recipes', 'interpretation_reconciliations', 'topo_features',
             'evidence_anchors', 'interpretation_revisions', 'interpretation_units', 'interpretation_runs',
             'source_entity_bindings', 'source_fact_revisions', 'source_observation_identities',
             'source_subject_identities', 'fact_evidence', 'facts', 'entities', 'review_page_events',
             'review_page_progress', 'cooldowns', 'account_tasks']
AI_UNIT_KINDS = ['understand', 'review_interpretation', 'repair_interpretation', 'diagnose_interpretation',
                 'inspect_interpretation', 'format_interpretation', 'extract', 'verify', 'correct']


def sh(*args, check=True, input=None):
    result = subprocess.run(args, text=True, capture_output=True, input=input)
    if check and result.returncode:
        raise SystemExit(f'{args[:4]} failed ({result.returncode}): {result.stderr.strip()[-2000:]}')
    return result.stdout.strip()


def docker(*args, **kwargs):
    return sh('sudo', '-n', 'docker', *args, **kwargs)


def names(run):
    prefix = f'rockingest-qual-{run}'
    return {'prefix': prefix, 'db': prefix + '-postgres', 'net': prefix + '-db', 'dir': BASE / run}


def psql(run, statement, database='rockingest_engine_v1'):
    return docker('exec', '-i', names(run)['db'], 'psql', '-XAtq', '-v', 'ON_ERROR_STOP=1', '-U', 'postgres',
                  '-d', database, input=statement)


def up(args):
    n = names(args.run)
    root = n['dir']
    for sub in ('pg', 'upper', 'work', 'merged', 'secrets'):
        sh('sudo', '-n', 'install', '-d', '-m', '0711', str(root / sub))
    if subprocess.run(['mountpoint', '-q', str(root / 'merged')]).returncode:
        sh('sudo', '-n', 'mount', '-t', 'overlay', 'overlay', '-o',
           f'lowerdir={LIVE_EVIDENCE},upperdir={root / "upper"},workdir={root / "work"}', str(root / 'merged'))
    if not docker('network', 'ls', '-q', '--filter', 'name=^' + n['net'] + '$'):
        # The host's default address pools are exhausted; runs use 10.252.200.0/24 by slot.
        docker('network', 'create', '--internal', '--label', 'owner=' + OWNER,
               '--subnet', f'10.252.200.{16 * args.slot}/28', n['net'])
    if not docker('ps', '-aq', '--filter', 'name=^' + n['db'] + '$'):
        docker('run', '-d', '--name', n['db'], '--label', 'owner=' + OWNER, '--network', n['net'],
               '--entrypoint', 'docker-entrypoint.sh', '-e', 'POSTGRES_HOST_AUTH_METHOD=trust',
               # Production role bootstrap needs production passwords; the run uses only postgres.
               '--tmpfs', '/docker-entrypoint-initdb.d',
               '--memory', '1g', '--cpus', '1.0', '-v', f'{root / "pg"}:/var/lib/postgresql/data',
               DATABASE_IMAGE, 'postgres')
    for _ in range(60):
        if docker('exec', n['db'], 'pg_isready', '-U', 'postgres', check=False):
            if 'accepting' in docker('exec', n['db'], 'pg_isready', '-U', 'postgres', check=False):
                break
        time.sleep(2)
    if 'rockingest_engine_v1' not in docker('exec', n['db'], 'psql', '-XAtq', '-U', 'postgres', '-c',
                                            'SELECT datname FROM pg_database'):
        docker('exec', n['db'], 'createdb', '-U', 'postgres', 'rockingest_engine_v1')
        dump = Path(args.dump)
        restore = subprocess.run(f'sudo -n cat {dump} | sudo -n docker exec -i {n["db"]} pg_restore --no-owner '
                                 f'--no-acl -U postgres -d rockingest_engine_v1', shell=True, text=True,
                                 capture_output=True)
        if restore.returncode:
            raise SystemExit('restore failed: ' + restore.stderr[-2000:])
    print(json.dumps({'run': args.run, 'database': n['db'], 'evidence': str(root / 'merged'),
                      'tables': int(psql(args.run, "SELECT count(*) FROM pg_tables WHERE schemaname='public'"))}))


def reset(args):
    human = psql(args.run, 'SELECT (SELECT count(*) FROM decisions)+(SELECT count(*) FROM decision_requests)'
                           '+(SELECT count(*) FROM deliveries)')
    if int(human):
        raise SystemExit('refusing to reset: the restored database holds human decisions or deliveries')
    statement = f'''BEGIN;
    DELETE FROM execution_spans s USING units u WHERE s.unit_id=u.id AND u.kind=ANY(ARRAY{AI_UNIT_KINDS!r});
    -- Unit IDs are deterministic, so a rerun would reuse these finished workflow IDs and never execute.
    CREATE TEMP TABLE stale ON COMMIT DROP AS SELECT w.workflow_uuid FROM dbos.workflow_status w
      WHERE w.workflow_uuid LIKE 'unit:%' AND NOT EXISTS (SELECT 1 FROM units u
        WHERE w.workflow_uuid LIKE 'unit:' || u.id || ':%' AND u.kind<>ALL(ARRAY{AI_UNIT_KINDS!r}));
    DELETE FROM dbos.operation_outputs WHERE workflow_uuid IN (SELECT workflow_uuid FROM stale);
    DELETE FROM dbos.workflow_input WHERE workflow_uuid IN (SELECT workflow_uuid FROM stale);
    DELETE FROM dbos.workflow_output WHERE workflow_uuid IN (SELECT workflow_uuid FROM stale);
    DELETE FROM dbos.workflow_status WHERE workflow_uuid IN (SELECT workflow_uuid FROM stale);
    TRUNCATE decisions, {', '.join(AI_TABLES)};
    DELETE FROM units WHERE kind=ANY(ARRAY{AI_UNIT_KINDS!r});
    DELETE FROM dbos.workflow_status WHERE status IN ('ENQUEUED','PENDING');
    UPDATE settings SET paused=false;
    COMMIT;'''
    psql(args.run, statement)
    counts = {table: int(psql(args.run, f'SELECT count(*) FROM {table}')) for table in
              ('agent_attempts', 'facts', 'interpretation_units', 'units', 'pages', 'versions')}
    print(json.dumps({'run': args.run, 'reset': True, 'counts': counts}))


def worker_common(args, n):
    """Container settings shared by the run's engine, inference workers and bench."""
    root = n['dir']
    url = f'postgresql://postgres@{n["db"]}/rockingest_engine_v1'
    token = root / 'secrets' / 'engine-token'
    if subprocess.run(['sudo', '-n', 'test', '-f', str(token)]).returncode:
        sh('sudo', '-n', 'sh', '-c', f'head -c 32 /dev/urandom | od -An -tx1 | tr -d " \\n" > {token}')
    common = ['--label', 'owner=' + OWNER, '--read-only', '--init', '--security-opt', 'no-new-privileges:true',
              '--tmpfs', '/tmp:rw,nosuid,nodev,size=256m,mode=1777',
              '-e', 'ENGINE_DATABASE_URL=' + url, '-e', 'ENGINE_EVIDENCE_DIR=/var/lib/rockingest/engine',
              '-e', 'ENGINE_INFERENCE_ADMISSION=host-v1',
              '-e', 'ROCKDB_APPROVED_DELIVERY_ORIGIN=http://127.0.0.1:9', '-e', 'ROCKDB_SOURCE_COPY_ORIGIN=http://127.0.0.1:9',
              '-v', f'{root / "merged"}:/var/lib/rockingest/engine',
              '-v', f'{SECRETS / "agent-connections"}:/etc/topomare/rockingest/secrets/agent-connections',
              '-v', f'{SECRETS / "codex-subscription"}:/etc/topomare/rockingest/secrets/codex-subscription',
              '-v', '/run/topomare/workload-summary:/run/topomare/workload-summary:ro',
              '-v', '/run/topomare/work-state.lock:/run/topomare/work-state.lock:ro',
              '-v', '/var/lib/topomare/heavy-work:/run/topomare/work-state:ro']
    if args.engine_src:
        common += ['-v', f'{args.engine_src}/engine/rockingest_engine:/app/engine/rockingest_engine:ro',
                   '-v', f'{args.engine_src}/workers/ingestion/src/climbing_ingest_worker:'
                         '/app/adapters/climbing_ingest_worker:ro',
                   '-v', f'{args.engine_src}/packages/core/src/providerRegistry.json:/app/providerRegistry.json:ro']
    return common, token


def inference_args(args, n, suffix):
    return [*worker_common(args, n)[0], '--user', '0:62005',
            '--cap-drop', 'ALL', '--cap-add', 'CHOWN', '--cap-add', 'DAC_READ_SEARCH', '--cap-add', 'KILL',
            '--cap-add', 'SETGID', '--cap-add', 'SETUID', '--security-opt', 'apparmor=unconfined',
            '--security-opt', 'seccomp=unconfined', '--security-opt', 'systempaths=unconfined',
            '--memory', '1g', '--cpus', '1.0', '--pids-limit', '256',
            '-e', 'ENGINE_EXECUTOR_ID=engine-inference-' + suffix, '-e', 'ENGINE_QUEUES=inference',
            '-e', 'HOME=/tmp/controller', '-e', 'CODEX_CHILD_UID=62010', '-e', 'CODEX_CHILD_GID=62010',
            '-e', 'CODEX_SUBSCRIPTION_AUTH_FILE=/etc/topomare/rockingest/secrets/codex-subscription/auth.json']


def start(args):
    n = names(args.run)
    common, token = worker_common(args, n)
    control = n['prefix'] + '-engine'
    if not docker('ps', '-aq', '--filter', 'name=^' + control + '$'):
        docker('run', '-d', '--name', control, '--network', n['net'], *common, '--user', '0:0',
               '--cap-drop', 'ALL', '--cap-add', 'DAC_OVERRIDE', '--memory', '384m', '--cpus', '0.5',
               '-e', 'ENGINE_EXECUTOR_ID=engine-control', '-e', 'ENGINE_QUEUES=control',
               '-e', 'ENGINE_TOKEN_FILE=/run/engine-token', '-v', f'{token}:/run/engine-token:ro',
               '--entrypoint', 'python', args.image, '-m', 'rockingest_engine.main')
    for suffix in ('a', 'b'):
        name = f'{n["prefix"]}-inference-{suffix}'
        if docker('ps', '-aq', '--filter', 'name=^' + name + '$'):
            continue
        docker('create', '--name', name, '--network', n['net'], *inference_args(args, n, suffix),
               '--entrypoint', 'python', args.image, '-m', 'rockingest_engine.main', '--inference-worker')
        docker('network', 'connect', AGENT_EGRESS, name)
        docker('start', name)
    print(json.dumps({'run': args.run, 'started': True, 'image': args.image, 'engineSrc': args.engine_src}))


def metrics(args):
    """Run run_metrics.py in a throwaway engine container on the run's network."""
    n = names(args.run)
    script = (Path(__file__).resolve().parent / 'run_metrics.py').read_text()
    print(docker('run', '--rm', '-i', '--network', n['net'], '--read-only', '--tmpfs', '/tmp', '--user', '62005:62005',
                 '-e', f'ENGINE_DATABASE_URL=postgresql://postgres@{n["db"]}/rockingest_engine_v1',
                 '--entrypoint', 'python', args.image, '-', input=script))


def gold(args):
    """Score the run's ready facts against reference JSONL files (gold_eval.py, read-only)."""
    n = names(args.run)
    here = Path(__file__).resolve().parent
    reference = ''.join(Path(path).read_text() for path in args.reference)
    script = (here / 'gold_eval.py').read_text()
    print(docker('run', '--rm', '-i', '--network', n['net'], '--read-only', '--tmpfs', '/tmp', '--user', '62005:62005',
                 '-e', f'ENGINE_DATABASE_URL=postgresql://postgres@{n["db"]}/rockingest_engine_v1',
                 '--entrypoint', 'python', args.image, '-c', script, input=reference))


def script(args):
    """Run a local analysis script read-only, with the run's evidence mounted read-only for blob reads."""
    n = names(args.run)
    source = ['-v', f'{args.engine_src}/engine/rockingest_engine:/app/engine/rockingest_engine:ro',
              '-v', f'{args.engine_src}/workers/ingestion/src/climbing_ingest_worker:/app/adapters/climbing_ingest_worker:ro'
              ] if args.engine_src else []
    print(docker('run', '--rm', '-i', '--network', n['net'], '--read-only', '--tmpfs', '/tmp', '--user', '0:0',
                 '--cap-drop', 'ALL', '--cap-add', 'DAC_READ_SEARCH',
                 '-e', f'ENGINE_DATABASE_URL=postgresql://postgres@{n["db"]}/rockingest_engine_v1',
                 '-e', 'ENGINE_EVIDENCE_DIR=/var/lib/rockingest/engine',
                 '-v', f'{n["dir"] / "merged"}:/var/lib/rockingest/engine:ro', *source,
                 '--entrypoint', 'python', args.image, '-', *args.args, input=Path(args.file).read_text()))


def bench(args):
    """Run a bench script with an inference worker's credentials, egress and limits; it writes only to /out."""
    n = names(args.run)
    out = n['dir'] / 'bench' / args.label
    sh('sudo', '-n', 'install', '-d', '-m', '0777', str(out))
    name = f'{n["prefix"]}-bench-{args.label}'
    docker('rm', '-f', name, check=False)
    docker('create', '--name', name, '--network', n['net'], *inference_args(args, n, 'bench'),
           '-v', f'{Path(__file__).resolve().parent}:/bench:ro', '-v', f'{out}:/out',
           '-e', 'PYTHONPATH=/bench', '--entrypoint', 'python', args.image, f'/bench/{Path(args.file).name}', *args.args)
    docker('network', 'connect', AGENT_EGRESS, name)
    docker('start', name)
    print(json.dumps({'run': args.run, 'bench': name, 'output': str(out)}))


def stop(args):
    n = names(args.run)
    for suffix in ('inference-a', 'inference-b', 'engine'):
        docker('stop', '-t', '1890' if suffix.startswith('inference') else '60', f'{n["prefix"]}-{suffix}', check=False)
        docker('rm', f'{n["prefix"]}-{suffix}', check=False)
    print(json.dumps({'run': args.run, 'stopped': True}))


def down(args):
    stop(args)
    n = names(args.run)
    docker('stop', '-t', '120', n['db'], check=False)
    docker('rm', n['db'], check=False)
    docker('network', 'rm', n['net'], check=False)
    merged = n['dir'] / 'merged'
    if not subprocess.run(['mountpoint', '-q', str(merged)]).returncode:
        sh('sudo', '-n', 'umount', str(merged))
    if not subprocess.run(['mountpoint', '-q', str(merged)]).returncode:
        raise SystemExit(f'{merged} is still mounted; refusing to continue')
    if args.purge:
        sh('sudo', '-n', 'rm', '-rf', '--one-file-system', str(n['dir']))
    print(json.dumps({'run': args.run, 'down': True, 'purged': args.purge}))


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest='command', required=True)
    for command in ('up', 'reset', 'start', 'sql', 'metrics', 'gold', 'script', 'bench', 'stop', 'down'):
        sub = commands.add_parser(command)
        sub.add_argument('--run', required=True)
        if command == 'up':
            sub.add_argument('--dump', required=True)
            sub.add_argument('--slot', type=int, default=0, choices=range(16))
        if command in ('start', 'metrics', 'gold', 'script', 'bench'):
            sub.add_argument('--image', required=True)
        if command == 'gold':
            sub.add_argument('reference', nargs='+')
        if command == 'script':
            sub.add_argument('--engine-src')
            sub.add_argument('file')
            sub.add_argument('args', nargs='*')
        if command == 'start':
            sub.add_argument('--engine-src')
        if command == 'bench':
            sub.add_argument('--engine-src')
            sub.add_argument('--label', required=True, type=lambda v: re.fullmatch(r'[a-z0-9-]{1,32}', v).group())
            sub.add_argument('file')
            sub.add_argument('args', nargs=argparse.REMAINDER)
        if command == 'sql':
            sub.add_argument('statement')
        if command == 'down':
            sub.add_argument('--purge', action='store_true')
    args = parser.parse_args()
    if args.command == 'sql':
        print(psql(args.run, args.statement))
    else:
        {'up': up, 'reset': reset, 'start': start, 'metrics': metrics, 'gold': gold, 'script': script,
         'bench': bench, 'stop': stop, 'down': down}[args.command](args)


if __name__ == '__main__':
    sys.exit(main())
