"""Private host control for independently supervised guide sidecar processes."""
import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import tempfile
import time

PAUSE = 'pause'
ACTIVITY = 'activity.lock'
OPERATOR = 'operator.lock'


def pause_requested(control):
    try:
        (control / PAUSE).stat()
    except FileNotFoundError:
        return False
    return True


class Gate:
    def __init__(self, path):
        self.path = path
        if path:
            # The operator provisions this inode. Workers must never replace it.
            with (path / ACTIVITY).open('rb'):
                pass

    def paused(self):
        return bool(self.path and pause_requested(self.path))

    @contextmanager
    def permit(self):
        if not self.path:
            yield True
            return
        with (self.path / ACTIVITY).open('rb') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
            yield not self.paused()


def atomic(path, value):
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, prefix='.'+path.name+'-', delete=False) as stream:
        staged = Path(stream.name)
        try:
            json.dump(value, stream, sort_keys=True, separators=(',', ':'))
            stream.flush()
            os.replace(staged, path)
        finally:
            staged.unlink(missing_ok=True)


class Runtime:
    def __init__(self, control, status, *, mode):
        self.gate = Gate(control)
        self.status = status
        self.mode = mode
        self.started = int(time.time())
        self.last = {}
        self.value = None

    def update(self, phase, *, active=False, completed=None, result=None):
        if not self.status:
            return
        if result is not None:
            safe = result if isinstance(result,str) and re.fullmatch(r'[a-z0-9_]{1,120}',result) else 'result_unavailable'
            self.last = {**self.last, completed: {'result': safe, 'at': int(time.time())}}
        value = {'mode': self.mode, 'startedAt': self.started, 'phase': phase,
                 'active': active, 'last': self.last}
        if value != self.value:
            atomic(self.status, value)
            self.value = value

    def perform(self, phase, operation):
        with self.gate.permit() as admitted:
            if not admitted:
                self.update('paused')
                return False
            self.update(phase, active=True)
            result = operation()
            self.update('waiting', completed=phase, result=result)
        return True

    def interruptible(self, stop, seconds):
        # Poll only the local stop event. While paused, notice manual resume
        # promptly even if this role has a long normal poll interval.
        stop.wait(min(seconds, 2) if self.value and self.value['phase']=='paused' else seconds)


def perform(runtime, phase, operation):
    if runtime:
        return runtime.perform(phase, operation)
    operation()
    return True


def open_state(runtime, stop, once, operation):
    if not runtime:
        return operation()
    while not stop.is_set():
        with runtime.gate.permit() as admitted:
            if admitted:
                return operation()
        runtime.update('paused')
        if once:
            return None
        runtime.interruptible(stop, 2)
    return None


def init(control):
    control.mkdir(mode=0o755, exist_ok=True)
    for name in (ACTIVITY, OPERATOR):
        # A read-only bind mount needs an inode readable by all admitted worker UIDs.
        with (control / name).open('ab') as stream:
            os.fchmod(stream.fileno(), 0o644)


def boundary(control):
    with (control / ACTIVITY).open('rb') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 'draining' if pause_requested(control) else 'active'
        return 'drained' if pause_requested(control) else 'running'


def role_status(status, lease):
    try:
        with lease.open('rb') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                with status.open('rb') as stream:
                    return {'running': True, **json.loads(stream.read(4096))}
    except FileNotFoundError:
        if not lease.exists():
            return {'running': False, 'phase': 'not_started'}
        return {'running': None, 'phase': 'status_unavailable'}
    except (OSError, ValueError):
        return {'running': None, 'phase': 'status_unavailable'}
    return {'running': False, 'phase': 'stopped'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('init', 'status', 'pause', 'resume'))
    parser.add_argument('--control', type=Path, required=True)
    parser.add_argument('--observer-state', type=Path, help='Private observer SQLite path')
    parser.add_argument('--broker-state', type=Path, help='Private broker SQLite path')
    parser.add_argument('--deadline-seconds', type=int, default=120)
    args = parser.parse_args()
    if not 1 <= args.deadline_seconds <= 2400:
        parser.error('--deadline-seconds must be 1 through 2400')
    control = args.control
    if args.action=='init':
        init(control)
        return
    try:
        Gate(control)
        if args.action in ('pause', 'resume'):
            with (control / OPERATOR).open('rb') as operator:
                try:
                    fcntl.flock(operator, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    parser.error('another operator command owns this control directory')
                if args.action=='pause':
                    (control / PAUSE).touch(mode=0o644)
                    deadline = time.monotonic()+args.deadline_seconds
                    while boundary(control)!='drained' and time.monotonic()<deadline:
                        time.sleep(min(.25, max(0, deadline-time.monotonic())))
                    state = boundary(control)
                else:
                    (control / PAUSE).unlink(missing_ok=True)
                    state = boundary(control)
        else:
            state = boundary(control)
    except OSError:
        parser.error('control directory unavailable, initialize it before launching roles')
    result = {'boundary': state, 'roles': {}}
    for path, roles in ((args.observer_state, (('observer', '.lock'), ('proposals', '.proposals.lock'))),
                        (args.broker_state, (('broker', '.broker.lock'),))):
        if path:
            for role, suffix in roles:
                result['roles'][role] = role_status(path.with_name(path.name+'.'+role+'.json'),
                                                    path.with_name(path.name+suffix))
    print(json.dumps(result, sort_keys=True))
    if args.action=='pause' and state!='drained':
        raise SystemExit(1)


if __name__=='__main__':
    main()
