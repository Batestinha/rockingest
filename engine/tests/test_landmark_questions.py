"""A worded parking or walk start that names a listed parking's landmark is put to the verifier (Endomorfismo, 2026-11-20)."""
import inspect
import unittest
from unittest.mock import patch

from rockingest_engine import climb_work, sector_access as access

AREA_PARKING = {'name': 'Baía do Mexilhoeiro', 'point': [-9.4356, 38.6941], 'basis': 'printed',
                'where': '38°41\'38.8"N 9°26\'08.1"W', 'sharedFrom': 'area Baía do Mexilhoeiro', 'areaLevel': True}
LINE = 'Av. Rei Humberto II de Itália, with parking P beside Roulote Hot Dogs and stairs down the cliffs to the boulders.'


def context(parkings):
    return {'sector': {'key': 'endo', 'subject': 's', 'name': 'Endomorfismo'}, 'said': [{'field': 'access', 'subject': 's', 'text': LINE}],
            'parkings': parkings}


def reading(parkings=(), approaches=()):
    return {'parkings': list(parkings), 'approaches': list(approaches), 'tide': []}


class TheAreasPrintedParkingIsAsked(unittest.TestCase):
    def test_the_areas_only_printed_parking_is_put_beside_an_unmatched_worded_one(self):
        stated = {'name': 'P', 'quote': LINE, 'lookup': 'Roulote Hot Dogs, Av. Rei Humberto II de Itália', 'parking': None}
        found = access.claims(context({'P1': AREA_PARKING}), reading([stated]))
        self.assertEqual([(c['id'], c['kind'], c['parking'], c['sharedFrom']) for c in found],
                         [('K0P1', 'parking_match', 'P1', 'area Baía do Mexilhoeiro')])

    def test_of_several_only_those_sharing_a_landmark_word_and_never_one_already_tied(self):
        stated = {'name': 'P', 'quote': 'park beside the chapel', 'lookup': None, 'parking': None}
        parkings = {'P1': {**AREA_PARKING, 'name': 'Parking Chapel of Santa Eufémia'}, 'P2': {**AREA_PARKING, 'name': 'Praça Dom Fernando'}}
        self.assertEqual([c['parking'] for c in access.claims(context(parkings), reading([stated]))], ['P1'])
        tied = {**stated, 'parking': 'P2'}
        self.assertNotIn('K0P1', [c['id'] for c in access.claims(context(parkings), reading([tied]))])

    def test_a_confirmed_question_writes_that_parking_for_the_sector(self):
        stated = {'name': 'P', 'quote': LINE, 'lookup': None, 'parking': None}
        ctx, read = context({'P1': AREA_PARKING}), reading([stated])
        written = access.wanted_facts(ctx, read, {'K0P1'})
        self.assertEqual([(field, value['parking']['name']) for field, _identity, value, _line in written if field == 'served_by_parking'],
                         [('served_by_parking', 'Baía do Mexilhoeiro')])
        self.assertFalse([w for w in access.wanted_facts(ctx, read, set()) if w[0] == 'served_by_parking'], 'unconfirmed: nothing')


class AWalkStartingAtALandmark(unittest.TestCase):
    FAROL = {'name': 'Parking Farol Cabo Roca', 'point': [-9.498, 38.781], 'basis': 'map_pin', 'where': 'on the map the guide links to'}
    WALK = 'Estacionar perto do posto de turismo junto ao farol. Depois de estacionar, voltar pelo caminho asfaltado.'

    def approach(self, parking=None):
        return {'quote': self.WALK, 'parking': parking, 'minutes': None, 'metres': None, 'steepness': None, 'safety': None}

    def test_which_parking_it_starts_from_is_asked_and_the_confirmed_one_is_kept(self):
        ctx = {**context({'P1': self.FAROL}), 'said': [{'field': 'access', 'subject': 's', 'text': self.WALK}]}
        read = reading(approaches=[self.approach()])
        self.assertEqual([(c['id'], c['kind']) for c in access.claims(ctx, read)], [('A0P1', 'approach_parking')])
        routes = [v for f, _i, v, _l in access.wanted_facts(ctx, read, {'A0P1'}) if f == 'approach_route']
        self.assertEqual(routes[0]['parking']['name'], 'Parking Farol Cabo Roca')
        unconfirmed = [v for f, _i, v, _l in access.wanted_facts(ctx, read, set()) if f == 'approach_route']
        self.assertIsNone(unconfirmed[0]['parking'], 'kept without a parking, as before')

    def test_a_walk_naming_no_listed_parkings_landmark_asks_nothing(self):
        ctx = context({'P1': self.FAROL})
        read = reading(approaches=[{**self.approach(), 'quote': 'Walk down the stairs to the boulders.'}])
        self.assertEqual(access.claims(ctx, read), [])


