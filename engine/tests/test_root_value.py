"""Interpretation work ranks on one scale: held climbs released per call still needed, plus age (2026-11-21).

On 2026-11-21 659 eligible recovery units had waited since as early as 11-03: the cascade served the oldest source
only, then one awaited reading, then a finishing review, then hinted repairs. A Penoita review whose root holds 153
climbs was never dispatched again after 11-19. With the switch on, every candidate competes on root_value.value."""
import contextlib
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from rockingest_engine import interpretation_schedule as schedule
from rockingest_engine import root_value

NOW = 1_800_000_000.0


def unit(identifier, kind='review_interpretation', version='v', lane='recovery', ordinal=1, waited=0.0, **extra):
    return {'id': identifier, 'version_id': version, 'kind': kind, 'ordinal': ordinal,
            'input': {'rootId': identifier, 'lane': lane},
            'eligible_at': datetime.fromtimestamp(NOW - waited * 86400, timezone.utc), **extra}


def held(**credits):
    return {(version, root): {'credit': credit, 'held_any': 1, 'held_only': 0}
            for (version, root), credit in ((tuple(key.split('_')), value) for key, value in credits.items())}


class OneScale(unittest.TestCase):
    def test_a_review_releasing_more_climbs_per_call_goes_first(self):
        # Live 13:45: Penoita 6aeaa45e credit 61.7 (a review), Cabo 7ae826d1 credit 45.7 (a repair, then its review).
        penoita = unit('6aeaa45e', version='penoita')
        cabo = unit('7ae826d1', kind='repair_interpretation', version='cabo')
        credits = held(penoita_6aeaa45e=61.7, cabo_7ae826d1=45.7)
        self.assertIs(root_value.best([cabo, penoita], credits, {}, NOW), penoita)
        self.assertAlmostEqual(root_value.value(cabo, credits, None, NOW), 45.7 / 2)

    def test_a_repair_counts_the_review_it_still_needs(self):
        credits = held(v_r=10.0, v_p=10.0)
        review, repair = unit('r'), unit('p', kind='repair_interpretation')
        self.assertEqual(root_value.value(review, credits, None, NOW), 10.0)
        self.assertEqual(root_value.value(repair, credits, None, NOW), 5.0)
        self.assertEqual(root_value.value(unit('d', kind='diagnose_interpretation'), held(v_d=9.0), None, NOW), 3.0)

    def test_waiting_lifts_a_unit_that_holds_nothing_past_shared_work_but_not_past_a_big_release(self):
        old = unit('old', waited=18)  # eligible since 11-03
        shared = unit('shared', kind='repair_interpretation')
        big = unit('big')
        credits = held(v_shared=6.0, v_big=20.0)
        self.assertAlmostEqual(root_value.value(old, credits, None, NOW), 9.0)
        self.assertIs(root_value.best([shared, old], credits, {}, NOW), old)
        self.assertIs(root_value.best([shared, old, big], credits, {}, NOW), big)

    def test_the_wait_counts_from_the_roots_last_run(self):
        old = unit('old', waited=18)
        self.assertAlmostEqual(root_value.value(old, {}, NOW - 86400, NOW), root_value.AGE_CREDIT_PER_DAY)

    def test_an_awaited_reading_counts_climbs_woken_per_unread_root(self):
        # Cinzentos (2026-11-20): 2 roots wake 7 climbs -> reading_rank 2/7 -> 3.5 climbs per call.
        reading = unit('topo', awaited_rank=(False, 2 / 7, 4))
        self.assertAlmostEqual(root_value.value(reading, {}, None, NOW), 3.5)
        self.assertEqual(root_value.awaited_credit((True, 0.0, 4)), 0.0, 'a document no held climb is near')
        self.assertIs(root_value.best([unit('x'), reading], held(v_x=3.0), {}, NOW), reading)

    def test_a_unit_just_back_from_an_account_wait_goes_after_the_rest_for_a_while(self):
        waited = unit('top', error_code='inference_account_wait', waited=30 / 86400)
        other = unit('other')
        credits = {('v', 'top'): {'credit': 50.0}, ('v', 'other'): {'credit': 1.0}}
        self.assertIs(root_value.best([waited, other], credits, {}, NOW), other)
        self.assertIs(root_value.best([waited], credits, {}, NOW), waited, 'alone it still goes')
        later = dict(waited, eligible_at=datetime.fromtimestamp(NOW - root_value.ACCOUNT_WAIT_BACKOFF_SECONDS - 1, timezone.utc))
        self.assertIs(root_value.best([later, other], credits, {}, NOW), later)

    def test_equal_values_go_in_source_order(self):
        first, second = unit('a', ordinal=3), unit('b', ordinal=7)
        self.assertIs(root_value.best([second, first], {}, {}, NOW), first)


