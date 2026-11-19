import os
import signal
import sys
import threading
import time

from dbos import DBOS

from .db import APP, database_url, migrate, connect, enqueue
from . import workflows, delivery, accounts, climb_assembly, climb_work, climb_owner_watch, climb_execution


def main():
    os.umask(0o007)
    inference = '--inference-worker' in sys.argv
    worker = '--worker' in sys.argv or inference
    queues = os.environ.get('ENGINE_QUEUES', 'inference' if inference else 'capture' if worker else 'control').split(',')
    if not worker:
        queues=list(dict.fromkeys([*queues,climb_execution.CONTROL,climb_execution.QUEUE,climb_execution.MEDIA,climb_execution.DELIVERY,
                                   climb_execution.ROUTING]))
    # Recovered workflows must not race schema DDL on the same tables.
    migrate()
    if inference:
        with connect() as db:
            accounts.route_pending_tasks(db)
    DBOS(config={'name': APP, 'system_database_url': database_url(), 'application_version': 'engine-v1',
                 'executor_id': os.environ.get('ENGINE_EXECUTOR_ID', 'engine-control'),
                 'sys_db_pool_size': 8, 'max_executor_threads': 8, 'enable_otlp': False})
    DBOS.listen_queues(queues)
    DBOS.launch()
    DBOS.register_queue('control', worker_concurrency=3, global_concurrency=3)
    DBOS.register_queue('capture', worker_concurrency=1, global_concurrency=1)
    DBOS.register_queue('extract', worker_concurrency=1, global_concurrency=1)
    DBOS.register_queue('inference', worker_concurrency=1, global_concurrency=2)
    DBOS.register_queue('delivery', worker_concurrency=1, global_concurrency=1)
    DBOS.register_queue(climb_execution.CONTROL,worker_concurrency=1,global_concurrency=1)
    # Two climb completions at once (2026-11-19): each spends much of its ~45 s
    # waiting on the database, the owner snapshot and the assembler subprocess,
    # while the serial lane (~80/h) paced every guide's migration. Writes of
    # one source still serialize on its version lock.
    DBOS.register_queue(climb_execution.QUEUE,worker_concurrency=climb_execution.COMPLETIONS,global_concurrency=climb_execution.COMPLETIONS)
    DBOS.register_queue(climb_execution.MEDIA,worker_concurrency=1,global_concurrency=1)
    DBOS.register_queue(climb_execution.DELIVERY,worker_concurrency=1,global_concurrency=1)
    DBOS.register_queue(climb_execution.ROUTING,worker_concurrency=1,global_concurrency=1)
    if worker:
        stop = threading.Event()
        signal.signal(signal.SIGTERM, lambda *_: stop.set())
        signal.signal(signal.SIGINT, lambda *_: stop.set())
        if inference:
            from .throughput import heartbeat
            threading.Thread(target=heartbeat,args=(stop,),daemon=True,name='inference-heartbeat').start()
        deadline = time.monotonic() + int(os.environ.get('ENGINE_WORKER_SECONDS', '600'))
        idle_since = None
        while not stop.wait(1) and (inference or time.monotonic() < deadline):
            if inference:continue  # Durable workers idle without repeated host launches.
            with connect() as db:
                if (db.execute('SELECT paused FROM settings WHERE id=1').fetchone() or {}).get('paused'):
                    break
                pending = db.execute('''SELECT 1 FROM dbos.workflow_status WHERE application_name=%s
                    AND queue_name=ANY(%s) AND status IN ('ENQUEUED','PENDING') LIMIT 1''', (APP, queues)).fetchone()
            idle_since = None if pending else (idle_since or time.monotonic())
            if idle_since and time.monotonic() - idle_since > 5:
                break
        # Stop claiming work, then allow already-paid provider calls and their
        # result commits to drain. A source has no overall processing deadline.
        DBOS.destroy(workflow_completion_timeout_sec=1860)
    else:
        with connect() as db:
            climb_execution.start(db)
            prior = db.execute("SELECT 1 FROM dbos.workflow_status WHERE name='maintain' AND status IN ('ENQUEUED','PENDING','DELAYED') LIMIT 1").fetchone()
            if not prior:
                enqueue(db, 'maintain', 'maintain:' + str(time.time_ns()), [])
        import uvicorn
        from .api import app
        from .views import warm_overview
        threading.Thread(target=warm_overview, daemon=True).start()
        try:
            uvicorn.run(app, host='0.0.0.0', port=4105, access_log=False)
        finally:
            DBOS.destroy()


if __name__ == '__main__':
    main()
