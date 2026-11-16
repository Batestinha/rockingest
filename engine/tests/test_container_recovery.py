"""Recovery must revisit the defining source, not fabricate container positions."""
import unittest
from unittest.mock import patch

from rockingest_engine import climb_recovery


class ContainerRecoveryTests(unittest.TestCase):
    def test_missing_rock_position_reopens_the_rock_not_its_climb_or_containers(self):
        candidate = {'id': 'climb', 'subjectId': 'source-climb', 'errors': ['rock_position_unresolved'],
            'records': [{'fields': {'kind': kind, 'sources': [{'subjectId': 'source-' + kind}]}}
                        for kind in ('REGION', 'AREA', 'SECTOR', 'BOULDER', 'PROBLEM')]}
        with patch.object(climb_recovery, 'recheck_climb') as recheck:
            climb_recovery.recheck_whereabouts(object(), 'version', candidate)
        self.assertEqual(recheck.call_count, 1)
        self.assertEqual(recheck.call_args.args[2]['subjectId'], 'source-BOULDER')
        self.assertEqual(recheck.call_args.args[-1], 'rock-position')
        self.assertIn('never invent', recheck.call_args.args[-2])

    def test_missing_parent_reopens_only_its_defining_child(self):
        candidate = {'id': 'climb', 'subjectId': 'source-climb', 'dependencies': [],
            'errors': ['container_ancestry_unresolved'], 'records': [
                {'fields': {'kind': kind, 'parentId': parent, 'sources': [{'subjectId': kind}]}}
                for kind, parent in [('REGION', None), ('AREA', 'REGION'), ('SECTOR', None), ('BOULDER', 'SECTOR')]]}
        with patch.object(climb_recovery, 'recheck_climb') as recheck:
            climb_recovery.recheck_ancestry(object(), 'version', candidate, [])
        self.assertEqual(recheck.call_count, 1)
        self.assertEqual(recheck.call_args.args[2]['subjectId'], 'SECTOR')

