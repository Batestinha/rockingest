#!/usr/bin/env python3
"""Host orchestration only. All application/test code executes in containers.

Creates no host ports and mounts no production state, credentials or Docker
socket into a test container. Exact resource ownership is recorded before use.
"""
import argparse
import hashlib
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import secrets
import subprocess
import sys
import time
import tarfile
import uuid
from copy import copy
from scheduled_stack import ScheduledStack
from scenario_policy import ProgressOracle, ScenarioFailure, WaitBudget, admission, zero_automated_work
from scenario_suite import REQUIRED, SCENARIOS, STACK_SCENARIOS, run_cases

DB_IMAGE = 'postgis/postgis@sha256:44126d872ac91993766c341e369c539e8196614321765d36a6f1bab0419a5fa5'
REQUIRED_STACK_CHECKS = {'browser-intake', 'preparation-checkpoint', 'capture-relevance',
    'provider-unavailable', 'native-canary', 'browser-review', 'zero-automated-work',
    'interruption-recovery', 'provider-recovery', 'approved-delivery', 'backup-restore'}
REQUIRED_SOAK_SCENARIOS = {'native-discovery-under-pressure', 'native-preparation-interrupted',
    'native-api-restart', 'native-pressure-recovery', 'native-scheduled-completion', 'native-allocation-sharing',
    'retained-pdf-repair-replay', 'large-pdf-preparation-fairness', 'scheduler-starvation-negative-control',
    'stalled-at-27-negative-control', 'native-scheduler-restart', 'native-executor-recovery',
    'visible-progress-and-blockers', 'native-compose'}


def source_digest(root, platform_source=None):
    digest = hashlib.sha256()
    for name in ['package.json','package-lock.json','tsconfig.base.json','compose.development.yaml']:
        digest.update(name.encode()+b'\0'+hashlib.sha256((Path(root)/name).read_bytes()).digest())
    for name in ['apps', 'packages', 'workers', 'db', 'ops', 'scripts', 'tests/e2e']:
        for file in sorted((Path(root)/name).rglob('*')):
            if file.is_file() and not {'node_modules', '__pycache__', 'dist', '.git'}.intersection(file.parts):
                digest.update(str(file.relative_to(root)).encode()+b'\0')
                digest.update(hashlib.sha256(file.read_bytes()).digest())
    platform=Path(platform_source or Path(root)/'platform')
    for file in sorted((platform/'ops').rglob('*')):
        if file.is_file() and not {'node_modules','__pycache__','.git'}.intersection(file.parts):
            digest.update(('platform/'+str(file.relative_to(platform))).encode()+b'\0')
            digest.update(hashlib.sha256(file.read_bytes()).digest())
    return digest.hexdigest()


