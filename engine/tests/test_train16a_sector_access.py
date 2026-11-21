"""Train 16a, sector access (e7, 2026-11-21): 1,248 climbs held on sector_access_incomplete in 88 sectors were mostly
reading defects. The guide states the access, but its readings were refused or never re-judged, and parkings the guide
prints or words were never put to the verifier."""
import unittest
from unittest.mock import patch

from rockingest_engine import sector_access as access

PLACED = {'name': 'Place P', 'point': [-9.427861, 38.754778], 'basis': 'printed', 'where': '(38.754778, -9.427861)', 'sharedFrom': 'page 3'}
OTHER = {'name': 'Place P', 'point': [-9.434685, 38.752446], 'basis': 'printed', 'where': '(38.752446, -9.434685)', 'sharedFrom': 'page 19'}
WALK = 'From the parking lot, walk for 250m on the dirt road to get to the boulders.'


def context(parkings, said=(WALK,)):
    return {'sector': {'key': 'dino-key', 'subject': 'dino', 'name': 'Dinossauros'},
            'said': [{'field': 'access', 'subject': 'dino', 'text': text, 'page': 'p3'} for text in said], 'parkings': parkings,
            'trails': [], 'drawn': []}


def reading(parkings=(), approaches=()):
    return {'parkings': list(parkings), 'approaches': list(approaches), 'tide': []}


def walk(quote=WALK, parking=None):
    return {'quote': quote, 'parking': parking, 'minutes': 4, 'metres': 250, 'steepness': None, 'safety': None}


class AWalkFromTheSectorsOnlyPlacedParking(unittest.TestCase):
    """(5) São Pedro, Cabo da Roca: written walks tied to no parking beside the sector's one placed parking."""

    def test_a_walk_from_the_parking_is_asked_whether_it_starts_at_the_only_placed_one(self):
        found = access.claims(context({'P1': PLACED}), reading(approaches=[walk()]))
        self.assertEqual([(c['id'], c['kind'], c['parking']) for c in found], [('A0P1', 'approach_parking', 'P1')])

    def test_several_placed_parkings_or_a_walk_naming_none_ask_nothing(self):
        # Several placed parkings that are not the sector's own page pins stay unasked (16a); the page pins are asked (16h).
        area = {**PLACED, 'sharedFrom': 'area Malveira'}
        self.assertEqual(access.claims(context({'P1': area, 'P2': {**OTHER, 'sharedFrom': 'area Malveira'}}), reading(approaches=[walk()])), [])
        self.assertEqual(access.claims(context({'P1': PLACED}), reading(approaches=[walk('Walk down the stairs to the boulders.')])), [])

    def test_a_walk_from_the_parking_beside_the_sector_s_page_pins_is_asked_against_each(self):
        self.assertEqual([c['id'] for c in access.claims(context({'P1': PLACED, 'P2': OTHER}), reading(approaches=[walk()]))],
                         ['A0P1', 'A0P2'])

    def test_a_looked_up_landmark_is_no_placed_parking(self):
        landmark = {**PLACED, 'basis': 'geocoded_landmark'}
        self.assertEqual(access.claims(context({'P1': landmark}), reading(approaches=[walk()])), [])


class ParkingsPrintedOnTheSectorsOwnPages(unittest.TestCase):
    """(B) Dinossauros: "the designated parking lot" beside two "Place P" pins printed on its pages, never asked."""

    def test_a_worded_parking_is_asked_against_each_printed_on_its_pages(self):
        stated = {'name': 'designated parking lot', 'quote': 'park the car at the designated parking lot', 'lookup': None, 'parking': None}
        found = access.claims(context({'P1': PLACED, 'P2': OTHER}), reading([stated]))
        self.assertEqual([(c['id'], c['kind'], c['parking']) for c in found], [('K0P1', 'parking_match', 'P1'), ('K0P2', 'parking_match', 'P2')])

    def test_page_parkings_are_each_listed_once_by_point_at_most_three(self):
        class Rows(list):
            def fetchall(self):
                return list(self)
        row = lambda point, page: {'fact': 'f', 'subject_name': 'Place P', 'subject': 's', 'number': page,
                                   'value': {'normalized': {'geometry': {'type': 'Point', 'coordinates': point}},
                                             'raw': {'coordinateText': str(point)}}}
        rows = [row([-9.427861, 38.754778], 3), row([-9.427861, 38.754778], 19), row([-9.434685, 38.752446], 19),
                row([-9.40, 38.70], 20), row([-9.41, 38.71], 21)]

        class Db:
            def execute(self, sql, params=None):
                return Rows(rows)
        found = access.page_parkings(Db(), {'id': 'v'}, context({})['said'], [])
        self.assertEqual([(p['point'], p['sharedFrom']) for p in found],
                         [([-9.427861, 38.754778], 'page 3'), ([-9.434685, 38.752446], 'page 19'), ([-9.40, 38.70], 'page 20')])
        self.assertEqual(access.page_parkings(Db(), {'id': 'v'}, [], []), [], 'no own page, no candidate')


