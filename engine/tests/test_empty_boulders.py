import re
import unittest

from rockingest_engine import empty_boulders


class EmptyBoulders(unittest.TestCase):
    """User decision 2026-11-10: hide a boulder until it has a problem or a printed name."""
    def test_placeholder_names_are_not_printed_names(self):
        for name in ('Unnamed boulder', 'Boulder', 'Boulder 3', 'Bloco 12', 'boulder #4', ''):
            with self.subTest(name=name):
                self.assertTrue(re.match(empty_boulders.PLACEHOLDER, name, re.I))
        for name in ('Bloco da Estrada', 'Obélix', 'Pedra do Urso', 'Bloco do Rio', 'Boulder of the Sea'):
            with self.subTest(name=name):
                self.assertFalse(re.match(empty_boulders.PLACEHOLDER, name, re.I))

    def test_withholding_and_reinstating_are_told_apart(self):
        self.assertNotEqual(empty_boulders.WITHHELD, empty_boulders.REINSTATED)
