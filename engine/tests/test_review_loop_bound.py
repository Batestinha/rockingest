"""A review and repair loop stops before another paid round, across epochs, and keeps what was verified (2026-11-20)."""
import datetime
import inspect
import unittest
from unittest.mock import patch

from rockingest_engine import interpretation, interpretation_budget as budget

T0 = datetime.datetime(2026, 11, 20, 10, tzinfo=datetime.timezone.utc)


def at(hours):
    return T0 + datetime.timedelta(hours=hours)


def review(*findings):
    return [{'target': t, 'code': c} for t, c in findings]


class Db:
    """Answers review_loop's two reads: the root's round counts and its newest informative reviews."""
    def __init__(self, reviews=(), total=0, epoch=0):
        self.reviews, self.total, self.epoch, self.sql = list(reviews), total, epoch, []

    def execute(self, sql, params=None):
        self.sql.append((sql, params))
        me = self

        class R:
            def fetchone(self):
                return {'total': me.total, 'epoch': me.epoch}

            def fetchall(self):
                return [{'completed_at': when, 'findings': found} for when, found in me.reviews[:params[-1]]]
        return R()


ROOT = {'id': 'root-1', 'budget_from': at(0), 'revision_id': 'rev-9', 'state': 'repairing', 'settled_reason': None,
        'technical_blocker': None, 'settled_revision_id': None}


class RepeatedFindingsAreStagnation(unittest.TestCase):
    def test_the_same_findings_three_reviews_running_repeat(self):
        same = review(('entity:r32', 'containment'), ('entity:roca', 'identity'))
        self.assertEqual(budget.repeated_findings([same, same, same]), {('entity:r32', 'containment'), ('entity:roca', 'identity')})

    def test_a_finding_that_comes_and_goes_beside_one_that_stays_repeats(self):
        # 88515cbe (Cabo da Roca): the region key finding alternated, the missing route-table row never left.
        both, one = review(('entity:r32', 'containment'), ('entity:roca', 'identity')), review(('entity:r32', 'containment'))
        self.assertEqual(budget.repeated_findings([both, one, both]), {('entity:r32', 'containment')})

    def test_a_genuinely_improving_repair_continues(self):
        self.assertEqual(budget.repeated_findings([review(('a', 'x')), review(('a', 'x'), ('b', 'y')),
                                                   review(('a', 'x'), ('b', 'y'), ('c', 'z'))]), set())
        self.assertEqual(budget.repeated_findings([review(('a', 'x')), review(('b', 'y')), review(('a', 'x'))]), set())

    def test_too_few_or_a_clean_review_is_not_a_loop(self):
        same = review(('a', 'x'))
        self.assertEqual(budget.repeated_findings([same, same]), set())
        self.assertEqual(budget.repeated_findings([same, [], same]), set())


class TheLoopStopsAcrossEpochs(unittest.TestCase):
    same = review(('entity:r32', 'containment'))

    def test_repeated_findings_stop_it_even_when_a_new_epoch_reset_the_budget(self):
        db = Db([(at(3), self.same), (at(-20), self.same), (at(-40), self.same)], total=30, epoch=2)
        loop = budget.review_loop(db, ROOT)
        self.assertEqual(loop['reason'], 'repeated_findings')
        self.assertEqual(loop['findings'], [['entity:r32', 'containment']])
        self.assertIn("receipt->'assessment'->'checks'", db.sql[1][0], 'a review that checked and found nothing is skipped')

    def test_new_feedback_is_always_tried_once(self):
        # A fresh epoch (human feedback) whose first review has not run yet: the earlier repetition does not stop it.
        db = Db([(at(-1), self.same), (at(-20), self.same), (at(-40), self.same)], total=30, epoch=0)
        self.assertIsNone(budget.review_loop(db, ROOT))

    def test_the_lifetime_cap_survives_epoch_resets(self):
        self.assertEqual(budget.review_loop(Db([], total=budget.LIFETIME_ROUNDS, epoch=budget.REOPEN_ROUNDS), ROOT)['reason'],
                         'lifetime_rounds')
        self.assertIsNone(budget.review_loop(Db([], total=budget.LIFETIME_ROUNDS, epoch=budget.REOPEN_ROUNDS - 1), ROOT),
                          'a fresh epoch still gets its few rounds')
        self.assertIsNone(budget.review_loop(Db([], total=budget.LIFETIME_ROUNDS - 1, epoch=40), ROOT))

    def test_an_improving_root_under_the_cap_continues(self):
        db = Db([(at(3), review(('a', 'x'))), (at(2), review(('a', 'x'), ('b', 'y'))), (at(1), review(('a', 'x'), ('b', 'y'), ('c', 'z')))],
                total=20, epoch=20)
        self.assertIsNone(budget.review_loop(db, ROOT))