class SameAccessAsASibling(unittest.TestCase):
    """(4) Monte da Cruz: "A - Same access as Dinossauros, but keep walking another 200m on the dirt road"."""
    STRUCTURE = {'nodes': {'serra': {'kind': 'AREA', 'name': 'Serra de Sintra', 'parentSubjectId': None},
                           'dino': {'kind': 'SECTOR', 'name': 'Dinossauros', 'parentSubjectId': 'serra'},
                           'mdc': {'kind': 'SECTOR', 'name': 'Monte da Cruz', 'parentSubjectId': 'serra'},
                           'far': {'kind': 'SECTOR', 'name': 'Peninha', 'parentSubjectId': 'elsewhere'}}}

    def said(self, text, **extra):
        return [{'field': 'access', 'subject': 'mdc', 'text': text, **extra}]

    def test_the_sibling_its_own_words_name_is_found(self):
        line = 'A - Same access as Dinossauros, but keep walking another 200m on the dirt road.'
        self.assertEqual(access.same_access_sibling(self.STRUCTURE, 'mdc', self.said(line)), ('dino', 'sector Dinossauros'))
        self.assertEqual(access.same_access_sibling(self.STRUCTURE, 'mdc', self.said('Mesmo acesso que o Dinossauros.')),
                         ('dino', 'sector Dinossauros'))

    def test_only_its_own_words_and_only_a_sibling(self):
        line = 'Same access as Dinossauros.'
        self.assertIsNone(access.same_access_sibling(self.STRUCTURE, 'mdc', self.said(line, shared='area Serra de Sintra')))
        self.assertIsNone(access.same_access_sibling(self.STRUCTURE, 'mdc', self.said('Same access as Peninha.')), 'not a sibling')
        self.assertIsNone(access.same_access_sibling(self.STRUCTURE, 'mdc', self.said('Same access as the old quarry.')))


class TheAreasWordsForAParkingStatedThere(unittest.TestCase):
    """(6) Penoita, Vivendas, Altos Picos, Penha: "4 minutes from the parking", the parking stated only in the area's words."""
    STRUCTURE = {'nodes': {'area': {'kind': 'AREA', 'name': 'Vivendas', 'parentSubjectId': None},
                           'sector': {'kind': 'SECTOR', 'name': 'Placas', 'parentSubjectId': 'area'}}, 'legacy': {}, 'legacyRocks': {}}
    AREA = 'Park the car at the end of Rua das Vivendas, by the water tank.'

    def context(self, own):
        calls = []

        def lines(db, version, subjects, budget, shared=None, fields=access.TEXT_FIELDS, most=access.MOST_SAID, whereabouts=False):
            calls.append((sorted(subjects), shared, whereabouts))
            texts = () if whereabouts else (self.AREA,) if shared else own
            return [{'subject': sorted(subjects)[0], 'field': 'access', 'text': t, 'fact': 'f', 'page': 'p',
                     **({'shared': shared} if shared else {})} for t in texts]

        class Rows(list):
            def fetchall(self):
                return list(self)

            def fetchone(self):
                return self[0] if self else None

        class Db:
            def execute(self, sql, params=None):
                return Rows([{'n': 0}] if 'count(*)' in sql else [])
        with patch.object(access, '_lines', side_effect=lines), patch.object(access, 'landmarks', return_value=[]), \
                patch.object(access, 'near_landmarks', return_value=[]), \
                patch('rockingest_engine.climb_omission_evidence.sector_members', side_effect=lambda db, v, st, node: {node}):
            found = access.sector_context(Db(), {'id': 'v'}, self.STRUCTURE, 'sector-key', {'subject': 'sector', 'name': 'Placas'})
        return found, calls

    def test_words_naming_a_parking_stated_elsewhere_read_the_area_too(self):
        context, calls = self.context(('4 minutes from the parking.',))
        self.assertEqual([(line['text'], line.get('shared')) for line in context['said'] if not line.get('whereabouts')],
                         [('4 minutes from the parking.', None), (self.AREA, 'area Vivendas')])
        self.assertTrue(all(line.get('ref') for line in context['said']), 'every line has its ref')

    def test_words_stating_their_own_parking_are_read_as_before(self):
        context, calls = self.context(('Park by the fort.',))
        self.assertEqual([line['text'] for line in context['said']], ['Park by the fort.'])
        self.assertFalse(any(shared for _s, shared, _w in calls))


