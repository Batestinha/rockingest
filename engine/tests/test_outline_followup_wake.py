"""An outline follow-up round wakes only what it changed (19d, 2026-11-22).

Every outline unit is listed on every climb's outline requirement, so guide_outline.commit's request(unit_id) for a
follow-up round judged the whole guide again: 1,437 Cabo da Roca climbs at 08:58:15 for a round whose adoption changed
nothing (readings 0, nodes 0, facts 0), 8 such rounds a day. apply_followup wakes the climbs citing a changed reading itself.
"""
import unittest
from unittest import mock

from rockingest_engine import guide_outline as outline


class TheRule(unittest.TestCase):
    def test_only_changed_outline_places_wake_the_guide(self):
        self.assertFalse(outline.followup_wakes_guide(None), 'a proposal, a rejection or an unapplied patch')
        self.assertFalse(outline.followup_wakes_guide({'readings': 0, 'nodes': 0, 'wokenClimbs': 0}))
        self.assertFalse(outline.followup_wakes_guide({'readings': 3, 'nodes': 0, 'wokenClimbs': 41}),
                         'apply_followup woke the citing climbs itself')
        self.assertTrue(outline.followup_wakes_guide({'readings': 0, 'nodes': 2, 'wokenClimbs': 0}))


class Db:
    def execute(self, sql, params=None):
        class R:
            def fetchone(self):
                return {'id': 'v', 'source_id': 's'}
        return R()


class TheCommit(unittest.TestCase):
    def commit(self, applied):
        unit = {'id': 'u', 'version_id': 'v', 'kind': outline.VERIFY, 'input': {'mode': outline.FOLLOWUP}}
        with mock.patch.object(outline, 'commit_followup', return_value=applied) as followup, \
                mock.patch.object(outline, 'requirement') as requirement, \
                mock.patch('rockingest_engine.climb_assembly.request') as request, \
                mock.patch('rockingest_engine.climb_work.count_wake') as counted:
            outline.commit(Db(), unit, {'verified': True, 'findings': []})
        followup.assert_called_once()
        requirement.assert_called_once()
        return request, counted

    def test_a_round_that_changed_nothing_wakes_no_climb(self):
        request, counted = self.commit(None)
        request.assert_not_called()
        counted.assert_called_once_with(mock.ANY, 'outline_followup_skipped', 0)
        request, _ = self.commit({'readings': 0, 'nodes': 0, 'wokenClimbs': 0})
        request.assert_not_called()

    def test_a_readings_only_adoption_leaves_the_wake_to_apply_followup(self):
        request, _ = self.commit({'readings': 18, 'nodes': 0, 'wokenClimbs': 41})
        request.assert_not_called()

    def test_changed_outline_places_judge_the_guide_again(self):
        request, _ = self.commit({'readings': 1, 'nodes': 2, 'wokenClimbs': 5})
        request.assert_called_once_with(mock.ANY, 'v', unit_id='u')


if __name__ == '__main__':
    unittest.main()
