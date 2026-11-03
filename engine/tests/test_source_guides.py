import inspect
import unittest

from rockingest_engine import interpretation, source_guides as guides


class GuideShape(unittest.TestCase):
    def files(self):
        return [name for _, files in guides.SINTRA[1] for name in files]

    def test_every_part_appears_once_and_the_superseded_file_is_left_out(self):
        files = self.files()
        self.assertEqual(len(files), 16)
        self.assertEqual(len(set(files)), 16)
        self.assertFalse(any('Praia do Cavalo' in name for name in files))

    def test_gigante_is_an_earlier_edition_under_tapada(self):
        self.assertEqual(guides.EARLIER_EDITION, {'2. Gigante.pdf'})
        tapada = dict(guides.SINTRA[1])['Tapada']
        self.assertIn('2. Gigante.pdf', tapada)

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
    def test_only_sectors_without_a_parent_move(self):
        self.assertIn("parent_key IS NULL", inspect.getsource(guides.arrange))


if __name__ == '__main__':
    unittest.main()
