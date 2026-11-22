"""Categorisation: a person's choice, then structural rules, then AI, kept current (user, 2026-11-21).

13 of 94 top-level sources stayed uncategorised: blocked websites waited for pages forever, archives (whose content lives
in their files) were judged empty, and gyms were judged no fit. A sports complex or club counts as a gym when its wall is
publicly accessible."""
import inspect
import pathlib
import unittest
from unittest.mock import patch

from rockingest_engine import source_categorization as sc, workflows

TOPOS, GYMS = 'c1a5c7a0-9c01-4a8c-917c-4526e17da56e', '7697cafa-145c-43c3-8120-90628d812aad'


class Result:
    def __init__(self, rows):
        self.rows = rows

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


class FakeDb:
    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def execute(self, sql, params=None):
        self.calls.append((sql, params))
        for needle, rows in self.answers:
            if needle in sql:
                return Result(rows(params) if callable(rows) else rows)
        return Result([])


SIGNALS = ('FROM source_categories WHERE signal IS NOT NULL', [{'id': TOPOS, 'signal': 'climbing_records'},
                                                               {'id': GYMS, 'signal': 'public_climbing_facility'}])


def signals(policy=None, climbs=False, venues=0, private=0):
    return ('AS climbs', [{'reading_policy': policy, 'climbs': climbs, 'venues': venues, 'private': private}])


def source(**values):
    return {'id': 'S', 'kind': 'web', 'parent_id': None, 'scope': 'website', 'categories_manual': False, **values}


class Signals(unittest.TestCase):
    def test_a_source_listing_climbs_is_a_topo_and_a_facility_is_a_gym_unless_every_venue_read_is_private(self):
        self.assertEqual(sc.source_signals(FakeDb([signals(climbs=True)]), 'S'), {'climbing_records': True})
        self.assertEqual(sc.source_signals(FakeDb([signals(sc.FACILITY_POLICY)]), 'S'), {'public_climbing_facility': True},
                         'unread, or a reading with no venues: added as a gym, nothing says it is private')
        self.assertEqual(sc.source_signals(FakeDb([signals(sc.FACILITY_POLICY, venues=2, private=1)]), 'S'),
                         {'public_climbing_facility': True})
        self.assertEqual(sc.source_signals(FakeDb([signals(sc.FACILITY_POLICY, venues=1, private=1)]), 'S'),
                         {'public_climbing_facility': False})

    def test_the_signals_read_the_adopted_reading_and_live_climb_work_only(self):
        fake = FakeDb([signals()])
        sc.source_signals(fake, 'S')
        sql = fake.calls[0][0]
        self.assertIn("venue->>'access'='PRIVATE'", sql, 'the adopted reading keeps access as a flat string')
        self.assertIn('FROM facility_readings r', sql)
        self.assertIn("w.state NOT IN ('withdrawn','superseded')", sql)
        self.assertIn('v.current', sql)


class Rules(unittest.TestCase):
    def test_rules_choose_the_categories_that_opted_into_a_signal(self):
        self.assertEqual(sc.rule_categories(FakeDb([SIGNALS, signals(climbs=True)]), source()), ([TOPOS], 'rules:climbing_records'))
        self.assertEqual(sc.rule_categories(FakeDb([SIGNALS, signals(sc.FACILITY_POLICY)]), source()),
                         ([GYMS], 'rules:public_climbing_facility'))
        self.assertIsNone(sc.rule_categories(FakeDb([signals(climbs=True)]), source()), 'no category opted in: AI decides')

    def test_an_archive_takes_its_files_categories_and_waits_while_they_have_none(self):
        archive = source(kind='file', scope='page')
        members = ('JOIN source_category_assignments a ON a.source_id=c.id', [{'category_id': TOPOS}])
        children = ('SELECT count(*) n FROM sources c', [{'n': 11}])
        self.assertEqual(sc.rule_categories(FakeDb([SIGNALS, signals(), children, members]), archive), ([TOPOS], 'rules:archive_members'))
        self.assertIsNone(sc.rule_categories(FakeDb([SIGNALS, signals(), children]), archive))

    def test_a_linked_file_takes_its_websites_categories_and_a_private_wall_is_no_gym(self):
        linked = source(kind='file', parent_id='P', scope='attachment')
        parent = ('FROM source_category_assignments WHERE source_id=%s', [{'category_id': GYMS}])
        with patch.object(sc.source_categories, 'assignments', return_value={'sourceId': 'P', 'categoryIds': [GYMS]}):
            self.assertEqual(sc.rule_categories(FakeDb([SIGNALS, signals(), parent]), linked), ([GYMS], 'rules:linked_from_parent'))
        self.assertEqual(sc.rule_categories(FakeDb([SIGNALS, signals(sc.FACILITY_POLICY, venues=1, private=1)]), source()),
                         ([], 'rules:not_publicly_accessible'))

    def test_a_persons_choice_is_never_touched(self):
        fake = FakeDb([SIGNALS, signals(climbs=True)])
        self.assertIsNone(sc.apply_rules(fake, source(categories_manual=True)))
        self.assertEqual(fake.calls, [])

    def test_a_manual_edit_committed_after_the_sweep_snapshot_wins_at_the_write_boundary(self):
        stale = source(version_id='V')
        db = FakeDb([('FOR UPDATE OF s', [{**stale, 'categories_manual': True}])])
        with patch.object(sc, 'rule_categories', return_value=([GYMS], 'rules:public_climbing_facility')), \
                patch.object(sc.source_categories, 'assignments', return_value={'categoryIds': [TOPOS]}):
            self.assertIsNone(sc.apply_rules(db, stale))
        self.assertEqual(len(db.calls), 2)
        self.assertIn('rockingest-source-categories', db.calls[0][0])
        self.assertIn('FOR UPDATE OF s', db.calls[1][0])

    def test_an_unchanged_sweep_takes_no_category_or_source_write_locks(self):
        db = FakeDb([])
        decision = ([GYMS], 'rules:public_climbing_facility')
        with patch.object(sc, 'rule_categories', return_value=decision), \
                patch.object(sc.source_categories, 'assignments', return_value={'categoryIds': [GYMS]}):
            self.assertEqual(sc.apply_rules(db, source(version_id='V')), decision)
        self.assertEqual(db.calls, [])


