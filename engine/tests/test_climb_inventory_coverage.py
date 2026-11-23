"""Unseen outline sectors receive native work, never an inferred empty inventory."""
from unittest.mock import patch

from psycopg.types.json import Jsonb

from rockingest_engine import climb_execution, climb_inventory as inventory, climb_work as work
from rockingest_engine import guide_outline as outline
from rockingest_engine.db import connect, uid
import test_guide_outline as fixtures


class InventoryCoverageTests(fixtures.GuideOutlineTests):
    def coverage_fixture(self, sectors=1):
        f = self.fixture()
        with connect() as db:
            db.execute('''UPDATE sources SET climb_workflow=%s,structure_policy=%s,
                climb_inventory_policy=%s,auto_publish=false WHERE id=%s''',
                (work.POLICY, outline.POLICY, inventory.POLICY, f['source']))
            version = db.execute('SELECT * FROM versions WHERE id=%s', (f['version'],)).fetchone()
            outline.ensure(db, version)
            read = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s',
                              (f['version'], outline.READ)).fetchone()
            proposal = {'nodes': [fixtures._node('region', 'REGION', None),
                                   fixtures._node('area', 'AREA', 'region'),
                                   *[fixtures._node('sector'+str(i), 'SECTOR', 'area') for i in range(sectors)]],
                        'legacy': [{'subjectId': p['subjectId'], 'disposition': 'UNRESOLVED',
                                    'nodeId': None, 'reason': 'Synthetic reading not placed in a sector'}
                                   for p in read['input']['outlineInput']['legacyPlaces']], 'summary': ''}
            outline.commit(db, read, {**proposal, 'provider': {}})
            verify = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s',
                                (f['version'], outline.VERIFY)).fetchone()
            outline.commit(db, verify, {'verified': True, 'findings': [], 'summary': 'Synthetic review', 'provider': {}})
        return f

    def stage(self):
        stages = dict(climb_execution.stages())
        self.assertIn('inventory_coverage', stages,
                      'Native maintenance must visit sectors that no existing climb has requested')
        return stages['inventory_coverage']

    def assert_admitted(self, db, unit, expected=True):
        self.assertEqual(bool(work.eligible_units(db, [unit])), expected)
        self.assertEqual(bool(db.execute('SELECT 1 FROM units u WHERE u.id=%s AND '+work.preparation_sql(),
                                         (unit['id'],)).fetchone()), expected)
        scope='(SELECT version_id FROM preparation_scope)'
        scoped=db.execute(f'''WITH preparation_scope AS (SELECT %s::uuid version_id)
            SELECT 1 FROM units u WHERE u.id=%s AND u.version_id={scope} AND
            {work.preparation_sql(version_sql=scope)}''', (unit['version_id'],unit['id'])).fetchone()
        self.assertEqual(bool(scoped), expected)

    def test_unread_sector_is_planned_and_checked_without_a_climb_or_acceptance(self):
        f = self.coverage_fixture()
        with connect() as db, db.transaction(force_rollback=True), patch('rockingest_engine.provider.invoke') as native:
            db.execute('UPDATE sources SET retired_at=now() WHERE id<>%s', (f['source'],))
            facts = db.execute('SELECT * FROM facts WHERE version_id=%s ORDER BY id', (f['version'],)).fetchall()
            self.assertEqual(self.stage()(db), 1)
            read = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s',
                              (f['version'], inventory.READ)).fetchone()
            self.assertEqual(read['input']['inventoryInput']['readings'], [])
            self.assertTrue(read['input']['inventoryInput']['pages'], 'The native reader receives original cited pages')
            self.assertIsNone(read['receipt'])
            self.assertEqual(self.stage()(db), 0, 'No duplicate reading is planned')
            self.assert_admitted(db, read)
            from rockingest_engine.climb_work_order import preparation
            self.assertEqual(preparation(db, read, inventory.KINDS)['id'], read['id'])
            sector = read['input']['sectorSubjectId']
            requirement = inventory.requirement(db, {'id': f['version']}, sector)
            self.assertIsNone(requirement['receipt'])
            self.assertIsNone(inventory.adopted(db, f['version'], sector))
            inventory.commit(db, read, {'climbs': [], 'readings': [], 'summary': 'Synthetic reader only', 'provider': {}})
            verify = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s',
                                (f['version'], inventory.VERIFY)).fetchone()
            self.assert_admitted(db, verify)
            self.assertIsNone(inventory.adopted(db, f['version'], sector), 'A reading is not independent verification')
            inventory.commit(db, verify, {'verified': True, 'findings': [], 'summary': 'Synthetic verification', 'provider': {}})
            self.assertIsNotNone(inventory.adopted(db, f['version'], sector))
            self.assert_admitted(db, verify, False)
            self.assertEqual(self.stage()(db), 0)
            self.assertEqual(db.execute('SELECT * FROM facts WHERE version_id=%s ORDER BY id', (f['version'],)).fetchall(), facts)
            for table in ('climb_work', 'climb_outbox'):
                self.assertEqual(db.execute('SELECT count(*) n FROM '+table+' WHERE version_id=%s',
                                            (f['version'],)).fetchone()['n'], 0)
            native.assert_not_called()

    def test_coverage_plans_one_sector_at_a_time_and_honours_source_scope(self):
        f = self.coverage_fixture(sectors=2)
        with connect() as db, db.transaction(force_rollback=True):
            db.execute('UPDATE sources SET retired_at=now() WHERE id<>%s', (f['source'],))
            changes = [('climb_inventory_policy', None), ('structure_policy', None),
                       ('climb_workflow', 'legacy'), ('climb_rollout_subjects', [uid()])]
            for column, value in changes:
                with self.subTest(column=column), db.transaction(force_rollback=True):
                    db.execute('UPDATE sources SET '+column+'=%s WHERE id=%s', (value, f['source']))
                    self.assertEqual(self.stage()(db), 0)
            with db.transaction(force_rollback=True):
                db.execute('UPDATE sources SET retired_at=now() WHERE id=%s', (f['source'],))
                self.assertEqual(self.stage()(db), 0)
            with db.transaction(force_rollback=True):
                db.execute('UPDATE versions SET current=false WHERE id=%s', (f['version'],))
                self.assertEqual(self.stage()(db), 0)
            self.assertEqual(self.stage()(db), 1)
            read = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s',
                              (f['version'], inventory.READ)).fetchone()
            for column, value in changes:
                with self.subTest(admission=column), db.transaction(force_rollback=True):
                    db.execute('UPDATE sources SET '+column+'=%s WHERE id=%s', (value, f['source']))
                    if column != 'climb_workflow':
                        self.assert_admitted(db, read, False)
            self.assertEqual(self.stage()(db), 1)
            self.assertEqual(self.stage()(db), 0)
            self.assertEqual(db.execute('SELECT count(*) n FROM units WHERE version_id=%s AND kind=%s',
                                        (f['version'], inventory.READ)).fetchone()['n'], 2)

    def test_unbound_or_differently_scoped_units_do_not_gain_coverage_admission(self):
        f = self.coverage_fixture()
        with connect() as db, db.transaction(force_rollback=True):
            db.execute('UPDATE sources SET retired_at=now() WHERE id<>%s', (f['source'],))
            self.assertEqual(self.stage()(db), 1)
            read = db.execute('SELECT * FROM units WHERE version_id=%s AND kind=%s',
                              (f['version'], inventory.READ)).fetchone()
            for changed in ({'sectorSubjectId': uid()}, {'policy': 'different-policy'}, {'stage': inventory.ROCKS}):
                with self.subTest(changed=changed), db.transaction(force_rollback=True):
                    altered = {**read, 'input': {**read['input'], **changed}}
                    db.execute('UPDATE units SET input=%s WHERE id=%s', (Jsonb(altered['input']), read['id']))
                    self.assert_admitted(db, altered, False)
            db.execute('UPDATE climb_requirements SET work_ids=\'{}\' WHERE version_id=%s AND kind=%s',
                       (f['version'], inventory.REQUIREMENT))
            self.assert_admitted(db, read, False)

    def test_busy_source_is_skipped_then_planned_after_its_lock_is_released(self):
        f = self.coverage_fixture()
        with connect() as blocking:
            blocking.execute('SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE', (f['version'],))
            with connect() as db, db.transaction(force_rollback=True):
                db.execute('UPDATE sources SET retired_at=now() WHERE id<>%s', (f['source'],))
                self.assertEqual(self.stage()(db), 0)
                self.assertIsNone(db.execute('SELECT id FROM units WHERE version_id=%s AND kind=%s',
                                             (f['version'], inventory.READ)).fetchone())
                blocking.rollback()
                self.assertEqual(self.stage()(db), 1)