class Stack:
    def __init__(self, args):
        self.args = args
        self.name = 'rockingest-e2e-' + uuid.uuid4().hex[:12]
        self.root = Path(args.output).resolve() / self.name
        self.root.mkdir(parents=True, mode=0o700)
        self.resources, self.results = [], []
        self.started_at = datetime.now(timezone.utc).isoformat()
        self.finished = False
        self.waits = []
        self.source_unchanged = False
        self.oracle = ProgressOracle(scope={'Preparation','Extraction','Evidence presentation'} if args.scenario=='retained-pdfs' else None)
        self.source_sha256 = source_digest(args.source,args.platform_source)
        images = [getattr(args, key) for key in ('tests_image', 'worker_image', 'capture_image', 'automation_image')]
        images += [DB_IMAGE]+([args.gateway_image] if args.gateway_image else [])
        inspected = subprocess.check_output(['docker', 'image', 'inspect', *images], text=True)
        self.image_ids = {name: row['Id'] for name, row in zip(images, json.loads(inspected))}
        self.scratch = self.root / 'scratch'
        self.scratch.mkdir()
        self.base_env = {
            'NODE_ENV': 'test', 'TOPO_QA_DISPOSABLE': '1',
            'PLATFORM_API_ORIGIN': 'http://platform-api:3200',
            'ROCKDB_API_ORIGIN': 'http://rockdb-api:3200',
            'DATABASE_URL': 'postgresql://climbing@db/climbing_guide_ingest',
            'STORAGE_DIR': '/evidence', 'PYTHONPATH': '/app/workers/ingestion/src',
            'TOPOMARE_WORK_CLASS': 'foreground', 'WORKER_RUN_ONCE': 'true',
            'TOPOMARE_WORK_QUANTUM_SECONDS': '120',
        }
        self.record()

    def record(self):
        completed = {row['name'] for row in self.results if row['status'] == 'passed'}
        passed = bool(self.results) and all(row['status'] == 'passed' for row in self.results)
        required = REQUIRED[self.args.scenario]
        (self.root / 'receipt.json').write_text(json.dumps({
            'schemaVersion': 'rockingest.stack-qualification.v1', 'run': self.name,
            'observedAt': datetime.now(timezone.utc).isoformat(),
            'images': {key: getattr(self.args, key) for key in ('tests_image', 'worker_image', 'capture_image', 'automation_image','gateway_image')},
            'externalServices': 'Deterministic Platform, RockDB and model transport fixtures; no production credentials',
            'resources': self.resources, 'checks': self.results,
            'phase': self.args.phase, 'startedAt': self.started_at, 'finished': self.finished,
            'scenario': self.args.scenario, 'fixtureScale': self.args.fixture_scale,
            'legacyController': self.args.legacy_controller, 'waits': self.waits,
            'sourceUnchanged': self.source_unchanged,
            'progressScope': sorted(self.oracle.scope) if self.oracle.scope is not None else 'all',
            'sourceSha256': self.source_sha256, 'imageIds': self.image_ids,
            'passed': self.finished and passed,
            'requiredStackChecksMissing': sorted((REQUIRED_STACK_CHECKS & required) - completed),
            # A single case cannot qualify a soak; only the independent suite's
            # aggregate verifies coverage, identity and cleanup across cases.
            'qualifiedForSoak': False,
            'hostPolicyOverride': self.args.diagnostic_host_reserve_mib,
            'requiredChecksMissing': sorted(required - completed),
            'requiredSoakScenariosMissing': sorted((REQUIRED_SOAK_SCENARIOS & required) - completed),
            'soakScenarios': [row for row in self.results if row['name'] in REQUIRED_SOAK_SCENARIOS],
        }, indent=2) + '\n')

    def own(self, kind, name):
        if any(row['name'] == name for row in self.resources):
            raise RuntimeError('Resource identity reused: ' + name)
        self.resources.append({'kind': kind, 'name': name, 'removed': False})
        self.record()
        return name

    def docker(self, *args, **kwargs):
        return subprocess.run(['docker', *args], check=True, **kwargs)

    def run(self, key, image, command, *, env=None, mounts=(), memory='768m', user=None,
            network=None, timeout=300, check=True, input=None, detached=False, aliases=(), require_no_skips=False, source_code=True,
            capabilities=None, read_only=False):
        name = self.own('container', f'{self.name}-{key}')
        args = ['run', '--name', name, '--label', f'rockingest.qualification={self.name}',
                '--network', network or self.name, '--memory', memory, '--memory-swap', memory, '--cpus', '1',
                '--pids-limit', '256', '--security-opt', 'no-new-privileges:true', '--security-opt', 'label=disable']
        if capabilities is not None:
            args += ['--cap-drop', 'ALL']
            for capability in capabilities:
                args += ['--cap-add', capability]
        if read_only:
            args += ['--read-only', '--tmpfs', '/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777']
        if detached:
            args += ['-d']
        if input is not None:
            args += ['--interactive']
        if user:
            args += ['--user', user]
        for alias in aliases:
            args += ['--network-alias', alias]
        image_env = {'PYTHONPATH': '/app/workers/web_capture/src:/app/workers/ingestion/src'} if image == self.args.capture_image else {}
        for env_name, value in {**self.base_env, **image_env, **(env or {})}.items():
            args += ['-e', f'{env_name}={value}']
        for mount in mounts:
            args += ['--mount', mount]
        if self.args.source and source_code:
            source = Path(self.args.source).resolve()
            # Test code is always the recorded source snapshot; dependency
            # images can be reused without silently testing stale source.
            paths = ['db', 'ops', 'scripts', 'tests/e2e', 'workers/ingestion']
            if image in (self.args.tests_image, self.args.automation_image):
                paths += ['apps/api/src', 'apps/web/src']
            if image == self.args.capture_image:
                paths += ['workers/web_capture']
            for relative in paths:
                target = '/app/' + relative
                if any(f'dst={target}' in mount for mount in mounts):
                    continue
                args += ['--mount', f'type=bind,src={source / relative},dst={target},readonly']
        args += ['--entrypoint', command[0], image, *command[1:]]
        start = time.monotonic()
        with (self.root / f'{key}.log').open('w') as log:
            try:
                result = subprocess.run(['docker', *args], input=input, text=True,
                    stdout=log, stderr=subprocess.STDOUT, timeout=timeout)
                status = 'passed' if result.returncode == 0 else 'failed'
            except subprocess.TimeoutExpired:
                status = 'failed'
                log.write('\nQualification deadline exceeded.\n')
                # A timed-out check must not keep consuming capacity while an
                # independent browser/storage assertion runs. Check exact owner.
                owned = subprocess.run(['docker','container','inspect',name],capture_output=True,text=True)
                if owned.returncode == 0 and json.loads(owned.stdout)[0].get('Config',{}).get('Labels',{}).get(
                        'rockingest.qualification') == self.name:
                    subprocess.run(['docker','stop','--time','20',name],capture_output=True,timeout=30)
        if detached:
            if status != 'passed':
                raise RuntimeError(f'{key} failed to start; see {self.root}')
            return name
        inspected = self.docker('inspect', name, capture_output=True, text=True)
        state = json.loads(inspected.stdout)[0]['State']
        output = (self.root / f'{key}.log').read_text()
        skips = sum(int(value) for value in re.findall(r'(?:# skipped |skipped=)(\d+)', output))
        if require_no_skips and skips:
            status = 'failed'
        measurements = []
        for line in output.splitlines():
            try:
                row = json.loads(line)
                if isinstance(row, dict) and row.get('schemaVersion') == 'rockingest.worker-resources.v1':
                    measurements.append(row)
            except ValueError:
                pass
        self.results.append({'name': key, 'status': status, 'seconds': round(time.monotonic()-start, 3),
                             'exitCode': state['ExitCode'], 'oomKilled': state['OOMKilled'],
                             'skipped': skips, 'resources': measurements})
        self.record()
        print(f'{key}: {status}', flush=True)
        if check and status != 'passed':
            raise RuntimeError(f'{key} failed; see {self.root / (key + ".log")}')
        return status

    def wait_for_host(self, key):
        self.run(key, self.args.worker_image,
            ['python', '/app/tests/e2e/stack_controller.py', 'wait-for-host'],
            memory='128m', timeout=1260)

    def run_worker(self, key, image, command, **options):
        """Admission deferrals are waits; only actual work consumes a quantum."""
        started=time.monotonic()
        for attempt in range(10):
            name=key if attempt==0 else f'{key}-resume-{attempt}'
            result=self.run(name,image,command,**options)
            log=(self.root/f'{name}.log').read_text()
            outcomes=[]
            for line in log.splitlines():
                try:
                    row=json.loads(line)
                    if isinstance(row,dict) and row.get('schemaVersion')=='topomare.worker-result.v1':
                        outcomes.append(row)
                except ValueError:pass
            deferred=any(row.get('outcome')=='deferred' and row.get('reason') in
                         ('host_pressure','agent_test_waiting') for row in outcomes)
            if not deferred or '"automatedComplete": true' in log:
                if attempt:
                    self.results.append({'name':f'{key}-host-deferral-recovery','status':'passed',
                        'classification':'working_properly','interruptions':attempt,
                        'secondsIncludingWait':round(time.monotonic()-started,3)})
                    self.record()
                return result
            self.wait_for_host(f'{key}-host-wait-{attempt}')
        raise RuntimeError(f'{key} repeatedly lost host admission after waiting')

    def setup(self):
        self.own('network', self.name)
        self.docker('network', 'create', '--internal', '--subnet', self.args.subnet,
                    '--label', f'rockingest.qualification={self.name}', self.name,
                    stdout=subprocess.DEVNULL)
        db_data = self.scratch / 'postgres'
        db_data.mkdir(mode=0o700)
        self.db = self.run('db', DB_IMAGE, ['docker-entrypoint.sh', 'postgres', '-c', 'max_connections=60',
                          '-c', 'shared_buffers=32MB', '-c', 'max_wal_size=128MB'],
            env={'POSTGRES_USER': 'climbing', 'POSTGRES_HOST_AUTH_METHOD': 'trust', 'POSTGRES_DB': 'climbing_guide_ingest'},
            mounts=[f'type=bind,src={db_data},dst=/var/lib/postgresql/data'],
            memory='512m', detached=True, aliases=['db', 'rockingest-74h-postgres',
              'rockingest-native-db-vnhoul', 'rockingest-heavy-lane-test-db', 'rockingest-heavy-lane-role-db',
              'rockingest-unattended-native-database-20261001', 'rockingest-readiness-parity-db-20261007'])
        for _ in range(60):
            ready = subprocess.run(['docker', 'exec', self.db, 'pg_isready', '-h', '127.0.0.1', '-U', 'climbing'], capture_output=True)
            if ready.returncode == 0:
                break
            time.sleep(0.5)
        else:
            raise RuntimeError('Isolated PostgreSQL did not become ready')
        self.docker('exec', self.db, 'psql', '-U', 'climbing', '-d', 'postgres', '-v', 'ON_ERROR_STOP=1',
            '-c', 'CREATE ROLE postgres LOGIN SUPERUSER;', stdout=subprocess.DEVNULL)

    def bootstrap_native(self):
        # This entire server belongs to the recorded disposable test container.
        # Recreate its test database so role-policy fixture facts never leak into
        # the end-to-end journey, which must start with genuinely empty data.
        self.docker('exec', self.db, 'dropdb', '-U', 'climbing', '--force', 'climbing_guide_ingest')
        self.docker('exec', self.db, 'createdb', '-U', 'climbing', 'climbing_guide_ingest')
        self.sql("""DO $$ BEGIN
          IF NOT EXISTS(SELECT FROM pg_roles WHERE rolname='climbing_migrator') THEN
            CREATE ROLE climbing_migrator LOGIN; CREATE ROLE climbing_runtime LOGIN;
            CREATE ROLE climbing_api LOGIN; CREATE ROLE climbing_backup LOGIN;
          END IF; END $$;
          CREATE EXTENSION postgis; CREATE EXTENSION pg_trgm;
          CREATE EXTENSION "uuid-ossp"; CREATE EXTENSION pgcrypto;
          REVOKE ALL ON DATABASE climbing_guide_ingest FROM PUBLIC;
          GRANT CONNECT ON DATABASE climbing_guide_ingest TO climbing_migrator,climbing_runtime,climbing_api,climbing_backup;
          REVOKE ALL ON SCHEMA public FROM PUBLIC;
          GRANT USAGE,CREATE ON SCHEMA public TO climbing_migrator;
          GRANT USAGE ON SCHEMA public TO climbing_runtime,climbing_api,climbing_backup;""")
        self.run('migrate-current', self.args.tests_image, ['node', '--import', 'tsx', 'apps/api/src/migrate.ts'],
            env={'DATABASE_URL': 'postgresql://climbing_migrator@db/climbing_guide_ingest'})
        self.run('reconcile-runtime-access', self.args.tests_image,
            ['node', '--import', 'tsx', 'apps/api/src/reconcileRuntimeAccess.ts'],
            env={'DATABASE_URL': 'postgresql://climbing_migrator@db/climbing_guide_ingest'})
        self.docker('exec', self.db, 'createdb', '-U', 'climbing', '-T', 'climbing_guide_ingest',
                    'rockingest_qualification_template')

    def reset_native(self):
        self.docker('exec', self.db, 'dropdb', '-U', 'climbing', '--force', 'climbing_guide_ingest')
        self.docker('exec', self.db, 'createdb', '-U', 'climbing', '-T',
                    'rockingest_qualification_template', 'climbing_guide_ingest')

    def database_checks(self):
        self.run('runtime-roles', self.args.tests_image,
            ['node', '--import', 'tsx', '--test', 'apps/api/src/runtimeAccess.integration.test.ts'],
            env={'ROCKINGEST_ROLE_TEST_BOOTSTRAP_URL': 'postgresql://climbing@rockingest-74h-postgres/climbing_guide_ingest'},
            timeout=240, require_no_skips=True)
        self.run('migration-ledger', self.args.tests_image,
            ['node', '--import', 'tsx', '--test', 'apps/api/src/migrationLedger.integration.test.ts'],
            env={'MIGRATION_LEDGER_TEST_DATABASE_URL': self.base_env['DATABASE_URL'], 'MIGRATION_LEDGER_TEST_REQUIRED': '1'},
            timeout=240, require_no_skips=True)
        self.bootstrap_native()
        self.candidate_worker_startup()
        for database in ['rockingest_unattended_final', 'rockingest_ai_review_test',
                         'rockingest_topo_job_test', 'rockingest_soak_test', 'source_verification_test',
                         'stage_dispatch_test', 'activity_rockingest', 'rockingest_workflow_test', 'stale_queue_test']:
            self.docker('exec', self.db, 'createdb', '-U', 'climbing', '-T', 'climbing_guide_ingest', database)
        self.docker('exec','-i',self.db,'psql','-U','climbing','-d','rockingest_workflow_test','-v','ON_ERROR_STOP=1',
            input=(Path(self.args.source)/'tests/e2e/workflow-provider.sql').read_text(),text=True)
        for database in ['readiness_cost_test', 'legacy_readiness_test']:
            self.docker('exec', self.db, 'createdb', '-U', 'climbing', database)
        aliases = {
            'AGENT_RUNTIME_TEST_DATABASE_URL': 'postgresql://climbing@rockingest-heavy-lane-test-db/climbing_guide_ingest',
            'AGENT_RUNTIME_TEST_EXECUTION_DATABASE_URL': 'postgresql://climbing_runtime@rockingest-heavy-lane-test-db/climbing_guide_ingest',
            'STALE_QUEUE_TEST_DATABASE_URL': 'postgresql://postgres@127.0.0.1/stale_queue_test',
            'WORKFLOW_CAPTURE_TEST_DATABASE_URL': 'postgresql://climbing@127.0.0.1/rockingest_workflow_test',
            'READINESS_COST_TEST_DATABASE_URL': 'postgresql://postgres@127.0.0.1/readiness_cost_test',
            'LEGACY_CHECK_TEST_DATABASE_URL': 'postgresql://climbing@rockingest-readiness-parity-db-20261007/legacy_readiness_test',
            'TOPO_QA_JOB_TEST_DATABASE_URL': 'postgresql://climbing@db/rockingest_topo_job_test',
            'RESTORE_VERIFIER_TEST_DATABASE_URL': 'postgresql://climbing@rockingest-unattended-native-database-20261001/climbing_guide_ingest',
            'SOURCE_VERIFICATION_TEST_ADMIN_URL': 'postgresql://climbing@db/source_verification_test',
            'SOURCE_VERIFICATION_TEST_RUNTIME_URL': 'postgresql://climbing_runtime@db/source_verification_test',
            'STAGE_DISPATCH_TEST_DATABASE_URL': 'postgresql://climbing@rockingest-heavy-lane-test-db/stage_dispatch_test',
        }
        self.run('worker-database', self.args.worker_image,
            ['python', '-m', 'unittest', 'discover', '-s', '/app/workers/ingestion/tests', '-p', '*postgres.py'],
            env=aliases, network=f'container:{self.db}', memory='1536m', timeout=600, require_no_skips=True)
        self.run('review-source-fairness', self.args.worker_image,
            ['python', '-m', 'unittest', '-v', 'workers/ingestion/tests/test_review_job_database.py'],
            env={'AI_EXTRACTION_REVIEW_TEST_DATABASE_URL': 'postgresql://climbing@db/rockingest_ai_review_test',
                 'TOPO_QA_DISPOSABLE': '1'}, memory='512m', timeout=180, require_no_skips=True)
        self.docker('exec', self.db, 'dropdb', '-U', 'climbing', '--force', 'rockingest_unattended_final')
        self.docker('exec', self.db, 'createdb', '-U', 'climbing', '-T',
                    'rockingest_qualification_template', 'rockingest_unattended_final')
        self.run('evidence-recovery-database', self.args.worker_image,
            ['python', '-m', 'unittest', '-v', 'workers/ingestion/tests/test_page_presentation.py',
             'workers/ingestion/tests/test_asset_quantum.py', 'workers/ingestion/tests/test_ocr_retry_crop.py'],
            env={'PRESENTATION_TEST_DATABASE_URL': 'postgresql://climbing@db/rockingest_unattended_final',
                 'ASSET_QUANTUM_TEST_DATABASE_URL': 'postgresql://climbing@db/rockingest_unattended_final',
                 'TOPO_QA_DISPOSABLE': '1'}, memory='512m', timeout=240, require_no_skips=True)
        self.reset_native()
        self.docker('exec',self.db,'createdb','-U','climbing','-T','rockingest_qualification_template','rockingest_activity_test')
        self.run('capture-database',self.args.capture_image,
            ['python','-m','unittest','discover','-s','/app/workers/web_capture/tests'],
            env={'WEB_CAPTURE_TEST_DATABASE_URL':'postgresql://climbing@db/rockingest_unattended_final',
                 'VISUAL_LOCATION_TEST_DATABASE_URL':'postgresql://climbing@db/rockingest_activity_test',
                 'WORKFLOW_CAPTURE_TEST_DATABASE_URL':'postgresql://climbing@127.0.0.1/rockingest_workflow_test'},
            network=f'container:{self.db}',timeout=240,require_no_skips=True)
        node_env = {name: self.base_env['DATABASE_URL'] for name in [
            'RECONCILIATION_TEST_DATABASE_URL', 'CATALOG_PUBLICATION_TEST_DATABASE_URL',
            'SUBJECT_PUBLICATION_TEST_DATABASE_URL', 'PROPOSAL_STAMP_TEST_DATABASE_URL',
            'SNAPSHOT_MAINTENANCE_TEST_DATABASE_URL', 'SOURCE_HIERARCHY_TEST_DATABASE_URL', 'WEB_SOURCES_TEST_DATABASE_URL']}
        node_env.update({'WORKFLOW_CAPTURE_TEST_DATABASE_URL':'postgresql://climbing@127.0.0.1/rockingest_workflow_test',
            'ADAPTIVE_ROUTING_TEST_DATABASE_URL': 'postgresql://climbing@rockingest-native-db-vnhoul/climbing_guide_ingest',
            'ACTIVITY_TEST_DATABASE_URL': 'postgresql://climbing@db/activity_rockingest',
            'AI_EXTRACTION_REVIEW_TEST_DATABASE_URL': 'postgresql://climbing@db/rockingest_ai_review_test',
            'UNATTENDED_FACTS_TEST_DATABASE_URL': 'postgresql://climbing@db/rockingest_unattended_final',
            'SOURCE_HIERARCHY_TEST_DATABASE_URL': 'postgresql://climbing@db/rockingest_soak_test',
            'SOURCE_PROGRESS_TEST_DATABASE_URL': 'postgresql://climbing@db/rockingest_soak_test',
            'STORAGE_DIR': '/tmp/evidence',
            'ROCKINGEST_UPLOAD_DB_TEST_REQUIRED': '1', 'ROCKINGEST_DOCUMENT_DB_TEST_REQUIRED': '1'})
        files = sorted(str(p.relative_to(self.args.source)) for p in Path(self.args.source).glob('apps/api/src/**/*.integration.test.ts')
            if p.name not in ['runtimeAccess.integration.test.ts', 'migrationLedger.integration.test.ts',
                              'topoExportBlockers.integration.test.ts'])
        self.run('api-database', self.args.tests_image,
            ['node', '--import', 'tsx', '--test', '--test-concurrency=1', *files],
            env=node_env,network=f'container:{self.db}',timeout=600,require_no_skips=True)
        self.reset_native()
        self.run('operational-database', self.args.tests_image,
            ['node', '--test', 'scripts/tests/pending-heavy-work.test.mjs', 'scripts/tests/stale-pending-work.test.mjs'],
            env={'PENDING_WORK_TEST_DATABASE_URL': 'postgresql://climbing@rockingest-heavy-lane-role-db/climbing_guide_ingest',
                 'STALE_QUEUE_TEST_DATABASE_URL': 'postgresql://postgres@127.0.0.1/stale_queue_test'},
            network=f'container:{self.db}', require_no_skips=True)
        self.docker('exec', self.db, 'createdb', '-U', 'climbing', '-T',
                    'rockingest_qualification_template', 'rockingest_topo_export_test')
        fixtures = self.scratch / 'database-fixtures'
        fixtures.mkdir(mode=0o777)
        fixtures.chmod(0o777)
        mount=f'type=bind,src={fixtures},dst=/fixtures'
        self.run('export-fixtures', self.args.worker_image,
            ['python', '/app/tests/e2e/services/stack_fixtures.py', '--generate-only'], mounts=[mount], user='0:0')
        self.run('export-boundary', self.args.tests_image,
            ['node', '--import', 'tsx', '--test', 'apps/api/src/topoExportBlockers.integration.test.ts'],
            env={'DATABASE_URL': 'postgresql://climbing@db/rockingest_topo_export_test',
                'STORAGE_DIR': '/fixtures', 'TOPO_QA_EXPORT_DB_TEST_REQUIRED': '1', 'TOPO_RECORD_PIPELINE_ENABLED': 'true',
                'TOPO_QA_PDF_FIXTURE': '/fixtures/qualification-topo.pdf', 'TOPO_QA_IMAGE_FIXTURE': '/fixtures/qualification-page.png'},
            mounts=[mount], require_no_skips=True)
        self.reset_native()

    def candidate_worker_startup(self):
        # The shared fixture environment previously concealed API-only settings
        # accidentally imported by this production worker. Start its real CLI
        # with only worker configuration and the restricted database role.
        self.run('candidate-worker-startup-process', self.args.automation_image,
            ['/usr/bin/env', '-i', 'PATH=/usr/local/bin:/usr/bin:/bin',
             'DATABASE_URL=postgresql://climbing_runtime@db/climbing_guide_ingest',
             'STORAGE_DIR=/tmp/evidence', 'CODEX_CANDIDATE_AUTOMATION_RUN_ONCE=true',
             'node', 'apps/api/dist/run-codex-candidate-automation.js'],
            user='0:0', memory='512m', timeout=90)
        results=[]
        for line in (self.root/'candidate-worker-startup-process.log').read_text().splitlines():
            try:
                row=json.loads(line)
                if isinstance(row,dict) and row.get('schemaVersion')=='topomare.worker-result.v1':
                    results.append(row)
            except ValueError:
                pass
        assert len(results)==1 and results[0]['outcome']=='idle', results
        self.passed('candidate-worker-startup', nativeEntryPoint=True, workerOutcome='idle',
            databaseRole='climbing_runtime', apiCredentialsProvided=False)

    def unit_checks(self):
        source = Path(self.args.source)
        # Resolve the real deployment files before fixture substitutions. This
        # catches broken stage services that a hand-built test Compose could hide.
        start=time.monotonic()
        command=['docker','compose','--project-name',self.name+'-config',
            '--env-file',str(source/'ops/production/.env.example')]
        for name in ['compose.yaml','compose.heavy.yaml','compose.agent-sandbox.yaml']:
            command+=['--file',str(source/'ops/production'/name)]
        result=subprocess.run([*command,'--profile','heavy','config','--format','json'],
            capture_output=True,text=True,timeout=60)
        (self.root/'native-compose.log').write_text(result.stdout+result.stderr)
        try:
            assert result.returncode==0,result.stderr
            services=json.loads(result.stdout)['services']
            for name,job in [('source-preparation-worker','rockingest-preparation'),
                             ('web-extraction-worker','rockingest-web-extraction'),
                             ('evidence-worker','rockingest-evidence')]:
                service=services[name]
                assert service['image']==services['ingestion-worker']['image']
                assert service['entrypoint']==services['ingestion-worker']['entrypoint']
                assert service['environment']['TOPOMARE_WORK_JOB']==job
                assert service['volumes']==services['ingestion-worker']['volumes']
            status='passed'
        except Exception:
            self.results.append({'name':'native-compose','status':'failed'})
            self.record()
            raise
        self.results.append({'name':'native-compose','status':status,'seconds':round(time.monotonic()-start,3)})
        self.record()
        print('native-compose: passed',flush=True)
        native_config = self.root / 'native-compose.json'
        native_config.write_text(json.dumps(json.loads(result.stdout)) + '\n')
        self.run('native-scratch-constraints', self.args.worker_image,
            ['python', '/app/scripts/qualification/verify_scheduled_scratch.py', '/native-compose.json'],
            mounts=[f'type=bind,src={native_config},dst=/native-compose.json,readonly'],
            network='none', memory='128m', user='0:0', require_no_skips=True)
        self.run('compiled-assets-match',self.args.tests_image,['node','/verify-assets.mjs'],
            mounts=[f'type=bind,src={source.resolve()},dst=/qualified-source,readonly',
                    f'type=bind,src={source.resolve()}/tests/e2e/asset_manifest.mjs,dst=/verify-assets.mjs,readonly'],
            source_code=False,network='none',memory='192m')
        registry_sha = hashlib.sha256((source/'packages/core/src/providerRegistry.json').read_bytes()).hexdigest()
        # Test the packaged modules before any source mounts can supply a
        # missing dependency. This includes the actual capture CLI imports.
        for role,image,python,modules,pythonpath in [
            ('worker',self.args.worker_image,'python','climbing_ingest_worker.main, climbing_ingest_worker.worker_result','/app/workers/ingestion/src'),
            ('automation',self.args.automation_image,'/app/.venv/bin/python','climbing_ingest_worker.auto_patch, climbing_ingest_worker.codex_review','/app/workers/ingestion/src'),
            ('capture',self.args.capture_image,'python','climbing_web_capture.main, climbing_ingest_worker.worker_result','/app/source-coordinate-parser'),
        ]:
            smoke='import '+modules
            if role!='capture':
                smoke+='; from climbing_ingest_worker.resumable_sha256 import ResumableSha256; ResumableSha256()'
            self.run(role+'-packaged-startup',image,[python,'-B','-c',smoke],
                env={'PYTHONPATH':pythonpath},source_code=False,network='none',memory='768m',timeout=60)
        for role, image, python in [('worker', self.args.worker_image, 'python'),
                                   ('automation', self.args.automation_image, '/app/.venv/bin/python')]:
            self.run(role+'-runtime-inputs', image, [python, '-c',
                'from pathlib import Path; import hashlib; '
                'from climbing_ingest_worker.native_reasoning import registry; '
                f'assert hashlib.sha256(Path("/app/providerRegistry.json").read_bytes()).hexdigest()=="{registry_sha}"; '
                'assert registry()["profiles"]'], network='none', memory='192m', timeout=30)
        self.run('candidate-workspace-boundary', self.args.automation_image,
            ['node', '/candidate-workspace-boundary.mjs'],
            mounts=[f'type=bind,src={source.resolve()}/tests/e2e/candidate_workspace_boundary.mjs,dst=/candidate-workspace-boundary.mjs,readonly',
                    f'type=bind,src={source.resolve()}/tests/e2e/services/candidate_bridge_fixture.py,dst=/app/workers/ingestion/src/climbing_ingest_worker/agent_runtime.py,readonly'],
            env={'ROCKINGEST_CANDIDATE_BRIDGE_QUALIFICATION':'1','CODEX_CHILD_UID':'62010','CODEX_CHILD_GID':'62010'},
            capabilities=['CHOWN','DAC_READ_SEARCH','KILL','SETGID','SETUID'], read_only=True,
            source_code=False, network='none', user='0:0', memory='256m', timeout=60)
        self.run('typecheck',self.args.tests_image,
            ['node','--max-old-space-size=1024','node_modules/typescript/bin/tsc','--project','apps/api/tsconfig.json','--noEmit','--incremental','false'],
            network='none',memory='1536m',timeout=120)
        self.run('web-typecheck',self.args.tests_image,
            ['node','--max-old-space-size=1024','node_modules/typescript/bin/tsc','--project','apps/web/tsconfig.json','--noEmit','--incremental','false'],
            network='none',memory='1536m',timeout=120)
        core=sorted(str(p.relative_to(source)) for p in source.glob('packages/core/src/**/*.test.ts'))
        self.run('core-contracts',self.args.tests_image,['node','--import','tsx','--test',*core],network='none')
        self.run('web-contracts',self.args.tests_image,
            ['node','node_modules/vitest/vitest.mjs','run','--root','apps/web','--maxWorkers','1','--no-file-parallelism'],network='none')
        files = sorted(str(p.relative_to(source)) for p in source.glob('apps/api/src/**/*.test.ts')
                       if '.integration.' not in p.name)
        files += sorted(str(p.relative_to(source)) for p in source.glob('scripts/tests/*.test.mjs'))
        files += sorted(str(p.relative_to(source)) for p in source.glob('scripts/qualification/*.test.mjs'))
        self.run('api-contracts', self.args.tests_image,
            ['node', '--import', 'tsx', '--test', '--test-concurrency=1', *files],
            env={'DATABASE_URL': 'postgresql://invalid@127.0.0.1:1/unused'}, network='none', timeout=240)
        self.run('worker-contracts', self.args.worker_image,
            ['python', '-m', 'unittest', 'discover', '-s', '/app/workers/ingestion/tests'],
            env={'DATABASE_URL': 'postgresql://invalid@127.0.0.1:1/unused',
                 'TOPOMARE_WORK_CLASS': 'background', 'TOPOMARE_WORK_QUANTUM_SECONDS': '780'},
            user='0:0', network='none', memory='1536m', timeout=600)
        self.run('deployment-migrations', self.args.worker_image,
            ['python','-m','unittest','discover','-s','/app/ops/direct-release','-p','test_migrate_only.py'],
            network='none',memory='256m',timeout=60,require_no_skips=True)
        self.run('parser-promotion-boundary', self.args.worker_image,
            ['python','-m','unittest','discover','-s','/app/ops/direct-release','-p','test_promote_parser.py'],
            user='0:0',network='none',memory='256m',timeout=90,require_no_skips=True)
        self.run('prepared-text-fidelity', self.args.worker_image,
            ['python', '-m', 'unittest', '-v', 'workers/ingestion/tests/test_prepared_text_fidelity.py'],
            user='0:0', network='none', memory='512m', timeout=120, require_no_skips=True)
        self.run('review-execution-budget', self.args.worker_image,
            ['python', '-m', 'unittest', 'discover', '-s', '/app/workers/ingestion/tests',
             '-p', 'test_review_deadline.py'],
            user='0:0', network='none', memory='512m', timeout=60, require_no_skips=True)
        self.run('durable-progress', self.args.worker_image,
            ['python', '-m', 'unittest', 'discover', '-s', '/app/scripts/qualification', '-p', 'test_*.py'], network='none')
        self.run('stalled-at-27-negative-control', self.args.worker_image,
            ['python', '/app/tests/e2e/assert_stalled_observation.py'], network='none',
            input=(source/'tests/e2e/fixtures/stalled-at-27.json').read_text(), memory='128m')
        self.run('capture-contracts', self.args.capture_image,
            ['python', '-m', 'unittest', 'discover', '-s', '/app/workers/web_capture/tests'], network='none',
            mounts=[f'type=bind,src={Path(self.args.source).resolve()}/workers/web_capture,dst=/app/workers/web_capture,readonly'],
            env={'PYTHONPATH': '/app/workers/web_capture/src:/app/workers/ingestion/src'}, timeout=240)
        platform = Path(self.args.platform_source or (source/'platform')).resolve()
        if not (platform/'ops/host-portability/work-scheduler.mjs').is_file():
            raise ValueError('Platform scheduler source is required for stack qualification')
        files=['contract', 'work-fairness', 'work-scheduler', 'work-history', 'worker-outcomes', 'heavy-work-dispatch', 'host-resources',
               'bootstrap-shell', 'tool-source', 'compose-matrix', 'release-manager']
        self.run('platform-contracts', self.args.tests_image,
            ['node', '--test', '--test-concurrency=1',
             *[f'/platform/ops/host-portability/test/{name}.test.mjs' for name in files]],
            mounts=[f'type=bind,src={platform},dst=/platform,readonly'], network='none', timeout=300)
        self.run('scheduler-starvation-negative-control',self.args.tests_image,
            ['node','--test','/platform/ops/host-portability/test/soak-replay.test.mjs'],
            mounts=[f'type=bind,src={platform},dst=/platform,readonly'],network='none',timeout=300,require_no_skips=True)

    def sql(self, statement):
        return self.docker('exec', self.db, 'psql', '-XAt', '-U', 'climbing', '-d', 'climbing_guide_ingest',
                           '-v', 'ON_ERROR_STOP=1', '-c', statement, capture_output=True, text=True).stdout.strip()

    def stack_checks(self):
        if not self.args.source or not self.args.gateway_image:
            raise ValueError('Full-stack qualification requires --source and --gateway-image')
        source = Path(self.args.source).resolve()
        # The source is an explicit credential-free build context. These are
        # exact test-code mounts, never the developer home or production state.
        code = [f'type=bind,src={source}/workers/ingestion/src,dst=/app/workers/ingestion/src,readonly',
                f'type=bind,src={source}/tests/e2e,dst=/app/tests/e2e,readonly']
        evidence = self.scratch / 'evidence'
        evidence.mkdir(mode=0o777)
        evidence.chmod(0o777)
        evidence_mount = f'type=bind,src={evidence},dst=/evidence'
        secret_root=self.scratch/'test-only-secrets'
        secret_root.mkdir(mode=0o700)
        os.chown(secret_root,62005,62005)
        for name in ['source-copy','approved-delivery']:
            file=secret_root/name
            file.write_text(secrets.token_hex(32))
            file.chmod(0o400)
            os.chown(file,62005,62005)
        secret_mount=f'type=bind,src={secret_root},dst=/run/secrets,readonly'
        self.stack_mounts = [*code, evidence_mount]
        broker = self.scratch / 'broker'
        broker.mkdir(mode=0o750)
        os.chown(broker, 0, 62005)
        broker_mount = f'type=bind,src={broker},dst=/run/agent-broker'
        self.stack_mounts.append(broker_mount)
        self.base_env['AGENT_BROKER_SOCKET'] = '/run/agent-broker/broker.sock'
        fixtures = self.scratch / 'fixtures'
        fixtures.mkdir(mode=0o777)
        fixtures.chmod(0o777)
        fixture_mount = f'type=bind,src={fixtures},dst=/fixtures'
        self.fixture = self.run('fixtures', self.args.worker_image,
            ['python', '/app/tests/e2e/services/stack_fixtures.py'], memory='192m', detached=True, user='0:0',
            env={'QUALIFICATION_SOAK_REPLAY': '1' if self.args.fixture_scale == 'soak' else '0'},
            mounts=[*code, fixture_mount], aliases=['rockingest-local-model'])
        capture_network = self.own('network', self.name + '-capture-net')
        self.docker('network', 'create', '--internal', '--subnet', self.args.capture_subnet,
                    '--label', f'rockingest.qualification={self.name}', capture_network, stdout=subprocess.DEVNULL)
        self.docker('network', 'connect', '--alias', 'fixture.rockingest.test', capture_network, self.fixture)
        self.docker('network', 'connect', '--alias', 'db', capture_network, self.db)
        # Use the native application gateway and static-file service configs.
        assets = self.run('assets', self.args.tests_image, ['sleep', '3600'], memory='64m', detached=True)
        web = self.scratch / 'web'
        self.docker('cp', assets + ':/app/apps/web/dist', str(web))
        web_mount = f'type=bind,src={web},dst=/srv,readonly'
        cfg = lambda path: f'type=bind,src={source}/{path},dst=/etc/caddy/Caddyfile,readonly'
        self.run('platform', self.args.tests_image, ['node', '/app/tests/e2e/services/platform.mjs'],
                 memory='96m', detached=True, aliases=['platform-api'])
        self.run('rockdb', self.args.tests_image, ['node', '/app/tests/e2e/services/rockdb.mjs'],
                 memory='96m', detached=True, aliases=['rockdb-api','rockdb-media'],mounts=[secret_mount])
        scheduler_summary=self.scratch/'scheduler/summary'
        scheduler_summary.mkdir(parents=True)
        status_mount=f'type=bind,src={scheduler_summary},dst=/run/topomare/workload-summary,readonly'
        self.run('api', self.args.tests_image, ['node', 'apps/api/dist/server.js'],
                 env={'DATABASE_URL': 'postgresql://climbing_api@db/climbing_guide_ingest',
                      'ROCKDB_SOURCE_COPY_ORIGIN':'http://rockdb-media:3201',
                      'ROCKDB_SOURCE_COPY_TOKEN_FILE':'/run/secrets/source-copy',
                      'ROCKDB_APPROVED_DELIVERY_ORIGIN':'http://rockdb-api:3200',
                      'ROCKDB_APPROVED_DELIVERY_TOKEN_FILE':'/run/secrets/approved-delivery'},
                 memory='512m', user='62005:62005', detached=True, aliases=['api'], mounts=[evidence_mount, broker_mount, secret_mount,status_mount])
        self.run('broker', self.args.automation_image,
            ['/app/.venv/bin/python', '-m', 'climbing_ingest_worker.agent_broker'], user='0:0',
            env={'DATABASE_URL': 'postgresql://climbing_runtime@db/climbing_guide_ingest'},
            mounts=self.stack_mounts, memory='256m', detached=True)
        for name, path, aliases, extra in [
                ('web', 'apps/web/Caddyfile', ['web'], [web_mount]),
                ('gateway', 'ops/caddy/Caddyfile', ['console'], []),
                ('tls', 'tests/e2e/Caddyfile.tls', ['rockingest.topomare.de'], [])]:
            self.run(name, self.args.gateway_image, ['caddy', 'run', '--config', '/etc/caddy/Caddyfile', '--adapter', 'caddyfile'],
                     memory='96m', user='0:0', detached=True, aliases=aliases,
                     mounts=[cfg(path), *extra, 'type=tmpfs,destination=/data', 'type=tmpfs,destination=/config'])
        self.run('stack-readiness', self.args.tests_image, ['node', '--input-type=module', '-e',
            "for(const url of ['http://api:4100/health','http://rockingest-local-model:8000/__state']){"
            "let ready=false;for(let n=0;n<60;n++){try{if((await fetch(url)).ok){ready=true;break;}}catch{}"
            "await new Promise(resolve=>setTimeout(resolve,500));}if(!ready)throw new Error('Service not ready: '+url);}"],
            timeout=90)
        if self.args.scenario != 'retained-pdfs':
            self.run('browser-intake', self.args.tests_image, ['node', '/app/tests/e2e/stack_browser.mjs', 'intake'],
                     mounts=[*code, fixture_mount], memory='768m', timeout=180)
        if not self.args.legacy_controller:
            self.scheduled_checks(code, fixture_mount, evidence)
            return
        # Interrupt an actual claimed preparation process. Its handler must
        # release the lease promptly; a fresh process resumes the same source.
        self.wait_for_host('interruption-host-admission')
        interrupted=self.run('interrupted-preparation',self.args.worker_image,
            ['python','-m','climbing_ingest_worker.main'],
            env={'TOPOMARE_WORK_JOB':'rockingest-preparation',
                 'DATABASE_URL':'postgresql://climbing_runtime@db/climbing_guide_ingest'},
            mounts=self.stack_mounts,memory='2048m',detached=True)
        for _ in range(120):
            if self.sql("SELECT count(*) FROM capture_preparation_jobs WHERE state='running'")=='1':break
            time.sleep(0.1)
        else:raise RuntimeError('No claimed preparation process to interrupt')
        self.docker('stop','--time','45',interrupted,stdout=subprocess.DEVNULL,timeout=60)
        if self.sql("SELECT count(*) FROM capture_preparation_jobs WHERE state='queued' AND lease_expires_at IS NULL")!='1':
            raise RuntimeError('Interrupted preparation failed to release its durable work')
        self.run_worker('prepare-first-quantum', self.args.worker_image, ['python', '-m', 'climbing_ingest_worker.main'],
                 env={'TOPOMARE_WORK_JOB': 'rockingest-preparation', 'TOPOMARE_WORK_QUANTUM_SECONDS': '30',
                      'DATABASE_URL': 'postgresql://climbing_runtime@db/climbing_guide_ingest'},
                 mounts=self.stack_mounts, memory='2048m', timeout=300)
        self.run('preparation-checkpoint', self.args.tests_image,
                 ['node', '/app/tests/e2e/stack_assertions.mjs', 'checkpoint'], mounts=code)
        # Repeat native one-shot workers under the same SQL predicates as the
        # host dispatcher. Every invocation is bounded and independently metered.
        for iteration in range(30):
            self.run_worker(f'preparation-{iteration}', self.args.worker_image, ['python', '-m', 'climbing_ingest_worker.main'],
                env={'TOPOMARE_WORK_JOB': 'rockingest-preparation', 'TOPOMARE_WORK_QUANTUM_SECONDS': '30',
                     'DATABASE_URL': 'postgresql://climbing_runtime@db/climbing_guide_ingest'},
                mounts=self.stack_mounts, memory='2048m', timeout=300)
            if self.sql("SELECT count(*) FROM source_captures WHERE state IN('queued','preparing','failed')") == '0':
                break
        else:
            raise RuntimeError('Preparation did not drain within 30 bounded quanta')
        self.results.append({'name':'interruption-recovery','status':'passed',
            'interruption':'SIGTERM during claimed PDF preparation','classification':'working_properly'})
        self.record()
        self.run_worker('capture', self.args.capture_image, ['python','-m','climbing_ingest_worker.resource_receipt',
            '--command','python','-m','climbing_web_capture'],
            env={'WEB_CAPTURE_RUN_ONCE': 'true', 'TOPOMARE_WORK_JOB':'rockingest-capture',
                 'DATABASE_URL': 'postgresql://climbing_runtime@db/climbing_guide_ingest'},
            mounts=[evidence_mount], user='62005:62005', memory='768m', network=capture_network, timeout=300)
        self.run('capture-relevance', self.args.tests_image,
                 ['node', '/app/tests/e2e/stack_assertions.mjs', 'capture'], mounts=code)
        self.run_worker('linked-preparation', self.args.worker_image, ['python', '-m', 'climbing_ingest_worker.main'],
            env={'TOPOMARE_WORK_JOB': 'rockingest-preparation', 'DATABASE_URL': 'postgresql://climbing_runtime@db/climbing_guide_ingest'},
            mounts=self.stack_mounts, memory='2048m', timeout=300)
        for iteration in range(12):
            for kind, job, memory in [('file','rockingest-ingestion','2048m'),('web','rockingest-web-extraction','768m')]:
                self.run_worker(f'{kind}-extraction-{iteration}', self.args.worker_image, ['python', '-m', 'climbing_ingest_worker.main'],
                    env={'TOPOMARE_WORK_JOB': job, 'DATABASE_URL': 'postgresql://climbing_runtime@db/climbing_guide_ingest'},
                    mounts=self.stack_mounts, memory=memory, timeout=300)
            if self.sql("SELECT count(*) FROM ingestion_runs WHERE status<>'completed'") == '0':
                break
        else:
            raise RuntimeError('Extraction did not drain within its bound')
        self.run('provider-unavailable', self.args.tests_image,
            ['node', '/app/tests/e2e/stack_assertions.mjs', 'provider-block'], mounts=code)
        self.run('commission-fixture', self.args.worker_image,
            ['python', '/app/tests/e2e/stack_controller.py', 'commission'], mounts=self.stack_mounts, user='0:0')
        for index in range(20):
            self.run_worker('native-canary' if index==0 else f'native-canary-{index}', self.args.automation_image,
            ['/app/.venv/bin/python', '-m', 'climbing_ingest_worker.agent_broker', 'check-once'],
            env={'DATABASE_URL': 'postgresql://climbing_runtime@db/climbing_guide_ingest'},
                mounts=self.stack_mounts, memory='768m', user='0:0')
            if self.sql("SELECT count(*) FROM agent_connection_tests WHERE state IN('queued','running')")=='0':
                break
        else:
            raise RuntimeError('Configured vision and text canaries did not drain')
        self.drain_pipeline()
        self.run('browser-review', self.args.tests_image, ['node', '/app/tests/e2e/stack_browser.mjs', 'review'],
                 mounts=code, memory='768m', timeout=180)
        self.run('zero-automated-work', self.args.tests_image,
                 ['node', '/app/tests/e2e/stack_assertions.mjs', 'complete'], mounts=code)
        self.run('approved-delivery',self.args.tests_image,
            ['node','/app/tests/e2e/stack_browser.mjs','approve'],mounts=code,memory='768m',timeout=180)
        self.backup_restore(evidence)
        # Fault injection deliberately leaves broken test accounts awaiting
        # their native cooldown/recommissioning policy. Run it after proving
        # the healthy source journey has no remaining work; do not erase those
        # failures or manufacture successful health receipts for the zero check.
        self.run('provider-recovery',self.args.automation_image,
            ['/app/.venv/bin/python','/app/tests/e2e/stack_controller.py','provider-recovery'],
            mounts=self.stack_mounts,memory='768m',user='0:0')

    def passed(self, name, **evidence):
        self.results.append({'name': name, 'status': 'passed', **evidence})
        self.record()
        print(name + ': passed', flush=True)

    def observer(self, scheduler):
        def wait_for(name, predicate, seconds=1200, *, capacity_seconds=900, wall_seconds=None, activities=None):
            budget = WaitBudget(seconds, capacity_seconds, wall_limit=wall_seconds)
            previous = time.monotonic()
            previous_state, previous_reasons = 'eligible', set()
            last_report = 0
            row = {'name': name, 'status': 'running'}
            self.waits.append(row)
            try:
                while True:
                    observation = scheduler.probe()
                    now = time.monotonic()
                    budget.tick(now - previous, previous_state, previous_reasons)
                    previous = now
                    previous_state, previous_reasons = admission(observation, None if activities is None else set(activities))
                    # Inspect defects and expired budgets before accepting success:
                    # later progress cannot erase an earlier failed recovery.
                    self.oracle.observe(observation)
                    failure = budget.failure()
                    if failure:
                        raise ScenarioFailure(failure, 'Native scenario deadline: ' + name,
                                              timing=budget.report())
                    if predicate(observation):
                        row['status'] = 'passed'
                        return observation
                    if now - last_report >= 30:
                        print(json.dumps({'waitingFor': name, 'timing': budget.report(),
                            'admission': previous_state, 'sources': [
                            {'name': s['displayName'], 'extraction': s['progress']['extraction'],
                             'remaining': s['progress']['remaining'], 'issues': s['progress']['issues']}
                            for s in observation['sources']]}), flush=True)
                        last_report = now
                    time.sleep(5)
            except BaseException as error:
                row.update(status='failed', classification=getattr(error, 'classification', 'harness_error'),
                           error=str(error), evidence=getattr(error, 'evidence', {}))
                raise
            finally:
                row['timing'] = budget.report()
                self.record()
        return wait_for

    def scheduled_checks(self, code, fixture_mount, evidence):
        scheduler = self.scheduler = ScheduledStack(self)
        wait_for = self.observer(scheduler)
        scenario = self.args.scenario
        try:
            if scenario == 'retained-pdfs':
                if not self.args.retained_fixtures:
                    raise ScenarioFailure('missing_test_input', 'The four SHA-bound retained PDFs are required')
                self.retained_preparation(scheduler, wait_for, self.passed)
                return
            scheduler.start()
            if scenario == 'scheduler':
                self.scheduler_recovery(scheduler, wait_for, self.passed)
            if scenario == 'providers':
                # Observe the missing-account state on a small independent cohort.
                wait_for('visible missing provider with linked sources', lambda o:
                    any(s.get('parentSourceId') for s in o['sources']) and
                    any(i['kind']=='external' for s in o['sources'] for i in s['progress']['issues']), 900)
                self.run('provider-unavailable', self.args.tests_image,
                    ['node','/app/tests/e2e/stack_assertions.mjs','provider-block'],mounts=code,check=False)
                self.run('visible-progress-and-blockers',self.args.tests_image,
                    ['node','/app/tests/e2e/stack_browser.mjs','progress'],mounts=code,memory='768m',timeout=180,check=False)
            self.run('commission-fixture',self.args.worker_image,
                ['python','/app/tests/e2e/stack_controller.py','commission'],mounts=self.stack_mounts,user='0:0')
            wait_for('native scheduler drains all provider canaries',lambda o:
                self.sql("SELECT count(*) FROM agent_connection_tests WHERE state IN('queued','running')")=='0' and
                self.sql("SELECT count(*) FROM agent_connection_tests WHERE state='succeeded'")!='0',900,
                activities=('connection-check',))
            self.passed('native-canary', dispatch='native scheduler')
            if scenario == 'providers':
                # Promotion replaces the intake capture ID with the document
                # ID. Scope injected faults to the final, captured cohort.
                before=wait_for('provider fault cohort finishes capture',lambda o:
                    bool(o['sources']) and all(s['progress']['capture']['state']=='complete'
                                               for s in o['sources']),900,activities=('guide-processing','web-captures'))
                assert any(not row['progress']['automatedComplete'] for row in before['sources'])
                self.docker('exec',self.name+'-api','node','--input-type=module','-e',
                    "const r=await fetch('http://rockingest-local-model:8000/__control',{method:'POST',"
                    "headers:{'Content-Type':'application/json'},body:JSON.stringify({faults:"
                    "['rate_limit','unavailable','malformed','authentication']})});if(!r.ok)process.exit(1)",
                    stdout=subprocess.DEVNULL)
                for source in before['sources']:
                    for stage in ['Fact checks', 'Source verification']:
                        for code_name in ['agent_rate_limited','agent_unavailable','agent_invalid_response','agent_schema_mismatch']:
                            self.oracle.expect(source['sourceId'],stage,code_name,before['observedAt']+600)
                # Canaries may run while review is held. Release only after the
                # external faults are armed, so a tiny source cannot finish first.
                scheduler.fault(withholdProviderWork=False)
            final=wait_for('every source and queue reaches zero automated work', zero_automated_work,
                           5400 if scenario=='scheduler' else 1800)
            for name, assertion in [('capture-relevance','capture'),('preparation-checkpoint','all-checkpoints'),
                                    ('zero-automated-work','complete')]:
                self.run(name,self.args.tests_image,['node','/app/tests/e2e/stack_assertions.mjs',assertion],
                         mounts=[*code,fixture_mount],check=False)
            if scenario == 'providers':
                observed=self.docker('exec',self.name+'-api','node','--input-type=module','-e',
                    "console.log(JSON.stringify(await (await fetch('http://rockingest-local-model:8000/__state')).json()))",
                    capture_output=True,text=True)
                assert {row['fault'] for row in json.loads(observed.stdout)['faultsObserved']} >= {
                    'rate_limit','unavailable','malformed','authentication'}
                assert any(row['state']=='failed' for row in final['calls'])
                self.passed('provider-recovery', sourceCompletionAfterFaults=True, dispatch='native scheduler')
            if scenario == 'scheduler':
                receipts=scheduler.receipts()
                assert any(row['job']=='rockdev-detector' and row['status']=='succeeded' for row in receipts)
                self.passed('native-provider-discovery-recovery',failedApplication='rockdev',
                    nativeWorkerCompletedAfterDiscoveryRecovery=True,manualWorkerLaunches=0)
                for job in ['rockingest-preparation','rockingest-ingestion','rockingest-web-extraction']:
                    assert any(row['job']==job and row['status']=='succeeded' for row in receipts),job
                shared = {}
                for job, pattern in [('rockingest-preparation', r'Prepared capture job ([0-9a-f-]{36}):'),
                                     ('rockingest-ingestion', r'Claimed ingestion run ([0-9a-f-]{36}) for')]:
                    shared[job] = [row['requestId'] for row in receipts if row['job']==job and
                        row['status']=='succeeded' and len(set(re.findall(pattern,row.get('stderr') or ''))) > 1]
                def completed_units(row, actions):
                    count = 0
                    for line in (row.get('stdout') or '').splitlines():
                        try:
                            value = json.loads(line)
                        except ValueError:
                            # Native receipts bound stdout; a cut line is not
                            # evidence of a completed unit.
                            continue
                        count += isinstance(value,dict) and value.get('action') in actions
                    return count
                shared['rockingest-runtime-review'] = [row['requestId'] for row in receipts
                    if row['job']=='rockingest-runtime-review' and row['status']=='succeeded' and
                    completed_units(row, {'reviewed_pages','review_unit_completed'}) > 1]
                shared['rockingest-topo-records'] = [row['requestId'] for row in receipts
                    if row['job']=='rockingest-topo-records' and row['status']=='succeeded' and
                    completed_units(row, {'topo_pass_recorded'}) > 1]
                shared['rockingest-candidate-review'] = [row['requestId'] for row in receipts
                    if row['job']=='rockingest-candidate-review' and row['status']=='succeeded' and
                    completed_units(row, {'reviewed_candidates'}) > 0 and
                    completed_units(row, {'repaired_candidate','matched_topo_labels'}) > 0]
                assert all(shared.values()), 'Native allocations did not share ready work: '+str(shared)
                self.passed('native-allocation-sharing', requests=shared,
                    execution='Native claims and original shared deadlines; no manual worker advancement')
                self.passed('native-scheduled-completion',executions=len(receipts),competingRockdev=True,
                    sources=len(final['sources']),capturedPages=sum(s['progress']['capture']['pages'] or 0 for s in final['sources']))
                self.passed('interruption-recovery',classification='working_properly',
                    recovery='Every source resumed to zero automated work after the injected interruptions')
            if scenario == 'journey':
                self.run('browser-review',self.args.tests_image,['node','/app/tests/e2e/stack_browser.mjs','review'],
                         mounts=code,memory='768m',timeout=180,check=False)
                self.run('approved-delivery',self.args.tests_image,['node','/app/tests/e2e/stack_browser.mjs','approve'],
                         mounts=code,memory='768m',timeout=180,check=False)
            scheduler.fault(competingWork=False)
            wait_for('native host queues settle',lambda o:
                not list((scheduler.root/'queue').glob('*.json')) and
                not list((scheduler.root/'processing').glob('*.json')),180)
            scheduler.stop()
            if scenario == 'journey':
                self.backup_restore(evidence)
        finally:
            scheduler.stop()
            scheduler.retain()

    def scheduler_recovery(self, scheduler, wait_for, passed):
        queued = wait_for('discovery while memory admission is closed',
            lambda o: o['scheduler'] and bool(list((scheduler.root/'queue').glob('*.json'))), 120)
        assert not scheduler.receipts(), 'closed capacity must not launch workers'
        passed('native-discovery-under-pressure', queuedRequests=len(list((scheduler.root/'queue').glob('*.json'))))
        blocked_requests={json.loads(file.read_text())['requestId'] for file in
            (scheduler.root/'queue').glob('*.json') if json.loads(file.read_text())['job']=='rockdev-detector'}
        assert blocked_requests,'The failing application must already have durable queued work'
        fault_at=time.time()
        scheduler.fault(memoryAvailableKiB=None,providerDiscoveryFailure='rockdev')
        isolated=wait_for('healthy Rockingest runs while RockDev discovery fails',lambda o:
            (o.get('schedulerAdmission') or {}).get('availability')=='partial' and
            datetime.fromisoformat(o['schedulerAdmission']['observedAt'].replace('Z','+00:00')).timestamp()>fault_at and
            any(row['applicationKey']=='climbing-ingest' for row in o['schedulerAdmission']['running']),180)
        launches=[json.loads(line) for line in (scheduler.root/'scheduler.jsonl').read_text().splitlines()]
        assert not any(row.get('requestId') in blocked_requests for row in launches if row['event']=='launch')
        assert all((scheduler.root/'queue'/(request+'.json')).exists() for request in blocked_requests)
        passed('native-provider-discovery-isolation',healthyApplication='climbing-ingest',
            failedApplication='rockdev',failedRequestsPreserved=len(blocked_requests),
            observedAt=isolated['schedulerAdmission']['observedAt'],resourceGatesPreserved=True)
        scheduler.fault(providerDiscoveryFailure=None)
        wait_for('a natively claimed preparation to interrupt',
            lambda o: any(row['state']=='preparing' for row in o['captures']), 900)
        container = self.name+'-heavy-job'
        self.docker('stop', '--time', '45', container, stdout=subprocess.DEVNULL, timeout=60)
        passed('native-preparation-interrupted', signal='SIGTERM', container=container)
        wait_for('released preparation lease', lambda o: self.sql(
            "SELECT count(*) FROM capture_preparation_jobs WHERE state='running'")=='0', 90)
        before = self.sql("SELECT json_agg(json_build_object('id',id,'sha256',input_sha256) ORDER BY id) FROM source_captures")
        self.docker('restart', '--time', '20', self.name+'-api', stdout=subprocess.DEVNULL)
        self.docker('exec',self.name+'-api','node','--input-type=module','-e',
            "let ready=false;for(let n=0;n<60;n++){try{if((await fetch('http://127.0.0.1:4100/health',"
            "{signal:AbortSignal.timeout(1000)})).ok){ready=true;break;}}catch{}"
            "await new Promise(resolve=>setTimeout(resolve,500));}if(!ready)throw new Error('API restart did not recover');",
            stdout=subprocess.DEVNULL,timeout=90)
        after = self.sql("SELECT json_agg(json_build_object('id',id,'sha256',input_sha256) ORDER BY id) FROM source_captures")
        prior={row['id']:row['sha256'] for row in json.loads(before or '[]')}
        current={row['id']:row['sha256'] for row in json.loads(after or '[]')}
        assert prior and all(current.get(key)==value for key,value in prior.items())
        passed('native-api-restart', sourceIdentitiesAndHashesPreserved=True)
        # Keep observing the same durable queues across repeated protective
        # pauses. Releasing these injected host conditions is the only resume.
        def io_admission_closed(observation):
            admission = observation.get('schedulerAdmission') or {}
            return any(reason['code']=='io_pressure' for reason in admission.get('stateReasons',[]))
        for pulse in range(3):
            scheduler.fault(ioPressure=100)
            closed = wait_for('pressure closes new admission', io_admission_closed, 180)
            closed_at = closed['schedulerAdmission']['observedAt']
            # A bounded capture already running may keep the aggregate
            # state "busy". Prove admission stays closed across a later
            # scheduler tick and that no new executor was launched.
            wait_for('pressure holds admission closed', lambda o:io_admission_closed(o) and
                o['schedulerAdmission']['observedAt']>closed_at, 180)
            launches=[json.loads(line) for line in (scheduler.root/'scheduler.jsonl').read_text().splitlines()]
            assert not any(row['event']=='launch' and row['at']>closed_at for row in launches)
            scheduler.fault(ioPressure=0)
            wait_for('automatic pressure recovery', lambda o:o.get('schedulerAdmission') and
                not io_admission_closed(o), 180)
        passed('native-pressure-recovery', pulses=3, newAdmissionsWhileClosed=0)
        queued_before={file.name for directory in ['queue','processing'] for file in (scheduler.root/directory).glob('*.json')}
        scheduler.stop()
        restart_at = time.time()
        scheduler.start()
        wait_for('scheduler restart keeps serving the durable queue',lambda o:
            o['scheduler'] and o['scheduler']['availability']=='current' and
            (o.get('schedulerAdmission') or {}).get('observedAt') and
            datetime.fromisoformat(o['schedulerAdmission']['observedAt'].replace('Z', '+00:00')).timestamp() > restart_at,120)
        retained={file.name for directory in ['queue','processing','completed'] for file in (scheduler.root/directory).glob('*.json')}
        assert queued_before<=retained,'scheduler restart lost requests'
        passed('native-scheduler-restart',durableRequestsPreserved=len(queued_before))
        frozen=wait_for('captured website is durably queued with discovery suppressed', lambda o:
            any(s['sourceKind']=='web' and s['progress']['capture']['state']=='complete' for s in o['sources']) and
            sum(o['jobs']['rockingest-web-extraction'][cls]['queued'] for cls in ['foreground','background'])>0,
            900,activities=('web-captures',))
        self.run('suppressed-discovery-watchdog',self.args.worker_image,
            ['python','/app/tests/e2e/assert_stalled_observation.py','--completed','0'],
            input=json.dumps(frozen),network='none',memory='128m')
        scheduler.fault(negativeControl=None)
        wait_for('native discovery resumes the same website automatically',lambda o:any(s['sourceKind']=='web' and
            s['progress']['extraction']['completed']>0 for s in o['sources']),900,activities=('guide-processing',))
        passed('native-discovery-resumption',manualWorkerLaunches=0,productionQuantaPreserved=True)

    def retained_preparation(self,scheduler,wait_for,passed):
        inputs=json.loads((Path(self.args.source)/'tests/e2e/soak-inputs.json').read_text())['inputs']
        fixtures=Path(self.args.retained_fixtures).resolve()
        for name,expected in inputs.items():
            assert hashlib.sha256((fixtures/name).read_bytes()).hexdigest()==expected['sha256'],name
        # This independent, empty stack cannot inherit a synthetic cohort's
        # failures or successful processing receipts.
        # Run every deterministic stage on the exact original corpus. Provider
        # semantics are qualified separately against the live native sources;
        # a scripted model must not certify these real documents' content.
        scheduler.profile['resources']['heavyWork']['jobs']={
            key:value for key,value in scheduler.profile['resources']['heavyWork']['jobs'].items()
            if key in {'rockingest-preparation','rockingest-ingestion','rockingest-evidence'}}
        scheduler.write('profile.json',scheduler.profile)
        self.run('retained-pdf-intake',self.args.tests_image,
            ['node','/app/tests/e2e/stack_browser.mjs','retained-intake'],
            mounts=[f'type=bind,src={fixtures},dst=/retained,readonly'],memory='768m',timeout=240)
        names="'large-topo.pdf','baia.pdf','praia-da-ursa.pdf','espinhaco.pdf'"
        assert self.sql(f"SELECT count(*) FROM source_captures WHERE filename IN({names})")=='4'
        # Seed the historical failure at the start of the scenario, never a
        # success receipt or a manual retry. The native version gate must claim
        # and repair the two current failed attempts unaided.
        self.sql("""UPDATE capture_preparation_jobs j SET state='failed',
            error_code='pdf_unsupported_text_layer',completed_at=now(),
            checkpoint='{"textLayerValidationVersion":"pre-soak-validator"}'
            FROM source_captures c WHERE c.id=j.capture_id
              AND c.filename IN('praia-da-ursa.pdf','espinhaco.pdf');
            UPDATE source_captures SET state='failed'
              WHERE filename IN('praia-da-ursa.pdf','espinhaco.pdf');""")
        affected=json.loads(self.sql("SELECT json_agg(id) FROM source_captures WHERE filename IN('praia-da-ursa.pdf','espinhaco.pdf')"))
        assert len(affected)==2
        for source_id in affected:
            self.oracle.expect(source_id,'Preparation','pdf_unsupported_text_layer',time.time()+900)
        scheduler.start()
        def small_finished_while_large_pending(observation):
            captures={row['filename']:row for row in observation['captures'] if row['filename'] in inputs}
            return len(captures)==4 and captures['large-topo.pdf']['state']!='promoted' and any(
                captures[name]['state']=='promoted' for name in ['baia.pdf','praia-da-ursa.pdf','espinhaco.pdf']) and self.sql("""
                SELECT count(*) FROM processing_checkpoints p JOIN source_captures big ON big.id=p.resource_id
                  JOIN source_captures small ON small.filename IN('baia.pdf','praia-da-ursa.pdf','espinhaco.pdf')
                  JOIN capture_preparation_jobs j ON j.capture_id=small.id AND j.state='succeeded'
                WHERE big.filename='large-topo.pdf' AND p.resource_type='capture'
                  AND (p.evidence->>'completedPages')::int>0 AND p.created_at<j.completed_at""")!='0'
        wait_for('small real PDFs progress while the 57-page scan yields',small_finished_while_large_pending,2700)
        passed('large-pdf-preparation-fairness',largePages=57,largeBytes=97868435,
            policy='native 1536 MiB reservation; smaller sources progress between durable quanta')
        wait_for('large PDF has a live claim before executor loss',lambda o:any(
            row['filename']=='large-topo.pdf' and row['state']=='preparing' for row in o['captures']) and
            self.sql("SELECT count(*) FROM capture_preparation_jobs j JOIN source_captures c ON c.id=j.capture_id WHERE c.filename='large-topo.pdf' AND j.state='running'")=='1',900)
        before=self.sql("SELECT j.lease_token FROM capture_preparation_jobs j JOIN source_captures c ON c.id=j.capture_id WHERE c.filename='large-topo.pdf' AND j.state='running'")
        subprocess.run(['systemctl','kill','--kill-whom=main','--signal=KILL',scheduler.units[1]],check=True)
        wait_for('native executor reconciles and resumes its abandoned claim',lambda o:
            self.sql("SELECT j.lease_token::text FROM capture_preparation_jobs j JOIN source_captures c ON c.id=j.capture_id WHERE c.filename='large-topo.pdf' AND j.state='running'") not in ['',before],
            360,wall_seconds=360,activities=('guide-processing',))
        passed('native-executor-recovery',manualJobRetries=0,deadlineSeconds=360,clock='wall')
        wait_for('all retained PDFs automatically finish preparation',lambda o:
            sum(row['filename'] in inputs and row['state']=='promoted' for row in o['captures'])==4,7200)
        raw=self.sql(f"""SELECT json_agg(json_build_object('filename',c.filename,'inputSha256',r.input_sha256,
            'outputSha256',r.output_sha256,'validation',r.validation,'recipeVersion',r.recipe_version))
            FROM source_captures c JOIN source_cleanup_receipts r ON r.capture_id=c.id WHERE c.filename IN({names})""")
        receipts=json.loads(raw)
        assert len(receipts)==4
        for receipt in receipts:
            expected=inputs[receipt['filename']]
            assert receipt['inputSha256']==expected['sha256']
            assert receipt['validation']['passed'] is True
            assert len(receipt['validation']['pages'])==expected['pages']
        (self.root/'retained-pdf-preparation.json').write_text(json.dumps(receipts,indent=2)+'\n')
        passed('retained-pdf-repair-replay',inputHashes={name:value['sha256'] for name,value in inputs.items()},
            preparedPages=sum(value['pages'] for value in inputs.values()),manualJobRetries=0)
        def all_pages(stage):
            def complete(observation):
                sources={row['displayName']:row for row in observation['sources']}
                return all(name in sources and sources[name]['progress'][stage]['completed']==expected['pages']
                           for name,expected in inputs.items())
            return complete
        wait_for('all 98 retained PDF pages finish native extraction',all_pages('extraction'),14400)
        passed('retained-pdf-extraction',pages=98,nativeWorkers=True,manualJobRetries=0,
            workerMemoryMiB=scheduler.profile['resources']['heavyWork']['jobs']['rockingest-ingestion']['memoryMiB'])
        wait_for('all retained PDF pages have source-bound evidence presentation',all_pages('presentation'),3600)
        passed('retained-pdf-presentation',pages=98,nativeWorkers=True,
            workerMemoryMiB=scheduler.profile['resources']['heavyWork']['jobs']['rockingest-evidence']['memoryMiB'])
        # Missing providers must remain visible, never a manufactured full pass.
        observation=scheduler.probe()
        assert all(not row['progress']['automatedComplete'] for row in observation['sources'])
        passed('retained-corpus-provider-gate',automatedComplete=False,
            requiredFollowUp='Native real-provider completion on the preserved live corpus')
        scheduler.stop()

    def backup_restore(self,evidence):
        """Restore real source/fact state and bytes to a second empty server."""
        if self.sql('''SELECT count(*) FROM (SELECT source_page_id,input_sha256,manifest_sha256
                FROM runtime_review_unit_receipts GROUP BY source_page_id,input_sha256,manifest_sha256
                HAVING count(*)>1) completed_units''') == '0':
            raise RuntimeError('Restore qualification requires a completed review with multiple saved units')
        dump=self.scratch/'qualification.dump'
        with dump.open('wb') as output:
            self.docker('exec',self.db,'pg_dump','-U','climbing','-Fc','climbing_guide_ingest',stdout=output)
        archive=self.scratch/'evidence.tar'
        with tarfile.open(archive,'w') as output:output.add(evidence,arcname='evidence')
        restored=self.scratch/'restored'
        restored.mkdir()
        with tarfile.open(archive) as source:source.extractall(restored,filter='data')
        def manifest(root):
            return {str(p.relative_to(root)):hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in sorted(root.rglob('*')) if p.is_file()}
        original=manifest(evidence)
        if not original or original!=manifest(restored/'evidence'):
            raise RuntimeError('Restored evidence does not match the captured bytes')
        target=self.run('restored-db',DB_IMAGE,['docker-entrypoint.sh','postgres'],
            env={'POSTGRES_USER':'climbing','POSTGRES_HOST_AUTH_METHOD':'trust','POSTGRES_DB':'restored'},
            memory='512m',detached=True)
        for _ in range(60):
            if subprocess.run(['docker','exec',target,'pg_isready','-h','127.0.0.1','-U','climbing'],capture_output=True).returncode==0:break
            time.sleep(0.5)
        else:raise RuntimeError('Restore database did not become ready')
        self.docker('exec',target,'psql','-U','climbing','-d','restored','-v','ON_ERROR_STOP=1','-c',
            'CREATE ROLE climbing_migrator; CREATE ROLE climbing_runtime; CREATE ROLE climbing_api; CREATE ROLE climbing_backup;',
            stdout=subprocess.DEVNULL)
        with dump.open('rb') as source:
            self.docker('exec','-i',target,'pg_restore','-U','climbing','-d','restored','--exit-on-error',stdin=source)
        verification=(Path(self.args.source)/'ops/backup/verify-restored.sql').read_text()
        checked=self.docker('exec','-i',target,'psql','-X','-U','climbing','-d','restored',
                            input=verification,text=True,capture_output=True)
        (self.root/'backup-restore.log').write_text(checked.stdout+checked.stderr)
        tables=['source_documents','source_pages','source_assets','web_snapshots','web_snapshot_pages',
                'processing_checkpoints','runtime_review_unit_receipts',
                'fact_decisions','approved_delivery_outbox','source_copy_receipts','schema_migrations']
        for table in tables:
            sql=f'SELECT row_to_json(t)::text FROM {table} t ORDER BY row_to_json(t)::text'
            before=self.sql(sql)
            after=self.docker('exec',target,'psql','-XAt','-U','climbing','-d','restored','-c',sql,
                              capture_output=True,text=True).stdout.strip()
            if before!=after:raise RuntimeError('Restored rows changed: '+table)
        self.results.append({'name':'backup-restore','status':'passed','evidenceFiles':len(original),
                             'verifiedTables':tables,'nativeRestorePolicy':True})
        self.record()
        self.docker('stop','--time','20',target,stdout=subprocess.DEVNULL)

    def drain_pipeline(self,prefix='pipeline'):
        deadline=time.monotonic()+20*60
        for iteration in range(120):
            result = self.run_worker(f'{prefix}-{iteration}', self.args.automation_image,
                ['/app/.venv/bin/python', '/app/tests/e2e/stack_controller.py', 'advance'],
                env={'DATABASE_URL': 'postgresql://climbing_runtime@db/climbing_guide_ingest'},
                mounts=self.stack_mounts, memory='1536m', user='0:0', timeout=300)
            if self.sql("SELECT count(*) FROM ingestion_runs WHERE status<>'completed'") != '0':
                raise RuntimeError('Extraction failed to finish before automated verification')
            # This controller prints completion only after the production zero-
            # work projection succeeds. Activity or a successful exit is insufficient.
            log=(self.root / f'{prefix}-{iteration}.log').read_text()
            if '"automatedComplete": true' in log:
                return
            if time.monotonic()>=deadline:
                break
            # A busy shared host can legitimately defer a background quantum.
            # Respect that admission and avoid a tight retry/container loop.
            compact=log.replace(' ','')
            if any(reason in compact for reason in ['"reason":"host_pressure"','"reason":"agent_test_waiting"']):
                time.sleep(10)
        raise RuntimeError('Automated pipeline did not reach zero work within its bound')

    def cleanup(self):
        errors = []
        reload_units = False

        def stop_unit(resource):
            nonlocal reload_units
            unit_file = Path(resource['unitFile']) if resource.get('unitFile') else None
            if unit_file:
                assert unit_file == Path('/run/systemd/system') / resource['name']
                assert resource['name'].startswith((self.name + '-', self.name.replace('-', '')))
                if unit_file.exists() and hashlib.sha256(unit_file.read_bytes()).hexdigest() != resource['unitFileSha256']:
                    errors.append('Unit file ownership changed: ' + str(unit_file))
                    return
            subprocess.run(['systemctl','stop',resource['name']],capture_output=True)
            active=subprocess.run(['systemctl','is-active',resource['name']],capture_output=True,text=True)
            resource['removed']=active.stdout.strip() in ['inactive','failed','unknown','']
            if not resource['removed']:errors.append('Unit remains active: '+resource['name'])
            if active.stdout.strip() == 'failed':
                subprocess.run(['systemctl', 'reset-failed', resource['name']], capture_output=True)
            if resource['removed'] and unit_file and unit_file.exists():
                unit_file.unlink()
                reload_units = True

        # Stop producers first. Docker must remove its scopes before retiring
        # their slices; stopping a slice first can wait for PID 1's stop timeout.
        units = [r for r in reversed(self.resources) if r['kind'] == 'systemd' and not r['removed']]
        for resource in units:
            if resource['name'].endswith('.timer'):
                stop_unit(resource)
        if any(not r['removed'] for r in units if r['name'].endswith('.timer')):
            self.record()
            raise RuntimeError('Preserving resources while a scheduler timer cannot be retired: ' + '; '.join(errors))
        for resource in units:
            if not resource['name'].endswith(('.slice', '.timer')):
                stop_unit(resource)
        if any(not r['removed'] for r in units if not r['name'].endswith('.slice')):
            self.record()
            raise RuntimeError('Preserving resources while a scheduler service cannot be retired: ' + '; '.join(errors))
        if hasattr(self,'scheduler'):
            self.scheduler.retain()
        # Connected fixture containers may predate their secondary network.
        # Remove every owned container before removing any owned network.
        ordered = [r for kind in ('container', 'network') for r in reversed(self.resources) if r['kind'] == kind]
        for resource in ordered:
            if resource['removed']:
                continue
            kind, name = resource['kind'], resource['name']
            inspected = subprocess.run(['docker', kind, 'inspect', name], capture_output=True, text=True)
            if inspected.returncode:
                resource['removed'] = True
                continue
            data = json.loads(inspected.stdout)[0]
            labels = data.get('Config', {}).get('Labels', {}) if kind == 'container' else data.get('Labels', {})
            if labels.get('rockingest.qualification') != self.name:
                errors.append('Ownership mismatch: ' + name)
                continue
            if kind == 'container':
                logs = subprocess.run(['docker', 'logs', '--tail', '200', name], capture_output=True)
                (self.root / (name + '.container.log')).write_bytes(logs.stdout + logs.stderr)
            # Anonymous Postgres volumes belong to this exact disposable container.
            command = ['docker', 'rm', '-fv', name] if kind == 'container' else ['docker', 'network', 'rm', name]
            result = subprocess.run(command, capture_output=True, text=True)
            resource['removed'] = result.returncode == 0
            if result.returncode:
                errors.append('Cleanup failed: ' + name)
        for resource in units:
            if not resource['name'].endswith('.slice'):
                continue
            if any(r['kind'] == 'container' and not r['removed'] for r in self.resources):
                errors.append('Preserving slice with an unremoved container: ' + resource['name'])
                continue
            stop_unit(resource)
        if reload_units:
            reload = subprocess.run(['systemctl', 'daemon-reload'], capture_output=True, timeout=30)
            if reload.returncode:
                errors.append('Could not reload systemd after removing the run-owned unit files')
        self.record()
        if not errors:
            shutil.rmtree(self.scratch)
        if errors:
            self.results.append({'name': 'resource-cleanup', 'status': 'failed', 'error': '; '.join(errors)})
            self.record()
            raise RuntimeError('; '.join(errors))


