"""Produce a single read-only admission snapshot for the isolated benchmark worker."""
import json
import os
from pathlib import Path
import time


def sample(root=Path('/run/topomare'), cgroup=Path('/sys/fs/cgroup/topomare.slice')):
    pressure = json.loads((root/'pressure-state.json').read_bytes())
    throttle = json.loads((root/'workload-summary/background-throttle.json').read_bytes())
    io = {}
    for service in ('rockingest','rockdb','rockexplorer','platform','rockdev'):
        data = (cgroup/('topomare-'+service+'.slice')/'io.pressure').read_text()
        line = next(line for line in data.splitlines() if line.startswith('full '))
        metrics = dict(x.split('=') for x in line.split()[1:])
        io[service] = max(float(metrics['avg10']),float(metrics['avg60']))
    return dict(observedAt=int(time.time()*1000),pressure=pressure,
                throttle={k:throttle[k] for k in ('observedAt','starving','throttled')},io=io)


if __name__=='__main__':
    dest = Path('/run/rocksuite-ai-health/snapshot.json')
    tmp = dest.with_suffix('.next')
    tmp.write_text(json.dumps(sample(),allow_nan=False))
    os.chmod(tmp,0o644)
    tmp.replace(dest)
