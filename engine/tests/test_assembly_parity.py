"""Two assembler bundles over the live climbs' inputs: what differs, and whether only what may change did."""
import inspect
import unittest

from rockingest_engine import assembly_parity as parity


class WhatDiffers(unittest.TestCase):
    def test_paths_name_every_difference(self):
        old = {'records': [{'id': 'r', 'fields': {'kind': 'BOULDER', 'name': 'Boulder Azul'}}], 'errors': []}
        new = {'records': [{'id': 'r', 'fields': {'kind': 'CLIFF', 'name': 'Boulder Azul'}}], 'errors': [], 'extra': 1}
        self.assertEqual(parity.differences(old, new), ['.extra', '.records[r].fields.kind'])
        inserted = {'records': [{'id': 'a', 'v': 1}, {'id': 'n', 'v': 0}, {'id': 'b', 'v': 2}]}
        self.assertEqual(parity.differences({'records': [{'id': 'a', 'v': 1}, {'id': 'b', 'v': 2}]}, inserted), ['.records[n]+'],
                         'one inserted record is one difference')
        self.assertEqual(parity.differences(old, old), [])
        self.assertEqual(parity.differences({'a': [1, 2]}, {'a': [1]}), ['.a[len 2->1]'])

    def test_only_a_written_approach_to_a_sector_without_border_with_a_point_and_a_parking_may_change(self):
        def candidate(**sector):
            spatial = {'footprint': None, 'point': {'type': 'Point', 'coordinates': [-9, 38]}, 'precision': 'APPROXIMATE', **sector}
            return {'access': {'sectorId': 's'}, 'records': [
                {'id': 's', 'fields': {'kind': 'SECTOR', 'spatial': spatial}},
                {'id': 'a', 'fields': {'kind': 'APPROACH', 'sectorId': 's', 'parkingId': 'p', 'description': 'From P2, walk up.',
                                       'sourceAccess': {}}}]}
        self.assertTrue(parity.connector_eligible(candidate()))
        self.assertFalse(parity.connector_eligible(candidate(precision='SKETCH')))
        self.assertFalse(parity.connector_eligible(candidate(footprint={'type': 'Polygon'})))
        drawn = candidate(); drawn['records'][1]['fields']['sourceAccess'] = {'originalLine': [[-9, 38], [-8.9, 38]]}
        self.assertFalse(parity.connector_eligible(drawn))


class ReadOnlyByConstruction(unittest.TestCase):
    def test_each_source_runs_read_only_and_proves_it_wrote_nothing(self):
        source = inspect.getsource(parity.source_parity)
        self.assertIn("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY", source)
        self.assertIn('txid_current_if_assigned() IS NULL', source)
        imports = [l for l in inspect.getsource(parity).splitlines() if l.strip().startswith(('import ', 'from '))]
        self.assertFalse([l for l in imports if 'dbos' in l.lower() or 'workflows' in l], 'DBOS is never launched')

    def test_the_input_is_built_with_reads_only(self):
        builder = inspect.getsource(parity.climb_input)
        for planner in ('ensure(', 'review_context', 'source_requirements', 'ensure_native', 'assets.plan', 'plan=True'):
            self.assertNotIn(planner, builder, planner)



class PacedByTheHostsSignal(unittest.TestCase):
    def setUp(self):
        from rockingest_engine import assembly_parity as parity
        self.parity = parity
        self.addCleanup(parity.PACE.update, file=None, pause=0.0, chunk=None)

    def test_waits_while_the_signal_says_pause_and_goes_on_go(self):
        states, slept = iter(['PAUSE hub timeouts 2', 'PAUSE reads 9800', 'GO']), []
        self.parity.PACE.update(file='/run/pace')
        self.assertEqual(self.parity.paced(clock=slept.append, read=lambda p: next(states)), 240)
        self.assertEqual(slept, [120, 120])

    def test_no_signal_file_configured_never_waits_and_an_unreadable_one_is_a_pause(self):
        self.assertEqual(self.parity.paced(clock=lambda s: self.fail('waited')), 0)
        self.parity.PACE.update(file='/run/pace')
        reads = iter([OSError('gone'), 'GO'])
        def read(path):
            item = next(reads)
            if isinstance(item, Exception):
                raise item
            return item
        self.assertEqual(self.parity.paced(clock=lambda s: None, read=read), 120)

    def test_the_wait_is_between_transactions_only(self):
        import inspect
        source = inspect.getsource(self.parity.source_parity)
        self.assertLess(source.index('proven()\n            paced()'), source.index("db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')\n        if PACE"))


if __name__ == '__main__':
    unittest.main()
