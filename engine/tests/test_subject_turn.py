"""One inference turn in four goes to a queued subject question (2026-11-21: climb_assess got 2 of ~70 calls in 3 h while 182
waited outside held sources)."""
import unittest
from unittest.mock import patch

from rockingest_engine import inference_lanes as lanes


class FakeDb:
    def __init__(self):
        self.updates = []

    def execute(self, sql, params=None):
        if sql.lstrip().startswith('UPDATE'):
            self.updates.append(params)
        return self


def queued(waited=60, priority=lanes.WAKING_TIERS[-1][1]):
    return {'workflow_uuid': 'unit:assess:1', 'priority': priority, 'kind': 'climb_assess', 'waited': waited}


class SubjectTurnTests(unittest.TestCase):
    def setUp(self):
        lanes._subject_at[0] = -10 ** 9

    def turn(self, *, in_flight=False, row=None, recent=(), now=0.0):
        db = FakeDb()
        with patch.object(lanes, 'subject_in_flight', return_value=in_flight), \
                patch.object(lanes, 'oldest_subject', return_value=row), \
                patch.object(lanes, 'recent_call_kinds', return_value=list(recent)), \
                patch('rockingest_engine.db.audit') as audited:
            lifted = lanes.share_subject_turn(db, now=now)
        return lifted, db.updates, audited

    def test_a_starved_subject_question_gets_the_next_turn(self):
        lifted, updates, audited = self.turn(row=queued(), recent=['climb_topo_verify', 'review_interpretation', 'map_calibration'])
        self.assertEqual(lifted, 'unit:assess:1')
        self.assertEqual(updates, [(lanes.SUBJECT_PRIORITY, 'unit:assess:1')])
        self.assertEqual(audited.call_args[0][4]['reason'], 'starved')

    def test_one_served_within_the_last_turns_waits_unless_aged(self):
        recent = ['climb_assess', 'climb_topo_verify', 'map_calibration']
        self.assertIsNone(self.turn(row=queued(), recent=recent)[0], 'one of the last three calls was a subject question')
        lifted, _, audited = self.turn(row=queued(waited=lanes.SUBJECT_AGED_SECONDS), recent=recent, now=10 ** 6)
        self.assertEqual(lifted, 'unit:assess:1')
        self.assertEqual(audited.call_args[0][4]['reason'], 'aged')

    def test_one_at_a_time_and_paced(self):
        self.assertIsNone(self.turn(in_flight=True, row=queued(), recent=[])[0], 'one already running or lifted')
        self.assertIsNone(self.turn(row=None, recent=[])[0], 'nothing queued')
        self.turn(row=queued(), recent=[], now=100.0)
        self.assertIsNone(self.turn(row=queued(), recent=[], now=100.0 + lanes.SUBJECT_EVERY_SECONDS - 1)[0], 'paced')

    def test_the_turn_sits_behind_interpretation_and_ahead_of_every_direct_tier(self):
        self.assertGreater(lanes.SUBJECT_PRIORITY, 0, 'interpretation and parser work (DBOS default 0) stay first')
        self.assertLess(lanes.SUBJECT_PRIORITY, lanes.DIRECT_FLOOR, 'it holds the turn: interpretation_slots leaves it one')
        self.assertLess(lanes.SUBJECT_PRIORITY, min(priority for _, priority in lanes.WAKING_TIERS))
        import inspect
        self.assertIn('w.priority>=%s', inspect.getsource(lanes.retier_queued), 'the re-tier never moves it back')


if __name__ == '__main__':
    unittest.main()
