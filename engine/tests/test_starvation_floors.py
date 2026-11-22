"""No source and no tier waits for days (16k, 2026-11-21).

2,291 units had waited undispatched over 24 h, oldest 11-14: p10 started nothing in 6 h (189 map calibrations queued since
11-20 19:40), the media free-tier gate stayed closed behind them, Penoita MAR26's interpretation waited behind Cabo da
Roca's backlog, and week-old pause codes still described units no pause held."""
import contextlib
import inspect
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from rockingest_engine import db as engine_db, inference_lanes as lanes, interpretation_schedule as schedule

NOW = 1_800_000_000.0
LIVE = {'kind': {'review_interpretation': 37.0, 'repair_interpretation': 34.0}, 'version': {}}


def unit(identifier, version, eligible_hours, kind='review_interpretation', lane='recovery'):
    return {'id': identifier, 'version_id': version, 'kind': kind, 'ordinal': 1, 'input': {'rootId': identifier, 'lane': lane},
            'eligible_at': datetime.fromtimestamp(NOW - eligible_hours * 3600, timezone.utc)}


class SourceFloor(unittest.TestCase):
    def ranked(self, **extra):
        return {'held': {('cabo', 'c'): {'credit': 50.0}, ('pen', 'p'): {'credit': 0.1}, ('obe', 'o'): {'credit': 0.1}},
                'now': NOW, 'durations': LIVE, **extra}

    def test_a_source_unserved_for_6_h_gets_the_pick_once_per_pass(self):
        cabo, pen = unit('c', 'cabo', 1), unit('p', 'pen', 8)
        served = {('cabo', 'c'): NOW - 60, ('pen', 'p'): NOW - 7 * 3600}
        ranked = self.ranked()
        self.assertIs(schedule.choose([cabo, pen], {}, served, ranked=ranked), pen)
        self.assertIs(schedule.choose([cabo, pen], {}, served, ranked=dict(ranked, source_floor_used=True)), cabo,
                      'after its one floor pick, the pass ranks by value')

    def test_no_floor_while_the_source_was_served_lately_or_its_unit_is_young(self):
        cabo = unit('c', 'cabo', 1)
        self.assertIs(schedule.choose([cabo, unit('p', 'pen', 8)], {}, {('pen', 'p'): NOW - 3600}, ranked=self.ranked()), cabo)
        self.assertIs(schedule.choose([cabo, unit('p', 'pen', 2)], {}, {}, ranked=self.ranked()), cabo)

    def test_the_least_recently_served_source_goes_first(self):
        pen, obe = unit('p', 'pen', 8), unit('o', 'obe', 8)
        served = {('pen', 'p'): NOW - 7 * 3600}  # Obélix never served
        self.assertIs(schedule.choose([pen, obe], {}, served, ranked=self.ranked()), obe)

    def test_the_starved_lane_floor_still_comes_first(self):
        read = unit('r', 'cabo', 0.1, kind='understand', lane='advance')
        self.assertIs(schedule.choose([read, unit('p', 'pen', 8)], {}, {}, starved={'advance'}, ranked=self.ranked()), read)


class FirstReadFloor(unittest.TestCase):
    """2026-11-21: 18 sources uploaded that day waited from 17:35 with no first read (36 understand units)."""
    def ranked(self, **extra):
        return {'held': {('cabo', 'c'): {'credit': 50.0}}, 'now': NOW, 'durations': LIVE, 'read_versions': {'cabo'}, **extra}

    def test_a_source_never_read_gets_its_first_read_after_an_hour_once_per_pass(self):
        cabo, new = unit('c', 'cabo', 1), unit('n', 'porto', 2, kind='understand', lane='advance')
        ranked = self.ranked()
        picked = schedule.choose([cabo, new], {}, {}, ranked=ranked)
        self.assertIs(picked, new)
        self.assertTrue(picked['first_read_floor'])
        self.assertIs(schedule.choose([cabo, new], {}, {}, ranked=dict(ranked, first_read_floor_used=True)), cabo)

    def test_not_before_an_hour_not_for_a_source_already_read_and_the_longest_waiting_first(self):
        cabo = unit('c', 'cabo', 1)
        self.assertIs(schedule.choose([cabo, unit('n', 'porto', 0.5, kind='understand')], {}, {}, ranked=self.ranked()), cabo)
        read = unit('r', 'cabo', 3, kind='understand')
        self.assertIsNone(schedule.first_read_floor([read], {}, self.ranked()), 'a source already read is not a first read')
        older, newer = unit('a', 'azoia', 3, kind='understand'), unit('b', 'sintra', 2, kind='understand')
        self.assertIs(schedule.first_read_floor([newer, older], {}, self.ranked()), older)

    def test_without_the_read_set_there_is_no_floor_and_the_starved_lane_still_comes_first(self):
        new = unit('n', 'porto', 2, kind='understand', lane='advance')
        self.assertIsNone(schedule.first_read_floor([new], {}, {'now': NOW}))
        starved = unit('s', 'cabo', 0.1, kind='understand', lane='recovery')
        self.assertIs(schedule.choose([new, starved], {}, {}, starved={'recovery'}, ranked=self.ranked()), starved)


class OneLongCallAtATime(unittest.TestCase):
    """17b: the long-call guard keeps a seat for short work by waiting only behind a long call already running."""
    def test_schedule_marks_a_long_pick_so_a_second_long_one_waits_in_the_same_pass(self):
        source = inspect.getsource(schedule.schedule)
        self.assertIn("ranked['long_running']=any(long_call(", source, 'a long call already running is seen')
        self.assertIn("ranked['long_running']=long_call(selected", source, 'a long pick in this pass holds the long seat')
        self.assertIn("if ranked.get('hold_long') and ranked.get('long_running'):", inspect.getsource(schedule.choose))


