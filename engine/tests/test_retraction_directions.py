"""A refreshed delivery never drops written directions the reading still states and nothing in it carries (sidecar-e7,
2026-11-22: Baía dos Náufragos's five "Approach" records hold guide directions; four are carried by sector Esquina do
Vento's access paragraphs, L.S.D.'s by no current candidate)."""
import inspect
import unittest

from rockingest_engine import climb_retraction as cr

TOP = 'Do topo da parede, descer pelas lajes do lado sul.'
RAPPEL = 'Em alternativa, fazer rapel usando uma corda fixa para evitar molhar as cordas.'
LSD = 'Através do caminho de acesso, contornando a parede.'
READING = [TOP + ' ' + RAPPEL, LSD]


def record(identifier, kind, description=''):
    return {'id': identifier, 'fields': {'kind': kind, 'name': 'Approach' if kind == 'APPROACH' else identifier,
                                         'description': description}}


def read(text):
    return any(cr._plain(text) in cr._plain(statement) for statement in READING)


SECTOR_BEFORE = record('79f8d718', 'SECTOR', 'Access: Para as vias 1 (Via de Escape) e 2 (Diedro Finisterra), acesso em rappel.')
SECTOR_AFTER = record('79f8d718', 'SECTOR', 'Access: ' + TOP + ' ' + RAPPEL + '\n\nAccess: Para as vias 1 (Via de Escape) e 2 '
                      '(Diedro Finisterra), acesso em rappel.')
PLACEHOLDERS = [record('5ee58bc2', 'APPROACH', TOP), record('2e4b07da', 'APPROACH', RAPPEL), record('53aee546', 'APPROACH', LSD)]


class DirectionsAreNeverDropped(unittest.TestCase):
    def test_placeholders_carried_by_the_sector_may_go_and_the_uncarried_one_waits(self):
        lost = cr.lost_directions([SECTOR_BEFORE, *PLACEHOLDERS], [SECTOR_AFTER], read)
        self.assertEqual(lost, ['53aee546'])

    def test_before_the_assembler_keeps_both_access_paragraphs_all_three_wait(self):
        self.assertEqual(cr.lost_directions([SECTOR_BEFORE, *PLACEHOLDERS], [SECTOR_BEFORE], read),
                         ['5ee58bc2', '2e4b07da', '53aee546'])

    def test_a_text_the_reading_no_longer_states_may_go(self):
        stale = record('aaaa0001', 'APPROACH', 'Seguir o trilho antigo, hoje fechado.')
        self.assertEqual(cr.lost_directions([stale], [SECTOR_AFTER], read), [])

    def test_kept_records_and_other_kinds_are_not_judged(self):
        self.assertEqual(cr.lost_directions([PLACEHOLDERS[2]], [PLACEHOLDERS[2]], read), [])
        self.assertEqual(cr.lost_directions([record('c1', 'CLIFF', LSD)], [], read), [])

    def test_parkings_are_judged_too_and_labels_are_read_through(self):
        parking = record('p1', 'PARKING', 'Access: ' + LSD)
        self.assertEqual(cr.lost_directions([parking], [], read), ['p1'])
        self.assertEqual(cr.lost_directions([record('p2', 'PARKING', 'on the map the guide links to')], [], read), [],
                         'producer words are not the reading\'s')

    def test_the_plan_waits_before_anything_is_queued(self):
        source = inspect.getsource(cr.plan)
        guard = source.index('lost_directions(')
        self.assertLess(guard, source.index('envelope.update(base_row=base_row'))
        self.assertIn("return None, 'directions_not_carried'", source[guard:guard + 700])


if __name__ == '__main__':
    unittest.main()
