"""Recovery repairs that keep failing the same validation stop per root, and reopen when a change can matter (19b).

Cabo da Roca 7ae826d1, 2026-11-22 03:25-03:57: 7 recovery repairs, each ending with identity_not_in_evidence on
entity:farolsul (and invalid_identity on entity:fendaboi_cliff), every review between them with 0 findings and a new
cycle id each lap; neither
repeated_findings, the recovery-plan digest nor the cycle bounded it (held by hand, audit 1799303).
"""
import datetime
import inspect
import unittest
from unittest.mock import patch

from rockingest_engine import completion_policy as policy, interpretation_budget as budget, views

T0 = datetime.datetime(2026, 11, 22, 3, tzinfo=datetime.timezone.utc)
FAROL, FENDA = ('entity:farolsul', 'identity_not_in_evidence'), ('entity:fendaboi_cliff', 'invalid_identity')
C10, C152 = ('claim:c10', 'identity_not_in_evidence'), ('claim:c152', 'identity_not_in_evidence')


def at(minutes):
    return T0 + datetime.timedelta(minutes=minutes)


def validation(*errors):
    return [{'target': t, 'code': c, 'reason': 'The source citation does not contain this identity.'} for t, c in errors]


def repair(minute, *errors, lane='recovery'):
    return {'completed_at': at(minute), 'lane': lane, 'validation': validation(*errors)}


class Db:
    """Answers review_loop's reads: round counts, informative reviews (none here: Cabo's reviews raised nothing) and the
    newest repairs, newest first."""
    def __init__(self, repairs=(), total=43, epoch=43):
        self.repairs, self.total, self.epoch = sorted(repairs, key=lambda r: r['completed_at'], reverse=True), total, epoch

    def execute(self, sql, params=None):
        me = self

        class R:
            def fetchone(self):
                if "action='interpretation.claim_recheck_requested'" in sql:
                    return None
                return {'total': me.total, 'epoch': me.epoch, 'other': 0}

            def fetchall(self):
                if "u.kind='repair_interpretation'" in sql:
                    return me.repairs[:params[-1]]
                return []
        return R()


ROOT = {'id': '7ae826d1', 'budget_from': datetime.datetime(2026, 11, 14, 15, 27, tzinfo=datetime.timezone.utc),
        'revision_id': 'rev-5baf7f4f', 'state': 'verifying', 'settled_reason': None, 'technical_blocker': None,
        'settled_revision_id': None, 'evidence_blob': 'blob-1', 'version_id': 'version-1'}


class TheSignature(unittest.TestCase):
    def test_it_is_the_target_and_code_set_of_the_repairs_own_validation(self):
        self.assertEqual(budget.validation_signature(validation(FAROL, FENDA, FAROL)), {FAROL, FENDA})
        self.assertEqual(budget.validation_signature(None), frozenset())
        self.assertEqual(budget.validation_signature([{'target': 'x'}]), frozenset())


class RepeatedValidation(unittest.TestCase):
    def test_the_cabo_shape_stops_at_the_third_lap(self):
        same = {FAROL, FENDA}
        self.assertEqual(budget.repeated_validation([same, same, same]), same)
        self.assertEqual(budget.repeated_validation([same, same]), set())

    def test_a_lap_that_clears_one_entity_continues(self):
        self.assertEqual(budget.repeated_validation([{FAROL}, {FAROL, FENDA}, {FAROL, FENDA}]), set())

    def test_errors_that_come_and_go_beside_ones_that_stay_do_not_make_progress(self):
        self.assertEqual(budget.repeated_validation([{FAROL, FENDA, C10, C152}, {FAROL, FENDA}, {FAROL, FENDA, C10, C152}]),
                         {FAROL, FENDA})

    def test_a_clean_validation_in_the_window_is_not_a_loop(self):
        # Penoita b1ccd3a3: the binding repair c3b3518f validated clean.
        self.assertEqual(budget.repeated_validation([set(), {FAROL}, {FAROL}]), set())

    def test_the_real_cabo_history_stops_at_its_fourth_repair_not_its_eighth(self):
        laps = [{FAROL, FENDA, C10, C152, ('claim:c2', 'x'), ('entity:farolnorte', 'x'), ('entity:lourical_setor', 'x')}] * 2 \
            + [{FAROL, FENDA}, {FAROL, FENDA, C10, C152}, {FAROL, FENDA, C10, C152}, {FAROL, FENDA}, {FAROL, FENDA}]
        stopped = next(n for n in range(1, len(laps) + 1) if budget.repeated_validation(laps[:n][::-1]))
        self.assertEqual(stopped, 4)


