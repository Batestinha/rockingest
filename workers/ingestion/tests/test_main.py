from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from climbing_ingest_worker.db import IngestionJob
from climbing_ingest_worker.main import process_job, source_file_sha256


class SourceEvidenceTest(unittest.TestCase):
    def test_process_job_rejects_mutated_source_before_database_writes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "snapshot.web-snapshot.zip"
            source.write_bytes(b"mutated archive")
            job = IngestionJob(
                run_id="11111111-1111-1111-1111-111111111111",
                source_document_id="22222222-2222-2222-2222-222222222222",
                storage_path=str(source),
                media_type="application/vnd.climbing-guide.web-snapshot+zip",
                original_filename=source.name,
                source_sha256="0" * 64,
            )

            with self.assertRaisesRegex(ValueError, "Immutable source evidence hash mismatch"):
                process_job(object(), job)  # type: ignore[arg-type]

            self.assertNotEqual(source_file_sha256(source), job.source_sha256)


if __name__ == "__main__":
    unittest.main()
