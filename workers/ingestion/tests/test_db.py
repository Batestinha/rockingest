from __future__ import annotations

import unittest

from climbing_ingest_worker.db import WEB_SNAPSHOT_PAGE_LOOKUP_SQL


class WebSnapshotPageLookupTest(unittest.TestCase):
    def test_nullable_lookup_parameters_have_explicit_postgres_types(self) -> None:
        # Each `%s` becomes a distinct PostgreSQL parameter. A placeholder used
        # only by `IS NOT NULL` therefore needs an explicit type even when the
        # same Python value is also supplied to a later text comparison.
        self.assertEqual(WEB_SNAPSHOT_PAGE_LOOKUP_SQL.count("%s::text IS NOT NULL"), 3)
        self.assertNotIn("%s IS NOT NULL", WEB_SNAPSHOT_PAGE_LOOKUP_SQL)


if __name__ == "__main__":
    unittest.main()
