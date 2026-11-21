"""Owner deliveries go in bursts, then rest, when the pacer is switched on (16i, 2026-11-21).

The owner's native parse memory is released only after ~5 idle minutes; a steady stream (14 POSTs in 6 min) kept it
climbing to its restart line. With ownerDeliveryPacing on, BURST deliveries in REST seconds make the next one wait until
REST seconds after the last."""
import inspect
import unittest

from rockingest_engine import climb_assembly, delivery


class Db:
    def __init__(self, configuration, ages=()):
        self.configuration, self.ages, self.limit = configuration, list(ages), None

    def execute(self, sql, params=None):
        if 'FROM settings' in sql:
            c = self.configuration
            rows = [{'pacing': bool(c.get('ownerDeliveryPacing', False)), 'burst': c.get('ownerDeliveryBurst'),
                     'rest': c.get('ownerDeliveryRestSeconds')}]
        elif 'FROM climb_outbox' in sql:
            self.limit = params[0]
            rows = [{'age': a} for a in sorted(self.ages)[:params[0]]]
        else:
            raise AssertionError('unexpected query: ' + sql[:80])
        return type('Result', (), {'fetchone': lambda _s: rows[0] if rows else None, 'fetchall': lambda _s: rows})()


def steady(n, every, newest=0.0):
    return [newest + i * every for i in range(n)]


class OwnerPacing(unittest.TestCase):
    def test_off_by_default_and_reads_no_outbox(self):
        db = Db({}, ages=steady(20, 1))
        self.assertEqual(delivery.owner_pacing_wait(db), 0)
        self.assertIsNone(db.limit)

    def test_a_full_run_rests_until_rest_seconds_after_the_last_delivery(self):
        on = {'ownerDeliveryPacing': True}
        self.assertEqual(delivery.owner_pacing_wait(Db(on, ages=steady(9, 10, newest=10))), 0, 'under the burst: go')
        db = Db(on, ages=steady(10, 10, newest=40))
        self.assertEqual(delivery.owner_pacing_wait(db), delivery.PACING_REST_SECONDS - 40)
        self.assertEqual(db.limit, delivery.PACING_BURST)
        self.assertEqual((delivery.PACING_BURST, delivery.PACING_REST_SECONDS), (10, 300))

    def test_a_steady_trickle_rests_too(self):
        # One every 35 s is 8.6 per 300 s: a REST-long window never held 10, and the owner never got its idle minutes.
        self.assertEqual(delivery.owner_pacing_wait(Db({'ownerDeliveryPacing': True}, ages=steady(40, 35))), 300)

    def test_a_rest_inside_the_newest_burst_or_since_the_last_lets_it_go(self):
        on = {'ownerDeliveryPacing': True}
        self.assertEqual(delivery.owner_pacing_wait(Db(on, ages=[0, 30] + steady(10, 10, newest=400))), 0, 'a 370-s gap: a new run')
        self.assertEqual(delivery.owner_pacing_wait(Db(on, ages=steady(10, 10, newest=310))), 0, 'already rested')
        self.assertEqual(delivery.owner_pacing_wait(Db(on, ages=steady(3, 5))), 0, 'fewer than a burst ever')

    def test_burst_and_rest_come_from_settings_and_bad_values_fall_back(self):
        db = Db({'ownerDeliveryPacing': True, 'ownerDeliveryBurst': '4', 'ownerDeliveryRestSeconds': '600'}, ages=steady(4, 20, newest=100))
        self.assertEqual(delivery.owner_pacing_wait(db), 500)
        self.assertEqual(db.limit, 4)
        bad = Db({'ownerDeliveryPacing': True, 'ownerDeliveryBurst': 'lots'}, ages=steady(10, 1))
        self.assertEqual(delivery.owner_pacing_wait(bad), delivery.PACING_REST_SECONDS)

    def test_after_a_rest_the_waiting_deliveries_go_one_by_one_and_the_run_closes_at_burst(self):
        # climb-delivery runs one at a time, each checking at its start: 15 due at once, exactly BURST go.
        ages, went = steady(10, 10, newest=delivery.PACING_REST_SECONDS + 1), 0
        for _ in range(15):
            if delivery.run_wait(sorted(ages)[:delivery.PACING_BURST], delivery.PACING_BURST, delivery.PACING_REST_SECONDS):
                continue
            went += 1
            ages = [a + 2 for a in ages] + [0.0]  # a POST takes ~2 s; this one just landed
        self.assertEqual(went, delivery.PACING_BURST)
        from pathlib import Path
        main = (Path(delivery.__file__).parent / 'main.py').read_text()
        self.assertIn('DBOS.register_queue(climb_execution.DELIVERY,worker_concurrency=1,global_concurrency=1)', main)

    def test_the_climb_delivery_step_rests_after_the_pause_and_before_any_request(self):
        source = inspect.getsource(climb_assembly.deliver_once)
        pause, pace, request = source.index('owner_deliveries_paused(db)'), source.index('owner_pacing_wait(db)'), source.index('httpx.Client')
        self.assertLess(pause, pace)
        self.assertLess(pace, request)
        self.assertIn(":paced:", source)


if __name__ == '__main__':
    unittest.main()
