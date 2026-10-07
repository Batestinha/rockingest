import io
import json
import unittest
from contextlib import redirect_stdout, redirect_stderr, nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from climbing_ingest_worker.promote_retained_assets import main


class RetainedAssetsCommandTest(unittest.TestCase):
    args=["--ingestion-run-id","00000000-0000-4000-8000-000000000001",
          "--source-page-id","00000000-0000-4000-8000-000000000002"]

    def run_command(self, *, pressure=None, acquired=True):
        config=SimpleNamespace(database_url="fixture-database",storage_dir=Path("/immutable/evidence"))
        settings=SimpleNamespace(automation_safe_mode_enabled=False,automation_safe_mode_reason=None,
            automation_max_host_load_1m=6,automation_min_available_memory_mb=1536)
        db=Mock();db.read_worker_runtime_settings.return_value=settings
        with patch("climbing_ingest_worker.config.get_config",return_value=config), \
             patch("climbing_ingest_worker.db.Database",return_value=db), \
             patch("climbing_ingest_worker.host_pressure.automation_pause_reason",return_value=pressure), \
             patch("climbing_ingest_worker.heavy_job.heavy_job_lease",return_value=nullcontext(acquired)) as lease, \
             patch("climbing_ingest_worker.promote_retained_assets.promote_retained_page",return_value={"humanStampCreated":False}) as promote:
            with redirect_stdout(io.StringIO()) as stdout:
                code=main(self.args)
            return code,json.loads(stdout.getvalue()),lease,promote,db

    def test_success_uses_configured_storage_and_exact_old_ids_after_admission(self):
        code,result,lease,promote,db=self.run_command()
        self.assertEqual(code,0)
        self.assertEqual(result,{"state":"completed","humanStampCreated":False})
        lease.assert_called_once_with("fixture-database",workload="ingestion",run_id=self.args[1])
        promote.assert_called_once_with(db,ingestion_run_id=self.args[1],source_page_id=self.args[3],storage_dir=Path("/immutable/evidence"))

    def test_pause_or_busy_admission_creates_no_assets(self):
        for pressure,acquired in (("automation_safe_mode",True),(None,False)):
            with self.subTest(pressure=pressure):
                code,result,lease,promote,_=self.run_command(pressure=pressure,acquired=acquired)
                self.assertEqual(code,75)
                self.assertEqual(result["state"],"paused")
                promote.assert_not_called()
                if pressure:
                    lease.assert_not_called()

    def test_input_cannot_supply_storage_paths_or_non_uuid_ids(self):
        with patch("climbing_ingest_worker.config.get_config") as config:
            for args in ([*self.args,"--storage-dir","/caller/path"],["--ingestion-run-id","../source","--source-page-id",self.args[3]]):
                with self.subTest(args=args), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                    main(args)
            config.assert_not_called()