class LookupsHaveAPlaceToLookAround(unittest.TestCase):
    def test_a_sector_without_a_point_looks_around_its_printed_parking(self):
        class Db:
            def execute(self, sql, params=None):
                class R:
                    def fetchone(self):
                        return None
                return R()
        self.assertEqual(access.anchor(Db(), {'id': 'v'}, context({'P1': AREA_PARKING})), AREA_PARKING['point'])
        self.assertIsNone(access.anchor(Db(), {'id': 'v'}, context({})))


class SettledReadingsGetTheirLateQuestions(unittest.TestCase):
    def rows(self, verification='not_needed'):
        stated = {'name': 'P', 'quote': LINE, 'lookup': None, 'parking': None}
        return [{'id': 'u1', 'version_id': 'v', 'input_key': 'k', 'input': {'context': context({'P1': AREA_PARKING}), 'blockedClimbs': 38},
                 'receipt': {'reading': reading([stated]), 'claims': [], 'verification': verification}}]

    def db(self, rows, writes):
        class R(list):
            def fetchall(self):
                return list(self)

            def fetchone(self):
                return self[0] if self else None

        class Db:
            def execute(self, sql, params=None):
                writes.append(sql)
                return R(rows if 'DISTINCT ON' in sql else [])
        return Db()

    def test_planned_once_as_a_readings_own_verification_without_a_new_reading(self):
        writes = []
        # Its pin is looked up already, so the verification is planned at once (as a reading's own commit does).
        with patch.object(access, 'pin_geography', side_effect=lambda db, v, points: {p: 'a car park' for p in points}), \
                patch('rockingest_engine.db.add_unit') as add, \
                patch('rockingest_engine.db.audit') as audit:
            self.assertEqual(access.late_questions(self.db(self.rows(), writes)), [('endo', ['K0P1'])], 'a count writes nothing')
            add.assert_not_called()
            found = access.late_questions(self.db(self.rows(), writes), apply=True)
        self.assertEqual(found, [('endo', ['K0P1'])])
        self.assertEqual(add.call_args.args[3], 'k:verify')
        self.assertEqual([c['id'] for c in add.call_args.args[4]['claims']], ['K0P1'])
        self.assertEqual(audit.call_args.args[2], access.LATE_QUESTIONS)
        self.assertTrue(any('UPDATE units SET receipt' in sql for sql in writes))

    def test_a_verified_or_unread_reading_is_left_alone(self):
        writes = []
        with patch('rockingest_engine.db.add_unit') as add:
            self.assertEqual(access.late_questions(self.db(self.rows('pending'), writes), apply=True), [])
        add.assert_not_called()

    def test_maintenance_runs_the_pass(self):
        self.assertIn("guarded(db, 'late_access_questions', maintain_late_questions)", inspect.getsource(climb_work.maintain))


if __name__ == '__main__':
    unittest.main()


