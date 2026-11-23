"""The timer admits a cleanup only on a fresh public pressure observation."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from rockingest_engine import climb_topos, topo_repair


NOW = 1760000000
OBSERVED = '2025-10-09T08:53:20.000Z'
STALE = '2025-10-09T08:52:29.000Z'
CALM = lambda: (0.5, 0, 0)


def summary(*, observed=OBSERVED, guard_observed=OBSERVED, io=0.4, streak=0, emergency=False, starving=False, throttled=False):
    return {'schemaVersion': 'topomare.background-throttle.v1', 'observedAt': observed,
            'starving': starving, 'throttled': throttled, 'signals': {'protectedIo': io, 'pressureGuard': {
                'observedAt': guard_observed, 'consecutiveIoSamples': streak, 'emergencyMode': emergency}}}


class TheHostGate(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.state = Path(directory) / 'background-throttle.json'

    def read(self, load=CALM):
        return climb_topos.host_busy(load=load, state_path=self.state, now=NOW)

    def write(self, value):
        self.state.write_text(json.dumps(value))

    def test_load_limit_stops_even_when_the_guard_is_quiet(self):
        self.write(summary())
        self.assertIn('load', self.read(lambda: (topo_repair.WORK_LOAD_LIMIT, 0, 0)))
        self.assertIsNone(self.read(lambda: (topo_repair.WORK_LOAD_LIMIT - 0.1, 0, 0)))

    def test_high_io_a_streak_or_an_emergency_stops(self):
        for change in ({'io': 5.0}, {'streak': 1}, {'emergency': True}):
            with self.subTest(change=change):
                self.write(summary(**change))
                self.assertIn('io', self.read())
        for change in ({'starving': True}, {'throttled': True}):
            with self.subTest(change=change):
                self.write(summary(**change))
                self.assertIn('held', self.read())

    def test_old_missing_malformed_or_stale_summary_is_not_permission(self):
        self.assertIn('unavailable', self.read())
        self.state.write_text('{not json')
        self.assertIn('unavailable', self.read())
        old = summary()
        del old['signals']['pressureGuard']
        for state in (old, summary(observed=STALE), summary(guard_observed=STALE),
                      summary(observed='2025-10-09T08:53:20'), summary(streak=False),
                      summary(io='0.4'), summary(emergency='false'), []):
            with self.subTest(state=state):
                self.write(state)
                self.assertIn('pressure', self.read())

    def test_each_admission_sees_the_new_file_after_atomic_replacement(self):
        self.write(summary())
        with self.state.open() as old:
            replacement = self.state.with_suffix('.next')
            replacement.write_text(json.dumps(summary(emergency=True)))
            replacement.replace(self.state)
            self.assertFalse(json.load(old)['signals']['pressureGuard']['emergencyMode'])
            self.assertIn('emergency True', self.read())

    def test_pressure_change_finishes_the_admitted_cleanup_then_stops(self):
        self.write(summary())
        unit = {'id': 'one', 'version_id': 'version', 'input_key': 'photo', 'input': {'imageBlob': 'source'}}
        result = {'imageBlob': 'clean', 'maskOutcome': 'CLEANED'}
        db = MagicMock()

        def execute(sql, *_):
            if 'pg_try_advisory_lock' in sql:
                db.fetchone.return_value = {'held': True}
            elif 'SELECT paused' in sql:
                db.fetchone.return_value = {'paused': False}
            elif 'SELECT u.* FROM units' in sql:
                db.fetchone.return_value = unit
            return db

        def cleanup(_input, _model, checkpoint):
            replacement = self.state.with_suffix('.next')
            replacement.write_text(json.dumps(summary(emergency=True)))
            replacement.replace(self.state)
            checkpoint()
            return result

        db.execute.side_effect = execute
        gate = climb_topos.host_busy
        with patch.object(climb_topos, 'connect') as connect, \
                patch.object(climb_topos, 'host_busy', side_effect=lambda **_: gate(load=CALM, state_path=self.state, now=NOW)), \
                patch.object(climb_topos, 'clean', side_effect=cleanup) as clean, \
                patch('rockingest_engine.climb_work_order.preparation', return_value=unit), \
                patch('rockingest_engine.climb_work_order.record_admission') as admit, \
                patch('rockingest_engine.climb_topo_review.input_for', return_value={}), \
                patch.object(climb_topos, 'add_unit') as add, patch.object(climb_topos, 'enqueue') as enqueue, \
                patch.dict(os.environ, {'TOPO_REPAIR_MODEL': 'fixture'}), patch('builtins.print'):
            connect.return_value.__enter__.return_value = db
            topo_repair.work()
        clean.assert_called_once()
        admit.assert_called_once_with(db, unit)
        add.assert_called_once_with(db, 'version', 'climb_topo_verify', 'photo', {})
        enqueue.assert_called_once()
        sqls = [call.args[0] for call in db.execute.call_args_list]
        self.assertEqual(sum('SELECT u.* FROM units' in sql for sql in sqls), 1)
        self.assertEqual(sum('UPDATE units SET receipt' in sql for sql in sqls), 1)


class TimerLauncher(unittest.TestCase):
    def test_launcher_mounts_the_public_directory_and_passes_the_configurable_limit(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        docker = directory / 'docker'
        docker.write_text('''#!/bin/sh
case "$1" in
  exec) printf '%s\n' f ;;
  inspect) printf '%s\n' pinned-engine-image ;;
  run) printf '%s\n' "$@" ;;
  *) exit 1 ;;
esac
''')
        docker.chmod(0o700)
        launcher = Path(__file__).resolve().parents[2] / 'ops' / 'engine' / 'topo-repair-run.sh'
        env = dict(os.environ, PATH=str(directory) + os.pathsep + os.environ['PATH'])
        env.pop('TOPO_REPAIR_MAX_LOAD', None)
        for limit in ('3.5', '2.9'):
            if limit == '2.9':
                env['TOPO_REPAIR_MAX_LOAD'] = limit
            args = subprocess.run(['sh', str(launcher)], env=env, capture_output=True, text=True,
                                  check=True, timeout=5).stdout.splitlines()
            self.assertIn(f'TOPO_REPAIR_MAX_LOAD={limit}', args)
            self.assertIn('type=bind,src=/run/topomare/workload-summary,dst=/run/topomare/workload-summary,readonly', args)
            self.assertFalse(any('/run/topomare/pressure-state.json' in arg for arg in args))
            self.assertEqual(args[-4:], ['pinned-engine-image', '-m', 'rockingest_engine.topo_repair', 'work'])


if __name__ == '__main__':
    unittest.main()
