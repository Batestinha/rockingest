import inspect
import unittest

from rockingest_engine import auto_publish, main


class AutoPublishRules(unittest.TestCase):
    def test_a_sample_of_climbs_stays_for_a_person_but_never_the_structure(self):
        self.assertEqual(auto_publish.SAMPLE_ONE_IN, 20)
        for kind in ('sector', 'area', 'region', 'place'):
            self.assertNotIn(kind, auto_publish.SAMPLED_KINDS)

    def test_flagged_facts_keep_their_whole_place_in_review(self):
        rule = inspect.getsource(auto_publish.clean_facts)
        for flag in ('NOT ready', 'uncertain', 'Open review finding', 'source_alternatives', 'subject_key NOT IN'):
            self.assertIn(flag, rule)

    def test_no_person_is_recorded_as_having_approved(self):
        self.assertTrue(auto_publish.REASON)
        self.assertIn('coalesce(s.auto_publish,s.kind=', inspect.getsource(auto_publish.maintain))


class WorkerStartup(unittest.TestCase):
    def test_main_does_not_shadow_its_module_imports(self):
        # An inner import made `threading` local to main() and crashed every worker on start.
        self.assertNotIn('threading', main.main.__code__.co_varnames)
        self.assertNotIn('time', main.main.__code__.co_varnames)


if __name__ == '__main__':
    unittest.main()