class ASectorWithoutAccessLinesReadsItsAreas(unittest.TestCase):
    def context(self, own):
        class R(list):
            def fetchall(self):
                return list(self)

            def fetchone(self):
                return {'n': 0}

        class Db:
            def execute(self, sql, params=None):
                return R([])
        area = [{'field': 'access', 'subject': 'area', 'text': 'A steep stairs on the cliff leads to the boulders.', 'shared': 'area Baía'}]
        with patch('rockingest_engine.climb_omission_evidence.sector_members', return_value={'s'}), \
                patch.object(access, '_lines', side_effect=lambda db, v, members, budget, **k: [] if k.get('whereabouts') else list(own)), \
                patch.object(access, 'shared_lines', return_value=(area, {'area': 'area Baía'})) as shared, \
                patch.object(access, 'area_parkings', return_value=[]), patch.object(access, 'inherited_access', return_value=[]), \
                patch.object(access, 'landmarks', return_value=[]), patch.object(access, 'near_landmarks', return_value=[]):
            found = access.sector_context(Db(), {'id': 'v'}, {'nodes': {}}, 'key', {'subject': 's', 'name': 'Preto e Branco'})
        return found, shared

    def test_descriptions_alone_do_not_keep_the_areas_access_out(self):
        own = [{'field': 'description', 'subject': 's', 'text': 'Sit start with pinch, take the crack.'}]
        found, shared = self.context(own)
        shared.assert_called_once()
        self.assertEqual([line['field'] for line in found['said']], ['description', 'access'])
        self.assertEqual(found['said'][1]['shared'], 'area Baía')

    def test_a_maps_arrow_is_not_an_access_line_of_its_own(self):
        # Pedra Amarela, 2026-11-20: "< Indolor (70m)" kept the area's parking page out of the sector's reading.
        own = [{'field': 'access', 'subject': 's', 'text': '< Indolor (70m)'},
               {'field': 'description', 'subject': 's', 'text': 'Sit start on crimp and jump to lip.'}]
        found, shared = self.context(own)
        shared.assert_called_once()
        self.assertEqual(found['said'][-1]['shared'], 'area Baía')

    def test_its_own_access_lines_are_read_alone(self):
        own = [{'field': 'access', 'subject': 's', 'text': '3 minutes from the parking.'}]
        found, shared = self.context(own)
        shared.assert_not_called()
        self.assertEqual(len(found['said']), 1)


class TheAreasParkingsWhereItsWordsNameThem(unittest.TestCase):
    P1 = {'name': 'Parking P1', 'point': [-9.4369, 38.7591], 'basis': 'printed', 'sharedFrom': 'area Pedra Amarela', 'areaLevel': True}
    P2 = {'name': 'Parking P2', 'point': [-9.4367, 38.7671], 'basis': 'printed', 'sharedFrom': 'area Pedra Amarela', 'areaLevel': True}

    def test_listed_when_the_areas_words_read_for_this_sector_name_them(self):
        said = [{'field': 'description', 'subject': 's', 'text': 'Sit start on crimp and jump to lip.'},
                {'field': 'access', 'subject': 'area', 'shared': 'area Pedra Amarela',
                 'text': 'ACCESS TO THE BOULDERS: From P1, take the dirt road uphill for about 350m until you reach the water tank.'}]
        self.assertEqual(access.worth_listing(said, [self.P1, self.P2]), [self.P1, self.P2])

    def test_not_for_a_siblings_page_nor_without_parking_words(self):
        sibling = [{'field': 'access', 'subject': 'x', 'shared': 'page of Boulder X', 'text': 'Park at P1 and walk 5 minutes.'}]
        self.assertEqual(access.worth_listing(sibling, [self.P1, self.P2]), [])
        quiet = [{'field': 'access', 'subject': 'area', 'shared': 'area Pedra Amarela', 'text': 'The boulders face north.'}]
        self.assertEqual(access.worth_listing(quiet, [self.P1, self.P2]), [])


