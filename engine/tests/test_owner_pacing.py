"""Owner deliveries go in bursts, then rest, when the pacer is switched on (16i, 2026-11-21).

The owner's native parse memory is released only after ~5 idle minutes; a steady stream (14 POSTs in 6 min) kept it
climbing to its restart line. With ownerDeliveryPacing on, BURST deliveries in REST seconds make the next one wait until
REST seconds after the last."""
import inspect
import unittest

from rockingest_engine import climb_assembly, delivery


class Db:
    def __init__(self, configuration, delivered=0, since=0.0):
        self.configuration, self.delivered, self.since, self.window = configuration, delivered, since, None

    def execute(self, sql, params=None):
        if 'FROM settings' in sql:
            c = self.configuration
            rows = [{'pacing': bool(c.get('ownerDeliveryPacing', False)), 'burst': c.get('ownerDeliveryBurst'),
                     'rest': c.get('ownerDeliveryRestSeconds')}]
        elif 'FROM climb_outbox' in sql:
            self.window = params[0]
            rows = [{'n': self.delivered, 'since': self.since}]
        else:
            raise AssertionError('unexpected query: ' + sql[:80])
        return type('Result', (), {'fetchone': lambda _s: rows[0]})()


class OwnerPacing(unittest.TestCase):
    def test_off_by_default_and_reads_no_outbox(self):
        db = Db({})
        self.assertEqual(delivery.owner_pacing_wait(db), 0)
        self.assertIsNone(db.window)

    def test_a_full_burst_rests_until_rest_seconds_after_the_last_delivery(self):
        on = {'ownerDeliveryPacing': True}
        self.assertEqual(delivery.owner_pacing_wait(Db(on, delivered=9, since=10)), 0, 'under the burst: go')
        db = Db(on, delivered=10, since=40)
        self.assertEqual(delivery.owner_pacing_wait(db), delivery.PACING_REST_SECONDS - 40)
        self.assertEqual(db.window, delivery.PACING_REST_SECONDS)
        self.assertEqual((delivery.PACING_BURST, delivery.PACING_REST_SECONDS), (10, 300))

    def test_burst_and_rest_come_from_settings_and_bad_values_fall_back(self):
        db = Db({'ownerDeliveryPacing': True, 'ownerDeliveryBurst': '4', 'ownerDeliveryRestSeconds': '600'}, delivered=4, since=100)
        self.assertEqual(delivery.owner_pacing_wait(db), 500)
        self.assertEqual(db.window, 600)
        bad = Db({'ownerDeliveryPacing': True, 'ownerDeliveryBurst': 'lots'}, delivered=10, since=0)
        self.assertEqual(delivery.owner_pacing_wait(bad), delivery.PACING_REST_SECONDS)

    def test_the_climb_delivery_step_rests_after_the_pause_and_before_any_request(self):
        source = inspect.getsource(climb_assembly.deliver_once)
        pause, pace, request = source.index('owner_deliveries_paused(db)'), source.index('owner_pacing_wait(db)'), source.index('httpx.Client')
        self.assertLess(pause, pace)
        self.assertLess(pace, request)
        self.assertIn(":paced:", source)


if __name__ == '__main__':
    unittest.main()
