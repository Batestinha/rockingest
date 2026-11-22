"""A linked map's parking pin says where it is by Rockingest's own phrase; the assembler never shows it as a description
(sidecar-e7, 2026-11-22: Parking Pirolita read "on the map the guide links to" in a Portuguese interface)."""
import pathlib
import re
import unittest

from rockingest_engine import access_reading, linked_maps, map_access

ASSEMBLER = pathlib.Path(__file__).resolve().parents[2] / 'packages/climb-assembly/src/source-access.ts'


class TheLinkedMapPhraseIsOurs(unittest.TestCase):
    def test_both_readings_and_the_assembler_use_one_phrase(self):
        self.assertEqual(map_access.parking_value({'name': 'Parking Pirolita', 'point': None})['where'], linked_maps.WHERE)
        self.assertIn('linked_maps.WHERE', open(access_reading.__file__).read())
        found = re.search(r"export const LINKED_MAP_WHERE='([^']*)'", ASSEMBLER.read_text())
        self.assertIsNotNone(found)
        self.assertEqual(found.group(1), linked_maps.WHERE, 'the assembler must recognise the producer phrase exactly')


if __name__ == '__main__':
    unittest.main()
