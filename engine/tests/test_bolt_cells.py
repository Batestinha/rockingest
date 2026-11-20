"""A guide's bolt-condition and rebolted cells read as protection, gear or hazard are held from every climb, decided or
not (Cabo da Roca, 2026-11-20: approved cells reached the owner as roped.gearNotes)."""
import inspect
import os
import unittest
from urllib.parse import urlsplit
from uuid import uuid4

from rockingest_engine import bolt_cells, climb_assembly
from rockingest_engine.interpretation_publish import catalogue_cell

ROW = ('#: 11 | Sub Sector: Boulder Azul | Route Name: Gato das riscas | Grade: 7a | Style: Traditional | '
       'Bolt Conditions: Good | Rebolted: No (316L)\n#: 12 | Route Name: Tweedledee | Style: Sport | '
       'Bolt Conditions: Bad | Rebolted: Yes (Cosiroc RR)')


class TheCellIsFiledByItsOwnColumn(unittest.TestCase):
    def test_gear_and_hazard_are_judged_only_when_asked(self):
        self.assertEqual(catalogue_cell('hazard', 'Bad', [ROW], fields=bolt_cells.FIELDS), ('equipment_condition', 'Bolt Conditions: Bad'))
        self.assertEqual(catalogue_cell('hazard', 'Bad', [ROW]), ('hazard', 'Bad'), 'publication keeps its own scope')
        self.assertEqual(catalogue_cell('protection', 'Yes (Cosiroc RR)', [ROW]), ('rebolted_by', 'Yes (Cosiroc RR)'))
        self.assertEqual(catalogue_cell('protection', 'Friends.', [ROW], fields=bolt_cells.FIELDS), ('protection', 'Friends.'))

    def test_a_cell_rendered_as_words_ends_at_the_next_column(self):
        words = ('Opened 4/23/24 Quality 5 Single/Multipitch/Boulder Single Bolt Conditions Good Rebolted No (316L) '
                 'Rock Type Granite # 10 Route Name Tweedledum Grade 6c+')
        self.assertEqual(catalogue_cell('protection', 'No (316L)', [words]), ('equipment_condition', 'Rebolted: No (316L)'))
        self.assertEqual(catalogue_cell('protection', 'Good', [words]), ('equipment_condition', 'Bolt Conditions: Good'))
        self.assertEqual(catalogue_cell('protection', 'Granite', [words]), ('protection', 'Granite'), 'only bolt columns')

    def test_a_readings_trailing_punctuation_does_not_hide_the_cell(self):
        self.assertEqual(catalogue_cell('protection', 'No bolts.', ['Style Sport Bolt Conditions No bolts Rebolted No']),
                         ('equipment_condition', 'Bolt Conditions: No bolts.'))

    def test_open_readings_leave_held_cells_out_too(self):
        from rockingest_engine import climb_proposals
        self.assertIn("AND NOT '''+held_sql('f')+'''", inspect.getsource(climb_proposals.proposed_rows))

    def test_a_cell_the_page_runs_into_the_next_name_is_read_from_its_anchor(self):
        from unittest.mock import patch
        class Rows(list):
            def fetchall(self):
                return list(self)
        class Db:
            def execute(self, sql, params=None):
                if 'FROM facts f JOIN versions v' in sql:
                    return Rows([{'id': 'f1', 'version_id': 'v', 'page_id': 'p', 'field': 'protection', 'value': 'No (316L)',
                                  'source': 'Cabo da Roca', 'created_at': 1}])
                return Rows([{'id': 'p', 'text': 'Bolt Conditions Good Rebolted No (316L) Tweedledee (7a) e Tweedledum'}])
        with patch.object(bolt_cells, 'anchor_texts', return_value={'f1': '#: 11 | Style: Traditional | Bolt Conditions: Good | Rebolted: No (316L)'}):
            found = bolt_cells.candidates(Db())
        self.assertEqual([(i['fact'], i['filedAs'], i['filedValue']) for i in found], [('f1', 'equipment_condition', 'Rebolted: No (316L)')])

    def test_approved_rows_and_its_ids_only_recheck_both_leave_held_cells_out(self):
        self.assertIn('AND NOT {bolt_held}', climb_assembly._APPROVED_SQL)
        source = inspect.getsource(climb_assembly.approved_rows)
        self.assertEqual(source.count("bolt_held=bolt_held_sql('f')"), 2, 'the full read and the seal re-check alike')


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class DecidedCellsAreHeldToo(unittest.TestCase):
    def setUp(self):
        import psycopg
        from psycopg.rows import dict_row
        url = urlsplit(os.environ['ENGINE_DATABASE_URL'])
        self.assertIn(url.hostname, ('localhost', '127.0.0.1', 'database-test'))
        self.assertEqual(url.path, '/rockingest_test')
        self.db = psycopg.connect(os.environ['ENGINE_DATABASE_URL'], row_factory=dict_row)
        self.addCleanup(self.db.close)
        self.db.execute("SET statement_timeout='5s'")
        self.db.execute('''
          CREATE TEMP TABLE sources(id uuid PRIMARY KEY,display_name text,retired_at timestamptz);
          CREATE TEMP TABLE versions(id uuid PRIMARY KEY,source_id uuid,current boolean);
          CREATE TEMP TABLE pages(id uuid PRIMARY KEY,text text);
          CREATE TEMP TABLE facts(id uuid PRIMARY KEY,version_id uuid,page_id uuid,field text,value jsonb,recipe text,
            superseded boolean DEFAULT false,removed boolean DEFAULT false,created_at timestamptz DEFAULT clock_timestamp(),
            citation jsonb);
          CREATE TEMP TABLE interpretation_publications(fact_id uuid,interpretation_id uuid);
          CREATE TEMP TABLE interpretation_units(id uuid PRIMARY KEY,evidence_blob text);
          CREATE TEMP TABLE decisions(id uuid PRIMARY KEY,fact_id uuid,decision text);
          CREATE TEMP TABLE audit(id bigserial,actor_id uuid,action text,resource_id uuid,details jsonb,created_at timestamptz DEFAULT now());
        ''')
        self.source, self.version, self.page = str(uuid4()), str(uuid4()), str(uuid4())
        self.db.execute("INSERT INTO sources VALUES(%s,'Cabo da Roca',NULL)", (self.source,))
        self.db.execute('INSERT INTO versions VALUES(%s,%s,true)', (self.version, self.source))
        self.db.execute('INSERT INTO pages VALUES(%s,%s)', (self.page, ROW))

    def fact(self, field, value, recipe='source-understanding-v3', decided=True):
        from psycopg.types.json import Jsonb
        identifier = str(uuid4())
        self.db.execute('INSERT INTO facts(id,version_id,page_id,field,value,recipe) VALUES(%s,%s,%s,%s,%s,%s)',
                        (identifier, self.version, self.page, field, Jsonb(value), recipe))
        if decided:
            self.db.execute("INSERT INTO decisions VALUES(%s,%s,'approved')", (str(uuid4()), identifier))
        return identifier

    def held(self):
        return {r['id'] for r in self.db.execute(f'SELECT id::text id FROM facts f WHERE {bolt_cells.held_sql("f")}').fetchall()}

    def test_approved_cells_are_held_a_real_gear_note_and_a_persons_edit_are_not(self):
        good, rebolted_no = self.fact('protection', 'Good'), self.fact('protection', 'No (316L)')
        cosiroc, hazard = self.fact('protection', 'Yes (Cosiroc RR)'), self.fact('hazard', 'Bad')
        friends = self.fact('protection', 'Friends.')
        edited = self.fact('protection', 'Good', recipe='reviewer-edit-v1')
        preview = bolt_cells.hold(self.db)
        self.assertEqual(sorted(i['fact'] for i in preview['items']), sorted([good, rebolted_no, cosiroc, hazard]))
        self.assertEqual({i['fact']: i['filedAs'] for i in preview['items']}[cosiroc], 'rebolted_by')
        self.assertEqual(self.held(), set(), 'a preview writes nothing')
        with self.assertRaises(ValueError):
            bolt_cells.hold(self.db, apply=True)
        bolt_cells.hold(self.db, apply=True, by='sidecar-e7', request_id='r-1')
        self.assertEqual(self.held(), {good, rebolted_no, cosiroc, hazard})
        self.assertNotIn(friends, self.held())
        self.assertNotIn(edited, self.held(), "a person's own reading is never held")
        self.assertEqual(bolt_cells.hold(self.db)['facts'], 0, 'once each')

    def test_a_superseded_or_removed_cell_is_left_alone(self):
        old = self.fact('protection', 'Good')
        self.db.execute('UPDATE facts SET superseded=true WHERE id=%s', (old,))
        self.assertEqual(bolt_cells.hold(self.db)['facts'], 0)

    def test_the_pass_reads_only_facts_newer_than_the_last_it_read(self):
        bolt_cells._checked.update(at=None, since=None)
        self.fact('protection', 'Good')
        self.assertEqual(bolt_cells.maintain(self.db, clock=lambda: 0), 1, 'the first pass reads everything')
        since = bolt_cells._checked['since']
        self.assertIsNotNone(since)
        # An older cell the watermark has passed is not read again (a full pass follows an engine start).
        old = self.fact('protection', 'No (316L)')
        self.db.execute("UPDATE facts SET created_at=%s - interval '1 hour' WHERE id=%s", (since, old))
        newer = self.fact('protection', 'Yes (Cosiroc RR)')
        self.db.execute("UPDATE facts SET created_at=%s + interval '1 minute' WHERE id=%s", (since, newer))
        self.assertEqual(bolt_cells.maintain(self.db, clock=lambda: bolt_cells.EVERY_SECONDS), 1)
        self.assertIn(newer, self.held())
        self.assertNotIn(old, self.held())

    def test_the_pass_is_paced(self):
        bolt_cells._checked.update(at=None, since=None)
        self.fact('protection', 'Good')
        self.assertEqual(bolt_cells.maintain(self.db, clock=lambda: 0), 1)
        self.fact('protection', 'No (316L)')
        self.assertEqual(bolt_cells.maintain(self.db, clock=lambda: bolt_cells.EVERY_SECONDS - 1), 0)
        self.assertEqual(bolt_cells.maintain(self.db, clock=lambda: bolt_cells.EVERY_SECONDS), 1)


if __name__ == '__main__':
    unittest.main()
