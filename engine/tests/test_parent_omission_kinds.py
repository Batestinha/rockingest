"""Only a container states its missing parent (19d, 2026-11-22).

persist_candidate mapped every parentless record but a REGION to the element its parent would be, and a walk the envelope
carries (PATH_SEGMENT, parentId None) raised KeyError: two Mito & Meca climbs failed on every generation at 09:35.
"""
import inspect
import unittest

from rockingest_engine import climb_assembly as assembly

ASSESSED = [{'element': 'area', 'state': 'ABSENT'}, {'element': 'sector', 'state': 'ABSENT'}, {'element': 'region', 'state': 'ABSENT'}]


def record(kind, parent=None):
    return {'id': kind.lower(), 'fields': {'kind': kind, 'parentId': parent}}


class TheParentOmissions(unittest.TestCase):
    def test_a_parentless_walk_approach_and_parking_complete_and_containers_still_state_theirs(self):
        candidate = {'records': [record('ROUTE', 'b'), record('BOULDER'), record('SECTOR'), record('AREA'), record('REGION'),
                                 record('PATH_SEGMENT'), record('APPROACH'), record('PARKING'), record('CLIFF', 'x')]}
        assembly.state_parent_omissions(candidate, ASSESSED)
        stated = {r['id']: r['fields'].get('parentOmission', {}).get('element') for r in candidate['records']}
        self.assertEqual(stated, {'route': None, 'boulder': 'sector', 'sector': 'area', 'area': 'region', 'region': None,
                                  'path_segment': None, 'approach': None, 'parking': None, 'cliff': None})

    def test_persist_candidate_uses_it(self):
        self.assertIn('state_parent_omissions(candidate, assessed)', inspect.getsource(assembly.persist_candidate))


if __name__ == '__main__':
    unittest.main()
