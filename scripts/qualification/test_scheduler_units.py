"""Native cadence, sandbox identity and ownership boundaries for qualification."""
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from scheduler_units import (SchedulerUnits, replace_setting, service_candidate_changes,
                            timer_candidate_changes, timer_intervals, unit_argument, CONDITION)

SERVICE = '''[Unit]
ConditionPathExists=/etc/topomare/enabled-release-set.json
[Service]
Type=oneshot
ExecStart=/usr/local/libexec/topomare-work-scheduler --profile /etc/topomare/host-profile.json
ReadWritePaths=/var/lib/topomare/heavy-work /run/topomare
NoNewPrivileges=true
ProtectSystem=strict
'''
TIMER = '''[Timer]
OnBootSec=2min
OnUnitInactiveSec=1min
AccuracySec=2s
Persistent=true
Unit=topomare-heavy-work.service
'''
NATIVE = {'Type': 'oneshot', 'User': 'root', 'Group': 'root', 'OOMScoreAdjust': '900',
          'NoNewPrivileges': 'yes', 'PrivateTmp': 'yes', 'ProtectHome': 'yes',
          'ProtectSystem': 'strict', 'TimeoutStartUSec': '1min 30s', 'AccuracyUSec': '2s',
          'RandomizedDelayUSec': '0', 'Persistent': 'yes'}
INTERVALS = '{ OnUnitInactiveUSec=1min ; next_elapse=10min }\n{ OnBootUSec=2min ; next_elapse=2min }'
CANDIDATE = TIMER.replace('OnBootSec=2min', 'OnActiveSec=1s').replace('1min', '15s')
SERVICE_CANDIDATE = SERVICE.replace('ExecStart=', CONDITION + '\nExecStart=')
CANDIDATE_INTERVALS = INTERVALS.replace('OnBootUSec=2min', 'OnActiveUSec=1s').replace('1min', '15s')


