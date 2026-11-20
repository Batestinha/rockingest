"""An interpretation unit admits its successor while it still holds its inference slot (2026-11-20)."""
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from rockingest_engine import workflows


class HandoverTests(unittest.TestCase):
    def run_after(self, kind, schedule):
        class Db:
            def execute(self, sql, params=None):
                class R:
                    def fetchone(self):
                        return {'kind': kind} if kind else None
                return R()

        @contextmanager
        def connect():
            yield Db()
        with patch.object(workflows, 'connect', connect), \
                patch('rockingest_engine.interpretation_schedule.schedule', side_effect=schedule) as scheduled:
            workflows.hand_over_interpretation_slot('u')
        for call in scheduled.call_args_list:
            self.assertEqual(call.kwargs, {'handover': True})
        return scheduled

    def test_an_interpretation_unit_admits_its_successor(self):
        for kind in ('understand', 'review_interpretation', 'repair_interpretation', 'diagnose_interpretation', 'format_interpretation'):
            self.assertEqual(self.run_after(kind, None).call_count, 1, kind)

    def test_other_work_leaves_admission_to_its_own_dispatchers(self):
        for kind in ('climb_assess', 'map_calibration', 'capture', None):
            self.assertEqual(self.run_after(kind, None).call_count, 0, kind)

    def test_a_failed_handover_never_fails_the_unit(self):
        with self.assertLogs('rockingest_engine.workflows', level='ERROR'):
            self.run_after('review_interpretation', RuntimeError('lock'))

    def test_the_unit_workflow_hands_over_after_its_attempt(self):
        import inspect
        source = inspect.getsource(workflows.unit_workflow)
        self.assertLess(source.index('attempt_unit(unit_id, attempt)'), source.index('hand_over_interpretation_slot(unit_id)'))


class HandoverSlotTests(unittest.TestCase):
    """The slot an interpretation unit frees goes to waiting direct work only when that work releases held climbs."""
    def slots(self, *, handover, holding_waiting, any_waiting=True):
        from rockingest_engine import inference_lanes as lanes
        def waiting(db, holding=False):
            return holding_waiting if holding else any_waiting
        with patch.object(lanes, 'occupancy', return_value=(0, 1)), patch.object(lanes, 'parser_due', return_value=False), \
                patch.object(lanes, 'direct_waiting', side_effect=waiting):
            return lanes.interpretation_slots(None, 0, 2, handover=handover)

    def test_a_handover_keeps_the_slot_from_direct_work_that_holds_no_climb(self):
        self.assertEqual(self.slots(handover=True, holding_waiting=False), 1)

    def test_direct_work_that_releases_held_climbs_still_takes_it(self):
        self.assertEqual(self.slots(handover=True, holding_waiting=True), 0)

    def test_an_ordinary_pass_keeps_today_s_lane_share(self):
        self.assertEqual(self.slots(handover=False, holding_waiting=False), 0)

    def test_the_holding_filter_is_the_waking_tiers(self):
        import inspect
        from rockingest_engine import inference_lanes as lanes
        self.assertIn('coalesce(w.priority,0)<=%d', inspect.getsource(lanes.direct_waiting))
        self.assertIn('WAKING_TIERS[-1][1]', inspect.getsource(lanes.direct_waiting), 'aged idle work is not a waking tier')
        self.assertLess(lanes.WAKING_TIERS[-1][1], lanes.AGED_FLOOR)
        self.assertLess(lanes.AGED_FLOOR, lanes.DIRECT_PRIORITY)


if __name__ == '__main__':
    unittest.main()
