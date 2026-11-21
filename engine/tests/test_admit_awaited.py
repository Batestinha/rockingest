"""A source's pending linked-document roots start closest-to-waking-a-climb first (Cabo da Roca, 2026-11-21).

admit_fresh started pending interpretation roots by ordinal: all of a 57-root topo's pages went before a 13-root
document that wakes held climbs sooner. awaited_readings already ranks them (Smith's rule); the two first-pass chains
now take that order, and nothing else changes order."""
import unittest
from unittest.mock import patch

from rockingest_engine import interpretation


class FakeDb:
    def __init__(self, pending_attachments=(), pending=('r-ordinal',), active=0):
        self.pending_attachments, self.pending, self.active, self.locked = list(pending_attachments), list(pending), active, []

    def execute(self, sql, params=None):
        if 'count(DISTINCT' in sql:
            rows = [{'n': self.active}]
        elif "source_key LIKE 'attachment:" in sql:
            rows = [{'id': i} for i in self.pending_attachments]
        elif 'WHERE i.id=%s' in sql:
            root = params[0]
            rows = [{'id': root}] if root in self.pending and root not in self.locked else []
            if rows:
                self.locked.append(root)
        elif 'ORDER BY i.ordinal' in sql:
            free = [r for r in self.pending if r not in self.locked]
            rows = [{'id': free[0]}] if free else []
            if rows:
                self.locked.append(free[0])
        else:
            raise AssertionError('unexpected query: ' + sql[:80])
        return type('Result', (), {'fetchone': lambda _s: rows[0] if rows else None, 'fetchall': lambda _s: rows})()


class PendingLinkedDocumentRootsStartByRank(unittest.TestCase):
    def admitted(self, db, ranks):
        started = []
        with patch('rockingest_engine.climb_work.awaited_readings', return_value=ranks), \
                patch.object(interpretation, 'activate', side_effect=lambda _db, row: started.append(row['id'])):
            interpretation.admit_fresh(db, 'v')
        return started

    def test_the_root_closest_to_waking_a_climb_starts_first_then_the_next(self):
        # Cabo: the 13-root document (rank 4.33 roots per climb) before the 57-root topo (5.8), whatever their ordinals.
        ranks = {('v', 'topo-2243'): (False, 5.8, 2243), ('v', 'doc-2288'): (False, 4.33, 2288), ('v', 'doc-2289'): (False, 4.33, 2289)}
        db = FakeDb(pending_attachments=['topo-2243', 'doc-2288', 'doc-2289'], pending=['topo-2243', 'doc-2288', 'doc-2289'])
        self.assertEqual(self.admitted(db, ranks), ['doc-2288', 'doc-2289'])

    def test_an_in_flight_root_is_never_tried_so_the_bound_is_spent_on_pending_ones(self):
        ranks = {('v', f'busy-{n}'): (False, 1.0, n) for n in range(30)}
        ranks[('v', 'doc-1')] = (False, 9.0, 1)
        db = FakeDb(pending_attachments=['doc-1'], pending=['doc-1'])
        self.assertEqual(self.admitted(db, ranks), ['doc-1'], 'busy roots are ranked but not pending')

    def test_without_a_pending_linked_document_root_order_is_unchanged(self):
        with patch('rockingest_engine.climb_work.awaited_readings', side_effect=AssertionError('not asked')):
            started = []
            with patch.object(interpretation, 'activate', side_effect=lambda _db, row: started.append(row['id'])):
                interpretation.admit_fresh(FakeDb(pending=['r-ordinal']), 'v')
        self.assertEqual(started, ['r-ordinal'], 'source order, and awaited_readings is never asked')

    def test_a_ranked_root_already_taken_falls_back_to_source_order_and_two_chains_stay_the_bound(self):
        ranks = {('v', 'doc-1'): (False, 2.0, 10)}
        db = FakeDb(pending_attachments=['doc-1'], pending=['doc-1', 'r-ordinal'])
        self.assertEqual(self.admitted(db, ranks), ['doc-1', 'r-ordinal'])
        self.assertEqual(self.admitted(FakeDb(pending_attachments=['doc-1'], pending=['doc-1'], active=2), ranks), [],
                         'two first-pass chains already running')


if __name__ == '__main__':
    unittest.main()
