"""Bounded native timings; a returned operation is not proof of a committed result."""
from contextlib import contextmanager
from contextvars import ContextVar
import json
import logging
import threading
import time

INTERVAL_SECONDS = 600
MAX_SOURCES = 256
MAX_PHASES = 64
_sampled = {}
_lock = threading.Lock()
_active = ContextVar('source_preparation_sample', default=None)
_logger = logging.getLogger('dbos.rockingest.prepare')


def direct(operation, *args, **kwargs):
    return operation(*args, **kwargs)


class Sample:
    def __init__(self, key, started, preparation):
        self.key, self.started = key, started
        self.preparation = preparation
        self.phases = []
        self.phase_count = 0
        self.graphs = {'count': 0, 'milliseconds': 0, 'bytes': 0, 'errors': 0}

    def call(self, operation, *args, **kwargs):
        try:
            module = getattr(operation, '__module__', type(operation).__module__)
            name = getattr(operation, '__name__', type(operation).__name__)
            phase = {'name': module.rsplit('.', 1)[-1] + '.' + name}
            before = time.monotonic()
        except Exception:
            return operation(*args, **kwargs)
        try:
            return operation(*args, **kwargs)
        except BaseException as error:
            phase['error'] = type(error).__name__
            raise
        finally:
            try:
                phase['milliseconds'] = round(1000 * (time.monotonic() - before))
                self.phase_count += 1
                if len(self.phases) < MAX_PHASES:
                    self.phases.append(phase)
            except Exception:
                pass


@contextmanager
def observe(version_id, *, preparation=False):
    key = str(version_id)
    parent = _active.get()
    if parent and parent.key == key:
        parent.preparation |= preparation
        yield parent.call
        return
    try:
        started = time.monotonic()
        with _lock:
            eligible = started - _sampled.get(key, -INTERVAL_SECONDS) >= INTERVAL_SECONDS
            if eligible and key not in _sampled and len(_sampled) >= MAX_SOURCES:
                for old, at in list(_sampled.items()):
                    if started - at >= INTERVAL_SECONDS:
                        del _sampled[old]
                eligible = len(_sampled) < MAX_SOURCES
            if eligible:
                _sampled[key] = started
        sample = Sample(key, started, preparation) if eligible else None
    except Exception:
        sample = None
    if sample is None:
        yield direct
        return
    token = _active.set(sample)
    outcome = 'returned'
    try:
        yield sample.call
    except BaseException as error:
        outcome = type(error).__name__
        raise
    finally:
        _active.reset(token)
        try:
            # A successful cached scheduling pass must not consume the next
            # actual preparation sample. Failed passes retain their timing.
            if not sample.preparation and outcome == 'returned':
                with _lock:
                    if _sampled.get(key) == started:
                        del _sampled[key]
            else:
                _logger.info('source preparation sample %s', json.dumps({
                    'versionId': key, 'milliseconds': round(1000 * (time.monotonic() - started)),
                    'outcome': outcome, 'transactionCommitNotObserved': True,
                    'interpretationPrepared': sample.preparation, 'timingsAreInclusive': True,
                    'phaseCount': sample.phase_count, 'phases': sample.phases,
                    'graphReads': sample.graphs}, separators=(',', ':')))
        except Exception:
            pass


@contextmanager
def graph_loading():
    sample = _active.get()
    try:
        started = time.monotonic() if sample is not None else None
    except Exception:
        sample = None
    if sample is None:
        yield lambda size: None
        return
    size, failed = 0, False

    def record_size(value):
        nonlocal size
        size = value

    try:
        yield record_size
    except BaseException:
        failed = True
        raise
    finally:
        try:
            sample.graphs['count'] += 1
            sample.graphs['milliseconds'] += round(1000 * (time.monotonic() - started))
            sample.graphs['bytes'] += size
            sample.graphs['errors'] += int(failed)
        except Exception:
            pass
