import copy
import importlib.util
import json
import subprocess
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('direct_release', Path(__file__).with_name('deploy.py'))
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)


class ReloadHealthTest(unittest.TestCase):
    @contextmanager
    def runtime(self, snapshots=None, *, failures=1, engine=True):
        services = tuple(deploy.ENGINE_SERVICE_IMAGES)
        healthy = [{
            'id': f'id-{service}', 'image': f'image-{key}', 'status': 'running', 'health': 'healthy',
            'labels': {'com.docker.compose.project': 'rockingest',
                       'com.docker.compose.service': service,
                       'com.docker.compose.config-hash': f'hash-{service}'},
        } for service, key in deploy.ENGINE_SERVICE_IMAGES.items()]
        environment = {key: f'ref-{key}' for key in deploy.ENGINE_SERVICE_IMAGES.values()}
        if not engine:
            environment.pop('ROCKINGEST_ENGINE_IMAGE')
        clock = [0]
        calls = []
        reloads = []
        snapshots = iter(snapshots or [healthy])

        def run(*args, **kwargs):
            calls.append(args)
            if args == ('systemctl', 'reload', 'topomare-rockingest.service'):
                reloads.append(args)
                if len(reloads) <= failures:
                    raise subprocess.CalledProcessError(1, args)
                return
            self.assertGreater(kwargs['timeout'], 0)
            self.assertLessEqual(kwargs['timeout'], 15)
            if args[:3] == ('docker', 'image', 'inspect'):
                self.assertEqual(args[3:-2], tuple(environment[key] for key in deploy.ENGINE_SERVICE_IMAGES.values()))
                return '\n'.join(row['image'] for row in healthy)
            if args[:2] == ('docker', 'inspect'):
                self.assertEqual(args[2:-2], tuple(f'rockingest-{service}-1' for service in services))
                snapshot = next(snapshots)
                if isinstance(snapshot, Exception):
                    raise snapshot
                return '\n'.join(json.dumps(row) for row in snapshot)
            self.fail(f'unexpected mutating command: {args}')

        def sleep(seconds):
            self.assertLessEqual(seconds, 30)
            clock[0] += seconds

        with patch.object(deploy, 'read_env', return_value=environment), \
                patch.object(deploy, 'compose', return_value='\n'.join(f'{s} hash-{s}' for s in services)) as compose, \
                patch.object(deploy, 'run', side_effect=run), \
                patch.object(deploy.time, 'monotonic', side_effect=lambda: clock[0]), \
                patch.object(deploy.time, 'sleep', side_effect=sleep) as sleeper:
            yield healthy, reloads, calls, compose, sleeper

    def snapshot(self, **changes):
        with self.runtime() as (healthy, *_):
            rows = copy.deepcopy(healthy)
        rows[tuple(deploy.ENGINE_SERVICE_IMAGES).index('api')].update(changes)
        return rows

    def test_successful_reload_needs_no_recovery_checks(self):
        with self.runtime(failures=0) as (_, reloads, calls, compose, sleeper):
            deploy.reload_services()
            self.assertEqual(len(calls), 1)
            compose.assert_not_called()
            sleeper.assert_not_called()

    def test_api_recovers_on_its_existing_health_schedule_without_restart(self):
        stale = self.snapshot(health='unhealthy')
        healthy = self.snapshot()
        with self.runtime([stale, stale, healthy]) as (_, reloads, calls, compose, sleeper):
            deploy.reload_services()
            self.assertEqual(len(reloads), 2)
            self.assertEqual([c.args for c in sleeper.call_args_list], [(30,), (30,)])
            self.assertEqual(sum(c[:2] == ('docker', 'inspect') for c in calls), 3)
            self.assertEqual(compose.call_args.args[:4], ('--profile', 'core', 'config', '--hash'))

    def test_legacy_reload_failure_is_not_retried(self):
        with self.runtime(engine=False) as (_, reloads, calls, compose, sleeper):
            with self.assertRaises(subprocess.CalledProcessError):
                deploy.reload_services()
            self.assertEqual(len(calls), 1)
            compose.assert_not_called()

    def test_second_reload_failure_propagates_without_another_retry(self):
        with self.runtime(failures=2) as (_, reloads, *_):
            with self.assertRaises(subprocess.CalledProcessError):
                deploy.reload_services()
            self.assertEqual(len(reloads), 2)

    def test_running_services_without_healthchecks_are_allowed(self):
        rows = self.snapshot()
        for row in rows:
            if row['labels']['com.docker.compose.service'] in ('archive', 'web', 'gateway'):
                row['health'] = None
        with self.runtime([rows]) as (_, reloads, *_):
            deploy.reload_services()
            self.assertEqual(len(reloads), 2)

    def test_persistent_unhealthy_status_expires_without_reload_loop(self):
        with self.runtime([self.snapshot(health='unhealthy')] * 6) as (_, reloads, _, _, sleeper):
            with self.assertRaisesRegex(RuntimeError, 'deadline'):
                deploy.reload_services()
            self.assertEqual(len(reloads), 1)
            self.assertEqual(sum(c.args[0] for c in sleeper.call_args_list), 180)

    def test_stopped_or_wrong_release_containers_fail_immediately(self):
        bad_labels = self.snapshot()[tuple(deploy.ENGINE_SERVICE_IMAGES).index('api')]['labels'] | {'com.docker.compose.config-hash': 'previous-config'}
        for changes in ({'status': 'exited'}, {'image': 'previous-image'}, {'labels': bad_labels}):
            with self.subTest(changes=changes), self.runtime([self.snapshot(**changes)]) as (_, reloads, _, _, sleeper):
                with self.assertRaises(RuntimeError):
                    deploy.reload_services()
                self.assertEqual(len(reloads), 1)
                sleeper.assert_not_called()

    def test_replacement_during_recovery_is_not_mistaken_for_recovery(self):
        with self.runtime([self.snapshot(health='unhealthy'), self.snapshot(id='replacement')]) as (_, reloads, *_):
            with self.assertRaisesRegex(RuntimeError, 'changed during health recovery'):
                deploy.reload_services()
            self.assertEqual(len(reloads), 1)

    def test_missing_container_and_stalled_inspection_fail_closed(self):
        missing = subprocess.CalledProcessError(1, ['docker', 'inspect'])
        stalled = subprocess.TimeoutExpired(['docker', 'inspect'], 15)
        for snapshot in (self.snapshot()[:-1], missing, stalled):
            with self.subTest(snapshot=type(snapshot)), self.runtime([snapshot]) as (_, reloads, _, _, sleeper):
                with self.assertRaises((RuntimeError, subprocess.SubprocessError)):
                    deploy.reload_services()
                self.assertEqual(len(reloads), 1)
                sleeper.assert_not_called()


if __name__ == '__main__':
    unittest.main()