class Sweep(unittest.TestCase):
    def sweep(self, rows, last, pages=True, assigned=(), decided=None):
        fake = FakeDb([signals(), ('pg_try_advisory_xact_lock', [{'acquired': True}]), ('JOIN versions v ON v.source_id=s.id AND v.current', rows),
                       ('FOR UPDATE OF s', rows), ('ORDER BY (receipt IS NULL) DESC', [last] if last else []), ('FROM pages WHERE', [{'?': 1}] if pages else []),
                       ('SELECT count(*) n FROM units', [{'n': 1 if last else 0}])])
        with patch.object(sc, 'apply_rules', return_value=decided), \
                patch.object(sc.source_categories, 'assignments', return_value={'categoryIds': list(assigned)}), \
                patch.object(sc.source_categories, 'catalog', return_value=[{'id': GYMS, 'name': 'Gyms', 'description': 'new', 'archived': False}]), \
                patch.object(sc, 'add_unit', return_value='U') as add, patch.object(sc, 'enqueue') as enqueue, patch.object(sc, 'audit'):
            done = sc.maintain(fake, force=True)
        return done, add, enqueue

    def test_rules_decide_first_and_no_ai_is_asked(self):
        done, add, _ = self.sweep([source(version_id='V')], None, decided=([TOPOS], 'rules:climbing_records'))
        self.assertEqual(done, {'ruled': 1, 'reading': 0, 'waiting': 0})
        add.assert_not_called()

    def test_no_content_yet_is_a_wait_and_is_read_again_once_content_exists(self):
        empty = {'receipt': {'status': 'uncategorised', 'reason': 'no_captured_content'}, 'input': {}}
        done, add, _ = self.sweep([source(version_id='V')], empty, pages=False)
        self.assertEqual(done['waiting'], 1)
        add.assert_not_called()
        done, add, enqueue = self.sweep([source(version_id='V')], empty, pages=True)
        self.assertEqual(done['reading'], 1)
        self.assertEqual(add.call_args.args[3], sc.RECIPE + ':2', 'a second reading of the version has its own key')
        enqueue.assert_called_once()

    def test_a_judged_reading_is_asked_again_only_when_the_catalogue_changed(self):
        judged = {'receipt': {'status': 'uncategorised', 'reason': 'A multisport complex; climbing is one activity.'},
                  'input': {'catalog': [{'id': GYMS, 'name': 'Gyms', 'description': 'new'}]}}
        self.assertEqual(self.sweep([source(version_id='V')], judged)[0]['reading'], 0)
        judged['input']['catalog'][0]['description'] = 'old'
        self.assertEqual(self.sweep([source(version_id='V')], judged)[0]['reading'], 1)

    def test_categorised_sources_and_linked_files_never_get_a_reading_from_the_sweep(self):
        self.assertEqual(self.sweep([source(version_id='V')], None, assigned=[TOPOS])[0]['reading'], 0)
        self.assertEqual(self.sweep([source(version_id='V', scope='attachment', parent_id='P')], None)[0]['reading'], 0)


class Wiring(unittest.TestCase):
    def test_rules_run_before_any_ai_input_is_frozen_and_the_sweep_runs_in_maintenance(self):
        prepare = inspect.getsource(sc.prepare)
        self.assertLess(prepare.index('_apply_locked_rules(db, source)'), prepare.index('source_categories.catalog(db)'))
        self.assertIn("_maintenance_step(db, 'maintain_categories', maintain_categories)", inspect.getsource(workflows))

    def test_the_migration_names_the_starters_once_and_rewords_gyms_only_from_the_starter_text(self):
        sql = pathlib.Path(sc.__file__).with_name('migration_070.sql').read_text()
        self.assertIn("CHECK (signal IS NULL OR signal IN ('climbing_records','public_climbing_facility'))", sql)
        self.assertIn("AND description='Climbing facilities, opening hours, prices and services.'", sql)
        self.assertIn('publicly accessible climbing walls, including in sports complexes and clubs', sql)
        present = inspect.getsource(sc.source_categories.present)
        self.assertNotIn('signal', present, 'strict clients never meet the new column')


if __name__ == '__main__':
    unittest.main()
