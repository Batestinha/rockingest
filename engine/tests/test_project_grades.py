import unittest

from rockingest_engine.project_grades import prints_project


class ProjectGrades(unittest.TestCase):
    """User decision 2026-11-10: a printed project marker is the grade 'Proj.'; unknowns stay unknown."""

    def test_a_bare_project_marker_is_a_project(self):
        self.assertTrue(prints_project('Both tables print «Proj.» for problem 6.', '#: 6 | Sub Sector: Moedinhas'))
        self.assertTrue(prints_project('Impresso: Proj.', '#: 4 | Name: Proj. 4 | Grade: Proj. | Quality: 2'))
        self.assertTrue(prints_project('O croqui imprime «proj.»; não indica um grau numérico.', 'proj.'))
        self.assertTrue(prints_project('', 'Proj.'))
        self.assertTrue(prints_project('Proj. is printed in place of a grade; no completed grade is supplied.', 'Boulder C'))
        self.assertTrue(prints_project('Printed as "(Proj.)" — project, no grade given.', '[9]'))
        self.assertTrue(prints_project('No grade printed; the entry reads “2. Proj.”.', 'ae BoulderPlacas'))
        page = 'DRAFT / NOT FOR DISTRIBUTION [12] ... 3. "Proj. 8?" ... 4. Proj. ... ' * 3
        self.assertTrue(prints_project('The entry prints Proj. where a grade would stand. No grade token is given.', page))

    def test_unknown_markers_and_tentative_grades_stay_as_read(self):
        self.assertFalse(prints_project('A célula imprime «Desc.»; grau desconhecido.', 'Desc.'))
        self.assertFalse(prints_project('Both topos print «?».', '?'))
        self.assertFalse(prints_project('Grau apenas estimado para um projeto: «Proj. (8?)».', '#: 1 | Route Name: Projecto tritão'))
        self.assertFalse(prints_project('A fonte imprime «Proj. 8?»; projeto sem grau concluído confirmado.', ''))
        self.assertFalse(prints_project('Grau proposto e não confirmado para um projeto: as tabelas imprimem 8b?', ''))


if __name__ == '__main__':
    unittest.main()
