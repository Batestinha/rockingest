"""A coordinate read as printed must be printed on the page it cites (Dinossauros p. 88, 2026-11-20)."""
import inspect
import os
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from psycopg.types.json import Jsonb

from rockingest_engine import place_positions, printed_coordinates as coordinates

PAGE_88 = '''N 0 10m Placas 38°45'18.7"N 9°25'51.7"W El Dorado 38º45'17.1"N 9º25'49.9"W'''


class TheCheapTestFirst(unittest.TestCase):
    def test_a_coordinate_whose_seconds_are_on_the_page_needs_nothing_more(self):
        self.assertTrue(coordinates.on_page('38°45\'17.1"N 9°25\'49.9"W', PAGE_88))
        self.assertTrue(coordinates.on_page('38°45\'18.7"N\n9°25\'51.7"W', PAGE_88), 'split over two lines')
        self.assertTrue(coordinates.on_page('(38.754778, -9.427861)', 'P 38.754778 -9.427861'))

    def test_another_coordinate_on_the_page_is_not_this_one(self):
        self.assertFalse(coordinates.on_page('38°46\'57.9"N 9°26\'07.4"W | 38.782735, -9.435394', PAGE_88))

    def test_a_page_whose_ocr_holds_no_coordinate_cannot_say(self):
        self.assertIsNone(coordinates.on_page('38°46\'57.9"N 9°26\'07.4"W', 'a e <a O BY 1 Ls "ie'))
        self.assertIsNone(coordinates.on_page('beside the church', PAGE_88), 'nothing to look for')


class AMapLinkIsNotPrintedDegrees(unittest.TestCase):
    """75 link checks on 2026-11-21: 12 of 25 Grok cancels and 9 closed with no reading (settled not-applicable)."""
    def test_a_link_alone_is_never_asked(self):
        for link in ('https://goo.gl/maps/fC4L9DysrF8p8fRm', 'https://maps.app.goo.gl/AbC123xyz',
                     'https://www.google.com/maps/place/Peninha/@38.7701234,-9.4590123,17z/data=!3d38.7701234!4d-9.4590123',
                     'https://earth.google.com/web/@38.78273512,-9.43539401,120a', 'www.google.com/maps?q=38.7827351,-9.4353940'):
            self.assertFalse(coordinates.checkable(link), link)
            self.assertEqual(coordinates.printed_part(link), '')

    def test_degrees_printed_beside_a_link_are_still_checked_without_it(self):
        text = '38°46\'57.9"N 9°26\'07.4"W https://goo.gl/maps/efSUVvJ9JyaDWHXc'
        self.assertTrue(coordinates.checkable(text))
        self.assertEqual(coordinates.printed_part(text), '38°46\'57.9"N 9°26\'07.4"W')
        self.assertFalse(coordinates.on_page(coordinates.printed_part(text), PAGE_88))

    def test_printed_degrees_and_decimals_stay_checkable(self):
        self.assertTrue(coordinates.checkable('38°45\'17.1"N 9°25\'49.9"W'))
        self.assertTrue(coordinates.checkable('(38.754778, -9.427861)'))
        self.assertFalse(coordinates.checkable('beside the church, 200 m'))


class _Rows:
    def __init__(self, row): self.row = row
    def fetchone(self): return self.row


class _FakeDb:
    def __init__(self, failed_calls): self.failed_calls, self.writes = failed_calls, []
    def execute(self, sql, params=()):
        if sql.lstrip().startswith('SELECT count(*) n FROM agent_attempts'):
            return _Rows({'n': self.failed_calls})
        self.writes.append((sql, params))
        return _Rows(None)


