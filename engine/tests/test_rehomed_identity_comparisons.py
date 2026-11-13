"""Synthetic readings; no database, production data or provider calls."""
import unittest

from rockingest_engine import identity_comparisons as comparisons


def row(key, ordinal, path, *, field='source_label', token='1', kind='route'):
    return dict(key=key, kind=kind, field=field, token=token, path=path, interpretation_id='root-' + str(ordinal),
                target='entity:climb-' + key, ordinal=ordinal, anchor='anchor-' + key)


SECTOR = ['area:biscaia', 'sector:ultramar', 'sector:parede do arpão', 'route:1:as intocáveis']
CLIFF = ['area:biscaia', 'sector:ultramar', 'cliff:Parede do Arpão', 'route:1:as intocáveis']


class RehomedParentTests(unittest.TestCase):
    def test_same_climb_under_a_same_named_parent_of_another_kind_is_compared(self):
        found = comparisons.rehomed([row('a', 1, SECTOR), row('b', 2, CLIFF)])
        self.assertEqual(list(found), ['root-2'])
        [choice] = found['root-2']['entity:climb-b']
        self.assertEqual((choice['key'], choice['rootId'], choice['comparisonKind'], choice['anchorId']),
                         ('a', 'root-1', 'rehomed_parent', 'anchor-a'))
        self.assertEqual(choice['bindingPolicy'], comparisons.REFERENCE_BINDING_POLICY)
        self.assertEqual(choice['parentPath'], SECTOR[:-1])

    def test_a_name_match_and_a_label_match_ask_once(self):
        rows = [row('a', 1, SECTOR), row('b', 2, CLIFF),
                row('a', 1, SECTOR, field='name', token='As intocáveis'), row('b', 2, CLIFF, field='name', token='AS INTOCÁVEIS')]
        self.assertEqual(len(comparisons.rehomed(rows)['root-2']['entity:climb-b']), 1)

    def test_same_parent_kind_is_left_to_the_same_parent_comparison(self):
        other = ['area:biscaia', 'sector:ultramar', 'sector:Parede do Arpão', 'route:1:as intocáveis']
        self.assertFalse(comparisons.rehomed([row('a', 1, SECTOR), row('b', 2, other)]))

    def test_homonymous_parents_in_unrelated_places_are_not_compared(self):
        elsewhere = ['area:penha', 'sector:norte', 'cliff:parede do arpão', 'route:1:outra']
        self.assertFalse(comparisons.rehomed([row('a', 1, SECTOR), row('b', 2, elsewhere)]))

    def test_shorter_ancestry_is_compatible(self):
        short = ['sector:parede do arpão', 'route:1:as intocáveis']
        self.assertIn('root-2', comparisons.rehomed([row('a', 1, CLIFF), row('b', 2, short)]))

    def test_same_reading_same_key_placeholders_and_other_kinds_ask_nothing(self):
        self.assertFalse(comparisons.rehomed([row('a', 1, SECTOR), dict(row('b', 1, CLIFF), interpretation_id='root-1')]))
        self.assertFalse(comparisons.rehomed([row('a', 1, SECTOR), row('a', 2, CLIFF)]))
        self.assertFalse(comparisons.rehomed([row('a', 1, SECTOR, token='?'), row('b', 2, CLIFF, token='?')]))
        self.assertFalse(comparisons.rehomed([row('a', 1, SECTOR), row('b', 2, CLIFF, kind='pitch')]))
        self.assertFalse(comparisons.rehomed([row('a', 1, SECTOR), row('b', 2, CLIFF, token='2')]))

    def test_unparented_readings_ask_nothing(self):
        self.assertFalse(comparisons.rehomed([row('a', 1, ['route:1:as intocáveis']), row('b', 2, CLIFF)]))

    def test_later_view_already_using_the_earlier_key_is_not_asked_to_adopt_another(self):
        found = comparisons.rehomed([row('a', 1, SECTOR), row('a', 2, CLIFF), row('c', 3, SECTOR)])
        self.assertNotIn('root-2', found)
        self.assertEqual([c['key'] for c in found['root-3']['entity:climb-c']], ['a'])


if __name__ == '__main__':
    unittest.main()
