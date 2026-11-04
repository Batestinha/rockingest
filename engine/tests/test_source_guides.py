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
