import unittest

from rockingest_engine.parent_claims import heading_parts, resolve


def claims(*pairs):
    return [{'subject_key': subject, 'parent_key': parent} for subject, parent in pairs]


class HeadingsStandOverTheirSectors(unittest.TestCase):
    NAMES = {'h': 'ÉDEN, CANAL & ARCA', 'e': 'Éden', 'c': 'CANAL', 'a': 'ARCA', 'x': 'Países Baixos', 'y': 'Prison, Fortaleza & Terraço', 'p': 'Prison'}

    def test_a_heading_joining_known_sector_names_stands_over_them(self):
        self.assertEqual(heading_parts(self.NAMES), {'h': {'e', 'c', 'a'}})

    def test_a_heading_naming_a_sector_the_guide_does_not_have_is_a_sector_of_its_own(self):
        # Fortaleza and Terraço are not sectors here, so the heading cannot be resolved into parts.
        self.assertNotIn('y', heading_parts(self.NAMES))

    def test_the_sector_wins_over_the_heading_that_stands_over_it(self):
        rows = claims(('rock', 'a'), ('rock', 'h'), ('a', 'area'), ('h', 'area'), ('other', 'h'))
        self.assertEqual(resolve(rows).get('rock'), None)
        resolved = resolve(rows, heading_parts(self.NAMES))
        self.assertEqual(resolved['rock'], 'a')
        self.assertEqual(resolved['other'], 'h')

    def test_two_real_sectors_still_disagree(self):
        rows = claims(('rock', 'a'), ('rock', 'c'), ('a', 'area'), ('c', 'area'))
        self.assertIsNone(resolve(rows, heading_parts(self.NAMES)).get('rock'))
