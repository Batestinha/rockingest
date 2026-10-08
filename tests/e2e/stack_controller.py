"""Invoke native controllers in the disposable stack; replace no application code."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import urllib.request
from uuid import uuid4
import psycopg
from psycopg.types.json import Jsonb
from climbing_ingest_worker.resource_receipt import resource_receipt

URL = os.environ['DATABASE_URL']


def wait_for_host():
    from climbing_ingest_worker.db import Database
    from climbing_ingest_worker.host_pressure import automation_pause_reason
    db = Database(URL)
    deadline = time.monotonic() + 20 * 60
    while True:
        settings = db.read_worker_runtime_settings()
        reason = automation_pause_reason(
            safe_mode_enabled=settings.automation_safe_mode_enabled,
            safe_mode_reason=settings.automation_safe_mode_reason,
            max_host_load_1m=settings.automation_max_host_load_1m,
            min_available_memory_mb=settings.automation_min_available_memory_mb)
        print(json.dumps({'hostAdmission': not bool(reason), 'reason': reason}), flush=True)
        if not reason:
            return
        if time.monotonic() >= deadline:
            raise RuntimeError('Host protection remained active for the qualification admission window')
        time.sleep(10)


def commission():
    from climbing_ingest_worker.task_routing import TASK_ROLES
    accounts = [str(uuid4()) for _ in range(5)]
    account = accounts[0]
    model = 'qualification-climbing-model'
    configuration = {'provider': 'compatible', 'accessType': 'api',
        'endpoint': 'http://rockingest-local-model:8000/v1', 'model': model,
        'reasoningSettings': {}, 'accountPreferences': accounts}
    with psycopg.connect(URL) as conn:
        # Account setup is test input. Readiness and success receipts must be
        # produced by the actual native vision canary and model transports.
        for account_id in accounts:
            conn.execute("""INSERT INTO agent_connections(id,name,provider,access_type,endpoint,capabilities)
                VALUES(%s,'Isolated deterministic climbing provider','compatible','api',%s,%s)""",
                [account_id, configuration['endpoint'], Jsonb({'modelCatalog': {'entries': [
                    {'model': model, 'inputModalities': ['text', 'image'], 'outputLimit': 65536, 'contextWindow': 1000000}]}})])
            conn.execute("""INSERT INTO agent_connection_tests(connection_id,model,reasoning_settings,
                registry_version,needs_vision,connection_revision) VALUES(%s,%s,'{}','2026-10-06.1',true,1)""", [account_id, model])
        conn.execute('UPDATE processing_settings SET routing=%s,revision=revision+1 WHERE singleton',
            [Jsonb({'version': 3, 'preferredAccountId': account,
                'tasks': {task: {'primary': configuration, 'fallbacks': []} for task in TASK_ROLES}})])


def provider_recovery():
    from climbing_ingest_worker.agent_runtime import AgentRequest, AgentError, execute_agent
    schema={'type':'object','properties':{'digit':{'type':'integer','enum':[7]}},
            'required':['digit'],'additionalProperties':False}
    with psycopg.connect(URL) as conn:
        assert conn.execute("SELECT count(*) FROM agent_connection_tests WHERE state='succeeded' AND needs_vision").fetchone()[0]==5
    with tempfile.TemporaryDirectory(prefix='qualification-provider-') as directory:
        for fault in ['rate_limit','unavailable','malformed','authentication']:
            request=urllib.request.Request('http://rockingest-local-model:8000/__control',
                data=json.dumps({'nextFault':fault}).encode(),headers={'Content-Type':'application/json'})
            with urllib.request.urlopen(request,timeout=10) as response:assert response.status==200
            job=str(uuid4())
            try:
                result=execute_agent(URL,AgentRequest(task='runtime_review',prompt='Return the digit 7.',
                    job_id=job,cwd=Path(directory),timeout_seconds=30,output_schema=schema,max_output_tokens=256))
                assert json.loads(result.text)=={'digit':7}
            except AgentError:
                if fault!='authentication':raise
            with psycopg.connect(URL) as conn:
                rows=conn.execute('SELECT state,error_code,connection_id FROM agent_calls WHERE job_id=%s ORDER BY created_at',[job]).fetchall()
            assert any(row[0]=='failed' and row[1] for row in rows),(fault,rows)
            if fault!='authentication':
                assert rows[-1][0]=='succeeded' and len({row[2] for row in rows})>1,(fault,rows)
            print(json.dumps({'fault':fault,'attempts':len(rows),'classified':'working_properly'}),flush=True)
        result=execute_agent(URL,AgentRequest(task='runtime_review',prompt='Return the digit 7.',
            job_id=str(uuid4()),cwd=Path(directory),timeout_seconds=30,
            output_schema=schema,max_output_tokens=256))
        assert json.loads(result.text)=={'digit':7}


def advance():
    from climbing_ingest_worker import codex_review, topo_record_jobs
    from climbing_ingest_worker.agent_broker import run_connection_check
    from climbing_ingest_worker.main import run_loop
    os.environ.update(TOPOMARE_WORK_CLASS='background', TOPOMARE_WORK_JOB='rockingest-evidence',
                      CODEX_CANDIDATE_AUTOMATION_RUN_ONCE='true')
    print(json.dumps({'connectionCheck': run_connection_check()}), flush=True)
    codex_review.auto_review_once(URL, timeout_seconds=120)
    topo_record_jobs.run_once(URL)
    run_loop()
    subprocess.run(['node', '--import', 'tsx', 'apps/api/src/run-codex-candidate-automation.ts'],
                   check=True, timeout=180)
    request = urllib.request.Request('http://api:4100/api/workspace/v1/sources-overview/v2', headers={
        'Host': 'rockingest.topomare.de', 'Cookie': '__Host-topomare-session=rockingest-e2e-session'})
    with urllib.request.urlopen(request, timeout=30) as response:
        overview = json.load(response)
    probe = subprocess.run(['node', '--input-type=module', '-e',
        "import pg from 'pg';import {pendingHeavyWork} from './ops/production/pending-heavy-work.mjs';"
        "const db=new pg.Client({connectionString:process.env.DATABASE_URL});await db.connect();"
        "console.log(JSON.stringify(await pendingHeavyWork(db)));await db.end();"],
        check=True, capture_output=True, text=True, timeout=30)
    pending = {name: sum(job[service_class][state]
               for service_class in ('foreground', 'background') for state in ('queued', 'active', 'blocked'))
               for name, job in json.loads(probe.stdout).items()}
    completed = (bool(overview['items']) and all(row['progress']['automatedComplete'] for row in overview['items'])
                 and not any(pending.values()))
    print(json.dumps({'automatedComplete': completed,
        'pendingJobs': {name: count for name, count in pending.items() if count},
        'sources': [{'id': row['sourceId'], 'remaining': row['progress']['remaining'], 'issues': row['progress']['issues']}
                    for row in overview['items']]}), flush=True)


if __name__ == '__main__':
    try:
        if sys.argv[1] == 'commission':
            commission()
        elif sys.argv[1] == 'advance':
            advance()
        elif sys.argv[1] == 'provider-recovery':
            provider_recovery()
        elif sys.argv[1] == 'wait-for-host':
            wait_for_host()
        else:
            raise ValueError('Unknown qualification controller action')
    finally:
        resource_receipt()
