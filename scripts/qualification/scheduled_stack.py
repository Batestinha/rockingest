"""Host orchestration for an isolated native scheduler, never stage advancement."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time


class ScheduledStack:
    def __init__(self, stack):
        self.stack = stack
        self.root = stack.scratch / 'scheduler'
        self.root.mkdir(exist_ok=True)
        self.source = Path(stack.args.source).resolve()
        self.platform = Path(stack.args.platform_source or self.source / 'platform').resolve()
        self.accounted_lanes = {}
        self.driver = self.source / 'scripts/qualification/native_scheduler.mjs'
        self.config_file = self.root / 'config.json'
        for name in ['queue', 'processing', 'results', 'completed']:
            directory = self.root / name
            directory.mkdir(mode=0o750)
            os.chown(directory, 62008, 62008)
        self.profile = json.loads((self.platform / 'ops/host-portability/profiles/production-01.json').read_text())
        if stack.args.diagnostic_host_reserve_mib is not None:
            self.profile['resources']['hostReserveMiB']=stack.args.diagnostic_host_reserve_mib
        for name, service in self.profile['services'].items():
            service['enabled'] = name in ['rockingest', 'rockdev']
            service['projectName'] = stack.name + ('-competitor' if name == 'rockdev' else '')
            service['composeFiles'] = [str(self.root / 'compose.json')]
        heavy = self.profile['resources']['heavyWork']
        heavy['queueDirectory'] = str(self.root / 'queue')
        heavy['summaryFile'] = str(self.root / 'summary/status.json')
        heavy['jobs'] = {name: value for name, value in heavy['jobs'].items()
                         if value['app'] == 'rockingest' or name == 'rockdev-detector'}
        # The base profile predates the reviewed connection-check transition.
        # Import that native job contract, just as its release transition does;
        # otherwise queued canaries would have no scheduler consumer at all.
        reviewed = subprocess.check_output(['node', '--input-type=module', '-e',
            "const {ROCKINGEST_CONNECTION_CHECK_JOB}=await import(process.argv[1]);"
            "process.stdout.write(JSON.stringify(ROCKINGEST_CONNECTION_CHECK_JOB));",
            (self.platform/'ops/host-portability/release-manager.mjs').as_uri()], text=True)
        heavy['jobs']['rockingest-connection-check'] = json.loads(reviewed)
        self.prepare_lane_slices()
        # Preserve the reviewed job budgets. A 30-second override collides with
        # extraction's 30-second shutdown margin and forces one page per launch.
        for name in ['rockingest-ingestion', 'rockingest-web-extraction', 'rockingest-preparation']:
            if heavy['jobs'][name]['quantumSeconds'] <= 30:
                raise ValueError('Qualification requires a processing window beyond the shutdown margin')
        self.write('profile.json', self.profile)
        self.write('empty-compose.json', {'services': {}})
        (self.root / 'runtime.env').write_text('')
        recovery = stack.args.scenario == 'scheduler'
        self.write('faults.json', {'competingWork': recovery,
            'memoryAvailableKiB': 1 if recovery else None,
            'withholdProviderWork': stack.args.scenario == 'providers',
            'negativeControl': 'suppress-web-discovery' if recovery else None})
        self.make_compose()
        self.write('config.json', {
            'name': stack.name, 'root': str(self.root), 'platform': str(self.platform),
            'profile': str(self.root / 'profile.json'), 'api': stack.name + '-api',
            'compose': str(self.root / 'compose.json'), 'environment': str(self.root / 'runtime.env'),
            'emptyCompose': str(self.root / 'empty-compose.json'),
            'heavyCompose': str(self.source / 'ops/production/compose.heavy.yaml'),
            'slices': self.slices,
        })
        self.units = [stack.own('systemd', stack.name + suffix) for suffix in
                      ['-scheduler.service', '-heavy-executor.service', '-light-executor.service']]
        for lane in ['heavy', 'light']:
            stack.own('container', f'{stack.name}-{lane}-job')
        self.observations = []

    def write(self, name, value):
        destination = self.root / name
        temporary = destination.with_suffix(destination.suffix + '.tmp')
        temporary.write_text(json.dumps(value, indent=2) + '\n')
        temporary.replace(destination)

    def prepare_lane_slices(self):
        # Retain production's effective cgroup policies, changing only the
        # private names. A private aggregate parent also avoids charging or
        # enforcing the test workload against a production lane's cgroup.
        prefix = self.stack.name.replace('-', '')
        self.slice_parent = prefix + '.slice'
        self.slices = {lane: prefix + '-' + lane + '.slice' for lane in ['heavy', 'light']}
        properties = ['MemoryAccounting', 'MemorySwapMax', 'CPUQuotaPerSecUSec', 'CPUWeight',
                      'IOWeight', 'IOAccounting', 'IOReadBandwidthMax', 'IOWriteBandwidthMax',
                      'IOReadIOPSMax', 'IOWriteIOPSMax']
        self.slice_policies = {}
        for key, target in [('parent', self.slice_parent), *self.slices.items()]:
            source = 'topomare-work' + ('' if key == 'parent' else '-' + key) + '.slice'
            source_text = subprocess.check_output(['systemctl', 'cat', source], text=True, timeout=15)
            assert '[Slice]' in source_text and len(source_text) < 65536
            keys = ['MemoryAccounting', 'MemoryMax', 'MemorySwapMax'] if key == 'parent' else properties
            expected = self.slice_properties(source, keys)
            if key == 'parent':
                assert int(expected['MemoryMax']) == self.profile['resources']['heavyWork']['maximumCombinedMemoryMiB'] * 1024**2
            path = Path('/run/systemd/system') / target
            assert not path.exists(), 'Never replace an existing unit file'
            assert self.slice_properties(target, ['ActiveState', 'ControlGroup', 'FragmentPath']) == {
                'ActiveState': 'inactive', 'ControlGroup': '', 'FragmentPath': ''}
            self.stack.own('systemd', target)
            sha = hashlib.sha256(source_text.encode()).hexdigest()
            self.stack.resources[-1].update(unitFile=str(path), unitFileSha256=sha)
            self.stack.record()
            with path.open('x') as output:
                output.write(source_text)
            self.slice_policies[key] = {'source': source, 'unit': target, 'sourceSha256': sha,
                                        'properties': expected}
        subprocess.run(['systemctl', 'daemon-reload'], check=True, timeout=30)
        (self.stack.root / 'native-lane-policy.json').write_text(json.dumps(self.slice_policies, indent=2) + '\n')

    @staticmethod
    def slice_properties(unit, names):
        return {name: subprocess.check_output(['systemctl', 'show', '--property=' + name,
                                              '--value', unit], text=True, timeout=15).strip()
                for name in names}

    def fault(self, **values):
        current = json.loads((self.root / 'faults.json').read_text())
        current.update(values)
        self.write('faults.json', current)
        with (self.stack.root/'scenario-events.jsonl').open('a') as output:
            output.write(json.dumps({'at':time.time(),'faultChanges':values})+'\n')

    def make_compose(self):
        s = self.stack
        # Use the actual scratch limits: a writable container layer hid the
        # live PDF assembler's tmpfs exhaustion in retained-PDF qualification.
        command = ['docker', 'compose', '--project-name', s.name + '-config',
                   '--env-file', str(self.source / 'ops/production/.env.example')]
        for filename in ['compose.yaml', 'compose.heavy.yaml', 'compose.agent-sandbox.yaml']:
            command += ['--file', str(self.source / 'ops/production' / filename)]
        production = json.loads(subprocess.check_output(
            [*command, '--profile', 'heavy', 'config', '--format', 'json'], text=True, timeout=60))['services']
        mounts = [f'{self.source / relative}:/app/{relative}:ro' for relative in
                  ['workers/ingestion', 'workers/web_capture', 'ops', 'scripts', 'tests/e2e', 'apps/api/src']]
        mounts += [f'{s.scratch / "evidence"}:/evidence', f'{s.scratch / "broker"}:/run/agent-broker',
                   f'{s.scratch / "test-only-secrets"}:/run/secrets:ro']
        runtime_secret = s.scratch / 'test-only-secrets/runtime-database-url'
        runtime_secret.write_text('postgresql://climbing_runtime@db/climbing_guide_ingest')
        runtime_secret.chmod(0o444)
        api_secret = s.scratch / 'test-only-secrets/api-database-url'
        api_secret.write_text('postgresql://climbing_api@db/climbing_guide_ingest')
        os.chown(api_secret,62005,62005)
        api_secret.chmod(0o400)
        base = {'restart': 'no', 'entrypoint': ['/bin/sh', '-euc'], 'profiles': ['heavy'],
                'security_opt': ['no-new-privileges:true'], 'pids_limit': 256, 'cpus': 1,
                'volumes': mounts, 'networks': ['stack'], 'user': '62005:62005',
                'environment': {**s.base_env, 'TOPOMARE_WORK_CLASS': 'background',
                    'OMP_NUM_THREADS': '1', 'OPENBLAS_NUM_THREADS': '1', 'MKL_NUM_THREADS': '1'}}
        services = {}
        lanes = {job['service']: job['lane'] for job in self.profile['resources']['heavyWork']['jobs'].values()}
        def add(name, image, command, memory=1536, user='0:0'):
            services[name] = {**base, 'image': image, 'user': user,
                              'mem_limit': f'{memory}m', 'memswap_limit': f'{memory}m',
                              'cgroup_parent': self.slices[lanes[name]],
                              'command': [command]}
        prefix = 'export DATABASE_URL="$$(cat /run/secrets/runtime-database-url)"; exec '
        add('ingestion-worker', s.args.worker_image, prefix + 'rockingest-worker', 1536, '62005:62005')
        # Compose resolves same-file extends before merging the native heavy
        # overlay, so provide the base services just as production does.
        for name in ['source-preparation-worker','web-extraction-worker','evidence-worker']:
            add(name,s.args.worker_image,prefix+'rockingest-worker',
                1536 if name=='source-preparation-worker' else 768,'62005:62005')
        add('web-capture', s.args.capture_image, prefix + 'rockingest-web-capture-worker', 768, '62005:62005')
        services['web-capture']['networks'] = ['capture']
        services['web-capture']['environment'] = {**base['environment'],
            'PYTHONPATH': '/app/workers/web_capture/src:/app/workers/ingestion/src'}
        for name, module in [('codex-runtime-review', 'codex_review auto --run-once'),
                             ('codex-topo-records', 'topo_record_jobs once'),
                             ('agent-connection-check', 'agent_broker check-quantum'), ('auto-patch', 'auto_patch')]:
            add(name, s.args.automation_image, prefix + '/app/.venv/bin/python -m climbing_ingest_worker.' + module)
        add('codex-candidate-review', s.args.automation_image,
            prefix + 'node apps/api/dist/run-codex-candidate-automation.js')
        add('terrain-detector-worker', s.args.tests_image,
            'exec node /app/tests/e2e/competing_work.mjs', 1024)
        for name in ['ingestion-worker', 'source-preparation-worker', 'web-extraction-worker', 'evidence-worker']:
            scratch = production[name].get('tmpfs')
            if not scratch:
                raise ValueError('Native worker scratch constraints are missing: ' + name)
            services[name]['tmpfs'] = scratch
        self.write('compose.json', {'services': services, 'networks': {
            'stack': {'external': True, 'name': s.name},
            'capture': {'external': True, 'name': s.name + '-capture-net'}}})

    def start(self):
        (self.root / 'stop').unlink(missing_ok=True)
        # The retained corpus has separately bounded preparation, extraction
        # and presentation waits. Keep its orchestrator alive for that total;
        # worker deadlines and progress/starvation limits remain unchanged.
        runtime = 32400 if self.stack.args.scenario == 'retained-pdfs' else 10800
        subprocess.run(['systemd-run', '--quiet', '--collect', '--unit=' + self.units[0],
                        '--property=RuntimeMaxSec=' + str(runtime), '--property=TimeoutStopSec=30',
                        '/usr/bin/node', str(self.driver), str(self.config_file), 'loop'], check=True)

    def stop(self):
        (self.root / 'stop').touch()
        stopped = subprocess.run(['systemctl', 'stop', self.units[0]], capture_output=True, text=True)
        if stopped.returncode:
            state = subprocess.run(['systemctl', 'is-active', self.units[0]], capture_output=True, text=True)
            if state.stdout.strip() not in ['inactive', 'failed', 'unknown', '']:
                raise RuntimeError('Could not stop the isolated scheduler: ' + stopped.stderr)

    def probe(self):
        failed = self.root / 'scheduler-failed.json'
        if failed.exists():
            raise RuntimeError(failed.read_text())
        self.observe_lane_accounting()
        try:
            result = self.stack.docker('exec', self.stack.name + '-api',
                'node', '/app/tests/e2e/scheduled_observation.mjs',
                capture_output=True, text=True,timeout=45)
        except subprocess.CalledProcessError as error:
            (self.stack.root/'probe-failed.log').write_text((error.stdout or '')+(error.stderr or ''))
            raise
        value = json.loads(result.stdout)
        value['observedAt'] = time.time()
        summary = self.root / 'summary/status.json'
        value['scheduler'] = json.loads(summary.read_text()) if summary.exists() else None
        admission = self.root / 'summary/scheduler-intensive.json'
        value['schedulerAdmission'] = json.loads(admission.read_text()) if admission.exists() else None
        self.observations.append(value)
        with (self.stack.root / 'scheduled-observations.jsonl').open('a') as output:
            output.write(json.dumps(value) + '\n')
        return value

    def observe_lane_accounting(self):
        for lane, unit in self.slices.items():
            if lane in self.accounted_lanes:
                continue
            name = f'{self.stack.name}-{lane}-job'
            result = subprocess.run(['docker', 'inspect', name], capture_output=True, text=True, timeout=15)
            if result.returncode:
                continue
            container = json.loads(result.stdout)[0]
            if not container['State']['Running'] or not container['State']['Pid']:
                continue
            assert container['Config']['Labels'].get('rockingest.qualification') == self.stack.name
            assert container['HostConfig']['CgroupParent'] == unit, 'Worker is outside the measured lane slice'
            try:
                membership = Path(f"/proc/{container['State']['Pid']}/cgroup").read_text()
            except FileNotFoundError:
                continue  # The bounded worker finished between observations.
            assert f'/{unit}/' in membership, 'Kernel worker cgroup disagrees with the lane accounting'
            for key in ['parent', lane]:
                policy = self.slice_policies[key]
                assert self.slice_properties(policy['unit'], policy['properties']) == policy['properties'], \
                    'Private lane limits differ from the native host policy'
            memory = subprocess.check_output(['systemctl', 'show', '--property=MemoryCurrent',
                                              '--value', unit], text=True, timeout=15).strip()
            if not memory.isdigit() or int(memory) == 0:
                continue
            self.accounted_lanes[lane] = {'slice': unit, 'container': name,
                'parentSlice': self.slice_parent, 'nativePolicyMatched': True,
                'containerId': container['Id'], 'memoryCurrentBytes': int(memory), 'observedAt': time.time()}
            (self.stack.root / 'native-lane-accounting.json').write_text(
                json.dumps(self.accounted_lanes, indent=2) + '\n')
            self.stack.passed('native-lane-accounting-' + lane, **self.accounted_lanes[lane])

    def receipts(self):
        return [json.loads(file.read_text()) for file in sorted((self.root / 'results').glob('*.json'))]

    def retain(self):
        for name in ['scheduler.jsonl', 'profile.json', 'fairness.json']:
            source = self.root / name
            if source.exists():
                (self.stack.root / ('native-' + name)).write_bytes(source.read_bytes())
        (self.stack.root / 'native-executions.json').write_text(json.dumps(self.receipts(), indent=2) + '\n')
