"""Actual host heavy-work admission; no inferred capacity from board alone."""
from contextlib import contextmanager
import fcntl,json,os,stat
from pathlib import Path

HEAVY_LOCK=Path('/run/topomare/heavy-work.lock')
CONTRACT='rockingest.native-client-lane-deferred.v1'

class LaneDeferred(ValueError):
    def __init__(self,reason='heavy_work_lane_busy',receipt=None):
        self.receipt=receipt or {'contract':CONTRACT,'reason':reason,'started':False}
        super().__init__('native_client_update_lane_deferred')

@contextmanager
def heavy_slot(path=None):
    target=Path(path) if path is not None else HEAVY_LOCK
    fd=os.open(target,os.O_WRONLY|os.O_CLOEXEC|os.O_NOFOLLOW|os.O_CREAT,0o644)
    try:
        st=os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):raise ValueError('native_client_heavy_lock_invalid')
        try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise LaneDeferred() from None
        yield fd
    finally:os.close(fd)

def preflight():
    with heavy_slot():pass
