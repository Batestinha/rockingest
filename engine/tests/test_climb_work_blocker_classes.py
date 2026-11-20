import fnmatch
import unittest

from rockingest_engine import climb_work


def matches(code, patterns):
    return any(fnmatch.fnmatchcase(code, p.replace('%', '*')) for p in patterns)


class BlockerClassTests(unittest.TestCase):
    def test_a_lost_completion_race_is_re_judged_early_not_last(self):
        # Its work was done; only the fresh check raced a source event.
        self.assertTrue(matches('inputs_changed_during_completion', climb_work.CONTEXT_BLOCKERS))
        self.assertFalse(matches('inputs_changed_during_completion', climb_work.WORK_BLOCKERS))

    def test_the_retired_classification_hold_is_re_judged_early(self):
        # Rules 6: preparation no longer raises it, so a re-judge clears it.
        self.assertTrue(matches('approach_classification_pending:a1', climb_work.CONTEXT_BLOCKERS))
        self.assertFalse(matches('approach_classification_pending:a1', climb_work.WORK_BLOCKERS))

    def test_owed_work_still_ranks_after_context(self):
        for code in ('pending_work:climb_topo_verify', 'unfinished_media:p1', 'climb_requirements_pending'):
            self.assertTrue(matches(code, climb_work.WORK_BLOCKERS), code)
            self.assertFalse(matches(code, climb_work.CONTEXT_BLOCKERS), code)

    def test_a_climb_waiting_on_its_guide_outline_is_owed_work(self):
        # 2026-11-20: outside both classes, 1,171 climbs whose guide outline was verified hours earlier never reached
        # the fast lane (all blocking requirements satisfied, blockers only owed work) and waited for aging.
        self.assertTrue(matches('guide_outline_pending', climb_work.WORK_BLOCKERS))
        self.assertFalse(matches('guide_outline_pending', climb_work.CONTEXT_BLOCKERS))
        import inspect
        # The outline wait writes guide_outline_pending as its blocker unless the outline is held (fc911d4 names the hold instead).
        self.assertRegex(inspect.getsource(climb_work), r"Jsonb\(\[[^\]]*'guide_outline_pending'\]\)", 'the code the outline wait writes')

    def test_the_two_classes_never_overlap(self):
        for code in ('sector_access_incomplete:parking:s', 'original_links_pending:x', 'inputs_changed_during_completion',
                     'pending_work:x', 'approach_routing_pending:x', 'required_processing_pending',
                     'approach_classification_pending:x', 'guide_outline_pending'):
            self.assertFalse(matches(code, climb_work.CONTEXT_BLOCKERS) and matches(code, climb_work.WORK_BLOCKERS), code)


if __name__ == '__main__':
    unittest.main()
