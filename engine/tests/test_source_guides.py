import inspect
import unittest

from rockingest_engine import interpretation, source_guides as guides


class GuideShape(unittest.TestCase):
    def test_nothing_names_a_particular_book(self):
        source = inspect.getsource(guides)
        for printed in ('SINTRA', 'Sintra', 'Malveira', 'Tapada'):
            self.assertNotIn(printed, source)

    def test_an_earlier_edition_cannot_speak_for_the_current_book(self):
        self.assertIn("other['edition'] == 'earlier' and part['edition'] == 'current'", inspect.getsource(guides.context))


class Context(unittest.TestCase):
    def test_a_page_keeps_the_context_it_was_given(self):
        packet = {'guideContext': {'guide': 'x'}}
        self.assertIs(guides.attach(None, {'version_id': 'v'}, packet), packet)

    def test_a_file_outside_any_guide_is_unchanged(self):
        class Empty:
            def execute(self, *args):
                return self

            def fetchone(self):
                return None
        packet = {'anchors': []}
        self.assertIs(guides.attach(Empty(), {'version_id': 'v'}, packet), packet)

    def test_the_model_sees_it_and_is_told_never_to_cite_it(self):
        self.assertIn('guideContext', interpretation.prompt_packet({'anchors': [], 'guideContext': {'g': 1}, 'targets': []}, False))


class Arrangement(unittest.TestCase):
    def test_a_reread_cannot_lose_what_the_arrangement_said(self):
        class Db:
            def __init__(self):
                self.calls = []

            def execute(self, sql, params=()):
                self.calls.append(sql)
                return self

            def fetchone(self):
                return {'id': 'fact'}
        db = Db()
        self.assertEqual(guides._system_fact(db, {'id': 'v'}, {'key': 'k'}, 'name', 'x', {}, 'MEMBERS', 'area'), guides.stable_id('v', 'k', 'guide', 'name', 'area'))
        self.assertIn('superseded=false', db.calls[-1])

    def test_only_sectors_without_a_parent_move(self):
        self.assertIn("parent_key IS NULL", inspect.getsource(guides.arrange))


if __name__ == '__main__':
    unittest.main()


import test_engine as fixtures
from rockingest_engine.db import audit, connect
from rockingest_engine import intake


class SeparateBooksStaySeparate(unittest.TestCase):
    """The user, 2026-11-21: the José Carlos Sousa / Ana Marisa Correia guides, uploaded in one zip, are ten books by one
    author, never parts of one; a reading that read them together must not arrange them."""
    setUpClass = classmethod(lambda cls: fixtures.PersistenceTests.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: fixtures.PersistenceTests.tearDownClass.__func__(cls))
    setUp = fixtures.PersistenceTests.setUp

    def sources(self, db, n):
        return [str(intake.accept(db, fixtures.ACTOR, 'web:' + fixtures.uid(), 'web', f'Guia {i}', url='https://example.org/',
                                  scope='website')['id']) for i in range(n)]

    def test_a_separated_source_is_never_a_part_and_no_empty_book_is_made(self):
        with connect() as db:
            a, b, c = self.sources(db, 3)
            audit(db, None, guides.SEPARATED, b, {'decision': 'separate', 'by': 'user'})
            guide = guides.arrange_book(db, 'Guias 2025 ' + fixtures.uid(), [(a, 'A'), (b, 'B'), (c, 'C')])
            parts = [str(r['source_id']) for r in db.execute('SELECT source_id FROM source_guide_parts WHERE guide_id=%s ORDER BY ordinal', (guide,)).fetchall()]
            self.assertEqual(parts, [a, c])
            name = 'Two of one author ' + fixtures.uid()
            self.assertIsNone(guides.arrange_book(db, name, [(a, 'A'), (b, 'B')]), 'one part left: no book')
            self.assertIsNone(db.execute('SELECT 1 FROM source_guides WHERE name=%s', (name,)).fetchone())
            # A reading that finds the same parts another book (a person's decision) already holds makes no second, empty book.
            again = 'Same parts, another title ' + fixtures.uid()
            self.assertIsNone(guides.arrange_book(db, again, [(a, 'A'), (c, 'C')]))
            self.assertIsNone(db.execute('SELECT 1 FROM source_guides WHERE name=%s', (again,)).fetchone())
            db.rollback()
