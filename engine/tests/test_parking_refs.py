"""A sector reading's parking refs never collide with the guide's own parking labels (São Pedro, 2026-11-20)."""
import inspect
import unittest

from rockingest_engine import sector_access as access


def line(text):
    return {'field': 'access', 'subject': 's', 'text': text}


class Refs(unittest.TestCase):
    def test_a_labelled_parking_is_listed_under_its_own_label(self):
        said = [line('From parking P1, take Rua Serpa Pinto and turn left on Calçada da Pena.'),
                line('From parking P2, pass Santa Eufémia Chapel and walk down 180m.')]
        # The order the area lists them in is P2 then P1: before, the refs inverted the guide's labels.
        refs = access.parking_refs([{'name': 'Place P2'}, {'name': 'Place P1'}], said)
        self.assertEqual({ref: p['name'] for ref, p in refs.items()}, {'P2': 'Place P2', 'P1': 'Place P1'})

    def test_an_unlabelled_parking_beside_labels_is_never_a_p_ref(self):
        said = [line('10 minutes from the parking P1.')]
        refs = access.parking_refs([{'name': 'Place P1'}, {'name': 'Parking near the chapel'}, {'name': 'P 3 and P4'}], said)
        self.assertEqual({ref: p['name'] for ref, p in refs.items()},
                         {'P1': 'Place P1', 'K1': 'Parking near the chapel', 'K2': 'P 3 and P4'})
        twice = access.parking_refs([{'name': 'Place P1'}, {'name': 'P1 overflow'}], said)
        self.assertEqual(sorted(twice), ['K1', 'K2'], 'one label on two parkings names neither')

    def test_without_printed_labels_the_refs_and_keys_are_unchanged(self):
        refs = access.parking_refs([{'name': 'Baía do Mexilhoeiro'}, {'name': 'Parking'}], [line('Park by the hot dog stand.')])
        self.assertEqual(list(refs), ['P1', 'P2'])
        self.assertEqual(access.parking_refs([], [line('From parking P1.')]), {})

    def test_the_sector_context_uses_them(self):
        self.assertIn('listed = parking_refs(parkings, said)', inspect.getsource(access.sector_context))


if __name__ == '__main__':
    unittest.main()
