"""A part of a book never asserts the book's own region (sidecar-e7, 2026-11-21): 929 climbs of 13 sources waited for
good on container_map_assessment_pending because every part owed a statement of the WHOLE region's guide maps, which
one part of a split guide can never give; and a climb whose context lacked the region's name read it as "Unnamed
region". Where the owner holds the book region, the climb references it at its accepted revision."""
import inspect
import unittest
from unittest import mock

from rockingest_engine import climb_assembly, climb_assessment
from rockingest_engine.climb_assembly import context_reference, reference_book_region
from rockingest_engine.fact_revisions import wire_digest

SOURCE, BOOK, OTHER = '5b3a2204-0000-5000-8000-000000000001', 'b00c0000-0000-5000-8000-000000000002', 'a0a00000-0000-5000-8000-000000000003'
REGION, AREA = '48a640f1-1c34-59e0-b898-3702b5e5eebd', '261fe570-0584-58db-9bbf-b53274ff4564'


def owner_region(**extra):
    return {'id': REGION, 'kind': 'REGION', 'name': 'Serra de Sintra', 'parentId': None, 'revision': 200,
            'stage': 'DEVELOPMENT_ADVANCED', 'media': [{'kind': 'SOURCE_MAP'}], 'sources': [{'sourceId': 'other'}],
            'establishment': [{'x': 1}], 'characteristics': [{'y': 2}], 'container': {'guideMaps': {}}, **extra}


def candidate(name='Unnamed region', subject=BOOK, region=REGION):
    return {'records': [
        {'id': 'climb', 'fields': {'kind': 'PROBLEM', 'parentId': 'rock'}},
        {'id': AREA, 'fields': {'kind': 'AREA', 'name': 'Tapada', 'parentId': region, 'sources': [{'sourceId': SOURCE, 'subjectId': 'area'}]}},
        {'id': region, 'fields': {'kind': 'REGION', 'name': name, 'parentId': None, 'media': [], 'generated': False,
                                  'sources': [{'sourceId': SOURCE, 'subjectId': subject}]},
         'aliases': ['climbing_ingest:x'], 'evidenceIds': ['e1'], 'replaces': []}], 'errors': []}


def run(cand, owner_records, *, outline=True, book=BOOK):
    with mock.patch('rockingest_engine.climb_work.outline_structure', return_value={'nodes': {}} if outline else None), \
            mock.patch('rockingest_engine.climb_preparation.book_region_subject', return_value=book):
        return reference_book_region(None, {'id': 'v', 'source_id': SOURCE}, cand, {'boundaryRecords': owner_records})


class APartReferencesItsBooksRegion(unittest.TestCase):
    def test_the_governed_region_the_owner_holds_goes_as_a_reference(self):
        cand = candidate()
        self.assertEqual(run(cand, [owner_region()]), [REGION])
        region = cand['records'][2]
        self.assertEqual(region['referenceRevision'], 200)
        self.assertEqual(region['fields']['name'], 'Serra de Sintra')
        for empty in ('media', 'sources', 'establishment', 'characteristics'):
            self.assertEqual(region['fields'][empty], [], empty)
        for absent in ('container', 'information', 'sourceResolution', 'id', 'revision'):
            self.assertNotIn(absent, region['fields'], absent)
        self.assertEqual((region['aliases'], region['evidenceIds'], region['replaces']), ([], [], []))
        self.assertEqual(cand['records'][1]['fields']['parentId'], REGION, 'the area still asserts the region as its parent')

    def test_an_unnamed_region_is_never_sent_over_the_owners_named_record(self):
        for name in ('Unnamed region', 'Sintra mountain range', 'Serra de Sintra'):
            cand = candidate(name)
            run(cand, [owner_region()])
            asserted = [r for r in cand['records'] if r['fields']['kind'] == 'REGION' and 'referenceRevision' not in r]
            self.assertEqual(asserted, [], name)
            self.assertEqual(cand['records'][2]['fields']['name'], 'Serra de Sintra', name)

    def test_only_the_governed_region_the_owner_holds_live(self):
        cases = {'not held': ([], {}), 'archived': ([owner_region(stage='ARCHIVED')], {}),
                 'another kind': ([owner_region(kind='AREA')], {}), 'no outline': ([owner_region()], {'outline': False}),
                 'no book region': ([owner_region()], {'book': None})}
        for why, (records, options) in cases.items():
            cand = candidate()
            self.assertEqual(run(cand, records, **options), [], why)
            self.assertNotIn('referenceRevision', cand['records'][2], why)
        cand = candidate(subject=OTHER)
        self.assertEqual(run(cand, [owner_region()]), [], 'a region read from another subject is not the book region')

    def test_the_reference_matches_what_core_builds(self):
        # core's sourceContextReference: {id, referenceRevision: revision, fields: {...rest, media:[], sources:[],
        # establishment:[], characteristics:[], container/information/sourceResolution undefined}, aliases/evidence/replaces []}
        reference = context_reference(owner_region(information={'a': 1}, sourceResolution={'b': 2}))
        self.assertEqual(set(reference), {'id', 'referenceRevision', 'fields', 'aliases', 'evidenceIds', 'replaces'})
        self.assertEqual(reference['fields']['parentId'], None)
        self.assertEqual(reference['fields']['stage'], 'DEVELOPMENT_ADVANCED')

    def test_persisting_a_candidate_references_first(self):
        source = inspect.getsource(climb_assembly.persist_candidate)
        self.assertLess(source.index('reference_book_region(db, version, candidate, owner)'), source.index('processing_holds('))


class Planned:
    def __init__(self, keys=()):
        self.keys = set(keys)

    def execute(self, sql, params):
        found = params[1] in self.keys
        return type('Result', (), {'fetchone': lambda self: {'?column?': 1} if found else None})()


class AContainersMapQuestionIgnoresItsDisplayName(unittest.TestCase):
    VERSION = {'id': '32403561-78c2-4659-b847-76a626fc215b'}

    def basis(self, name, kind='AREA'):
        return {'policy': 'p', 'element': 'guidebook_map', 'subjectIds': ['s1', 's2'], 'originals': ['page-1'],
                'climb': {'id': AREA, 'kind': kind, 'name': name, 'printedLabel': None, 'whereabouts': None, 'context': []}}

    def dependency(self, db, name, container=True):
        return climb_assessment.question_dependency(db, self.VERSION, AREA, 'guidebook_map', self.basis(name), container, [0, 1])

    def test_a_new_question_is_keyed_without_the_name(self):
        self.assertEqual(self.dependency(Planned(), 'Tapada'), self.dependency(Planned(), 'Unnamed area'))

    def test_a_question_already_planned_under_its_name_keeps_that_key(self):
        from rockingest_engine import climb_omission_evidence as original
        named = wire_digest(self.basis('Tapada'))
        keys = [climb_assessment.stable_id(original.POLICY, self.VERSION['id'], AREA, 'guidebook_map', named, i) for i in (0, 1)]
        self.assertEqual(self.dependency(Planned(keys), 'Tapada'), named)
        self.assertNotEqual(self.dependency(Planned(keys[:1]), 'Tapada'), named, 'partly planned: the stable key')

    def test_other_questions_keep_their_full_identity(self):
        self.assertNotEqual(self.dependency(Planned(), 'Tapada', container=False),
                            self.dependency(Planned(), 'Unnamed area', container=False))


if __name__ == '__main__':
    unittest.main()
