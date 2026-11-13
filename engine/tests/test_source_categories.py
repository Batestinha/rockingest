"""An arbitrary new category works without changing processing or rebuilding source rows."""
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from rockingest_engine import source_categories as categories, views
from rockingest_engine.db import connect, migrate, uid

ACTOR = '11111111-1111-4111-8111-111111111111'


class SourceCategoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        migrate()

    def setUp(self):
        self.context = connect()
        self.db = self.context.__enter__()

    def tearDown(self):
        self.db.rollback()
        self.context.__exit__(None, None, None)

    def category(self, name='Climbing clubs'):
        return categories.save(self.db, ACTOR, uid(), {'name': name, 'description': 'Membership and activities',
            'position': 7, 'archived': False, 'expectedRevision': None})

    def source(self, index=0, parent=None):
        source_id = uid()
        self.db.execute('''INSERT INTO sources(id,identity,kind,display_name,parent_id,created_at)
            VALUES(%s,%s,'file',%s,%s,now()-%s*interval '1 second')''', (source_id, source_id, 'Fixture '+str(index), parent, index))
        return source_id

    def assign(self, source, ids, expected=()):
        return categories.assign(self.db, ACTOR, source, {'categoryIds': ids, 'expectedCategoryIds': list(expected)})

    def edit(self, category, **changes):
        return categories.save(self.db, ACTOR, category['id'], {key: category[key] for key in ('name','description','position','archived')} |
            {'expectedRevision': category['revision']} | changes)

    def test_a_new_category_can_be_assigned_renamed_and_saved_without_a_noop_write(self):
        category = self.category('  Climbing clubs  ')
        source = self.source()
        self.assign(source, [category['id']])
        self.assertEqual(category['name'], 'Climbing clubs')
        renamed = self.edit(category, name='Associações de escalada')
        self.assertEqual(renamed['id'], category['id'])
        self.assertEqual(categories.assignments(self.db, source)['categoryIds'], [category['id']])
        audit_before = self.db.execute('SELECT count(*) n FROM audit').fetchone()['n']
        self.assertEqual(self.edit(renamed), renamed)
        self.assign(source, [category['id']], [category['id']])
        self.assertEqual(self.db.execute('SELECT count(*) n FROM audit').fetchone()['n'], audit_before)

    def test_stale_edits_and_duplicate_names_are_rejected(self):
        category = self.category()
        self.edit(category, name='Clubs')
        with self.assertRaises(HTTPException) as error:
            self.edit(category, description='A stale editor')
        self.assertEqual(error.exception.status_code, 409)
        with self.assertRaises(HTTPException):
            self.category('clubs')

    def test_archive_keeps_assignments_allows_removal_and_blocks_new_assignments_until_restored(self):
        category, source, other = self.category(), self.source(), self.source()
        self.assign(source, [category['id']])
        archived = self.edit(category, archived=True)
        self.assertEqual(categories.assignments(self.db, source)['categoryIds'], [category['id']])
        with self.assertRaises(HTTPException):
            self.assign(other, [category['id']])
        self.assign(source, [], [category['id']])
        self.edit(archived, archived=False)
        self.assign(other, [category['id']])

    def test_assignments_are_multiple_and_stale_changes_do_not_overwrite_them(self):
        first, second, source = self.category(), self.category('Events'), self.source()
        assigned = self.assign(source, [first['id'],second['id']])
        self.assertEqual(set(assigned['categoryIds']), {first['id'],second['id']})
        with self.assertRaises(HTTPException):
            self.assign(source, [first['id']])
        self.assertEqual(categories.assignments(self.db, source), assigned)
        with self.assertRaises(HTTPException):
            self.assign(source, [uid()], assigned['categoryIds'])
        self.assertEqual(categories.assignments(self.db, source), assigned)

    def test_filtering_precedes_pagination_and_processing_counts_do_not_change(self):
        category = self.category('Events')
        sources = [self.source(index) for index in range(35)]
        self.assign(sources[-1], [category['id']])
        def cached(_db, source_ids, **_options):
            return ([{'sourceId': source_id, 'parentSourceId': None, 'processing': False,
                'progress': {'automatedComplete': True, 'facts': {'ready': 1}}} for source_id in source_ids], [])
        with patch.object(views, 'overview_rows', side_effect=cached):
            plain = views.overview(self.db, section='ready_for_review')
            filtered = views.overview(self.db, section='ready_for_review', categories=True, category=category['id'])
            unassigned = views.overview(self.db, section='ready_for_review', categories=True, category='uncategorised', offset=30)
        self.assertNotIn('categories', plain)
        self.assertNotIn(sources[-1], [item['sourceId'] for item in plain['items']])
        self.assertEqual(filtered['total'], 1)
        self.assertEqual(filtered['items'][0]['sourceId'], sources[-1])
        self.assertEqual(filtered['sections'], plain['sections'])
        self.assertEqual(filtered['categoryCounts'][category['id']], 1)
        self.assertEqual(filtered['categoryCounts']['uncategorised'], 34)
        self.assertEqual(unassigned['total'], 34)
        self.assertEqual(len(unassigned['items']), 4)

    def test_category_filter_keeps_linked_family_context_and_cached_rows_unchanged(self):
        category, parent = self.category(), self.source()
        child = self.source(parent=parent)
        self.assign(child, [category['id']])
        cached = [{'sourceId': parent, 'parentSourceId': None, 'processing': False,
                   'progress': {'automatedComplete': True, 'facts': {'reviewed': 1}}},
                  {'sourceId': child, 'parentSourceId': parent, 'processing': True,
                   'progress': {'automatedComplete': False, 'facts': {}}}]
        with patch.object(views, 'overview_rows', return_value=(cached, [])):
            result = views.overview(self.db, section='processing', categories=True, category=category['id'])
        self.assertEqual(result['total'], 1)
        self.assertEqual([item['sourceId'] for item in result['items']], [parent,child])
        self.assertEqual(result['items'][0]['categoryIds'], [])
        self.assertEqual(result['items'][1]['categoryIds'], [category['id']])
        self.assertNotIn('categoryIds', cached[0])


if __name__ == '__main__':
    unittest.main()
