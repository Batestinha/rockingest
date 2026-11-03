import unittest

from rockingest_engine import sector_split as split


class SectorSplitTests(unittest.TestCase):
    def test_a_boulder_joins_the_sector_with_the_nearest_printed_coordinates(self):
        sectors = split.SPLITS['BIKINI & ENDOMORFISMO']
        self.assertEqual(split.nearest((-9.4351556, 38.6934571), sectors), 'Bikini')  # Boulder B
        self.assertEqual(split.nearest((-9.4345512, 38.6929698), sectors), 'Endomorfismo')  # Muro dos Fetiches

    def test_every_split_names_two_sectors_with_distinct_coordinates(self):
        for sectors in split.SPLITS.values():
            self.assertEqual(len(set(sectors.values())), 2)

    def test_parent_links_move_and_other_values_stay(self):
        relation = {'relation': 'parent', 'targetSourceSubjectId': 'old'}
        self.assertEqual(split._repointed(relation, 'old', 'new')['targetSourceSubjectId'], 'new')
        self.assertEqual(relation['targetSourceSubjectId'], 'old')
        place = {'subject': {'sourceSubjectId': 'me', 'kind': 'place', 'parentSourceSubjectId': 'old'}}
        self.assertEqual(split._repointed(place, 'old', 'area', 'sector')['subject'],
                         {'sourceSubjectId': 'me', 'kind': 'sector', 'parentSourceSubjectId': 'area'})
        self.assertEqual(split._repointed('Porco Voador', 'old', 'new'), 'Porco Voador')
        self.assertFalse(split._pointed_at('Porco Voador', 'old'))


class RevisionIdentity(unittest.TestCase):
    def test_a_reason_is_part_of_a_revision_id(self):
        import inspect
        from rockingest_engine import fact_revisions
        self.assertIn("*([reason] if reason else [])", inspect.getsource(fact_revisions.materialize))


if __name__ == '__main__':
    unittest.main()
