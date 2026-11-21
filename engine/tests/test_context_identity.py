"""A place the owner holds under one record is never sent again under another (Serra da Freita, 2026-11-21: an outline
written after delivery re-identified the delivered sector, area and region; only a colliding parking alias kept a second
set of containers from the owner)."""
import inspect
import unittest

from rockingest_engine import climb_assembly
from rockingest_engine.climb_assembly import unresolved_context_identity

SOURCE = 'a37230ff-ae85-4623-8b03-01c23b9ed225'
OLD, NODE, LEGACY = 'e1e6d8bf', 'a7ba38bb-node', '2883ac15-legacy'


def owner(kind='SECTOR'):
    return {'aliases': [[f'climbing_ingest:{SOURCE}:{LEGACY}', OLD], [f'{SOURCE}:{LEGACY}', OLD]],
            'records': [{'record': {'id': OLD, 'kind': kind}, 'contributions': []}], 'heads': []}


def candidate(sector_id, sources=(NODE, LEGACY), source=SOURCE, **extra):
    sector = {'id': sector_id, 'aliases': [f'climbing_ingest:{SOURCE}:{NODE}'], **extra,
              'fields': {'kind': 'SECTOR', 'sources': [{'sourceId': source, 'subjectId': s} for s in sources]}}
    climb = {'id': 'climb', 'aliases': [], 'fields': {'kind': 'PROBLEM', 'sources': [{'sourceId': SOURCE, 'subjectId': 'c1'}]}}
    return {'records': [climb, sector], 'errors': []}


class OnePlaceOneRecord(unittest.TestCase):
    def test_the_serra_da_freita_shape_is_held(self):
        self.assertEqual(unresolved_context_identity(candidate('4a0cd923'), owner(), SOURCE),
                         ['context_identity_unresolved:4a0cd923'])

    def test_the_place_kept_on_its_delivered_record_goes(self):
        self.assertEqual(unresolved_context_identity(candidate(OLD), owner(), SOURCE), [])

    def test_a_genuinely_new_place_goes(self):
        self.assertEqual(unresolved_context_identity(candidate('4a0cd923', sources=(NODE,)), owner(), SOURCE), [])
        self.assertEqual(unresolved_context_identity(candidate('4a0cd923'), {'aliases': [], 'records': []}, SOURCE), [])

    def test_a_reading_held_as_another_kind_is_not_this_place(self):
        # An earlier rock reading inside the sector (INSIDE) is the boulder's record, not a second sector.
        self.assertEqual(unresolved_context_identity(candidate('4a0cd923'), owner('BOULDER'), SOURCE), [])

    def test_another_sources_subject_and_a_reference_are_not_judged_here(self):
        self.assertEqual(unresolved_context_identity(candidate('4a0cd923', source='other-source'), owner(), SOURCE), [])
        self.assertEqual(unresolved_context_identity(candidate('4a0cd923', referenceRevision=3), owner(), SOURCE), [])

    def test_checked_before_the_assembly_state_is_decided(self):
        source = inspect.getsource(climb_assembly.persist_candidate)
        guard = source.index("unresolved_context_identity(candidate, owner, version['source_id'])")
        self.assertLess(guard, source.index("state = 'failed' if any(e.startswith('assembly_failed:')"))
        self.assertLess(guard, source.index('queue(db, version, payload, owner)'))


if __name__ == '__main__':
    unittest.main()
