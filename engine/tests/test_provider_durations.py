"""Call durations follow the provider serving the work now, and a long call waits while only one seat is usable (18).

2026-11-21: OpenAI's first reads took 1.2-2.5 min, but the 7-day median per kind (mostly Grok) still said understand
was 779 s, so the long-call guard ran them one at a time; and at 20:54-21:08 a 15-minute understand took the only seat
while a Grok sign-in renewal made calls exclusive, and nothing else started."""
import unittest

from rockingest_engine import interpretation_schedule as schedule
from rockingest_engine import root_value

ROWS = [  # DURATIONS_SQL rows: (kind), (kind, version), (kind, provider) grouping sets
    {'kind': 'understand', 'version_id': None, 'provider': None, 'n': 58, 'recent': 0, 'by_kind_only': 1, 'no_provider': 1, 'p50': 727.0},
    {'kind': 'understand', 'version_id': 'cabo', 'provider': None, 'n': 9, 'recent': 0, 'by_kind_only': 0, 'no_provider': 1, 'p50': 760.0},
    {'kind': 'understand', 'version_id': None, 'provider': 'xai', 'n': 35, 'recent': 1, 'by_kind_only': 1, 'no_provider': 0, 'p50': 778.0},
    {'kind': 'understand', 'version_id': None, 'provider': 'openai', 'n': 21, 'recent': 14, 'by_kind_only': 1, 'no_provider': 0, 'p50': 112.0},
    {'kind': 'review_interpretation', 'version_id': None, 'provider': None, 'n': 2405, 'recent': 0, 'by_kind_only': 1, 'no_provider': 1, 'p50': 40.0},
    {'kind': 'review_interpretation', 'version_id': None, 'provider': 'openai', 'n': 940, 'recent': 19, 'by_kind_only': 1, 'no_provider': 0, 'p50': 49.0},
    {'kind': 'format_interpretation', 'version_id': None, 'provider': None, 'n': 10, 'recent': 0, 'by_kind_only': 1, 'no_provider': 1, 'p50': 100.0},
    {'kind': 'format_interpretation', 'version_id': None, 'provider': 'openai', 'n': 2, 'recent': 2, 'by_kind_only': 1, 'no_provider': 0, 'p50': 20.0},
]


def unit(i, kind='review_interpretation', version='v'):
    return {'id': i, 'kind': kind, 'version_id': version, 'ordinal': 1, 'input': {'rootId': i, 'lane': 'recovery'},
            'root_activated_seconds': 0.0}


class DurationsFollowTheProviderServingNow(unittest.TestCase):
    def test_openai_serving_understand_makes_it_a_short_call(self):
        known = root_value.durations_from(ROWS)
        self.assertEqual(known['primary']['understand'], 'openai')
        self.assertEqual(root_value.call_seconds('understand', 'cabo', known), 112.0, "the provider's median beats the 7-day mix")
        self.assertFalse(root_value.long_call(unit('u', kind='understand', version='cabo'), known))

    def test_too_few_samples_on_the_provider_fall_back_to_the_version_then_the_kind(self):
        known = root_value.durations_from(ROWS)
        self.assertEqual(root_value.call_seconds('format_interpretation', 'v', known), 100.0, '2 openai samples are too few')
        rows = [r for r in ROWS if r['provider'] != 'openai']
        known = root_value.durations_from(rows)
        self.assertEqual(root_value.call_seconds('understand', 'cabo', known), 778.0, 'xai serves it now: its median')
        rows = [dict(r, recent=0) for r in ROWS]
        known = root_value.durations_from(rows)
        self.assertEqual(root_value.call_seconds('understand', 'cabo', known), 760.0, 'no provider serving now: the version')
        self.assertEqual(root_value.call_seconds('understand', 'other', known), 727.0, 'then the kind')

    def test_old_rows_without_providers_read_as_before(self):
        known = root_value.durations_from([{'kind': 'understand', 'version_id': None, 'n': 5, 'p50': 700.0},
                                           {'kind': 'understand', 'version_id': 'v', 'n': 6, 'p50': 300.0}])
        self.assertEqual(known['kind'], {'understand': 700.0})
        self.assertEqual(known['version'], {('v', 'understand'): 300.0})

    def test_the_guard_counts_a_kind_long_only_on_the_provider_serving_it(self):
        import inspect
        self.assertIn('call_seconds(kind, None, known) > LONG_CALL_SECONDS', inspect.getsource(root_value.hold_long))


class OneUsableSeat(unittest.TestCase):
    def ranked(self, seats):
        known = root_value.durations_from([r for r in ROWS if r['provider'] != 'openai'])  # Grok serving: understand is long
        return {'held': {('v', 'read'): {'credit': 500.0}, ('v', 'review'): {'credit': 1.0}}, 'now': 0.0,
                'durations': known, 'seats': seats}

    def test_a_long_call_waits_while_short_work_can_use_the_only_seat(self):
        read, review = unit('read', kind='understand'), unit('review')
        self.assertIs(schedule.choose([read, review], {}, ranked=self.ranked(1)), review)

    def test_with_two_seats_it_goes(self):
        read, review = unit('read', kind='understand'), unit('review')
        self.assertIs(schedule.choose([read, review], {}, ranked=self.ranked(2)), read)

    def test_with_nothing_else_to_run_it_still_goes_so_the_seat_never_idles(self):
        read = unit('read', kind='understand')
        self.assertIs(schedule.choose([read], {}, ranked=self.ranked(1)), read)
        self.assertIn("'seats':seats", __import__('inspect').getsource(schedule.schedule))


if __name__ == '__main__':
    unittest.main()