class SchedulerUnitTests(unittest.TestCase):
    def fixture(self, root):
        unit_dir = root / 'units'; unit_dir.mkdir()
        events = []
        stack = SimpleNamespace(name='rockingest-e2e-abc123abc123', root=root, resources=[], checks=[])
        stack.args = SimpleNamespace(platform_source=str(root), source=str(root))
        renderer = root / 'ops/host-portability/lib/render.mjs'
        renderer.parent.mkdir(parents=True); renderer.write_text('versioned renderer fixture')
        def own(kind, name):
            self.assertFalse((unit_dir / name).exists())
            stack.resources.append({'kind': kind, 'name': name, 'removed': False})
            return name
        stack.own = own
        stack.record = lambda: events.append('record')
        stack.passed = lambda name, **proof: stack.checks.append({'name': name, **proof})
        changed = {}
        def command(*args):
            events.append(args)
            if args[0] == 'node':
                return (SERVICE_CANDIDATE if 'heavyWorkUnit' in args[3] else CANDIDATE).rstrip()
            if args[:2] == ('systemctl', 'cat'):
                return SERVICE if args[2].endswith('.service') else TIMER
            if args[:2] == ('systemctl', 'show'):
                unit = args[2]; key = args[3].removeprefix('--property=')
                if key == 'ActiveState': return 'inactive'
                if key == 'FragmentPath': return ''
                if key == 'Unit': return stack.name + '-scheduler.service'
                if key == 'ExecCondition':
                    return '{ argv[]=' + changed.get('conditionCommand',
                        '/usr/bin/systemctl --quiet is-active ' + stack.name + '-scheduler.timer') + ' ; }'
                if key == 'TimersMonotonic':
                    return changed.get('intervals', CANDIDATE_INTERVALS) if unit.startswith(stack.name) else INTERVALS
                return changed.get(key, NATIVE[key]) if unit.startswith(stack.name) else NATIVE[key]
            if args[:2] == ('systemctl', 'is-active'): return 'active'
            return ''
        return stack, unit_dir, command, changed, events

    def test_native_policy_is_copied_and_verified_and_restart_keeps_one_required_proof(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); stack, units, command, changed, events = self.fixture(root)
            with patch('scheduler_units.UNIT_DIRECTORY', units), patch.object(SchedulerUnits, 'command', side_effect=command):
                controller = SchedulerUnits(stack, root / 'work', root / 'driver.mjs', root / 'config.json')
                self.assertEqual(len(stack.resources), 2)
                self.assertIn('OnUnitInactiveSec=15s', (units / controller.timer).read_text())
                self.assertIn('OnActiveSec=1s', (units / controller.timer).read_text())
                text = (units / controller.service).read_text()
                self.assertIn('NoNewPrivileges=true', text)
                self.assertIn('ProtectSystem=strict', text)
                self.assertIn('"poll"', text)
                self.assertIn('ExecCondition=/usr/bin/systemctl --quiet is-active ' + controller.timer, text)
                self.assertNotIn('/etc/topomare/host-profile.json', text)
                controller.start(); controller.start()
                self.assertEqual([p['name'] for p in stack.checks], ['native-scheduler-timer'])
                proof = json.loads((root / 'native-scheduler-policy.json').read_text())
                self.assertEqual(len(proof['starts']), 2)
                self.assertEqual(proof['timer']['properties']['intervals'],
                                 {'OnUnitInactiveUSec': '15s', 'OnActiveUSec': '1s'})
                self.assertEqual(proof['timer']['candidateChanges'], ['-OnBootSec=2min', '+OnActiveSec=1s', '-OnUnitInactiveSec=1min', '+OnUnitInactiveSec=15s'])
                self.assertFalse(stack.checks[0]['nativePolicyMatched'])
                self.assertTrue(stack.checks[0]['candidatePolicyMatched'])

    def test_candidate_must_bind_both_explicit_production_timer_changes(self):
        self.assertEqual(timer_candidate_changes(TIMER, CANDIDATE), ['-OnBootSec=2min', '+OnActiveSec=1s', '-OnUnitInactiveSec=1min', '+OnUnitInactiveSec=15s'])
        self.assertEqual(timer_candidate_changes(CANDIDATE, CANDIDATE), [])
        activated = TIMER.replace('OnBootSec=2min', 'OnActiveSec=1s')
        self.assertEqual(timer_candidate_changes(activated, CANDIDATE),
                         ['-OnUnitInactiveSec=1min', '+OnUnitInactiveSec=15s'])
        for candidate in [TIMER, CANDIDATE.replace('15s', '2s'), CANDIDATE + 'OnActiveSec=1s\n', CANDIDATE + 'OnBootSec=2min\n']:
            with self.assertRaises(AssertionError): timer_candidate_changes(TIMER, candidate)

    def test_accelerated_timer_or_relaxed_service_cannot_pass(self):
        for alteration in [{'intervals': INTERVALS.replace('1min', '2s')}, {'NoNewPrivileges': 'no'},
                           {'conditionCommand': '/usr/bin/true'}]:
            with self.subTest(alteration=alteration), tempfile.TemporaryDirectory() as temp:
                root = Path(temp); stack, units, command, changed, events = self.fixture(root)
                with patch('scheduler_units.UNIT_DIRECTORY', units), patch.object(SchedulerUnits, 'command', side_effect=command):
                    controller = SchedulerUnits(stack, root, root / 'driver.mjs', root / 'config.json')
                    changed.update(alteration)
                    with self.assertRaisesRegex(AssertionError, 'differs from native'):
                        controller.start()
                    self.assertEqual(stack.checks, [])

    def test_candidate_service_preserves_sandbox_and_requires_a_timer_guard(self):
        self.assertEqual(service_candidate_changes(SERVICE, SERVICE_CANDIDATE), ['+' + CONDITION])
        self.assertEqual(service_candidate_changes(SERVICE_CANDIDATE, SERVICE_CANDIDATE), [])
        for candidate in [SERVICE, SERVICE_CANDIDATE.replace('is-active', 'start'),
                          SERVICE_CANDIDATE.replace('ProtectSystem=strict', 'ProtectSystem=false'),
                          SERVICE_CANDIDATE + CONDITION + '\n']:
            with self.assertRaises(AssertionError): service_candidate_changes(SERVICE, candidate)

    def test_existing_unit_is_preserved_without_claiming_ownership(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); stack, units, command, changed, events = self.fixture(root)
            existing = units / (stack.name + '-scheduler.service'); existing.write_text('another owner')
            with patch('scheduler_units.UNIT_DIRECTORY', units), patch.object(SchedulerUnits, 'command', side_effect=command):
                with self.assertRaisesRegex(AssertionError, 'existing unit'):
                    SchedulerUnits(stack, root, root / 'driver.mjs', root / 'config.json')
            self.assertEqual(stack.resources, [])
            self.assertEqual(existing.read_text(), 'another owner')

    def test_timer_stops_before_service(self):
        controller = SchedulerUnits.__new__(SchedulerUnits)
        controller.timer = 'private.timer'; controller.service = 'private.service'; controller.started = True
        controller.stops = []
        inactive = {'ActiveState': 'inactive', 'Result': 'success', 'ExecMainCode': '1',
                    'ExecMainStatus': '0', 'InvocationID': ''}
        with patch('scheduler_units.subprocess.run', return_value=SimpleNamespace(returncode=0)) as run, \
             patch.object(controller, 'termination_status', return_value=inactive), \
             patch.object(controller, 'save'), patch.object(controller, 'command') as command:
            controller.stop()
            command.assert_not_called()
        self.assertEqual([call.args[0] for call in run.call_args_list],
                         [['systemctl', 'stop', 'private.timer'], ['systemctl', 'stop', 'private.service']])
        self.assertFalse(controller.started)

    def test_only_deliberately_terminated_live_invocation_is_acknowledged(self):
        live = {'ActiveState': 'activating', 'Result': 'success', 'ExecMainCode': '0',
                'ExecMainStatus': '0', 'InvocationID': 'same-invocation'}
        terminated = {**live, 'ActiveState': 'failed', 'Result': 'signal',
                      'ExecMainCode': '2', 'ExecMainStatus': '15'}
        cases = [('deliberate SIGTERM', live, terminated, True),
                 ('already failed', terminated, terminated, False),
                 ('different invocation', live, {**terminated, 'InvocationID': 'other'}, False),
                 ('no invocation', {**live, 'InvocationID': ''}, {**terminated, 'InvocationID': ''}, False),
                 ('SIGKILL', live, {**terminated, 'ExecMainStatus': '9'}, False),
                 ('real exit', live, {**terminated, 'Result': 'exit-code', 'ExecMainCode': '1', 'ExecMainStatus': '1'}, False),
                 ('timeout', live, {**terminated, 'Result': 'timeout'}, False)]
        for name, before, after, expected in cases:
            with self.subTest(name=name):
                controller = SchedulerUnits.__new__(SchedulerUnits)
                controller.timer = 'private.timer'; controller.service = 'private.service'
                controller.started = True; controller.stops = []
                with patch('scheduler_units.subprocess.run', return_value=SimpleNamespace(returncode=0)), \
                     patch.object(controller, 'termination_status', side_effect=[before, after]), \
                     patch.object(controller, 'save'), patch.object(controller, 'command') as command:
                    controller.stop()
                    self.assertEqual(controller.stops[0]['expectedTermination'], expected)
                    self.assertEqual(controller.stops[0]['after'], after)
                    if expected:
                        command.assert_called_once_with('systemctl', 'reset-failed', 'private.service')
                    else:
                        command.assert_not_called()

    def test_check_still_rejects_a_fresh_service_failure(self):
        controller = SchedulerUnits.__new__(SchedulerUnits)
        controller.timer = 'private.timer'; controller.service = 'private.service'; controller.started = True
        with patch.object(controller, 'command', side_effect=['active', 'failed']):
            with self.assertRaisesRegex(RuntimeError, 'scheduler service failed'):
                controller.check()

    def test_ambiguous_native_commands_and_unit_expansions_fail_closed(self):
        with self.assertRaises(ValueError): replace_setting(SERVICE + 'ExecStart=/other\n', 'ExecStart', '/safe')
        with self.assertRaises(ValueError): timer_intervals('{ OnBootUSec=2min ; next_elapse=2min }')
        for value in ['/tmp/a\nExecStart=/other', '/tmp/%n', '/tmp/$NAME']:
            with self.assertRaises(ValueError): unit_argument(value)
        self.assertEqual(unit_argument('/tmp/space here'), '"/tmp/space here"')


if __name__ == '__main__': unittest.main()
