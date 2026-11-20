"""A catalogue's bolt columns are the bolts' state, never the protection to bring (Cabo da Roca, 2026-11-20)."""
import inspect
import unittest
from unittest.mock import patch

from rockingest_engine import climb_work, interpretation_publish as publication

WORDS = (' # 4 Sub Sector Boulder Azul Route Name Casquinha Grade 6c Quality 4 Style Traditional Type Single Rock Type Granite '
         'Opened by Francisco Ataíde, Paulo Roxo Date 9/5/98 Bolt Conditions Good Rebolted Yes (Cosiroc RR) # 5 Sub Sector Boulder Azul')
ROW = ('#: 4 | Sub Sector: Boulder Azul | Route Name: Casquinha | Grade: 6c | Quality: 4 | Style: Traditional | Type: Single | '
       'Rock Type: Granite | Opened by: Francisco Ataíde, Paulo Roxo | Date: 9/5/98 | Bolt Conditions: Good | Rebolted: Yes (Cosiroc RR)')


class FiledWhereTheyBelong(unittest.TestCase):
    def test_a_bolt_condition_cell_is_the_equipment_s_condition_with_its_column_kept(self):
        self.assertEqual(publication.catalogue_cell('protection', 'Good', [ROW]), ('equipment_condition', 'Bolt Conditions: Good'))
        self.assertEqual(publication.catalogue_cell('protection', 'No bolts', ['| Bolt Conditions: No bolts | Rebolted: Yes ']),
                         ('equipment_condition', 'Bolt Conditions: No bolts'))

    def test_a_rebolted_yes_is_a_rebolting_in_its_own_words_and_a_no_is_a_condition(self):
        self.assertEqual(publication.catalogue_cell('protection', 'Yes (Cosiroc RR)', [ROW]), ('rebolted_by', 'Yes (Cosiroc RR)'))
        self.assertEqual(publication.catalogue_cell('protection', 'No (316L)', ['| Bolt Conditions: Good | Rebolted: No (316L) #: 9 |']),
                         ('equipment_condition', 'Rebolted: No (316L)'), 'the next row begins after it')

    def test_the_same_table_rendered_as_words_is_read_the_same(self):
        # Cabo da Roca's cited page 1747 prints the catalogue without colons or pipes.
        self.assertEqual(publication.catalogue_cell('protection', 'Good', [WORDS]), ('equipment_condition', 'Bolt Conditions: Good'))
        self.assertEqual(publication.catalogue_cell('protection', 'Yes (Cosiroc RR)', [WORDS]), ('rebolted_by', 'Yes (Cosiroc RR)'))
        self.assertEqual(publication.catalogue_cell('protection', 'Goo', [WORDS]), ('protection', 'Goo'), 'a whole cell only')

    def test_a_sentence_naming_the_anchors_condition_is_read_the_same(self):
        prose = 'Condição das ancoragens: Boa. Altura da via: Aproximadamente 10 a 30 m.'
        self.assertEqual(publication.catalogue_cell('protection', 'Boa', [prose]), ('equipment_condition', 'Condição das ancoragens: Boa'))

    def test_real_protection_and_other_fields_are_untouched(self):
        self.assertEqual(publication.catalogue_cell('protection', 'Cams 0.5-3 and nuts', [ROW]), ('protection', 'Cams 0.5-3 and nuts'))
        self.assertEqual(publication.catalogue_cell('protection', 'Good', ['Protection is good on the crack.']), ('protection', 'Good'),
                         'only a cell of its own row')
        self.assertEqual(publication.catalogue_cell('source_style', 'Traditional', [ROW]), ('source_style', 'Traditional'),
                         'the Style column stays the style')
        self.assertEqual(publication.catalogue_cell('protection', {'v': 1}, [ROW]), ('protection', {'v': 1}))


class ReprojectedOnceEach(unittest.TestCase):
    def test_only_roots_publishing_a_bolt_cell_are_reprojected_a_few_a_pass_then_done(self):
        class Rows(list):
            def fetchall(self):
                return list(self)

            def fetchone(self):
                return self[0] if self else None
        calls = []

        class Db:
            def execute(self, sql, params=None):
                calls.append(sql)
                if 'catalogue_cells_done' in str(params) and 'SELECT 1 FROM audit' in sql:
                    return Rows([])
                if 'FROM facts f' in sql:
                    return Rows([{'interpretation_id': f'root-{i}', 'value': 'Good', 'text': ROW} for i in range(5)] +
                                [{'interpretation_id': 'root-plain', 'value': 'Cams', 'text': ROW}])
                if 'FROM interpretation_units' in sql:
                    return Rows([{'id': params[0], 'revision_id': 'rev'}])
                return Rows([])
        publication._cells_checked['at'] = None
        with patch.object(publication, 'reconcile') as reconcile, patch('rockingest_engine.db.audit') as audit:
            done = publication.maintain_catalogue_cells(Db(), clock=lambda: 0)
            again = publication.maintain_catalogue_cells(Db(), clock=lambda: 1)
        self.assertEqual(done, ['root-0', 'root-1', 'root-2'])
        self.assertEqual(again, [], 'paced')
        self.assertTrue(all(call.kwargs == {'force': True} for call in reconcile.call_args_list))
        self.assertEqual([c.args[2] for c in audit.call_args_list], [publication.CELLS_REPROJECTED] * 3)

    def test_the_projection_files_each_claim_and_maintenance_runs_the_pass(self):
        self.assertIn('field,value=catalogue_cell(field,value,', inspect.getsource(publication.publish))
        self.assertIn("guarded(db, 'catalogue_cells', maintain_catalogue_cells)", inspect.getsource(climb_work.maintain))


if __name__ == '__main__':
    unittest.main()
