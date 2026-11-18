"""Record actual execution windows, without counting a dead worker as active."""
from contextlib import contextmanager
from contextvars import ContextVar
import logging
import os
import threading

from .db import connect, uid

HEARTBEAT_SECONDS = 5
STALE_SECONDS = 15
# A work item that leaves its worker this much larger is named in the log. On
# 2026-11-18 the inference worker's Python process alone reached 1.0-1.2 GB on
# some items with no provider client running, and nothing said which.
MEMORY_GROWTH_MIB = 200
current_unit = ContextVar('processing_unit', default=None)


def resident_mib():
    """This process's resident set, from the kernel; None where unavailable."""
    try:
        with open('/proc/self/statm') as statm:
            return int(statm.read().split()[1]) * os.sysconf('SC_PAGE_SIZE') // 1048576
    except (OSError, ValueError, IndexError):
        return None


def stage_for(unit):
    kind, data = unit['kind'], unit['input']
    if kind in ('parser_repair','parser_observe','parser_verify_observation'): return 'parser_improvement'
    if kind in ('climb_outline_read','climb_outline_verify','climb_inventory_read','climb_inventory_verify','climb_assess','climb_verify_absence','climb_photo_check','climb_approach_route','climb_access_assess','categorize_source','understand','map_calibration'): return 'extraction'
    if kind in ('review_interpretation','climb_access_verify','climb_topo_verify'): return 'verification'
    if kind in ('repair_interpretation','diagnose_interpretation','format_interpretation'): return 'correction'
    if kind == 'transcribe':
        return 'ocr'
    if kind in ('plan_web','outline_web') and data.get('issues'):
        return 'correction'
    if kind in ('render_web','render_document','plan_web','outline_web'):
        return 'conversion'
    if kind in ('verify','verify_web_plan','verify_web_outline'):
        return 'verification'
    if kind == 'correct' or kind == 'extract' and data.get('candidateBlob'):
        return 'correction'
    return 'extraction' if kind == 'extract' else 'capture'


@contextmanager
def execution(unit, stage=None):
    identifier, stop = uid(), threading.Event()
    before = resident_mib()
    with connect() as db:
        db.execute('''INSERT INTO execution_spans(id,unit_id,version_id,attempt,stage,revision,executor_id)
            VALUES(%s,%s,%s,%s,%s,%s,%s)''',
            (identifier, unit['id'], unit['version_id'], unit['attempt'], stage or stage_for(unit),
             os.environ.get('ROCKINGEST_ENGINE_REVISION'),os.environ.get('ENGINE_EXECUTOR_ID')))

    def heartbeat():
        while not stop.wait(HEARTBEAT_SECONDS):
            try:
                with connect() as db:
                    db.execute('UPDATE execution_spans SET heartbeat_at=clock_timestamp() WHERE id=%s', (identifier,))
            except Exception:
                logging.getLogger(__name__).warning('Processing timing heartbeat unavailable')

    thread = threading.Thread(target=heartbeat, daemon=True, name='processing-timing')
    token = current_unit.set(unit)
    thread.start()
    outcome = 'completed'
    try:
        yield identifier
    except BaseException as error:
        from .recovery import execution_wait
        code = getattr(error, 'error_code', str(error))
        outcome = 'waiting' if execution_wait(code) else 'failed'
        raise
    finally:
        stop.set()
        thread.join(timeout=1)
        current_unit.reset(token)
        after = resident_mib()
        if before is not None and after is not None and after - before >= MEMORY_GROWTH_MIB:
            logging.getLogger(__name__).warning('Worker memory grew %d -> %d MiB during %s %s unit %s (%s)',
                before, after, unit['kind'], stage or stage_for(unit), unit['id'], outcome)
        try:
            with connect() as db:
                db.execute('''UPDATE execution_spans SET finished_at=clock_timestamp(),heartbeat_at=clock_timestamp(),outcome=%s
                    WHERE id=%s''', (outcome, identifier))
        except Exception:
            logging.getLogger(__name__).warning('Processing timing completion unavailable')


@contextmanager
def phase(stage):
    unit = current_unit.get()
    if unit is None:
        yield
    else:
        with execution(unit, stage):
            yield


def interval(span, now):
    end = span['finished_at'] or (now if (now-span['heartbeat_at']).total_seconds() <= STALE_SECONDS else span['heartbeat_at'])
    return span['started_at'], max(span['started_at'], min(end, now))


def active_seconds(spans, now):
    """Union overlapping OCR/capture and concurrent workers; never double count."""
    merged = []
    for start, end in sorted(interval(span, now) for span in spans if span.get('outcome') != 'waiting'):
        if merged and start <= merged[-1][1]:
            merged[-1] = merged[-1][0], max(merged[-1][1], end)
        else:
            merged.append((start, end))
    return max(0, int(sum((end-start).total_seconds() for start, end in merged)))
