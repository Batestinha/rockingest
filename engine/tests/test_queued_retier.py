"""Queued direct and extract units take their live tier, aged (2026-11-20: Cabo's outline read, holding 1,730 climbs,
waited at the flat priority from 10:30 to 15:57 because DBOS priority is fixed at dispatch)."""
import unittest
from unittest.mock import patch

from rockingest_engine import inference_lanes as lanes


class FakeDb:
    def transaction(self):  # the floor's savepoint (retier_queued); the floor itself is patched out below
        import contextlib
        return contextlib.nullcontext()

    def __init__(self, rows):
        self.rows, self.updates = rows, []

    def execute(self, sql, params=None):
        if sql.lstrip().startswith('UPDATE'):
            self.updates.append(params)
        rows = self.rows if 'FROM dbos.workflow_status w JOIN units u' in sql else []

        class R:
            def fetchall(self):
                return list(rows)
        return R()


def row(kind, priority, waited, held=0):
    return {'id': f'u-{kind}-{priority}-{waited}', 'kind': kind, 'version_id': 'v', 'input': {'blockedClimbs': held},
            'workflow_uuid': f'unit:{kind}:{priority}:{waited}', 'priority': priority, 'waited': waited}


class RetierTests(unittest.TestCase):
    def setUp(self):
        lanes._retiered_at[0] = 0.0

    def retier(self, rows, live):
        db = FakeDb(rows)
        # lift_aged (the aged-unit lift after the re-tier) reads its own rows; this fake answers only the re-tier query.
        with patch.object(lanes, 'live_priority', side_effect=lambda db, r: live[r['workflow_uuid']]), \
                patch.object(lanes, 'lift_aged', return_value=None), patch.object(lanes, 'lift_climb_floor', return_value=None), \
                patch('rockingest_engine.db.audit') as audited:
            changed = lanes.retier_queued(db)
        return changed, audited

    def test_a_unit_dispatched_before_its_tier_takes_its_live_tier(self):
        cabo = row('climb_outline_read', lanes.DIRECT_PRIORITY, 60)
        changed, audited = self.retier([cabo], {cabo['workflow_uuid']: lanes.waking_priority(1730)})
        self.assertEqual([(c['from'], c['to']) for c in changed], [(lanes.DIRECT_PRIORITY, lanes.WAKING_PRIORITY)])
        self.assertEqual(audited.call_count, 1, 'each pass that re-tiers is audited')

    def test_aging_is_one_tier_per_period_from_the_live_tier_and_never_compounds(self):
        waited = 2 * lanes.AGING_SECONDS + 5
        self.assertEqual(lanes.aged_priority(lanes.DIRECT_PRIORITY, lanes.AGING_SECONDS - 1), lanes.DIRECT_PRIORITY)
        self.assertEqual(lanes.aged_priority(lanes.DIRECT_PRIORITY, waited), lanes.AGED_FLOOR)
        self.assertEqual(lanes.aged_priority(lanes.DIRECT_PRIORITY, 100 * lanes.AGING_SECONDS), lanes.AGED_FLOOR)
        already = row('map_calibration', lanes.AGED_FLOOR, waited)
        changed, _ = self.retier([already], {already['workflow_uuid']: lanes.DIRECT_PRIORITY})
        self.assertEqual(changed, [], 'a second pass does not age it again')

    def test_work_releasing_the_most_held_climbs_still_goes_first(self):
        # Aged idle work sorts after every waking tier: any unit releasing a held climb stays ahead of it.
        self.assertLess(lanes.waking_priority(1), lanes.AGED_FLOOR)
        self.assertLess(lanes.AGED_FLOOR, lanes.DIRECT_PRIORITY)
        for held in (1, 10, 100, 150, 500):
            self.assertLess(lanes.waking_priority(held), lanes.AGED_FLOOR, held)
            self.assertEqual(lanes.aged_priority(lanes.waking_priority(held), 10 * lanes.AGING_SECONDS), lanes.waking_priority(held))

    def test_interpretation_never_sits_below_a_queued_direct_unit(self):
        # Interpretation and parser work queue at DBOS's default (0); aged direct work never reaches DIRECT_FLOOR.
        self.assertGreater(lanes.AGED_FLOOR, lanes.DIRECT_FLOOR)
        self.assertGreaterEqual(lanes.aged_priority(lanes.DIRECT_PRIORITY, 10 ** 6), lanes.AGED_FLOOR)
        import inspect
        self.assertIn('w.priority>=%s', inspect.getsource(lanes.retier_queued), 'units below the floor are never touched')

    def test_aged_idle_work_never_counts_as_releasing_held_climbs_at_a_handover(self):
        import inspect
        self.assertIn('WAKING_TIERS[-1][1]', inspect.getsource(lanes.direct_waiting))
        self.assertGreater(lanes.AGED_FLOOR, lanes.WAKING_TIERS[-1][1])

    def test_promotion_only_bounded_and_paced(self):
        stale = row('climb_inventory_read', lanes.AGED_FLOOR, 30)
        changed, _ = self.retier([stale], {stale['workflow_uuid']: lanes.DIRECT_PRIORITY})
        self.assertEqual(changed, [], 'a unit whose held climbs fell is not demoted')
        with patch.object(lanes, 'live_priority') as live:
            self.assertEqual(lanes.retier_queued(FakeDb([stale])), [], 'at most one pass per RETIER_EVERY_SECONDS')
            live.assert_not_called()



