"""Private container liveness projection; no provider or queue side effects."""
import os
from .db import connect

if __name__=='__main__':
    with connect() as db:
        assert db.execute("SELECT 1 FROM inference_workers WHERE executor_id=%s AND heartbeat_at>now()-interval '15 seconds'",
                          (os.environ['ENGINE_EXECUTOR_ID'],)).fetchone()
