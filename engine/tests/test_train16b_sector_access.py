"""Train 16b, sector access (e7, 2026-11-21): what 16a left of the access hold. Pedra Amarela's walks are quoted from
area lines a text-sorted list never holds consecutively, and its verifier is never told that Boulder Caos is the area's
only sector. Vivendas' outline split one guide section into sibling sectors with no access words of their own."""
import unittest
from unittest.mock import patch

from rockingest_engine import sector_access as access

PEDRA = ['10 minutes from parking P2.', '15mm >', '7 minutes from parking P1.', 'Acácias (70m) >',
         'From Lagoa Azul: Take Estrada da Serra (N9-1) towards Malveira da Serra, drive for about 4.6km and park (Parking P1).',
         'From P1, take the dirt road uphill for about 350m until you reach the water tank.',
         'From P1, the mapped track runs north to the water tank and the trail into the boulder area.',
         'From P2, pass the gate and walk for about 600m on the dirt road until you reach the water tank.',
         'From P2, the western mapped approach passes the Gate and continues south to the water tank.',
         'From Sintra: Take the road uphill to Palácio da Pena, then turn right.', '< P1 (300m)', '< P2 (650m)', 'Solid >',
         'The trail to the boulders is behind the water tank.',
         'The trail to the boulders leaves behind the water tank and runs through the mapped rock groups.']


class ScatteredPassagesOfOneParking(unittest.TestCase):
    def test_pedra_amarelas_five_part_walk_from_p1(self):
        quote = ('7 minutes from parking P1....From P1, take the dirt road uphill for about 350m until you reach the water tank....'
                 'From P1, the mapped track runs north to the water tank and the trail into the boulder area....The trail to the '
                 'boulders is behind the water tank....The trail to the boulders leaves behind')
        self.assertTrue(access.quoted(quote, PEDRA))

    def test_a_walk_mixing_two_parkings_is_refused(self):
        mixed = ('7 minutes from parking P1....From P2, pass the gate and walk for about 600m on the dirt road....The trail to the '
                 'boulders is behind the water tank')
        self.assertFalse(access.quoted(mixed, PEDRA))
        both = '7 minutes from parking P1....From P1, take the dirt road uphill....From P2, pass the gate and walk for about 600m'
        self.assertFalse(access.quoted(both, PEDRA), 'a passage of the other parking among them')

    def test_scattered_passages_need_the_headings_label_and_their_own_words(self):
        unlabelled = ['4 minutes from the parking.', 'Overhangs.', 'Landings.', 'Sit starts.', 'Morning sun.',
                      'Pass the gate and walk on the dirt road.', 'Slab.', 'Crimps.', 'The trail to the boulders is behind the tank.']
        self.assertFalse(access.quoted('4 minutes from the parking....Pass the gate and walk on the dirt road....The trail to '
                                       'the boulders is behind the tank', unlabelled), 'no label to tie them to one parking')
        self.assertFalse(access.quoted('7 minutes from parking P1....From P1, walk up the stairs to the top....The trail to the '
                                       'boulders is behind the water tank', PEDRA), 'a passage the guide never wrote')
        self.assertFalse(access.quoted('7 minutes from parking P1....From P1,....The trail to the boulders is behind the '
                                       'water tank', PEDRA), 'a passage too short to say where it came from')


class WalkingTimeHeadingsAsPrinted(unittest.TestCase):
    """e7, 2026-11-21: the walking-time heading as the Sintra guides print it, ranges and OCR-joined forms included."""
    def test_a_range_heading_joins_its_own_passage(self):
        # São Pedro's Santa Eufémia, its reading of 2026-11-20 14:14 (refused access_quote_not_in_sector).
        lines = ['Between 5 and 10 minutes from parking P2.', 'Blackwoods >', 'Calçada da Pena — S. Pedro >',
                 'From parking P2, pass Santa Eufémia Chapel and walk down 180m going around some park building. There’s a 1st '
                 'trail on the left that takes you to “Império dos Conídios” and a 2nd that goes to “Alucina na Aresta” boulders.']
        self.assertTrue(access.quoted('Between 5 and 10 minutes from parking P2. ... From parking P2, pass Santa Eufémia Chapel '
                                      'and walk down 180m going around some park building.', lines))

    def test_joined_ocr_heading_forms_are_walking_times(self):
        for line in ('WALKINGTIME: 10 minutesfrom the parkingP1.', 'WALKING TIME: 7 minutesfrom parkA /4 minutesfrom park B.',
                     '5-10 minutes from parking P2.', 'Entre 5 e 10 minutos do estacionamento.'):
            self.assertTrue(access.WALKING_TIME.match(access.plain(line)), line)

    def test_a_long_line_is_still_not_a_heading(self):
        self.assertFalse(access.WALKING_TIME.match(access.plain(
            'Between 5 and 10 minutes from parking P2, pass Santa Eufémia Chapel and walk down 180m going around some park building.')))

    def test_a_range_heading_never_lends_its_walk_to_another_parking(self):
        lines = ['Between 5 and 10 minutes from parking P2.', 'Overhangs.', 'Slabs.', 'Crimps.', 'Landings.',
                 'From parking P1, take Rua Serpa Pinto and turn left on Calçada da Pena going uphill for around 430m.']
        self.assertFalse(access.quoted('Between 5 and 10 minutes from parking P2. ... From parking P1, take Rua Serpa Pinto and '
                                       'turn left on Calçada da Pena', lines))