class LateQuestionsAreAskedAgainWhenTheCodeChanges(unittest.TestCase):
    """(3) A reading judged once under yesterday's quoted() is re-judged from its stored output, never read again."""
    LINES = ['4 minutes from the park.', 'A - From Malveira drive for about 3km and park the car at the designated parking lot.',
             'B - From Malveira drive for 1.7km and park the car on the parking lot 100m before the N9-1 junction.', WALK]

    def rows(self, receipt):
        ctx = context({}, said=self.LINES)
        return [{'id': 'u1', 'version_id': 'v', 'input_key': 'k', 'input': {'context': ctx, 'blockedClimbs': 52}, 'receipt': receipt}]

    def db(self, rows, writes, existing=()):
        class R(list):
            def fetchall(self):
                return list(self)

            def fetchone(self):
                return self[0] if self else None

        class Db:
            def execute(self, sql, params=None):
                writes.append((sql, params))
                if 'DISTINCT ON' in sql:
                    return R(rows)
                if params and len(params) > 1 and params[1] in existing:
                    return R([{'x': 1}])
                return R([])
        return Db()

    def test_a_refused_walk_the_fixed_check_holds_is_recovered_though_judged_before(self):
        refused = {'kind': 'approaches', 'reason': access.REFUSED_QUOTE,
                   'claim': walk('4 minutes from the park. ... From the parking lot, walk for 250m on the dirt road to get to the boulders.')}
        receipt = {'reading': reading(), 'refused': [refused], 'claims': [], 'verification': 'not_needed', 'lateQuestions': True}
        writes = []
        with patch('rockingest_engine.db.audit') as audit, patch('rockingest_engine.db.add_unit') as add:
            found = access.late_questions(self.db(self.rows(receipt), writes), apply=True)
        self.assertEqual(found, [('dino-key', ['recovered'])])
        add.assert_not_called()
        updated = [p for sql, p in writes if sql.startswith('UPDATE units SET receipt')]
        self.assertEqual(len(updated[0][0].obj['reading']['approaches']), 1)
        self.assertEqual(updated[0][0].obj['refused'], [])
        self.assertTrue(audit.called)
        # Judged again with nothing new: nothing changes.
        again = {**updated[0][0].obj}
        writes = []
        with patch('rockingest_engine.db.audit'), patch('rockingest_engine.db.add_unit') as add:
            self.assertEqual(access.late_questions(self.db(self.rows(again), writes), apply=True), [])

    def test_a_later_round_has_a_verification_of_its_own(self):
        stated = {'name': 'designated parking lot', 'quote': 'park the car at the designated parking lot', 'lookup': None, 'parking': None}
        ctx = context({'P1': PLACED}, said=self.LINES)
        receipt = {'reading': reading([stated]), 'refused': [], 'claims': [], 'verification': 'pending', 'lateQuestions': True}
        rows = [{'id': 'u1', 'version_id': 'v', 'input_key': 'k', 'input': {'context': ctx, 'blockedClimbs': 52}, 'receipt': receipt}]
        writes = []
        with patch.object(access, 'pin_geography', side_effect=lambda db, v, points: {p: 'a car park' for p in points}), \
                patch('rockingest_engine.db.audit'), patch('rockingest_engine.db.add_unit') as add:
            access.late_questions(self.db(rows, writes, existing=('k:verify', 'k:verify-late')), apply=True)
        self.assertTrue(add.call_args.args[3].startswith('k:verify-late:'), 'not the earlier round\'s key')