class ReviewLoopStopsIt(unittest.TestCase):
    def test_three_recovery_repairs_with_the_same_errors_hold_the_root_with_the_entities_named(self):
        db = Db([repair(25, FAROL, FENDA), repair(41, FAROL, FENDA), repair(57, FAROL, FENDA)])
        loop = budget.review_loop(db, ROOT)
        self.assertEqual(loop['reason'], budget.REPEATED_VALIDATION)
        self.assertEqual(loop['entities'], ['farolsul', 'fendaboi_cliff'])
        self.assertEqual(sorted(map(tuple, loop['errors'])), sorted([FAROL, FENDA]))

    def test_a_repair_outside_the_recovery_lane_breaks_the_run(self):
        db = Db([repair(25, FAROL, FENDA), repair(41, FAROL, FENDA, lane='review'), repair(57, FAROL, FENDA)])
        self.assertIsNone(budget.review_loop(db, ROOT))

    def test_penoitas_binding_chain_is_unaffected(self):
        db = Db([repair(30, FAROL), repair(40, FAROL), repair(51)])
        self.assertIsNone(budget.review_loop(db, ROOT))

    def test_new_feedback_is_tried_once_before_the_loop_stops(self):
        reopened = {**ROOT, 'budget_from': at(58)}
        db = Db([repair(25, FAROL, FENDA), repair(41, FAROL, FENDA), repair(57, FAROL, FENDA)])
        self.assertIsNone(budget.review_loop(db, reopened))

    def test_the_held_reason_is_spent_so_no_retained_recovery_pays_for_another_round(self):
        self.assertIn(budget.REPEATED_VALIDATION, budget.SPENT)
        self.assertTrue(budget.spent_root({**ROOT, 'technical_blocker': budget.REPEATED_VALIDATION}))


class ItSettlesWithItsOwnReason(unittest.TestCase):
    def test_settle_loop_holds_with_the_validation_reason_and_records_the_hold(self):
        loop = {'reason': budget.REPEATED_VALIDATION, 'errors': [list(FAROL), list(FENDA)], 'entities': ['farolsul']}
        recorded = []
        with patch('rockingest_engine.completion_policy.enabled', return_value=False), \
                patch.object(budget, 'settlement_mode', return_value='hold'), \
                patch('rockingest_engine.completion_policy.hold_root', side_effect=lambda db, row, reason: reason) as hold, \
                patch.object(budget, 'record_validation_hold', side_effect=lambda *a: recorded.append(a)):
            self.assertEqual(budget.settle_loop(object(), ROOT, {'id': 'unit-1'}, loop), budget.REPEATED_VALIDATION)
        hold.assert_called_once()
        self.assertEqual(len(recorded), 1)

    def test_other_loops_keep_their_reason(self):
        with patch('rockingest_engine.completion_policy.enabled', return_value=False), \
                patch.object(budget, 'settlement_mode', return_value='hold'), \
                patch('rockingest_engine.completion_policy.hold_root', side_effect=lambda db, row, reason: reason), \
                patch.object(budget, 'record_validation_hold', side_effect=AssertionError('not a validation loop')):
            self.assertEqual(budget.settle_loop(object(), ROOT, {'id': 'u'}, {'reason': 'repeated_findings'}),
                             budget.LOOP_REASON)

    def test_the_hold_records_the_state_its_verdict_depends_on(self):
        with patch.dict('os.environ', {'ROCKINGEST_ENGINE_REVISION': 'abc'}):
            self.assertEqual(budget.validation_state(ROOT), {'engineRevision': 'abc', 'evidenceBlob': 'blob-1',
                                                             'revisionId': 'rev-5baf7f4f'})


class ItReopensOnARealChange(unittest.TestCase):
    STATE = {'engineRevision': 'old', 'evidenceBlob': 'blob-1', 'revisionId': 'rev-5baf7f4f'}

    def test_nothing_changed_means_no_new_check(self):
        self.assertFalse(policy.validation_recheck_due(self.STATE, dict(self.STATE)))

    def test_a_new_engine_revision_or_new_evidence_is_checked_again(self):
        self.assertTrue(policy.validation_recheck_due(self.STATE, {**self.STATE, 'engineRevision': 'new'}))
        self.assertTrue(policy.validation_recheck_due(self.STATE, {**self.STATE, 'evidenceBlob': 'blob-2'}))
        self.assertTrue(policy.validation_recheck_due(None, self.STATE))

    def test_it_reopens_only_when_the_errors_now_differ(self):
        held = {'baseline': [list(FAROL), list(FENDA)], 'errors': [list(FAROL), list(FENDA)]}
        self.assertFalse(policy.validation_reopen_due(held, [list(FENDA), list(FAROL)]))
        self.assertTrue(policy.validation_reopen_due(held, [list(FAROL)]))
        self.assertTrue(policy.validation_reopen_due(held, []))
        self.assertFalse(policy.validation_reopen_due({'baseline': None, 'errors': [list(FAROL)]}, [list(FAROL)]))

    def test_the_pass_is_bounded_and_audited_and_reopens_through_reopen_settled(self):
        source = inspect.getsource(policy.reopen_validation_holds)
        for needle in ('VALIDATION_CHECKS_PER_PASS', 'VALIDATION_REOPEN_EVERY_SECONDS', 'reopen_settled(', 'VALIDATION_CHECKED',
                       'VALIDATION_REOPENED', 'resource_id=%s AND action'):
            self.assertIn(needle, source)

    def test_a_person_or_a_new_revision_still_releases_it(self):
        # interpretation.stays_held is generic: an explicit reopening or a new revision releases any hold.
        from rockingest_engine import interpretation
        self.assertIn("startswith('reopen:')", inspect.getsource(interpretation.stays_held))


class TheSourcesViewNamesIt(unittest.TestCase):
    def test_the_issue_says_it_repeats_the_same_validation_error_and_names_the_entities(self):
        issue = views.validation_hold_issue([{'details': {'entities': ['fendaboi_cliff', 'farolsul']}}])
        self.assertEqual(issue['code'], 'repeated_validation_errors')
        self.assertIn('Repeating the same validation error on farolsul, fendaboi_cliff', issue['message'])
        self.assertEqual(issue['count'], 1)


if __name__ == '__main__':
    unittest.main()