class TwoParkingsInOneHeadingNeverScatter(unittest.TestCase):
    def test_c_a_heading_naming_two_parkings_is_refused_with_scattered_passages(self):
        lines = ['7 minutes from parking P1 / 10 minutes from parking P2.', 'Overhangs.', 'Landings.', 'Sit starts.',
                 'From P1, take the dirt road uphill for about 350m.', 'Slabs.', 'Crimps.',
                 'From P2, pass the gate and walk for about 600m on the dirt road.']
        self.assertFalse(access.quoted('7 minutes from parking P1 / 10 minutes from parking P2....From P1, take the dirt road '
                                       'uphill for about 350m....From P2, pass the gate and walk for about 600m', lines))


class ContextKeysOutside16bsTargetsStay(unittest.TestCase):
    """(a)/(b) e7's review of 009d921: an only-parking sector must keep its onlyParking (a context key change re-reads
    it); an only-sector sector carries both onlySectorOf and its true onlyParking."""
    STRUCTURE = {'nodes': {'area': {'kind': 'AREA', 'name': 'Pedra Amarela', 'parentSubjectId': None},
                           'caos': {'kind': 'SECTOR', 'name': 'Boulder Caos', 'parentSubjectId': 'area'}}, 'legacy': {}, 'legacyRocks': {}}
    AREA_PARKING = {'name': 'Parking P1', 'point': [-9.43, 38.76], 'where': '38.76, -9.43', 'basis': 'printed', 'subject': 'p',
                    'fact': 'f', 'sharedFrom': 'area Pedra Amarela', 'areaLevel': True}

    def context(self, own, area_words=()):
        def lines(db, version, subjects, budget, shared=None, fields=access.TEXT_FIELDS, most=access.MOST_SAID, whereabouts=False):
            texts = () if whereabouts else area_words if shared else own
            return [{'subject': sorted(subjects)[0], 'field': field, 'text': text, 'fact': 'f', 'page': 'p',
                     **({'shared': shared} if shared else {})} for field, text in texts]

        class Rows(list):
            def fetchall(self):
                return list(self)

            def fetchone(self):
                return self[0] if self else None

        class Db:
            def execute(self, sql, params=None):
                return Rows([{'n': 0}] if 'count(*)' in sql else [])
        with patch.object(access, '_lines', side_effect=lines), patch.object(access, 'landmarks', return_value=[]), \
                patch.object(access, 'near_landmarks', return_value=[]), patch.object(access, 'inherited_access', return_value=[]), \
                patch.object(access, 'shared_places', return_value=([], 'area')), \
                patch.object(access, 'area_parkings', return_value=[dict(self.AREA_PARKING)]), \
                patch('rockingest_engine.climb_omission_evidence.sector_members', side_effect=lambda db, v, st, node: {node}):
            return access.sector_context(Db(), {'id': 'v'}, self.STRUCTURE, 'caos-key', {'subject': 'caos', 'name': 'Boulder Caos'})

    def test_a_an_only_parking_sector_s_context_keeps_its_keys(self):
        context = self.context([('access', 'Follow the path to the boulders.')])
        self.assertEqual(sorted(k for k in context if k != '_blocked'), ['drawn', 'onlyParking', 'parkings', 'said', 'sector', 'trails'])
        self.assertEqual(context['onlyParking'], 'P1')

    def test_b_an_only_sector_sector_carries_both(self):
        context = self.context([('description', 'Sit start and climb the arete.')],
                               area_words=[('access', '7 minutes from parking P1.')])
        self.assertEqual(context['onlySectorOf'], 'Pedra Amarela')
        self.assertEqual(context['onlyParking'], 'P1')