class NewQuestionsOnlyWhereClimbsWait(unittest.TestCase):
    def test_a_sector_holding_no_climb_is_not_asked_again(self):
        stated = {'name': 'designated parking lot', 'quote': 'park the car at the designated parking lot', 'lookup': None, 'parking': None}
        ctx = context({'P1': PLACED})
        rows = [{'id': 'u1', 'version_id': 'v', 'input_key': 'k', 'input': {'context': ctx, 'blockedClimbs': 0},
                 'receipt': {'reading': reading([stated]), 'refused': [], 'claims': [], 'verification': 'not_needed', 'lateQuestions': True}}]
        writes = []
        with patch.object(access, 'reading_holds', return_value=0), patch('rockingest_engine.db.add_unit') as add:
            self.assertEqual(access.late_questions(LateQuestionsAreAskedAgainWhenTheCodeChanges().db(rows, writes), apply=True), [])
        add.assert_not_called()


class EveryLateRoundIsRead(unittest.TestCase):
    def db(self, rounds):
        class R:
            def __init__(self, rows):
                self.rows = rows

            def fetchone(self):
                return self.rows[0] if self.rows else None

            def fetchall(self):
                return self.rows

        class Db:
            def execute(self, sql, params=None):
                if "input->>'stage'=%s" in sql:
                    return R([{'id': 'u', 'input_key': 'k', 'input': {}, 'receipt': {'verification': 'pending'}}])
                if 'starts_with' in sql:
                    return R(rounds)
                return R([{'receipt': {'checks': [{'claim': 'K0', 'verdict': 'confirmed'}]}}])
        return Db()

    def test_waits_for_every_round_and_reads_them_all(self):
        one = {'receipt': {'checks': [{'claim': 'A0P1', 'verdict': 'confirmed'}]}}
        two = {'receipt': {'checks': [{'claim': 'K1P2', 'verdict': 'confirmed'}, {'claim': 'K2P1', 'verdict': 'rejected'}]}}
        self.assertEqual(access.settled_reading(self.db([one, two]), {'id': 'v'}, 'key')[1], {'K0', 'A0P1', 'K1P2'})
        self.assertIsNone(access.settled_reading(self.db([one, {'receipt': None}]), {'id': 'v'}, 'key'))


class AWordedParkingIsLookedUpOnce(unittest.TestCase):
    def test_owed_only_with_a_lookup_and_no_lookup_planned(self):
        class R:
            def __init__(self, row):
                self.row = row

            def fetchone(self):
                return self.row

        class Db:
            def __init__(self, planned):
                self.planned = planned

            def execute(self, sql, params=None):
                return R({'x': 1} if self.planned else None)
        stated = {'name': 'designated parking lot', 'quote': 'q', 'lookup': 'Quinta de Vale de Cavalos, Malveira', 'parking': None}
        row = {'version_id': 'v', 'input_key': 'k'}
        self.assertTrue(access.owed_lookups(Db(False), row, {}, reading([stated])))
        self.assertFalse(access.owed_lookups(Db(True), row, {}, reading([stated])), 'planned already')
        self.assertFalse(access.owed_lookups(Db(False), row, {}, reading([{**stated, 'parking': 'P1'}])), 'tied to a listed one')
        self.assertFalse(access.owed_lookups(Db(False), row, {}, reading([{**stated, 'lookup': None}])), 'nothing to look up')


class ALookupLooksAroundTheSectorsOwnRocks(unittest.TestCase):
    def test_with_no_pin_position_or_printed_parking_the_members_printed_position(self):
        class R:
            def __init__(self, row):
                self.row = row

            def fetchone(self):
                return self.row

        class Db:
            def execute(self, sql, params=None):
                return R({'point': [-9.4305, 38.7547]} if 'source_entity_bindings' in sql else None)
        with patch('rockingest_engine.map_access.outline_places', return_value=({}, {'nodes': {}})), \
                patch('rockingest_engine.climb_omission_evidence.sector_members', return_value={'rock-1'}):
            self.assertEqual(access.anchor(Db(), {'id': 'v'}, context({})), [-9.4305, 38.7547])


if __name__ == '__main__':
    unittest.main()