class ACheckThatKeepsFailingSettlesAsUnanswered(unittest.TestCase):
    """9 checks split into retired text extraction on 2026-11-21: no reading, never asked again."""
    unit = {'id': 'unit-1', 'version_id': 'version-1', 'input': {'stage': 'coordinate_check', 'factId': 'fact-1',
            'coordinate': '38°46\'57.9"N 9°26\'07.4"W'}}

    def test_it_is_retried_until_its_third_failed_call(self):
        for calls in (0, 1, 2):
            db = _FakeDb(calls)
            self.assertFalse(coordinates.failed(db, self.unit, 'agent_incomplete_output'))
            self.assertEqual(db.writes, [])

    def test_then_it_settles_unanswered_with_an_audit_and_no_fact_change(self):
        db = _FakeDb(3)
        self.assertTrue(coordinates.failed(db, self.unit, 'agent_incomplete_output'))
        (update, params), (insert, details) = db.writes
        self.assertIn('UPDATE units SET receipt', update)
        self.assertEqual(params[0].obj, {'printed': None, 'unanswered': 'agent_incomplete_output', 'failedCalls': 3,
                                         'policy': coordinates.UNIT_VERSION})
        self.assertIn('INSERT INTO audit', insert)
        self.assertEqual(details[1], coordinates.UNANSWERED)
        self.assertFalse(any('facts' in sql for sql, _ in db.writes))

    def test_a_wait_for_a_slot_is_not_a_failure(self):
        db = _FakeDb(5)
        self.assertFalse(coordinates.failed(db, self.unit, 'inference_account_wait'))
        self.assertEqual(db.writes, [])

    def test_the_failure_path_settles_a_check_before_any_split_and_splits_only_extraction(self):
        from rockingest_engine import workflows
        source = inspect.getsource(workflows)
        self.assertEqual(workflows.SPLITTABLE_KINDS, ('extract', 'correct'))
        self.assertLess(source.index('coordinate_failed(db, locked, code)'), source.index('split_visual_work(db, locked, code)'))
        self.assertEqual(source.count("locked['kind'] in SPLITTABLE_KINDS"), 1)


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class CheckedOnTheImageAndThenNeverAPosition(unittest.TestCase):
    def setUp(self):
        import psycopg
        from psycopg.rows import dict_row
        url = urlsplit(os.environ['ENGINE_DATABASE_URL'])
        self.assertIn(url.hostname, ('localhost', '127.0.0.1', 'database-test'))
        self.assertEqual(url.path, '/rockingest_test')
        self.db = psycopg.connect(os.environ['ENGINE_DATABASE_URL'], row_factory=dict_row)
        self.addCleanup(self.db.close)
        self.db.execute('''CREATE TEMP TABLE facts(id uuid PRIMARY KEY,version_id uuid,page_id uuid,subject_key text,field text,value jsonb,
              recipe text,fact_sha256 text,delivery_revision_id uuid,ready boolean DEFAULT true,uncertain boolean DEFAULT false,
              superseded boolean DEFAULT false,removed boolean DEFAULT false,verification_note text);
            CREATE TEMP TABLE pages(id uuid PRIMARY KEY,text text,image_blob text);
            CREATE TEMP TABLE units(id uuid PRIMARY KEY,version_id uuid,kind text,input_key text,input jsonb,receipt jsonb,
              completed_at timestamptz,error_code text);
            CREATE TEMP TABLE source_fact_revisions(id uuid PRIMARY KEY,observation_id uuid,payload jsonb);
            CREATE TEMP TABLE audit(id bigserial,actor_id uuid,action text,resource_id uuid,details jsonb,created_at timestamptz DEFAULT now());''')
        self.version = {'id': str(uuid4())}
        self.page = str(uuid4())
        self.db.execute('INSERT INTO pages VALUES(%s,%s,%s)', (self.page, PAGE_88, 'page-88-image'))
        self.correcting = True

    def fact(self, coordinate, **flags):
        identifier, revision = str(uuid4()), str(uuid4())
        self.db.execute('INSERT INTO source_fact_revisions VALUES(%s,%s,%s)',
                        (revision, str(uuid4()), Jsonb({'sourceSubjectId': 'subject-1', 'visibility': 'MEMBERS'})))
        self.db.execute('''INSERT INTO facts(id,version_id,page_id,subject_key,field,value,recipe,fact_sha256,delivery_revision_id,uncertain)
            VALUES(%s,%s,%s,'designated parking lot','spatial_observation',%s,%s,%s,%s,%s)''',
            (identifier, self.version['id'], self.page, Jsonb({'role': 'parking', 'raw': {'coordinateText': coordinate}}),
             coordinates.RECIPE, 'sha-' + identifier[:8], revision, flags.get('uncertain', False)))
        return identifier

    def test_only_what_the_ocr_does_not_confirm_is_asked_once(self):
        invented = self.fact('38°46\'57.9"N 9°26\'07.4"W | 38.782735, -9.435394')
        self.fact('38°45\'17.1"N 9°25\'49.9"W')  # printed on the page
        self.fact('38°46\'57.9"N 9°26\'07.4"W', uncertain=True)  # already a doubt
        owed = coordinates.due(self.db, self.version['id'])
        self.assertEqual([o['input']['factId'] for o in owed], [invented])
        self.assertEqual(owed[0]['input']['stage'], coordinates.STAGE)
        self.db.execute("INSERT INTO units(id,version_id,kind,input_key,input) VALUES(%s,%s,'map_calibration',%s,%s)",
                        (str(uuid4()), self.version['id'], owed[0]['key'], Jsonb(owed[0]['input'])))
        self.assertEqual(coordinates.due(self.db, self.version['id']), [], 'asked once per reading of it')

    def test_a_link_reading_is_never_owed_and_a_link_beside_degrees_is_asked_without_it(self):
        self.fact('https://goo.gl/maps/efSUVvJ9JyaDWHXc')
        self.fact('https://www.google.com/maps/place/x/@38.7827351,-9.4353940,17z')
        mixed = self.fact('38°46\'57.9"N 9°26\'07.4"W https://goo.gl/maps/efSUVvJ9JyaDWHXc')
        owed = coordinates.due(self.db, self.version['id'])
        self.assertEqual([o['input']['factId'] for o in owed], [mixed])
        self.assertEqual(owed[0]['input']['coordinate'], '38°46\'57.9"N 9°26\'07.4"W')

    def checked(self, fact, printed):
        unit = {'id': str(uuid4()), 'version_id': self.version['id'],
                'input': {'stage': coordinates.STAGE, 'factId': fact, 'factSha256': 'sha-' + fact[:8], 'coordinate': '38°46\'57.9"N'}}
        self.db.execute("INSERT INTO units(id,version_id,kind,input_key,input) VALUES(%s,%s,'map_calibration','k',%s)",
                        (unit['id'], self.version['id'], Jsonb(unit['input'])))
        with patch('rockingest_engine.db.audit', side_effect=lambda db, a, action, r, d: db.execute(
                'INSERT INTO audit(action,resource_id,details) VALUES(%s,%s,%s)', (action, r, Jsonb(d)))):
            coordinates.commit(self.db, unit, {'printed': printed, 'seen': 'Placas 38°45\'18.7"N', 'provider': {}})
            if self.correcting:
                coordinates.switch(self.db, True, 'e7', 'request-1')
            with patch('rockingest_engine.fact_revisions.materialize') as materialize, \
                    patch('rockingest_engine.climb_assembly.request') as request:
                changed = coordinates.apply(self.db, self.version)
        return changed, materialize, request

    def test_a_coordinate_the_page_does_not_print_becomes_a_doubt_and_its_climbs_are_judged_again(self):
        fact = self.fact('38°46\'57.9"N 9°26\'07.4"W')
        changed, materialize, request = self.checked(fact, printed=False)
        self.assertEqual(changed, [fact])
        row = self.db.execute('SELECT uncertain,verification_note FROM facts WHERE id=%s', (fact,)).fetchone()
        self.assertTrue(row['uncertain'])
        self.assertTrue(row['verification_note'].startswith(coordinates.NOTE))
        self.assertEqual((materialize.call_args.kwargs['successor'], materialize.call_args.kwargs['visibility']), (True, 'MEMBERS'))
        self.assertEqual(request.call_args.kwargs['subjects'], ['subject-1'])
        actions = [a['action'] for a in self.db.execute('SELECT action FROM audit ORDER BY id').fetchall()]
        self.assertEqual(actions, [coordinates.CHECKED, coordinates.SWITCH, coordinates.NOT_PRINTED])
        self.assertEqual(coordinates.apply(self.db, self.version), [], 'once')

    def test_nothing_is_corrected_until_the_switch_is_on(self):
        self.correcting = False
        fact = self.fact('38°46\'57.9"N 9°26\'07.4"W')
        changed, materialize, _request = self.checked(fact, printed=False)
        self.assertEqual(changed, [])
        materialize.assert_not_called()
        self.assertFalse(self.db.execute('SELECT uncertain FROM facts WHERE id=%s', (fact,)).fetchone()['uncertain'])

    def test_a_printed_one_or_a_changed_reading_is_left_alone(self):
        printed = self.fact('38°46\'57.9"N 9°26\'07.4"W')
        changed, materialize, _request = self.checked(printed, printed=True)
        self.assertEqual(changed, [])
        materialize.assert_not_called()
        moved = self.fact('38°46\'57.9"N 9°26\'07.4"W')
        self.db.execute("UPDATE facts SET fact_sha256='a newer reading' WHERE id=%s", (moved,))
        self.assertEqual(self.checked(moved, printed=False)[0], [])


class AskedInBothPositionPasses(unittest.TestCase):
    def test_the_stage_is_performed_committed_planned_and_applied(self):
        source = inspect.getsource(place_positions)
        self.assertIn("from .printed_coordinates import perform as check_coordinate", source)
        self.assertIn("from .printed_coordinates import commit as commit_coordinate", source)
        self.assertEqual(source.count('*printed_coordinates.due(db, version'), 2)
        self.assertEqual(source.count('printed_coordinates.apply(db, version)'), 2)


if __name__ == '__main__':
    unittest.main()
