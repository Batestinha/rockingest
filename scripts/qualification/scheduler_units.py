"""Private native units, with an explicit proof of any candidate timer change."""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import time

UNIT_DIRECTORY = Path('/run/systemd/system')
SERVICE_PROPERTIES = ['Type', 'User', 'Group', 'OOMScoreAdjust', 'NoNewPrivileges',
                      'PrivateTmp', 'ProtectHome', 'ProtectSystem', 'TimeoutStartUSec']
TIMER_PROPERTIES = ['AccuracyUSec', 'RandomizedDelayUSec', 'Persistent']
CONDITION = 'ExecCondition=/usr/bin/systemctl --quiet is-active topomare-heavy-work.timer'


def service_candidate_changes(installed, candidate):
    settings = lambda text: [line.strip() for line in text.splitlines()
                             if line.strip() and not line.lstrip().startswith('#')]
    native, proposed = settings(installed), settings(candidate)
    assert proposed.count(CONDITION) == 1, 'Completion wake-ups must respect a stopped timer'
    revised, changes = list(native), []
    if CONDITION not in revised:
        assert not any(line.startswith('ExecCondition=') for line in revised)
        starts = [i for i, line in enumerate(revised) if line.startswith('ExecStart=')]
        assert len(starts) == 1
        revised.insert(starts[0], CONDITION)
        changes.append('+' + CONDITION)
    assert revised == proposed, 'Candidate changes unrelated native service policy'
    return changes


def condition_command(text):
    commands = re.findall(r'argv\[\]=([^;]+);', text)
    assert len(commands) == 1, 'Expected exactly one scheduler admission condition'
    return commands[0].strip()


def replace_setting(text, key, value):
    lines = text.splitlines()
    matches = [i for i, line in enumerate(lines) if line.startswith(key + '=')]
    if len(matches) != 1:
        raise ValueError('Expected one native unit setting: ' + key)
    lines[matches[0]] = key + '=' + value
    return '\n'.join(lines) + '\n'


def timer_intervals(text):
    result = dict((key, value.strip()) for key, value in
                  re.findall(r'(On\w+USec)=([^;]+);', text))
    if 'OnUnitInactiveUSec' not in result:
        raise ValueError('Native scheduler must declare its inactivity interval')
    return result


def timer_candidate_changes(installed, candidate):
    def settings(text):
        return [line.strip() for line in text.splitlines()
                if line.strip() and not line.lstrip().startswith('#')]
    native, proposed = settings(installed), settings(candidate)
    activation = 'OnActiveSec=1s'
    assert proposed.count(activation) == 1, 'Candidate timer must rearm on activation'
    assert proposed.count('OnUnitInactiveSec=15s') == 1, 'Candidate must use the deployed 15-second policy'
    # These are explicit production changes, copied from the versioned Platform
    # renderer and verified again on the actual units. Never accelerate only
    # the qualification timer or relax unrelated sandbox/pressure settings.
    revised, changes = list(native), []
    for old, new in [('OnBootSec=2min', activation), ('OnUnitInactiveSec=1min', 'OnUnitInactiveSec=15s')]:
        if old in revised:
            assert revised.count(old) == 1 and new not in revised
            revised[revised.index(old)] = new
            changes.extend(['-' + old, '+' + new])
    assert revised == proposed, 'Candidate changes unrelated native timer policy'
    return changes


def unit_argument(value):
    value = str(value)
    if any(c in value for c in '\n\r\0%$'):
        raise ValueError('Unsupported unit argument: control character or systemd expansion')
    return json.dumps(value, ensure_ascii=False)