class ArrowsAreNotWalks(unittest.TestCase):
    def test_a_maps_arrow_to_a_neighbour_is_refused_as_an_approach_and_a_walk_is_kept(self):
        for label in ('Cavaleiro Monge >', 'Blairwitch W. >', '< Vale das Acácias', 'Purgatório 80m > (thick vegetation)', '< P 300m'):
            self.assertTrue(access.direction_label(label), label)
        for walk in ('From the parking lot, walk for 250m on the dirt road to get to the boulders.',
                     'Take the uphill trail and turn right after the ramp.', 'Turn left at the junction > 50 m along the wall to the boulders'):
            self.assertFalse(access.direction_label(walk), walk)
        lines = ['Cavaleiro Monge >', 'From the parking lot, walk for 250m on the dirt road.']
        kept, refused = access.checked({'approaches': [{'quote': lines[0]}, {'quote': lines[1]}], 'parkings': [], 'tide': []}, lines)
        self.assertEqual([a['quote'] for a in kept['approaches']], [lines[1]])
        self.assertEqual([r['reason'] for r in refused], [access.DIRECTION_LABEL])

    def test_a_settled_reading_no_longer_publishes_one(self):
        ctx = context({})
        read = reading(approaches=[{'quote': '< Vale das Acácias', 'parking': None, 'minutes': None, 'metres': None,
                                    'steepness': None, 'safety': None}])
        self.assertEqual([w for w in access.wanted_facts(ctx, read, set()) if w[0] == 'approach_route'], [])


class AWordedParkingPlacedByTheMap(unittest.TestCase):
    PIN = {'name': 'Parking Farol Cabo Roca', 'point': [-9.4968, 38.7818], 'basis': 'map_pin', 'where': 'on the map the guide links to'}
    WORDED = {'name': 'posto de turismo junto ao farol', 'point': None, 'basis': 'printed',
              'where': 'estacionar perto do posto de turismo junto ao farol.'}
    WALK = 'estacionar perto do posto de turismo junto ao farol. ... Depois de estacionar, voltar pelo caminho asfaltado.'

    def setUp(self):
        self.ctx = {**context({'P1': self.PIN, 'P2': self.WORDED}), 'said': [{'field': 'access', 'subject': 's', 'text': self.WALK}]}
        self.read = reading(approaches=[{'quote': self.WALK, 'parking': 'P2', 'minutes': None, 'metres': None,
                                         'steepness': None, 'safety': None}])

    def test_is_asked_whether_the_maps_parking_is_that_place(self):
        asked = [c for c in access.claims(self.ctx, self.read) if c['id'] == 'A0P1']
        self.assertEqual([(c['kind'], c['parking'], c['samePlaceAs']) for c in asked],
                         [('approach_parking', 'P1', 'posto de turismo junto ao farol')])

    def test_confirmed_the_walk_starts_at_the_placed_parking_and_otherwise_as_before(self):
        routes = [v for f, _i, v, _l in access.wanted_facts(self.ctx, self.read, {'A0P1'}) if f == 'approach_route']
        self.assertEqual(routes[0]['parking']['name'], 'Parking Farol Cabo Roca')
        before = [v for f, _i, v, _l in access.wanted_facts(self.ctx, self.read, set()) if f == 'approach_route']
        self.assertEqual(before[0]['parking']['name'], 'posto de turismo junto ao farol')

    def test_the_verifier_is_shown_which_place_it_is_asked_about(self):
        self.assertIn('"samePlaceAs"', access.VERIFY_PROMPT)
        self.assertIn("'samePlaceAs': c['samePlaceAs']", inspect.getsource(access.perform_verify))


