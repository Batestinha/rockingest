from __future__ import annotations

import unittest
from pathlib import Path

from climbing_ingest_worker.db import WEB_SNAPSHOT_PAGE_LOOKUP_SQL


class WebSnapshotPageLookupTest(unittest.TestCase):
    def test_nullable_lookup_parameters_have_explicit_postgres_types(self) -> None:
        # Each `%s` becomes a distinct PostgreSQL parameter. A placeholder used
        # only by `IS NOT NULL` therefore needs an explicit type even when the
        # same Python value is also supplied to a later text comparison.
        self.assertEqual(WEB_SNAPSHOT_PAGE_LOOKUP_SQL.count("%s::text IS NOT NULL"), 3)
        self.assertNotIn("%s IS NOT NULL", WEB_SNAPSHOT_PAGE_LOOKUP_SQL)


class ImmutableParserEvidenceTest(unittest.TestCase):
    def test_page_layout_and_rendered_table_retries_never_overwrite_evidence(self) -> None:
        source = (
            Path(__file__).parents[1]
            / "src"
            / "climbing_ingest_worker"
            / "db.py"
        ).read_text(encoding="utf-8")
        method = source.split("    def write_page_artifact(", 1)[1].split(
            "    def write_extraction_artifact(", 1
        )[0]

        self.assertEqual(method.count("ON CONFLICT (ingestion_run_id, page_number) DO NOTHING"), 1)
        self.assertEqual(
            method.count(
                "ON CONFLICT (ingestion_run_id, source_page_id, rendered_table_key) DO NOTHING"
            ),
            1,
        )
        self.assertNotIn("DO UPDATE", method)
        self.assertNotIn("UPDATE extraction_artifacts", method)
        self.assertIn("Immutable source-page evidence differs", method)
        self.assertIn("Immutable page-layout evidence differs", method)
        self.assertIn("Immutable rendered-table evidence differs", method)


if __name__ == "__main__":
    unittest.main()