def execute_case(args):
    stack = Stack(args)
    print('Qualification receipts: ' + str(stack.root), flush=True)
    try:
        if args.phase in ('unit', 'all'):
            stack.unit_checks()
        if args.phase in ('database', 'stack', 'all'):
            stack.setup()
            if args.phase == 'stack':
                stack.bootstrap_native()
            else:
                stack.database_checks()
        if args.phase in ('stack', 'all'):
            stack.stack_checks()
        passed = {row['name'] for row in stack.results if row['status']=='passed'}
        missing = REQUIRED[args.scenario] - passed
        if missing:
            raise ScenarioFailure('coverage_missing', 'Required checks did not pass', missing=sorted(missing))
        stack.finished = True
    except Exception as error:
        stack.results.append({'name': 'qualification-completion', 'status': 'failed', 'error': str(error),
            'classification': getattr(error,'classification','harness_error'),
            'evidence': getattr(error,'evidence',{})})
    finally:
        try:
            try:
                stack.source_unchanged = source_digest(args.source,args.platform_source) == stack.source_sha256
            except Exception as error:
                stack.source_unchanged = False
                stack.results.append({'name':'source-integrity-read','status':'failed','error':str(error)})
            if not stack.source_unchanged:
                stack.results.append({'name':'source-integrity','status':'failed','classification':'source_changed'})
            stack.record()
        finally:
            if args.keep_failed and (not stack.finished or any(r['status']=='failed' for r in stack.results)):
                print('Debug hold: '+str(stack.root)+'; remove the exact owned resources after debugging.',flush=True)
            else:
                stack.cleanup()
    receipt = json.loads((stack.root/'receipt.json').read_text())
    receipt['receiptPath'] = str(stack.root/'receipt.json')
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ['tests', 'worker', 'capture', 'automation']:
        parser.add_argument('--' + key + '-image', required=True)
    parser.add_argument('--output', required=True, help='Retained, credential-free qualification receipts')
    parser.add_argument('--phase', choices=['unit', 'database', 'stack', 'all'], default='all')
    parser.add_argument('--scenario',choices=['all',*STACK_SCENARIOS],default='all',
        help='Independent case, or all cases; only the complete aggregate can qualify a soak')
    parser.add_argument('--subnet', default='10.253.239.0/24', help='Unused isolated Docker subnet; overlaps fail closed')
    parser.add_argument('--capture-subnet', default='11.242.239.0/24', help='Internal fixture network exercising public-IP capture checks')
    parser.add_argument('--source', required=True, help='Credential-free source staging directory for stack fixtures')
    parser.add_argument('--platform-source', help='Matching Platform source checkout; defaults to SOURCE/platform')
    parser.add_argument('--gateway-image')
    parser.add_argument('--fixture-scale',choices=['smoke','soak'],default='soak',
        help='Scheduler workload size; independent workflow/provider cases always use smoke')
    parser.add_argument('--retained-fixtures',help='Private copies of the four SHA-bound PDFs from the failed soak')
    parser.add_argument('--legacy-controller',action='store_true',help='Diagnostic only; cannot qualify a soak')
    parser.add_argument('--diagnostic-host-reserve-mib',type=int,choices=range(1024,1537),metavar='1024..1536',
        help='Diagnostic only; any override prevents soak qualification')
    parser.add_argument('--keep-failed',action='store_true',help='Single-case diagnostic hold; never qualifies a soak')
    args = parser.parse_args()
    if args.scenario=='all' and args.phase in ('stack','all'):
        if args.keep_failed or args.legacy_controller:
            parser.error('Multi-case qualification requires automatic cleanup and native scheduling; select one scenario for diagnostics')
        names = SCENARIOS if args.phase=='all' else STACK_SCENARIOS
        directory=Path(args.output).resolve()/('rockingest-suite-'+uuid.uuid4().hex[:12])
        directory.mkdir(parents=True,mode=0o700)
        def record(value):
            tmp=directory/'receipt.json.tmp'
            tmp.write_text(json.dumps(value,indent=2)+'\n')
            tmp.replace(directory/'receipt.json')
        def execute(name):
            case=copy(args)
            case.scenario=name
            case.phase='unit' if name=='contracts' else 'database' if name=='database' else 'stack'
            case.fixture_scale=args.fixture_scale if name=='scheduler' else 'smoke'
            case.output=str(directory)
            return execute_case(case)
        report=run_cases(names,execute,record)
        print('Suite receipt: '+str(directory/'receipt.json'),flush=True)
        raise SystemExit(0 if report['passed'] and (args.phase!='all' or report['qualifiedForLiveVerification']) else 1)
    if args.phase in ('unit','database'):
        args.scenario='contracts' if args.phase=='unit' else 'database'
    if args.scenario!='scheduler':
        args.fixture_scale='smoke'
    receipt=execute_case(args)
    raise SystemExit(0 if receipt['passed'] else 1)


if __name__ == '__main__':
    main()