class TheOnlySectorOfItsArea(unittest.TestCase):
    STRUCTURE = {'nodes': {'pa-region': {'kind': 'REGION', 'name': 'Pedra Amarela', 'parentSubjectId': None},
                           'pa-area': {'kind': 'AREA', 'name': 'Pedra Amarela', 'parentSubjectId': 'pa-region'},
                           'caos': {'kind': 'SECTOR', 'name': 'Boulder Caos', 'parentSubjectId': 'pa-area'},
                           'm-area': {'kind': 'AREA', 'name': 'Malveira', 'parentSubjectId': 'pa-region'},
                           'a': {'kind': 'SECTOR', 'name': 'A', 'parentSubjectId': 'm-area'},
                           'b': {'kind': 'SECTOR', 'name': 'B', 'parentSubjectId': 'm-area'}}}

    def test_named_when_it_reads_its_areas_words_and_holds_alone(self):
        self.assertEqual(access.only_sector_of(self.STRUCTURE, 'caos', {'pa-area': 'area Pedra Amarela'}), 'Pedra Amarela')
        self.assertIsNone(access.only_sector_of(self.STRUCTURE, 'caos', {}), 'not reading the area: no key change')
        self.assertIsNone(access.only_sector_of(self.STRUCTURE, 'a', {'m-area': 'area Malveira'}), 'the area holds another')

    def test_the_verifier_is_told_and_what_it_means(self):
        context = {'sector': {'name': 'Boulder Caos'}, 'said': [], 'parkings': {}, 'trails': [], 'onlySectorOf': 'Pedra Amarela'}
        self.assertEqual(access.shown(context)[access.ONLY_SECTOR_SHOWN], 'Pedra Amarela')
        self.assertIn('"the only sector of the area"', access.VERIFY_PROMPT)
        self.assertNotIn(access.ONLY_SECTOR_SHOWN, access.shown({**context, 'onlySectorOf': None}))


class AnOverSplitSectorIsOfferedItsSiblingsAccess(unittest.TestCase):
    """Vivendas: "1.9 VIVENDAS - WALKING TIME: 4 minutes from the parking" belongs to sector Vivendas; Visão Distorcida,
    H2O and Esperanto, its boulders, became sibling sectors with only problem descriptions."""
    STRUCTURE = {'nodes': {'malveira': {'kind': 'AREA', 'name': 'Malveira', 'parentSubjectId': None},
                           'vivendas': {'kind': 'SECTOR', 'name': 'Vivendas', 'parentSubjectId': 'malveira'},
                           'visao': {'kind': 'SECTOR', 'name': 'Visão Distorcida', 'parentSubjectId': 'malveira'},
                           'h2o': {'kind': 'SECTOR', 'name': 'H2O', 'parentSubjectId': 'malveira'}}, 'legacy': {}, 'legacyRocks': {}}

    def test_only_the_siblings_with_settled_access_are_offered(self):
        settled = lambda db, version, shared: [{'ref': 'I1'}] if 'vivendas' in shared else []
        with patch.object(access, 'inherited_access', side_effect=settled):
            self.assertEqual(access.section_siblings(None, {'id': 'v'}, self.STRUCTURE, 'visao'), {'vivendas': 'sector Vivendas'})
        self.assertEqual(access.section_siblings(None, {'id': 'v'}, {'nodes': {'x': {'kind': 'SECTOR', 'parentSubjectId': None}}}, 'x'), {})

    def context(self, own):
        calls = {}

        def lines(db, version, subjects, budget, shared=None, fields=access.TEXT_FIELDS, most=access.MOST_SAID, whereabouts=False):
            return [] if shared or whereabouts else [{'subject': 'visao', 'field': 'description', 'text': t, 'fact': 'f', 'page': 'p'} for t in own]

        class Rows(list):
            def fetchall(self):
                return list(self)

            def fetchone(self):
                return self[0] if self else None

        class Db:
            def execute(self, sql, params=None):
                return Rows([{'n': 0}] if 'count(*)' in sql else [])

        def inherited(db, version, shared):
            calls.setdefault('shared', []).append(dict(shared))
            return [{'ref': 'I1', 'field': 'served_by_parking', 'value': {}, 'fact': 'f', 'from': 'sector Vivendas', 'text': 't'}] \
                if 'vivendas' in shared else []
        with patch.object(access, '_lines', side_effect=lines), patch.object(access, 'landmarks', return_value=[]), \
                patch.object(access, 'near_landmarks', return_value=[]), patch.object(access, 'inherited_access', side_effect=inherited), \
                patch.object(access, 'shared_places', return_value=None), \
                patch('rockingest_engine.climb_omission_evidence.sector_members', side_effect=lambda db, v, st, node: {node}):
            found = access.sector_context(Db(), {'id': 'v'}, self.STRUCTURE, 'visao-key', {'subject': 'visao', 'name': 'Visão Distorcida'})
        return found, calls

    def test_a_sector_with_only_problem_descriptions_gets_the_section_s_access_proposed(self):
        context, _calls = self.context(['Low start with crimps, traverse to grab left arête and climb the prow'])
        self.assertEqual([i['from'] for i in context.get('inherited') or []], ['sector Vivendas'])

    def test_a_sector_with_words_of_its_own_about_reaching_it_is_read_as_before(self):
        context, _calls = self.context(['Walk up the trail from the road for five minutes.'])
        self.assertNotIn('inherited', context)


