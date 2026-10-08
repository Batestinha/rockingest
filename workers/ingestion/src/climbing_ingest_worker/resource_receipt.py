"""Whole-container measurements, separate from work-completion receipts."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys


def resource_receipt():
    def number(name):
        try:
            value = (Path('/sys/fs/cgroup') / name).read_text().strip()
            return int(value) if value.isdigit() else None
        except OSError:
            return None
    print(json.dumps({'schemaVersion': 'rockingest.worker-resources.v1',
        'job': os.environ.get('TOPOMARE_WORK_JOB', 'all'),
        'memoryPeakBytes': number('memory.peak'), 'memoryLimitBytes': number('memory.max'),
        'swapPeakBytes': number('memory.swap.peak')}), flush=True)


def main():
    if len(sys.argv)<3 or sys.argv[1]!='--command':
        raise ValueError('Usage: resource_receipt --command PROGRAM [ARGUMENTS]')
    child=None
    def forward(signum, _frame):
        if child and child.poll() is None:
            try:os.killpg(child.pid,signum)
            except ProcessLookupError:pass
    for signum in (signal.SIGTERM,signal.SIGINT):signal.signal(signum,forward)
    try:
        child=subprocess.Popen(sys.argv[2:],start_new_session=True)
        code=child.wait()
    finally:
        if child and child.poll() is None:
            os.killpg(child.pid,signal.SIGKILL);child.wait()
        resource_receipt()
    raise SystemExit(code if code>=0 else 128-code)


if __name__=='__main__':main()
