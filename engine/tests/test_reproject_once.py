"""One revision with the same inputs is re-projected once, however many passes ask (fd45a327, 2026-11-20)."""
import unittest
from unittest.mock import patch

from rockingest_engine import interpretation_publish as publication


class Db:
    """Holds the projection markers publish() writes, as the audit table would."""
    def __init__(self):
        self.markers, self.sql = [], []

    def execute(self, sql, params=None):
        self.sql.append(sql)
        markers, row = self.markers, {'id': 'i1', 'revision_id': 'r1', 'evidence_blob': 'e1', 'version_id': 'v'}

        class R:
            def fetchone(self):
                if 'FROM interpretation_units i WHERE i.id' in sql:
                    return row
                if "a.details->>'inputsSha256'" in sql:
                    wanted = params[-1]
                    return {'?column?': 1} if any(m['inputsSha256'] == wanted for m in markers) else None
                if 'interpretation_checks' in sql:
                    return {'work_id': 'w1'}
                return None
        return R()


class ReprojectedExactlyOnce(unittest.TestCase):
    def passes(self, checks_per_pass):
        db, published = Db(), []

        def publish(db_, row, graph, packet, checks, deps, work_id, blocked):
            published.append(dict(checks))
            db_.markers.append({'inputsSha256': publication.reprojection_inputs(deps, checks, blocked)})
        statuses = iter(checks_per_pass)
        with patch.object(publication, 'publish', side_effect=publish), \
                patch('rockingest_engine.interpretation.graph_for', return_value={}), \
                patch('rockingest_engine.interpretation.check_status', side_effect=lambda db_, row, graph, packet: ({'t': 'd1'}, next(statuses))), \
                patch('rockingest_engine.interpretation.findings', return_value=[]), \
                patch.object(publication.k, 'validate', return_value=[]), \
                patch('rockingest_engine.blobs.read', return_value=b'{}'):
            for _ in checks_per_pass:
                publication.reconcile(db, {'id': 'i1'}, force=True)
        return published, db

    def test_two_passes_on_one_revision_with_the_same_inputs_project_once(self):
        published, db = self.passes([{'t': 'accepted'}, {'t': 'accepted'}])
        self.assertEqual(len(published), 1)
        self.assertIn('pg_advisory_xact_lock', db.sql[0], 'the lock comes before any check')

    def test_a_pass_whose_checks_changed_still_projects(self):
        published, _db = self.passes([{'t': 'accepted'}, {'t': 'rejected'}])
        self.assertEqual(len(published), 2)

    def test_the_marker_names_the_inputs(self):
        self.assertNotEqual(publication.reprojection_inputs({'t': 'd'}, {'t': 'accepted'}, []),
                            publication.reprojection_inputs({'t': 'd'}, {'t': 'accepted'}, ['t']))


if __name__ == '__main__':
    unittest.main()