class AFloorFault(unittest.TestCase):
    """19k: a climb-floor failure never aborts the re-tier or the aged lift; it is audited at most once an hour."""
    def setUp(self):
        lanes._retiered_at[0] = 0.0
        lanes._climb_floor_failed_at[0] = float('-inf')

    def test_the_retier_and_the_aged_lift_still_run(self):
        aged = {'workflowId': 'w-aged', 'aged': True}
        with patch.object(lanes, 'lift_climb_floor', side_effect=RuntimeError('starved-tiers query failed')), \
                patch.object(lanes, 'lift_aged', return_value=aged) as lift_aged, \
                patch('rockingest_engine.db.audit') as audited:
            result = lanes.retier_queued(FakeDb([]))
            lanes._retiered_at[0] = 0.0
            again = lanes.retier_queued(FakeDb([]))
        self.assertEqual(result, [aged], 'the aged lift still ran and is returned')
        self.assertEqual(again, [aged])
        self.assertEqual(lift_aged.call_count, 2)
        failed = [c for c in audited.call_args_list if c.args[2] == lanes.CLIMB_FLOOR_FAILED]
        self.assertEqual(len(failed), 1, 'audited once within the hour')
        self.assertIn('starved-tiers query failed', failed[0].args[4]['error'])


class SectorReadingPriorityTests(unittest.TestCase):
    """A sector's access reading ranks by the held climbs its settlement wakes (wake_held), not by listed requirements:
    42 queued readings holding 1-71 climbs each waited at the flat direct priority (2026-11-20 16:06)."""
    def test_a_sector_reading_ranks_by_the_climbs_its_settlement_wakes(self):
        reading = {'kind': 'map_calibration', 'version_id': 'v', 'input': {'stage': 'sector_access', 'blockedClimbs': 0}}
        with patch('rockingest_engine.sector_access.reading_holds', return_value=71) as holds:
            self.assertEqual(lanes.map_priority(None, reading), lanes.waking_priority(71))
            self.assertEqual(lanes.live_priority(None, reading), lanes.waking_priority(71))
        holds.assert_called()
        for stage in lanes.SECTOR_READING_STAGES:
            with patch('rockingest_engine.sector_access.reading_holds', return_value=0):
                self.assertEqual(lanes.map_priority(None, {'input': {'stage': stage, 'blockedClimbs': 600}}), lanes.WAKING_PRIORITY,
                                 'the planned count still counts')

    def test_other_map_work_keeps_its_planned_priority_and_dispatch_uses_the_same_rule(self):
        with patch('rockingest_engine.sector_access.reading_holds') as holds:
            self.assertEqual(lanes.map_priority(None, {'input': {'stage': 'source_map_inventory'}}), lanes.DIRECT_PRIORITY)
        holds.assert_not_called()
        import inspect
        from rockingest_engine import place_positions, sector_access
        self.assertIn('priority=map_priority(db, unit)', inspect.getsource(place_positions))
        self.assertIn('_HELD_BY_SECTOR', inspect.getsource(sector_access.reading_holds))

if __name__ == '__main__':
    unittest.main()