class SchedulerUnits:
    def __init__(self, stack, root, driver, config):
        self.stack, self.root = stack, root
        self.service = stack.name + '-scheduler.service'
        self.timer = stack.name + '-scheduler.timer'
        self.started = False
        self.proved = False
        self.starts = []
        self.stops = []
        self.proof = {}
        platform = Path(stack.args.platform_source or Path(stack.args.source) / 'platform')
        renderer = platform.resolve() / 'ops/host-portability/lib/render.mjs'
        for kind, target, properties in [('service', self.service, SERVICE_PROPERTIES),
                                          ('timer', self.timer, TIMER_PROPERTIES)]:
            native = 'topomare-heavy-work.' + kind
            original = self.command('systemctl', 'cat', native) + '\n'
            expected = self.properties(native, properties)
            export = 'heavyWorkUnit' if kind == 'service' else 'heavyWorkTimer'
            candidate = self.command('node', '--input-type=module', '-e',
                "import {pathToFileURL} from 'node:url';"
                "const {" + export + "}=await import(pathToFileURL(process.argv[1]));"
                "process.stdout.write(" + export + "());", str(renderer)) + '\n'
            if kind == 'service':
                assert expected['Type'] == 'oneshot'
                changes = service_candidate_changes(original, candidate)
                expected['conditionCommand'] = '/usr/bin/systemctl --quiet is-active ' + self.timer
                text = replace_setting(candidate, 'ExecCondition', expected['conditionCommand'])
                text = replace_setting(text, 'ExecStart', '/usr/bin/node ' + ' '.join(
                    unit_argument(arg) for arg in [driver, config, 'poll']))
                text = replace_setting(text, 'ConditionPathExists', str(config))
                text = replace_setting(text, 'ReadWritePaths', unit_argument(root))
            else:
                changes = timer_candidate_changes(original, candidate)
                text = replace_setting(candidate, 'Unit', self.service)
                expected['intervals'] = timer_intervals(self.command(
                    'systemctl', 'show', native, '--property=TimersMonotonic', '--value'))
                assert expected['intervals'].get('OnActiveUSec', '1s') == '1s'
                expected['intervals'].pop('OnBootUSec', None)
                expected['intervals']['OnActiveUSec'] = '1s'
                assert expected['intervals']['OnUnitInactiveUSec'] in ['1min', '15s']
                expected['intervals']['OnUnitInactiveUSec'] = '15s'
            path = UNIT_DIRECTORY / target
            assert not path.exists(), 'Never replace an existing unit file'
            assert self.properties(target, ['ActiveState', 'FragmentPath']) == {
                'ActiveState': 'inactive', 'FragmentPath': ''}
            stack.own('systemd', target)
            sha = hashlib.sha256(text.encode()).hexdigest()
            stack.resources[-1].update(unitFile=str(path), unitFileSha256=sha)
            stack.record()
            with path.open('x') as output:
                output.write(text)
            self.proof[kind] = {'source': native, 'unit': target,
                'sourceSha256': hashlib.sha256(original.encode()).hexdigest(),
                'unitFileSha256': sha, 'properties': expected,
                'candidateSource': str(renderer),
                'candidateSourceSha256': hashlib.sha256(renderer.read_bytes()).hexdigest(),
                'candidateUnitSha256': hashlib.sha256(candidate.encode()).hexdigest(),
                'candidateChanges': changes}
            if kind == 'timer':
                self.proof[kind].update(candidateSource=str(renderer),
                    candidateSourceSha256=hashlib.sha256(renderer.read_bytes()).hexdigest(),
                    candidateTimerSha256=hashlib.sha256(candidate.encode()).hexdigest(),
                    candidateChanges=changes)
        self.command('systemctl', 'daemon-reload')
        self.save()

    @staticmethod
    def command(*args):
        return subprocess.check_output(args, text=True, timeout=30).strip()

    @classmethod
    def properties(cls, unit, names):
        return {name: cls.command('systemctl', 'show', unit, '--property=' + name,
                                  '--value') for name in names}

    def save(self):
        (self.stack.root / 'native-scheduler-policy.json').write_text(
            json.dumps({**self.proof, 'starts': self.starts, 'stops': self.stops}, indent=2) + '\n')

    def start(self):
        self.command('systemctl', 'start', self.timer)
        self.started = True
        for kind, properties in [('service', SERVICE_PROPERTIES), ('timer', TIMER_PROPERTIES)]:
            policy = self.proof[kind]
            actual = self.properties(policy['unit'], properties)
            if kind == 'service':
                actual['conditionCommand'] = condition_command(self.command('systemctl', 'show',
                    self.service, '--property=ExecCondition', '--value'))
            else:
                actual['intervals'] = timer_intervals(self.command('systemctl', 'show',
                    self.timer, '--property=TimersMonotonic', '--value'))
                assert self.command('systemctl', 'show', self.timer, '--property=Unit',
                                    '--value') == self.service
            assert actual == policy['properties'], 'Private scheduler differs from native candidate policy'
        assert self.command('systemctl', 'is-active', self.timer) == 'active'
        self.starts.append(time.time())
        self.save()
        if not self.proved:
            self.stack.passed('native-scheduler-timer', candidatePolicyMatched=True,
                              nativePolicyMatched=not any(self.proof[k]['candidateChanges'] for k in ['service','timer']),
                              service=self.proof['service'], timer=self.proof['timer'])
            self.proved = True

    def check(self):
        if self.started:
            assert self.command('systemctl', 'is-active', self.timer) == 'active'
            state = self.command('systemctl', 'show', self.service,
                                 '--property=ActiveState', '--value')
            if state == 'failed':
                raise RuntimeError('The private native scheduler service failed')

    def stop(self):
        # Stop the producer before its service; retain files for restart tests.
        for unit in [self.timer, self.service]:
            before = self.termination_status() if unit == self.service else None
            stopped = subprocess.run(['systemctl', 'stop', unit], capture_output=True, text=True)
            if stopped.returncode:
                state = subprocess.run(['systemctl', 'is-active', unit], capture_output=True, text=True)
                if state.stdout.strip() not in ['inactive', 'failed', 'unknown', '']:
                    raise RuntimeError('Could not stop the isolated scheduler: ' + stopped.stderr)
            if before is not None:
                after = self.termination_status()
                # A oneshot stopped during its tick retains Result=signal until
                # the next invocation. A restarted timer has not necessarily
                # fired when check() first observes that stale result. Only
                # acknowledge SIGTERM of the invocation we deliberately stopped;
                # an earlier failure or any other exit must remain visible.
                expected = (before['ActiveState'] in ['active', 'activating']
                    and bool(before['InvocationID'])
                    and after['InvocationID'] == before['InvocationID']
                    and after['ActiveState'] == 'failed' and after['Result'] == 'signal'
                    and after['ExecMainCode'] == '2' and after['ExecMainStatus'] == '15')
                self.stops.append({'at': time.time(), 'before': before, 'after': after,
                                   'expectedTermination': expected})
                self.save()
                if expected:
                    self.command('systemctl', 'reset-failed', self.service)
        self.started = False

    def termination_status(self):
        # Read one atomic systemd property snapshot, not separate racing calls.
        names = ['ActiveState', 'Result', 'ExecMainCode', 'ExecMainStatus', 'InvocationID']
        result = dict(line.split('=', 1) for line in self.command('systemctl', 'show',
            self.service, '--property=' + ','.join(names)).splitlines())
        assert set(result) == set(names), 'Incomplete scheduler termination status'
        return result
