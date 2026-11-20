"""Every reopen takes the version row first (2026-11-20 16:43:24: a deadlock between a version row and its
interpretation run, written in opposite orders by different reopen sites)."""
import glob
import os
import unittest

ENGINE = os.path.join(os.path.dirname(__file__), '..', 'rockingest_engine')


class ReopenLockOrderTests(unittest.TestCase):
    def test_no_module_reopens_a_run_outside_the_helper(self):
        for path in glob.glob(os.path.join(ENGINE, '*.py')):
            if path.endswith('db.py'):
                continue
            with open(path, encoding='utf-8') as handle:
                self.assertNotIn("UPDATE interpretation_runs SET state='active',completed_at=NULL", handle.read(), path)

    def test_the_helper_takes_the_version_row_first(self):
        executed = []

        class Db:
            def execute(self, sql, params=None):
                executed.append(sql)
        from rockingest_engine.db import reopen_version
        reopen_version(Db(), 'v')
        self.assertTrue(executed[0].startswith('SELECT 1 FROM versions WHERE id=%s FOR NO KEY UPDATE'))
        self.assertIn('UPDATE interpretation_runs', executed[1])
        self.assertIn('UPDATE versions SET complete_at=NULL', executed[2])
        executed.clear(); reopen_version(Db(), 'v', version=False, only_inactive=True)
        self.assertEqual(len(executed), 2)
        self.assertIn("AND state<>'active'", executed[1])


if __name__ == '__main__':
    unittest.main()
