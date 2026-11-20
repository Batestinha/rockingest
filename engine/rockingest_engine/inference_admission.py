"""Admit network inference independently of bulk I/O, retaining host barriers."""
from contextlib import contextmanager
from datetime import datetime,timezone
import fcntl
import json
import os
from pathlib import Path

SUMMARY=Path('/run/topomare/workload-summary/status.json')
LOCK=Path('/run/topomare/work-state.lock')
MAINTENANCE=Path('/run/topomare/work-state/.maintenance.json')
AI_KINDS=('climb_outline_read','climb_outline_verify','climb_inventory_read','climb_inventory_verify','climb_assess','climb_verify_absence','climb_photo_check','climb_access_assess','climb_access_verify','climb_topo_verify','categorize_source','facility_read','facility_verify','map_calibration','understand','review_interpretation','repair_interpretation','diagnose_interpretation','format_interpretation','parser_repair','parser_observe','parser_verify_observation',
          'extract','correct','verify','transcribe','plan_web','verify_web_plan','outline_web','verify_web_outline')

# Network inference needs little local CPU. What matters is whether this
# container's own tasks are kept waiting, not how busy the host is: low-priority
# batch work (topo repair, redraws, scans) can fill every core while the engine
# still gets CPU at once, and gating on host CPU stalled ingestion behind it
# (2026-11-08). The container's own cgroup pressure answers that directly; the
# host figure remains the fallback when it cannot be read.
OWN_CPU_PRESSURE=Path('/sys/fs/cgroup/cpu.pressure')
OWN_CPU_PRESSURE_LIMIT=40.0
HOST_CPU_LIMIT=95
_READ=object()

def own_cpu_pressure():
    """Share of the last 10 s in which this container's tasks waited for CPU, or None."""
    try:text=OWN_CPU_PRESSURE.read_text()
    except OSError:return None
    for line in text.splitlines():
        if line.startswith('some '):
            for field in line.split()[1:]:
                key,_,value=field.partition('=')
                if key=='avg10':
                    try:return float(value)
                    except ValueError:return None
    return None

def decision(summary,now=None,own_pressure=_READ):
    now=now or datetime.now(timezone.utc)
    if summary.get('schemaVersion')!='topomare.workload-summary.v1':return 'host_state_unavailable'
    try:age=(now-datetime.fromisoformat(summary['observedAt'].replace('Z','+00:00'))).total_seconds()
    except (KeyError,ValueError,TypeError):return 'host_state_unavailable'
    if age < -5 or age>120:return 'host_state_stale'
    if summary.get('state')=='paused':
        codes={r.get('code') for r in summary.get('stateReasons') or [] if isinstance(r,dict)}
        return 'host_io_pressure' if codes=={'io_pressure'} else 'host_capacity_paused'
    resources=summary.get('resources',{});memory=resources.get('memory',{})
    if not isinstance(memory.get('totalMiB'),(int,float)) or not isinstance(memory.get('usedMiB'),(int,float)):
        return 'host_state_unavailable'
    if memory['totalMiB']-memory['usedMiB']<2560:return 'inference_memory_capacity'
    own=own_cpu_pressure() if own_pressure is _READ else own_pressure
    if own is not None:
        if own>=OWN_CPU_PRESSURE_LIMIT:return 'inference_cpu_capacity'
    elif resources.get('cpuPercent',100)>=HOST_CPU_LIMIT:return 'inference_cpu_capacity'
    if resources.get('ioPressure',{}).get('fullAvg10',100)>=50:return 'host_io_emergency'
    if any(item.get('status') in ('critical','failed') for item in resources.get('storage',[])):
        return 'host_storage_emergency'
    return None

# Host states during which no AI work is put on the inference queue at all. A unit queued then was dequeued, refused,
# retried and dispatched again: ~350 dequeues in 30 min instead of ~15 while a person used the apps (2026-11-20 09:20),
# load at exactly the wrong time, and each re-dispatch lost the unit's place. Only positive pause states: an unreadable
# or stale summary, or one container's own CPU, never stops dispatch (execution still checks those).
DISPATCH_PAUSE_CODES=('host_capacity_paused','host_io_pressure','host_maintenance','host_io_emergency','host_storage_emergency')

def dispatch_paused():
    """The pause reason while dispatching AI work must wait, else None."""
    code=reason()
    return code if code in DISPATCH_PAUSE_CODES else None

def reason():
    if os.environ.get('ENGINE_INFERENCE_ADMISSION')!='host-v1':return None
    try:
        if MAINTENANCE.exists():return 'host_maintenance'
        return decision(json.loads(SUMMARY.read_text()))
    except (OSError,ValueError,TypeError):return 'host_state_unavailable'

# A saturated host does not recover faster for being asked every few seconds:
# every waiting unit polling at 5 s added load exactly when there was none to
# spare (2026-11-08, 18 calibrations at the CPU limit). Host-wide limits are
# checked again after HOST_CAPACITY_RETRY_SECONDS; other deferrals stay short.
HOST_CAPACITY_CODES=('inference_cpu_capacity','inference_memory_capacity','host_io_emergency','host_storage_emergency')
HOST_CAPACITY_RETRY_SECONDS=30

class Deferred(RuntimeError):
    retry_after=5
    def __init__(self,code):
        super().__init__(code)
        if code in HOST_CAPACITY_CODES:self.retry_after=HOST_CAPACITY_RETRY_SECONDS
        elif code=='inference_source_order':self.retry_after=60

@contextmanager
def admission():
    if os.environ.get('ENGINE_INFERENCE_ADMISSION')!='host-v1':
        yield;return
    try:descriptor=os.open(LOCK,os.O_RDONLY|os.O_CLOEXEC|os.O_NOFOLLOW)
    except OSError:raise Deferred('host_state_unavailable') from None
    try:
        try:fcntl.flock(descriptor,fcntl.LOCK_SH|fcntl.LOCK_NB)
        except BlockingIOError:raise Deferred('host_maintenance') from None
        blocked=reason()
        if blocked:raise Deferred(blocked)
        # Maintenance waits for already admitted paid calls to drain.
        yield
    finally:os.close(descriptor)
