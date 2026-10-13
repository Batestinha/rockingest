#!/usr/bin/env python3
"""Host orchestration; application code executes only in isolated containers."""
import json
from pathlib import Path
import subprocess
import time

ROOT = Path('/home/sidecar/rockingest-engine-redesign-20261013')
EVIDENCE = Path('/home/sidecar/rockingest-engine-redesign-20261013-evidence')
PREFIX = 'rockingest-engine-redesign-20261013'


def run(*args, check=True):
    return subprocess.run(args, text=True, capture_output=True, check=check).stdout.strip()


def docker(*args, check=True):
    return run('sudo', '-n', 'docker', *args, check=check)


def query(database, statement):
    return docker('exec', PREFIX+'-postgres', 'psql', '-X', '-U', 'postgres', '-d', database, '-Atc', statement)


def main():
    receipts = []
    for phase, exit_code in [('before', 91), ('after', 92)]:
        database = 'engine_crash_' + phase
        name = PREFIX + '-crash-' + phase
        docker('exec', PREFIX+'-postgres', 'createdb', '-U', 'postgres', database)
        common = ['--name', name, '--network', PREFIX+'-test', '--security-opt', 'label=disable', '--user', '0:0',
                  '--label', 'owner='+PREFIX, '-e', f'ENGINE_DATABASE_URL=postgresql://postgres@{PREFIX}-postgres/{database}',
                  '-e', 'ENGINE_EVIDENCE_DIR=/evidence', '-e', 'ENGINE_EXECUTOR_ID=crash-worker',
                  '-e', 'ENGINE_QUEUES=capture', '-e', 'ENGINE_WORKER_SECONDS=25',
                  '-v', str(ROOT/'engine')+':/app/engine:ro', '-v', str(EVIDENCE/'test-evidence')+':/evidence']
        try:
            output = docker('run', '--rm', *common, 'rockingest-engine-redesign/engine:20261013',
                            'python', '/app/engine/tests/seed_crash.py')
            seed = next(json.loads(line) for line in output.splitlines() if line.startswith('{"sourceId"'))
            first_id = docker('run', '-d', *common, '-e', f'ENGINE_FAILPOINT={phase}_receipt',
                              'rockingest-engine-redesign/engine:20261013', 'python', '-m', 'rockingest_engine.main', '--worker')
            deadline = time.monotonic() + 45
            while docker('inspect', name, '--format', '{{.State.Running}}') == 'true' and time.monotonic() < deadline:
                time.sleep(1)
            actual = int(docker('inspect', name, '--format', '{{.State.ExitCode}}'))
            (EVIDENCE/f'crash-{phase}-first.log').write_text(docker('logs', name))
            if actual != exit_code:
                raise RuntimeError(f'{phase}: wrong failpoint exit {actual}')
            docker('rm', name)
            second_id = docker('run', '-d', *common, 'rockingest-engine-redesign/engine:20261013',
                               'python', '-m', 'rockingest_engine.main', '--worker')
            deadline = time.monotonic() + 45
            while docker('inspect', name, '--format', '{{.State.Running}}') == 'true' and time.monotonic() < deadline:
                time.sleep(1)
            state = query(database, f"SELECT status FROM dbos.workflow_status WHERE workflow_uuid='{seed['workflowId']}'")
            result = query(database, "SELECT json_build_object('completedOriginals',count(*) FILTER(WHERE kind='file' AND receipt IS NOT NULL),'pageUnits',count(*) FILTER(WHERE kind='page')) FROM units")
            counts = json.loads(result)
            if state != 'SUCCESS' or counts != {'completedOriginals': 1, 'pageUnits': 1}:
                raise RuntimeError(f'{phase}: receipt or recovery mismatch {state} {counts}')
            receipts.append({'phase': phase, 'crashedContainerId': first_id, 'recoveredContainerId': second_id,
                             'exitCode': actual, 'workflowState': state, **counts, 'passed': True})
            print(json.dumps(receipts[-1]), flush=True)
        finally:
            docker('rm', '-f', name, check=False)
            docker('exec', PREFIX+'-postgres', 'dropdb', '-U', 'postgres', database)
    (EVIDENCE/'crash-recovery.json').write_text(json.dumps(receipts, indent=2)+'\n')


if __name__ == '__main__':
    main()