class ChooseWithRanking(unittest.TestCase):
    def test_the_best_value_wins_across_sources_where_the_cascade_served_the_oldest_source_only(self):
        cabo = unit('cabo-root', version='cabo', queue_position=(1.0, 1.0, 'cabo'))
        penoita = unit('pen-root', version='penoita', queue_position=(5.0, 5.0, 'penoita'))
        ranked = {'held': {('penoita', 'pen-root'): {'credit': 61.7}, ('cabo', 'cabo-root'): {'credit': 1.0}}, 'now': NOW}
        with patch('rockingest_engine.climb_work_order.choose', return_value=None):
            self.assertIs(schedule.choose([cabo, penoita], {}, ranked=ranked), penoita)
            self.assertIs(schedule.choose([cabo, penoita], {}), cabo, 'switch off: the oldest source only, as before')

    def test_a_retained_paid_result_still_replays_first(self):
        replay = unit('replay', ordinal=9, retained_result_retry=True)
        ranked = {'held': {('v', 'big'): {'credit': 99.0}}, 'now': NOW}
        self.assertIs(schedule.choose([unit('big'), replay], {}, ranked=ranked), replay)

    def test_a_starved_lane_keeps_its_floor_turn(self):
        read = unit('read', kind='understand', lane='advance', ordinal=4)
        ranked = {'held': {('v', 'big'): {'credit': 99.0}}, 'now': NOW}
        self.assertIs(schedule.choose([unit('big'), read], {}, starved={'advance'}, ranked=ranked), read)
        self.assertEqual(schedule.choose([unit('big'), read], {}, ranked=ranked)['id'], 'big')


class CreditsDb:
    def __init__(self, rows=(), fail=False):
        self.rows, self.fail, self.reads, self.settings = list(rows), fail, 0, []

    def transaction(self):
        return contextlib.nullcontext()

    def execute(self, sql, params=None):
        rows = []
        if 'current_setting' in sql:
            rows = [{'t': '120s'}]
        elif 'set_config' in sql:
            self.settings.append(params[0])
        elif sql is root_value.CREDITS_SQL:
            self.reads += 1
            if self.fail:
                raise RuntimeError('canceling statement due to statement timeout')
            rows = self.rows
        else:
            raise AssertionError('unexpected query: ' + sql[:60])
        return type('Result', (), {'fetchone': lambda _s: rows[0] if rows else None, 'fetchall': lambda _s: rows})()


class Credits(unittest.TestCase):
    def setUp(self):
        root_value._credits.update(at=None, value=None)
        root_value._switch.update(at=None, value=False)

    def test_credits_are_read_once_per_window_under_their_own_timeout_and_the_old_one_comes_back(self):
        db = CreditsDb([{'version_id': 'v', 'root': 'r', 'credit': 2.5, 'held_any': 5, 'held_only': 1}])
        clock = iter([0.0, 10.0, root_value.ROOT_VALUE_SECONDS + 1]).__next__
        self.assertEqual(root_value.credits(db, clock=clock), {('v', 'r'): {'credit': 2.5, 'held_any': 5, 'held_only': 1}})
        root_value.credits(db, clock=clock)
        self.assertEqual(db.reads, 1)
        self.assertEqual(db.settings, [root_value.CREDIT_TIMEOUT, '120s'])
        root_value.credits(db, clock=clock)
        self.assertEqual(db.reads, 2)

    def test_a_failed_read_keeps_the_last_value_and_never_raises(self):
        self.assertIsNone(root_value.credits(CreditsDb(fail=True), clock=lambda: 0.0))
        root_value._credits.update(at=None, value={('v', 'r'): {'credit': 1.0}})
        self.assertEqual(root_value.credits(CreditsDb(fail=True), clock=lambda: 0.0), {('v', 'r'): {'credit': 1.0}})

    def test_the_switch_needs_who_and_why_and_is_read_from_its_latest_audit(self):
        with self.assertRaises(ValueError):
            root_value.switch(object(), True, '', 'req')

        class Db:
            reads = 0

            def execute(self, sql, params=None):
                Db.reads += 1
                return type('Result', (), {'fetchone': lambda _s: {'details': {'enabled': True}}})()
        clock = iter([0.0, 5.0, root_value.SWITCH_SECONDS + 1]).__next__
        self.assertTrue(root_value.enabled(Db(), clock=clock))
        self.assertTrue(root_value.enabled(Db(), clock=clock))
        self.assertEqual(Db.reads, 1)
        root_value.enabled(Db(), clock=clock)
        self.assertEqual(Db.reads, 2)


if __name__ == '__main__':
    unittest.main()
