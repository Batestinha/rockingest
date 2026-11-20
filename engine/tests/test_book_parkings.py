"""A parking another excerpt of the same declared book prints is asked for a sector, and never becomes a parking of this
source (Serra de Sintra "from park P1", 2026-11-20): behind its switch, held until it is delivered as serving the sector."""
import unittest
from unittest.mock import patch

from rockingest_engine import sector_access as access

LINE = 'Approach from park P1, 10 minutes along the path to the boulders.'
BOOK = {'name': 'Place P1', 'point': [-9.39, 38.79], 'where': 'book: 10. TAPADA, area Tapada', 'basis': 'book', 'label': 'P1',
        'sharedFrom': 'book: 10. TAPADA, area Tapada', 'book': {'sourceId': 'src-10', 'versionId': 'v-10', 'fact': 'f-p1'}}


def context(parkings):
    return {'sector': {'key': 'purg', 'subject': 's', 'name': 'Purgatório'}, 'said': [{'field': 'access', 'subject': 's', 'text': LINE}],
            'parkings': parkings}


def reading(parkings=(), approaches=()):
    return {'parkings': list(parkings), 'approaches': list(approaches), 'tide': []}


STATED = {'name': 'P1', 'quote': LINE, 'lookup': None, 'parking': None}
WALK = {'quote': LINE, 'parking': None, 'minutes': 10, 'metres': None, 'steepness': None, 'safety': None}


class ABookParkingIsAskedUnderItsOwnLabel(unittest.TestCase):
    def test_the_words_printing_its_label_are_asked_about_it(self):
        found = {c['id']: c for c in access.claims(context({'K1': BOOK}), reading([STATED]))}
        self.assertEqual((found['K0K1']['parking'], found['K0K1']['sharedFrom']), ('K1', BOOK['sharedFrom']))

    def test_words_printing_another_label_are_not(self):
        other = {**STATED, 'name': 'P2', 'quote': 'Approach from park P2.'}
        self.assertNotIn('K0K1', [c['id'] for c in access.claims(context({'K1': BOOK}), reading([other]))])


class ConfirmedItIsHeldNeverAParkingOfThisSource(unittest.TestCase):
    def test_no_served_by_fact_and_a_held_note_naming_the_excerpt(self):
        held = []
        wanted = access.wanted_facts(context({'K1': BOOK}), reading([STATED]), {'K0K1'}, held)
        self.assertEqual([w for w in wanted if w[0] == 'served_by_parking'], [])
        self.assertEqual([(h['kind'], h['parking'], h['book']['sourceId']) for h in held], [('book_parking', 'Place P1', 'src-10')])

    def test_a_walk_from_it_is_kept_as_before_without_a_parking_and_its_start_held(self):
        held = []
        wanted = access.wanted_facts(context({'K1': BOOK}), reading((), [WALK]), {'A0K1'}, held)
        routes = [v for f, _i, v, _l in wanted if f == 'approach_route']
        self.assertEqual([r['parking'] for r in routes], [None])
        self.assertEqual([h['kind'] for h in held], ['book_parking_start'])

    def test_it_is_never_the_areas_only_parking(self):
        ctx = {**context({'K1': BOOK}), 'said': [{'field': 'access', 'subject': 's', 'text': 'Boulders by the stream.'}]}
        self.assertIsNone(access.only_parking(ctx))


class OffUntilSwitchedOn(unittest.TestCase):
    def test_the_latest_row_decides_and_off_by_default(self):
        class Db:
            def __init__(self, row):
                self.row, self.seen = row, []

            def execute(self, sql, params=None):
                self.seen.append(params)
                row = self.row

                class R:
                    def fetchone(self):
                        return row
                return R()
        self.assertFalse(access.book_parkings_on(Db(None)))
        self.assertTrue(access.book_parkings_on(Db({'details': {'enabled': True}})))
        db = Db({'details': {'enabled': False}})
        self.assertFalse(access.book_parkings_on(db))
        self.assertEqual(db.seen[0], (access.BOOK_RESOURCE, access.BOOK_SWITCH))

    def test_a_switch_needs_who_and_which_request(self):
        with patch('rockingest_engine.db.audit') as audit:
            with self.assertRaises(ValueError):
                access.switch_book_parkings(object(), True, None, 'r')
            audit.assert_not_called()
            access.switch_book_parkings(object(), True, 'e7', 'r-1')
        self.assertEqual(audit.call_args.args[2:], (access.BOOK_SWITCH, access.BOOK_RESOURCE, {'enabled': True, 'by': 'e7', 'requestId': 'r-1'}))

    def test_switched_off_the_context_never_lists_them(self):
        import inspect
        source = inspect.getsource(access.sector_context)
        self.assertIn("book_parkings_on(db)", source)
        self.assertLess(source.index("if not any(parking.get('point') for parking in parkings) and book_parkings_on(db)"),
                        source.index('book_parkings(db, version, structure'))


if __name__ == '__main__':
    unittest.main()
