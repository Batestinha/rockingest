"""Intake classification uses the catalogue, captured evidence and human precedence."""
from contextlib import contextmanager
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from rockingest_engine import intake, provider, workflows, source_categories as categories, source_categorization as automatic
from rockingest_engine.db import add_unit, connect, migrate, schedule_next, uid

ACTOR = '11111111-1111-4111-8111-111111111111'


class AutomaticCategoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        migrate()

    def setUp(self):
        self.context = connect()
        self.db = self.context.__enter__()
        self.db.execute("INSERT INTO settings(id,configuration) VALUES(1,'{}') ON CONFLICT DO NOTHING")
        self.category = categories.save(self.db, ACTOR, uid(), {'name': 'Climbing clubs',
            'description': 'Membership, committees and club activities.', 'position': 3, 'archived': False,
            'expectedRevision': None})
        with patch.object(intake, 'schedule_next'):
            self.source = intake.accept(self.db, ACTOR, uid(), 'file', 'Membership brochure.pdf',
                                        original='a'*64, media='application/pdf')
        self.version = self.db.execute('SELECT id FROM versions WHERE source_id=%s', (self.source['id'],)).fetchone()['id']
        self.db.execute("UPDATE units SET receipt='{}' WHERE version_id=%s AND kind='file'", (self.version,))

    def tearDown(self):
        self.db.rollback()
        self.context.__exit__(None, None, None)

    def test_a_new_source_starts_on_the_only_climb_workflow(self):
        # The legacy climb workflow is retired: a guidebook file reads its outline, a web page does not.
        self.assertEqual((self.source['climb_workflow'], self.source['structure_policy']), ('requirements-v1', 'guide-outline-v1'))
        with patch.object(intake, 'schedule_next'):
            page = intake.accept(self.db, ACTOR, uid(), 'web', 'Gym page', url='https://example.invalid/' + uid())
        self.assertEqual((page['climb_workflow'], page['structure_policy']), ('requirements-v1', None))

    @contextmanager
    def connection(self):
        yield self.db

    def page(self, number=1, text='Members elect the committee and organise weekly climbing outings.', image=None, kind='page', component=False):
        unit = add_unit(self.db, self.version, kind, str(number), {'number': number, 'componentOnly': component})
        self.db.execute("UPDATE units SET receipt='{}' WHERE id=%s", (unit,))
        page = uid()
        self.db.execute('''INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256,image_blob)
            VALUES(%s,%s,%s,%s,'Source page',%s,%s,%s,%s)''',
            (page, self.version, unit, number, text, 'b'*64, 'b'*64, image))
        return page

    def unit(self):
        return self.db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s',
                               (self.version, automatic.KIND)).fetchone()

    def prepared(self):
        automatic.prepare(self.db, self.version)
        return self.unit()

    def result(self, identifiers=None):
        return {'categoryIds': identifiers if identifiers is not None else [self.category['id']],
                'reason': 'The captured source describes membership and club activities.'}

    def assign(self, selected, expected=()):
        return categories.assign(self.db, ACTOR, self.source['id'],
                                 {'categoryIds': selected, 'expectedCategoryIds': list(expected)})

    def selected(self):
        return categories.assignments(self.db, self.source['id'])['categoryIds']

    def edit_category(self, **changes):
        return categories.save(self.db, ACTOR, self.category['id'],
            {key: self.category[key] for key in ('name', 'description', 'position', 'archived')} |
            {'expectedRevision': self.category['revision']} | changes)

    def test_intake_adds_one_durable_task_and_duplicate_upload_does_not_restart_it(self):
        unit = self.unit()
        self.assertIsNone(unit['receipt'])
        self.assertNotIn('catalog', unit['input'])
        with patch.object(intake, 'schedule_next') as schedule:
            prior = intake.accept(self.db, ACTOR, self.source['identity'], 'file', 'Renamed.pdf', original='a'*64)
        schedule.assert_not_called()
        self.assertEqual(prior['id'], self.source['id'])
        self.assertEqual(self.unit()['id'], unit['id'])

    def test_file_waits_for_context_then_freezes_bounded_evidence_and_catalog(self):
        add_unit(self.db, self.version, 'page', 'pending', {})
        self.page(text='Copyright')
        self.assertNotIn('catalog', self.prepared()['input'])
        for number in range(2, 10):
            self.page(number, 'Text '+('a'*10000))
        unit = self.prepared()
        self.assertEqual(len(unit['input']['evidence']), automatic.MAX_PAGES)
        self.assertTrue(all(len(p['text']) <= automatic.TEXT_PER_PAGE for p in unit['input']['evidence']))
        self.edit_category(description='Changed after this snapshot')
        self.assertEqual(self.prepared()['input'], unit['input'])

    def test_website_root_is_classified_while_other_urls_are_still_capturing(self):
        self.db.execute("UPDATE sources SET kind='web',url='https://example.org/' WHERE id=%s", (self.source['id'],))
        add_unit(self.db, self.version, 'capture', 'later', {'url': 'https://example.org/later'})
        self.page(kind='capture')
        self.assertIn('catalog', self.prepared()['input'])

    def test_scan_supplies_images_and_excludes_component_assets(self):
        for number in range(1, 9):
            self.page(number, '', image=str(number)*64, kind='asset' if number == 1 else 'page', component=number == 1)
        data = self.prepared()['input']
        self.assertEqual(data['images'], ['2'*64, '3'*64, '4'*64])
        self.assertEqual([p.get('imageAttachment') for p in data['evidence'][:3]], [1, 2, 3])
        self.assertEqual(data['evidence'][0]['number'], 2)

    def test_provider_gets_arbitrary_active_catalogue_and_captured_content(self):
        archived = categories.save(self.db, ACTOR, uid(), {'name': 'Old category', 'description': '',
            'position': 4, 'archived': True, 'expectedRevision': None})
        self.page()
        unit = self.prepared()
        with patch.object(automatic, 'connect', self.connection), \
             patch.object(provider, 'invoke', return_value={'output': self.result(), 'provider': {'model': 'configured'}}) as call:
            result = automatic.perform(unit)
        self.assertEqual(call.call_args.args[0], 'topo_extraction')
        self.assertIn(self.category['id'], call.call_args.args[1])
        self.assertIn(self.category['description'], call.call_args.args[1])
        self.assertIn('Members elect the committee', call.call_args.args[1])
        self.assertNotIn(archived['id'], call.call_args.args[1])
        self.assertNotIn('uniqueItems', call.call_args.args[2]['properties']['categoryIds'])
        self.assertEqual(result['categoryIds'], [self.category['id']])
        automatic.commit(self.db, unit, result)
        self.assertEqual(self.selected(), [self.category['id']])
        assignment = self.db.execute('SELECT assigned_by FROM source_category_assignments WHERE source_id=%s', (self.source['id'],)).fetchone()
        self.assertIsNone(assignment['assigned_by'])
        event = self.db.execute("SELECT * FROM audit WHERE resource_id=%s AND action='source.categories_automatically_assigned'", (self.source['id'],)).fetchone()
        self.assertIsNone(event['actor_id'])
        self.assertEqual(event['details']['unitId'], str(unit['id']))
        automatic.commit(self.db, unit, result)
        self.assertEqual(self.db.execute("SELECT count(*) n FROM audit WHERE resource_id=%s AND action='source.categories_automatically_assigned'", (self.source['id'],)).fetchone()['n'], 1)
        self.assertEqual(self.db.execute('SELECT count(*) n FROM facts WHERE version_id=%s', (self.version,)).fetchone()['n'], 0)

    def test_manual_selection_before_processing_avoids_the_provider_call(self):
        self.page()
        unit = self.prepared()
        self.assign([self.category['id']])
        with patch.object(automatic, 'connect', self.connection), patch.object(provider, 'invoke') as call:
            result = automatic.perform(unit)
        call.assert_not_called()
        automatic.commit(self.db, unit, result)
        self.assertEqual(self.unit()['receipt']['status'], 'skipped')
        self.assertEqual(self.selected(), [self.category['id']])

    def test_explicit_empty_selection_wins_an_inflight_classification_and_is_idempotent(self):
        self.page()
        unit = self.prepared()
        self.assign([])
        before = self.db.execute('SELECT count(*) n FROM audit').fetchone()['n']
        self.assign([])
        self.assertEqual(self.db.execute('SELECT count(*) n FROM audit').fetchone()['n'], before)
        automatic.commit(self.db, unit, self.result())
        self.assertEqual(self.selected(), [])
        self.assertEqual(self.unit()['receipt']['status'], 'skipped')
        self.assertTrue(self.db.execute('SELECT categories_manual FROM sources WHERE id=%s', (self.source['id'],)).fetchone()['categories_manual'])

    def test_human_save_beats_a_new_automatic_result_but_not_a_conflicting_human(self):
        self.page()
        automatic.commit(self.db, self.prepared(), self.result())
        self.assign([], [])  # Editor loaded before the automatic result arrived.
        self.assertEqual(self.selected(), [])
        with self.assertRaises(HTTPException) as error:
            self.assign([self.category['id']], [self.category['id']])
        self.assertEqual(error.exception.status_code, 409)

    def test_archived_or_renamed_category_is_not_assigned_from_a_stale_response(self):
        self.page()
        unit = self.prepared()
        self.edit_category(archived=True)
        automatic.commit(self.db, unit, self.result())
        self.assertEqual(self.selected(), [])
        self.assertEqual(self.unit()['receipt']['reason'], 'category_catalog_changed')

    def test_renamed_description_is_not_applied_with_old_meaning(self):
        self.page()
        unit = self.prepared()
        self.edit_category(description='Competition results and rankings')
        automatic.commit(self.db, unit, self.result())
        self.assertEqual(self.selected(), [])
        self.assertEqual(self.unit()['receipt']['reason'], 'category_catalog_changed')

    def test_unknown_duplicate_and_unmatched_choices_never_create_assignments(self):
        self.page()
        unit = self.prepared()
        for identifiers in ([uid()], [self.category['id'], self.category['id']], []):
            with self.subTest(identifiers=identifiers), patch.object(automatic, 'connect', self.connection), \
                 patch.object(provider, 'invoke', return_value={'output': self.result(identifiers), 'provider': {}}):
                result = automatic.perform(unit)
                self.assertEqual(result['categoryIds'], [])
        automatic.commit(self.db, unit, self.result([]))
        self.assertEqual(self.selected(), [])
        self.assertEqual(self.unit()['receipt']['status'], 'uncategorised')

    def test_empty_catalog_or_empty_capture_finishes_without_paid_work(self):
        self.assertEqual(self.prepared()['receipt']['reason'], 'no_captured_content')
        self.db.execute('UPDATE units SET receipt=NULL,completed_at=NULL WHERE id=%s', (self.unit()['id'],))
        self.db.execute('UPDATE source_categories SET archived=true WHERE NOT archived')
        self.page()
        self.assertEqual(self.prepared()['receipt']['reason'], 'no_active_categories')

    def test_superseded_version_cannot_assign_categories(self):
        self.page()
        unit = self.prepared()
        self.db.execute('UPDATE versions SET current=false WHERE id=%s', (self.version,))
        automatic.commit(self.db, unit, self.result())
        self.assertEqual(self.selected(), [])
        self.assertEqual(self.unit()['receipt']['status'], 'skipped')


class IntakeCategorySchedulingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from test_engine import PersistenceTests
        PersistenceTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        from test_engine import PersistenceTests
        PersistenceTests.tearDownClass.__func__(cls)

    def legacy_source(self, db):
        with patch.object(intake, 'schedule_next'):
            source = intake.accept(db, ACTOR, uid(), 'file', 'Existing source.pdf', original='a'*64)
        version = db.execute('SELECT id FROM versions WHERE source_id=%s', (source['id'],)).fetchone()['id']
        db.execute('DELETE FROM units WHERE version_id=%s AND kind=%s', (version, automatic.KIND))
        return source, version

    def test_backfill_is_bounded_durable_and_idempotent(self):
        with connect() as db:
            sources = [self.legacy_source(db) for _ in range(2)]
            identifiers = [str(s['id']) for s, _ in sources]
            first = automatic.backfill(db, limit=1, source_ids=identifiers)
            second = automatic.backfill(db, limit=1, source_ids=identifiers)
            self.assertEqual(len(first), 1)
            self.assertEqual(len(second), 1)
            self.assertEqual({row['sourceId'] for row in first + second}, set(identifiers))
            self.assertEqual(automatic.backfill(db, source_ids=identifiers), [])
            for item in first + second:
                unit = db.execute('SELECT * FROM units WHERE id=%s', (item['unitId'],)).fetchone()
                self.assertEqual(add_unit(db, item['versionId'], automatic.KIND, automatic.RECIPE,
                                         {'recipe': automatic.RECIPE}), item['unitId'])
                self.assertIsNone(unit['workflow_id'])
                self.assertNotIn('catalog', unit['input'])
                workflow = db.execute('SELECT name,queue_name,status FROM dbos.workflow_status WHERE workflow_uuid=%s',
                                      ('categorize:prepare:'+item['unitId'],)).fetchone()
                self.assertEqual(workflow, {'name': 'advance_source', 'queue_name': 'control', 'status': 'ENQUEUED'})
                audits = db.execute("SELECT actor_id FROM audit WHERE resource_id=%s AND action='source.categories_backfill_queued'",
                                    (item['sourceId'],)).fetchall()
                self.assertEqual(audits, [{'actor_id': None}])
            with self.assertRaises(ValueError):
                automatic.backfill(db, limit=101)
            db.rollback()

    def test_backfill_preserves_human_choices_retired_sources_and_prior_jobs(self):
        with connect() as db:
            manual, _ = self.legacy_source(db)
            categories.assign(db, ACTOR, manual['id'], {'categoryIds': [], 'expectedCategoryIds': []})
            assigned, _ = self.legacy_source(db)
            category = categories.catalog(db)[0]
            db.execute('INSERT INTO source_category_assignments(source_id,category_id) VALUES(%s,%s)',
                       (assigned['id'], category['id']))
            retired, _ = self.legacy_source(db)
            db.execute('UPDATE sources SET retired_at=now() WHERE id=%s', (retired['id'],))
            superseded, old_version = self.legacy_source(db)
            db.execute('UPDATE versions SET current=false WHERE id=%s', (old_version,))
            prior, prior_version = self.legacy_source(db)
            old_job = add_unit(db, prior_version, automatic.KIND, automatic.RECIPE, {})
            db.execute("UPDATE units SET receipt='{}' WHERE id=%s", (old_job,))
            selected = [s['id'] for s in (manual, assigned, retired, superseded, prior)]
            self.assertEqual(automatic.backfill(db, source_ids=selected), [])
            self.assertEqual(db.execute('SELECT count(*) AS n FROM source_category_assignments WHERE source_id=%s',
                                        (assigned['id'],)).fetchone()['n'], 1)
            db.rollback()

    def test_category_completion_advances_without_an_interpretation_id(self):
        with connect() as db:
            source, version = self.legacy_source(db)
            item = automatic.backfill(db, source_ids=[source['id']])[0]
            unit = db.execute('SELECT * FROM units WHERE id=%s', (item['unitId'],)).fetchone()
            workflows.commit_result(db, unit, None, None,
                                    {'status': 'uncategorised', 'reason': 'insufficient_evidence', 'categoryIds': []})
            @contextmanager
            def connection():
                yield db
            with patch.object(workflows, 'connect', connection), patch.object(workflows, 'schedule_next') as advance, \
                 patch('rockingest_engine.throughput.record_pages') as record:
                workflows.advance_source_once(str(version), item['unitId'])
            advance.assert_called_once_with(db, str(version))
            record.assert_not_called()
            self.assertIsNotNone(db.execute('SELECT receipt FROM units WHERE id=%s', (item['unitId'],)).fetchone()['receipt'])
            db.rollback()

    def test_capture_completion_admits_the_intake_classifier_to_durable_inference(self):
        with connect() as db:
            source = intake.accept(db, ACTOR, uid(), 'file', 'Uploaded source.pdf', original='a'*64)
            version = db.execute('SELECT id FROM versions WHERE source_id=%s', (source['id'],)).fetchone()['id']
            classifier = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s', (version, automatic.KIND)).fetchone()
            self.assertIsNone(classifier['workflow_id'])
            db.execute("UPDATE units SET receipt='{}' WHERE version_id=%s AND kind='file'", (version,))
            page_unit = add_unit(db, version, 'page', '1', {'number': 1})
            db.execute("UPDATE units SET receipt='{}' WHERE id=%s", (page_unit,))
            db.execute('''INSERT INTO pages(id,version_id,unit_id,number,title,text,blob,sha256)
                VALUES(%s,%s,%s,1,'Uploaded source','Annual membership and club activities',%s,%s)''',
                (uid(), version, page_unit, 'b'*64, 'b'*64))
            schedule_next(db, version)
            scheduled = db.execute('SELECT * FROM units WHERE id=%s', (classifier['id'],)).fetchone()
            self.assertIn('catalog', scheduled['input'])
            workflow = db.execute('SELECT queue_name,status FROM dbos.workflow_status WHERE workflow_uuid=%s',
                                  (scheduled['workflow_id'],)).fetchone()
            self.assertEqual(workflow, {'queue_name': 'inference', 'status': 'ENQUEUED'})
            before = scheduled['workflow_id']
            schedule_next(db, version)
            self.assertEqual(db.execute('SELECT workflow_id FROM units WHERE id=%s', (classifier['id'],)).fetchone()['workflow_id'], before)
            db.rollback()


if __name__ == '__main__':
    unittest.main()