class ParkingKeepsWhatWasVerified(unittest.TestCase):
    def park(self):
        writes = []

        class Db:
            def execute(self, sql, params=None):
                writes.append((sql, params))
        loop = {'reason': 'lifetime_rounds', 'rounds': 146, 'epochRounds': 24, 'lifetimeRounds': 60}
        with patch('rockingest_engine.interpretation.finish_verified') as finish, \
                patch('rockingest_engine.interpretation_publish.publish') as publish, \
                patch('rockingest_engine.interpretation_publish.reconcile') as reproject, \
                patch('rockingest_engine.db.audit') as audit:
            budget.park_loop(Db(), ROOT, {'id': 'unit-7'}, loop)
        return writes, finish, publish, reproject, audit

    def test_it_completes_unverified_without_publishing_its_unaccepted_records(self):
        writes, finish, publish, reproject, audit = self.park()
        publish.assert_not_called()
        reproject.assert_not_called()
        self.assertEqual(finish.call_args.kwargs, {'verified': False})
        self.assertIsNone(finish.call_args.args[1]['settled_revision_id'], 'a settled revision would publish them uncertain')
        sql = ' '.join(s for s, _ in writes)
        self.assertIn('settled_revision_id=NULL', sql)
        self.assertNotIn('settled_revision_id=revision_id', sql)
        self.assertEqual(writes[-1][1], (budget.LOOP_REASON, 'root-1'))
        self.assertEqual(audit.call_args.args[2:4], ('interpretation.review_loop_parked', 'root-1'))
        self.assertEqual(audit.call_args.args[4]['reason'], 'lifetime_rounds')

    def test_a_parked_root_is_spent_until_feedback_reopens_it(self):
        parked = {**ROOT, 'state': 'complete', 'settled_reason': budget.LOOP_REASON}
        self.assertTrue(budget.spent_root(parked), 'a climb does not request it again')
        self.assertFalse(budget.spent_root({**parked, 'state': 'verifying'}), 'reopened by feedback')
        self.assertFalse(budget.spent_root(ROOT))

    def test_a_budget_settlement_still_publishes_as_before(self):
        self.assertIn("block(db,row,unit,'interpretation_budget_exhausted',spent)", inspect.getsource(budget.settle))


class EveryPaidRoundAsksFirst(unittest.TestCase):
    def test_review_repair_and_diagnosis_are_checked_before_the_budget_and_parked_on_commit(self):
        source = inspect.getsource(interpretation)
        ask = source.index('with connect() as db:loop=review_loop(db,row)')
        self.assertLess(ask, source.index('with connect() as db:spent=exhausted(db,row,packet,unit=unit,graph=graph)'))
        self.assertLess(source.index("park_loop(db,row,unit,result['reviewLoop'])"), source.index("settle(db,row,unit,result['budgetSettled'])"))
        self.assertEqual(set(budget.LOOP_KINDS), {'review_interpretation', 'repair_interpretation', 'diagnose_interpretation'})


if __name__ == '__main__':
    unittest.main()
