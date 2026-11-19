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

    def test_owed_work_still_ranks_after_context(self):
        for code in ('pending_work:climb_topo_verify', 'unfinished_media:p1', 'climb_requirements_pending'):
            self.assertTrue(matches(code, climb_work.WORK_BLOCKERS), code)
            self.assertFalse(matches(code, climb_work.CONTEXT_BLOCKERS), code)

    def test_the_two_classes_never_overlap(self):
        for code in ('sector_access_incomplete:parking:s', 'original_links_pending:x', 'inputs_changed_during_completion',
                     'pending_work:x', 'approach_routing_pending:x', 'required_processing_pending'):
            self.assertFalse(matches(code, climb_work.CONTEXT_BLOCKERS) and matches(code, climb_work.WORK_BLOCKERS), code)


if __name__ == '__main__':
    unittest.main()
