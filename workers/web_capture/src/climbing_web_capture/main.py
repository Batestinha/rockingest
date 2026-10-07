from __future__ import annotations

import logging
import signal
import threading
import time
from dataclasses import dataclass

from .capture import WebCaptureEngine,CaptureYield
from .config import WebCaptureConfig
from .db import WebCaptureDatabase
from .models import CheckJob
from .storage import ContentAddressedStore
from .heavy_job import heavy_job_lease
from .qr_capture import QrCaptureWorker
from .visual_locations import VisualLocationWorker

logger = logging.getLogger("climbing_web_capture")


@dataclass
class ShutdownState:
    requested: bool = False


class CheckLeaseHeartbeat:
    def __init__(
        self,
        database: WebCaptureDatabase,
        job: CheckJob,
        interval_seconds: float,
    ) -> None:
        self.database = database
        self.job = job
        self.interval_seconds = max(0.1, float(interval_seconds))
        self.stop_event = threading.Event()
        self.lost_event = threading.Event()
        self.thread: threading.Thread | None = None

    def __enter__(self) -> "CheckLeaseHeartbeat":
        if not self.database.heartbeat_check(self.job):
            raise RuntimeError("Web capture check lease was lost before capture started.")
        self.thread = threading.Thread(
            target=self._run,
            name=f"web-capture-heartbeat-{getattr(self.job, 'check_id', 'unknown')}",
            daemon=True,
        )
        self.thread.start()
        return self

    def _run(self) -> None:
        while not self.stop_event.wait(self.interval_seconds):
            try:
                if not self.database.heartbeat_check(self.job):
                    self.lost_event.set()
                    return
            except Exception:
                logger.exception(
                    "Could not renew web source check %s lease.",
                    getattr(self.job, "check_id", "unknown"),
                )
                self.lost_event.set()
                return

    def ensure_owned(self) -> None:
        if self.lost_event.is_set():
            raise RuntimeError("Web capture check lease was lost while capture was running.")

    def __exit__(self, _exc_type: object, _exc: object, _traceback: object) -> None:
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join(timeout=min(5.0, self.interval_seconds + 1.0))


def process_one(
    *,
    database: WebCaptureDatabase,
    engine: WebCaptureEngine,
    heartbeat_interval_seconds: float = 60.0,
    work_class: str = "background",
) -> bool:
    database.enqueue_due_checks()
    job = database.claim_next_check(work_class)
    if job is None:
        return False

    logger.info(
        "Claimed %s web source check %s for %s.",
        job.trigger_kind,
        job.check_id,
        job.start_url,
    )
    try:
        with CheckLeaseHeartbeat(database, job, heartbeat_interval_seconds) as heartbeat:
            previous_snapshot_id, previous_pages = database.previous_snapshot_pages(job.source_id)
            result = engine.capture(job, previous_pages)
            heartbeat.ensure_owned()
            if result.changed:
                finalized = database.finalize_changed(job, result, previous_snapshot_id)
                logger.info(
                    "Captured %s changed page(s) into snapshot %s and queued ingestion run %s.",
                    len(result.changes),
                    finalized["snapshotId"],
                    finalized["ingestionRunId"],
                )
            else:
                finalized = database.complete_unchanged(job, result)
                logger.info(
                    "Web source check %s retained unchanged snapshot %s; no ingestion run was queued.",
                    job.check_id,
                    finalized["snapshotId"],
                )
        return True
    except CaptureYield:
        database.defer_continuation(job)
        logger.info('Capture checkpoint saved; check %s will continue automatically.',job.check_id)
        return True
    except Exception as error:
        logger.exception("Web source check %s failed.", job.check_id)
        try:
            database.fail_check(job, error)
        except Exception:
            logger.exception("Could not mark web source check %s failed.", job.check_id)
        return True


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    config = WebCaptureConfig.from_env()
    database = WebCaptureDatabase(
        config.database_url,
        lease_duration_seconds=config.check_lease_seconds,
        max_check_attempts=config.max_check_attempts,
        storage_dir=config.storage_dir,
    )
    store = ContentAddressedStore(config.storage_dir)
    engine = WebCaptureEngine(config=config, store=store,checkpoint_load=database.load_checkpoint,checkpoint_save=database.save_checkpoint)
    qr_capture = QrCaptureWorker(database,config,store)
    visual_locations = VisualLocationWorker(database,store)
    shutdown = ShutdownState()

    def request_shutdown(_signum: int, _frame: object) -> None:
        shutdown.requested = True

    signal.signal(signal.SIGTERM, request_shutdown)
    signal.signal(signal.SIGINT, request_shutdown)

    while not shutdown.requested:
        database.enqueue_due_checks()
        next_check_id = database.next_runnable_check_id(config.work_class)
        next_qr_id = qr_capture.next_runnable() if config.work_class == "background" else None
        next_location_id = visual_locations.next_runnable() if config.work_class == "background" else None
        processed = False
        if next_qr_id is not None:
            with heavy_job_lease(config.database_url,run_id=next_qr_id) as acquired:
                if acquired:
                    try:
                        processed=qr_capture.process(next_qr_id)
                    except Exception:
                        logger.exception("Bounded QR capture failed; its finite lease recovery remains visible.")
        elif next_location_id is not None:
            with heavy_job_lease(config.database_url,run_id=next_location_id) as acquired:
                if acquired:
                    started = time.monotonic()
                    for _ in range(8):
                        processed = visual_locations.process(next_location_id) or processed
                        if shutdown.requested or time.monotonic()-started>=min(180,config.work_quantum_seconds):
                            break
                        next_location_id = visual_locations.next_runnable()
                        if next_location_id is None:
                            break
        elif next_check_id is not None:
            with heavy_job_lease(config.database_url, run_id=next_check_id) as acquired:
                if acquired:
                    processed = process_one(
                        database=database,
                        engine=engine,
                        heartbeat_interval_seconds=config.heartbeat_interval_seconds,
                        work_class=config.work_class,
                    )
        if config.run_once:
            return
        if not processed:
            time.sleep(config.poll_interval_seconds)


if __name__ == "__main__":
    main()