if __name__ == '__main__':
    unittest.main()


class JoinedQuotesAreCitedNotDropped(unittest.TestCase):
    """2026-11-21: a verified walk quoting the walking-time heading and its passage matched no single line, so apply's
    wanted_facts dropped it silently (Altos Picos, S. Pedro, Dinossauros: 18 statements of 14 sectors)."""
    CONTEXT = {'sector': {'key': 'k', 'subject': 's', 'name': 'Altos Picos'}, 'trails': [], 'drawn': [],
               'parkings': {'P1': {'fact': 'f', 'name': 'Altos Picos', 'basis': 'printed', 'point': [-9.4134, 38.7774],
                                   'where': 'park on the right side near the gate', 'subject': 'p'}},
               'said': [{'ref': 'L1', 'fact': 'f1', 'page': 'p', 'subject': 'Altos Picos', 'field': 'access', 'text': '10 minutes from the parking.'},
                        {'ref': 'L2', 'fact': 'f2', 'page': 'p', 'subject': 'Altos Picos', 'field': 'access', 'text': '< P (350m)'},
                        {'ref': 'L3', 'fact': 'f3', 'page': 'p', 'subject': 'Altos Picos', 'field': 'access',
                         'text': 'Pass to the other side of the road and enter "Tapada da Fonte Velha". Follow the same path for 350m and after '
                                 'passing a boulder on the left, enter the small trail that goes up through the bush.'}]}
    QUOTE = ('10 minutes from the parking. ... < P (350m) ... Pass to the other side of the road and enter "Tapada da Fonte Velha". '
             'Follow the same path for 350m')

    def test_a_joined_walk_is_cited_from_its_longest_part_s_line(self):
        line = access._line_of(self.CONTEXT, self.QUOTE)
        self.assertEqual(line['ref'], 'L3')
        reading = {'parkings': [], 'tide': [], 'approaches': [{'quote': self.QUOTE, 'metres': 350, 'minutes': 10, 'parking': 'P1',
                                                                'safety': None, 'steepness': None}]}
        held = []
        wanted = access.wanted_facts(self.CONTEXT, reading, {'A0'}, held)
        self.assertEqual([(field, line['ref']) for field, _i, _v, line in wanted], [('approach_route', 'L3')])
        self.assertEqual(held, [])

    def test_a_quote_no_line_holds_is_never_cited_and_is_held_visibly(self):
        self.assertIsNone(access._line_of(self.CONTEXT, 'Park by the lighthouse and walk down the cliff path for a while.'))
        context = {**self.CONTEXT, 'said': self.CONTEXT['said'][:1]}
        reading = {'parkings': [], 'tide': [], 'approaches': [{'quote': self.QUOTE, 'metres': 350, 'minutes': 10, 'parking': 'P1',
                                                                'safety': None, 'steepness': None}]}
        held = []
        self.assertEqual(access.wanted_facts(context, reading, {'A0'}, held), [])
        self.assertEqual([h['kind'] for h in held], ['uncited'])
