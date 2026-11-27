"""An owner refusal the same envelope would always get is held and named, never retried (owner r260, 2026-11-20)."""
import inspect
import json
import unittest

from rockingest_engine import climb_assembly as assembly


class Terminal(unittest.TestCase):
    def test_disabled_marked_readings_wait_for_the_owner_with_the_sealed_payload(self):
        from rockingest_engine.delivery import retry_delay, CONFLICT_RETRY_SECONDS
        reply = {'error': 'climb_rules_refused', 'reason': 'unverified_readings_disabled'}
        self.assertFalse(assembly.terminal_refusal(422, reply))
        self.assertEqual(assembly.refusal_code(reply), 'unverified_readings_disabled')
        self.assertEqual(retry_delay(assembly.refusal_code(reply), 0), CONFLICT_RETRY_SECONDS)
        self.assertTrue(assembly.terminal_refusal(422, {**reply, 'reason': 'unverified_field_not_markable'}))
    def test_every_named_422_is_terminal_including_a_route_on_a_boulder(self):
        for error in ('climb_rules_refused', 'climb_rock_kind_mismatch', 'unverified_field_not_markable'):
            self.assertTrue(assembly.terminal_refusal(422, {'error': error}), error)
        self.assertTrue(assembly.terminal_refusal(409, {'error': 'approach_valhalla_verification_required'}))

    def test_conflicts_unnamed_answers_and_outages_are_not(self):
        self.assertFalse(assembly.terminal_refusal(409, {'error': 'SOURCE_REVISION_CONFLICT'}), 'assembled again')
        self.assertFalse(assembly.terminal_refusal(422, {}))
        self.assertFalse(assembly.terminal_refusal(503, {'error': 'unavailable'}))


class Named(unittest.TestCase):
    def db(self, detail):
        class R:
            def fetchone(self):
                return {'detail': detail} if detail is not None else None

        class Db:
            def execute(self, sql, params=None):
                return R()
        return Db()

    def test_the_owner_s_own_code_is_read_back_from_the_superseded_audit(self):
        detail = json.dumps({'error': 'climb_rock_kind_mismatch', 'message': 'ROUTE on BOULDER'})
        self.assertEqual(assembly.owner_refusal(self.db(detail), 'delivery-1'), 'climb_rock_kind_mismatch')
        self.assertIsNone(assembly.owner_refusal(self.db(None), 'delivery-1'))
        self.assertIsNone(assembly.owner_refusal(self.db('not json'), 'delivery-1'))
        disabled = json.dumps({'error': 'climb_rules_refused', 'reason': 'unverified_readings_disabled'})
        self.assertEqual(assembly.owner_refusal(self.db(disabled), 'delivery-1'), assembly.UNVERIFIED_DISABLED)

    def test_the_same_envelope_is_held_with_the_reason_instead_of_sent_again(self):
        source = inspect.getsource(assembly)
        self.assertIn("candidate['errors'].append('owner_refused:' + reason)", source)
        self.assertIn('if terminal_refusal(response.status_code, refusal):', source)


if __name__ == '__main__':
    unittest.main()