class AReleasingUnitIsNotHeldBehindEarlierGuides(unittest.TestCase):
    def test_source_order_lets_it_through_before_any_query(self):
        from rockingest_engine import climb_release, source_inference_order as order
        with patch.object(climb_release, 'units', return_value=frozenset({'u1'})):
            self.assertFalse(order.blocked(None, {'id': 'u1', 'kind': 'climb_assess', 'version_id': 'v', 'input': {}}))
        self.assertIn('releases(db, unit', inspect.getsource(order.blocked))


class AgedLift(unittest.TestCase):
    def setUp(self):
        lanes._aged_lifts.clear()
        self.addCleanup(lanes._aged_lifts.clear)
        # Room in the one fairness budget (test_fairness_budget covers a spent one).
        from rockingest_engine import fairness_budget
        budget = patch.object(fairness_budget, 'room', return_value=10)
        durations = patch('rockingest_engine.root_value.durations', return_value={})
        budget.start(); durations.start()
        self.addCleanup(budget.stop); self.addCleanup(durations.stop)

    def db(self, rows):
        class Db:
            updates = []

            def execute(self, sql, params=None):
                if sql.startswith('SELECT w.workflow_uuid'):
                    data = rows
                elif sql.startswith('UPDATE dbos.workflow_status'):
                    Db.updates.append(params)
                    data = []
                else:
                    raise AssertionError('unexpected query: ' + sql[:60])
                return type('Result', (), {'fetchall': lambda _s: data})()
        return Db()

    def test_one_aged_workflow_per_pass_globally_sources_in_turn(self):
        rows = [{'workflow_uuid': 'map:1', 'priority': 10, 'kind': 'map_calibration', 'source': 'dino', 'waited': 80000},
                {'workflow_uuid': 'map:2', 'priority': 10, 'kind': 'map_calibration', 'source': 'dino', 'waited': 79000},
                {'workflow_uuid': 'topo:1', 'priority': 11, 'kind': 'climb_topo_verify', 'source': 'cabo', 'waited': 70000}]
        audits = []
        with patch('rockingest_engine.db.audit', side_effect=lambda *a: audits.append(a)):
            db = self.db(rows)
            first = lanes.lift_aged(db)
            self.assertEqual((first['workflowId'], first['to']), ('map:1', lanes.WAKING_PRIORITY), 'never lifted: oldest first')
            second = lanes.lift_aged(self.db([r for r in rows if r['workflow_uuid'] != 'map:1']))
            self.assertEqual(second['workflowId'], 'topo:1', 'the next pass turns to the source not yet lifted')
        self.assertEqual(len(audits), 2, 'one lift and one audit per pass')
        self.assertIsNone(lanes.lift_aged(self.db([])))

    def test_retier_runs_the_lift_and_the_window_is_six_hours(self):
        self.assertIn('lift_aged(db, now)', inspect.getsource(lanes.retier_queued))
        self.assertEqual(lanes.AGED_LIFT_SECONDS, 6 * 3600)
        self.assertGreater(lanes.WAKING_PRIORITY, 0, 'below interpretation (DBOS priority 0)')

    def test_the_media_free_tier_gate_counts_only_young_queued_units(self):
        source = inspect.getsource(engine_db._dispatch_media)
        self.assertIn('AGED_LIFT_SECONDS', source)
        self.assertIn('w.created_at>', source)


class StaleWaitCodes(unittest.TestCase):
    def setUp(self):
        lanes._stale_at[0] = float('-inf')
        self.addCleanup(lanes._stale_at.__setitem__, 0, float('-inf'))

    def db(self, paused=False, cleared=3):
        class Db:
            codes = None

            def execute(self, sql, params=None):
                if 'FROM settings' in sql:
                    data = [{'paused': paused}]
                elif sql.startswith('UPDATE units SET error_code=NULL'):
                    Db.codes = params[0]
                    data = [{'id': f'u{n}'} for n in range(cleared)]
                else:
                    raise AssertionError('unexpected query: ' + sql[:60])
                return type('Result', (), {'fetchall': lambda _s: data, 'fetchone': lambda _s: data[0]})()
        return Db()

    def test_codes_whose_pause_has_passed_are_cleared_with_one_audit(self):
        audits = []
        with patch('rockingest_engine.inference_admission.dispatch_paused', return_value=None), \
                patch('rockingest_engine.db.audit', side_effect=lambda *a: audits.append(a)):
            db = self.db()
            self.assertEqual(lanes.clear_stale_wait_codes(db, clock=lambda: 0.0), 3)
        self.assertEqual(set(db.codes), set(lanes.STALE_WAIT_CODES))
        self.assertEqual(len(audits), 1)

    def test_a_unit_whose_workflow_only_waits_in_the_queue_is_cleared_too(self):
        import inspect
        source = inspect.getsource(lanes.clear_stale_wait_codes)
        self.assertIn("u.workflow_id IS NULL OR EXISTS(SELECT 1 FROM dbos.workflow_status w", source)
        self.assertIn("w.status='ENQUEUED'", source, 'never a running or recovering workflow')

    def test_a_pause_still_in_force_keeps_its_code_and_passes_are_spaced(self):
        with patch('rockingest_engine.inference_admission.dispatch_paused', return_value='host_capacity_paused'), \
                patch('rockingest_engine.db.audit'):
            db = self.db(paused=True)
            lanes.clear_stale_wait_codes(db, clock=lambda: 0.0)
            self.assertEqual(db.codes, ['inference_account_wait'], 'administrative and host pauses still hold')
            self.assertEqual(lanes.clear_stale_wait_codes(db, clock=lambda: 10.0), 0, 'within STALE_EVERY_SECONDS: no pass')


if __name__ == '__main__':
    unittest.main()