class AlreadyVerifiedReadingsGetOnlyTheirNewQuestions(unittest.TestCase):
    def test_a_second_verification_holds_only_what_was_never_asked(self):
        pin, worded = AWordedParkingPlacedByTheMap.PIN, AWordedParkingPlacedByTheMap.WORDED
        walk = AWordedParkingPlacedByTheMap.WALK
        ctx = {**context({'P1': pin, 'P2': worded}), 'said': [{'field': 'access', 'subject': 's', 'text': walk}]}
        read = reading(approaches=[{'quote': walk, 'parking': 'P2', 'minutes': None, 'metres': None, 'steepness': None, 'safety': None}])
        rows = [{'id': 'u1', 'version_id': 'v', 'input_key': 'k', 'input': {'context': ctx, 'blockedClimbs': 5},
                 'receipt': {'reading': read, 'claims': [{'id': 'K0'}], 'verification': 'pending'}}]

        class R(list):
            def fetchall(self):
                return list(self)

            def fetchone(self):
                return self[0] if self else None

        class Db:
            def execute(self, sql, params=None):
                if 'DISTINCT ON' in sql:
                    return R(rows)
                if 'receipt IS NOT NULL' in sql:
                    return R([{'one': 1}])  # its first verification is done
                return R([])
        with patch.object(access, 'pin_geography', side_effect=lambda db, v, points: {p: 'a car park' for p in points}), \
                patch('rockingest_engine.db.add_unit') as add, patch('rockingest_engine.db.audit'):
            self.assertEqual(access.late_questions(Db(), apply=True), [('endo', ['A0P1'])])
        self.assertEqual(add.call_args.args[3], 'k:verify-late')
        self.assertEqual([c['id'] for c in add.call_args.args[4]['claims']], ['A0P1'])

    def test_the_settled_reading_waits_for_and_reads_both_verifications(self):
        def db_with(late):
            class R:
                def __init__(self, row):
                    self.row = row

                def fetchone(self):
                    return self.row

                def fetchall(self):
                    return [self.row] if self.row else []

            class Db:
                def execute(self, sql, params=None):
                    if "input->>'stage'=%s" in sql:
                        return R({'id': 'u', 'input_key': 'k', 'input': {}, 'receipt': {'verification': 'pending'}})
                    if params and params[1] == 'k:verify':
                        return R({'receipt': {'checks': [{'claim': 'K0', 'verdict': 'confirmed'}]}})
                    return R(late)
            return Db()
        self.assertEqual(access.settled_reading(db_with(None), {'id': 'v'}, 'key')[1], {'K0'})
        self.assertIsNone(access.settled_reading(db_with({'receipt': None}), {'id': 'v'}, 'key'), 'waits for the late one')
        done = {'receipt': {'checks': [{'claim': 'A0P1', 'verdict': 'confirmed'}, {'claim': 'A1P1', 'verdict': 'rejected'}]}}
        self.assertEqual(access.settled_reading(db_with(done), {'id': 'v'}, 'key')[1], {'K0', 'A0P1'})


class AWalkInTheSameLineAsItsParking(unittest.TestCase):
    def test_the_walk_is_asked_about_the_parking_its_own_line_names(self):
        walk = {'quote': LINE, 'parking': None, 'minutes': None, 'metres': None, 'steepness': None, 'safety': None}
        stated = {'name': 'P', 'quote': LINE, 'lookup': None, 'parking': None}
        found = {c['id']: c for c in access.claims(context({'P1': AREA_PARKING}), reading([stated], [walk]))}
        self.assertIn('K0P1', found, 'the parking is asked')
        self.assertEqual((found['A0P1']['kind'], found['A0P1']['parking']), ('approach_parking', 'P1'), 'and the walk from it')
        routes = [v for f, _i, v, _l in access.wanted_facts(context({'P1': AREA_PARKING}), reading([stated], [walk]), {'K0P1', 'A0P1'})
                  if f == 'approach_route']
        self.assertEqual(routes[0]['parking']['name'], 'Baía do Mexilhoeiro')

    def test_a_walk_in_another_line_is_not(self):
        walk = {'quote': 'Walk down the stairs to the boulders.', 'parking': None, 'minutes': None, 'metres': None, 'steepness': None, 'safety': None}
        stated = {'name': 'P', 'quote': LINE, 'lookup': None, 'parking': None}
        ctx = {**context({'P1': AREA_PARKING}), 'said': [{'field': 'access', 'subject': 's', 'text': LINE},
                                                          {'field': 'access', 'subject': 's', 'text': walk['quote']}]}
        self.assertNotIn('A0P1', [c['id'] for c in access.claims(ctx, reading([stated], [walk]))])
