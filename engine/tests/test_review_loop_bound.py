"""A review and repair loop stops before another paid round, across epochs, and settles without publishing identity rejections (2026-11-20)."""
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


class TheBoundSettlesLikeAnExhaustedBudget(unittest.TestCase):
    loop = {'reason': 'lifetime_rounds', 'rounds': 146, 'epochRounds': 24, 'lifetimeRounds': 60}

    def settle(self, enabled):
        with patch('rockingest_engine.completion_policy.enabled', return_value=enabled), \
                patch('rockingest_engine.completion_policy.block') as block, \
                patch.object(budget, 'settle') as legacy, \
                patch('rockingest_engine.interpretation.graph_for', return_value={}), \
                patch('rockingest_engine.interpretation.check_status', return_value=({'entity:a': 'h'}, {})), \
                patch('rockingest_engine.interpretation.findings', return_value=[{'target': 'entity:a'}]), \
                patch('rockingest_engine.blobs.read', return_value=b'{}'), \
                patch('rockingest_engine.interpretation_publish.publish') as publish:
            budget.settle_loop(object(), {**ROOT, 'version_id': 'v', 'evidence_blob': 'e'}, {'id': 'unit-7'}, self.loop)
        return block, legacy, publish

    def test_it_blocks_for_settlement_with_its_own_reason(self):
        block, legacy, publish = self.settle(True)
        legacy.assert_not_called()
        self.assertEqual(publish.call_args.args[-1], {'entity:a'}, 'the current reading, its findings still blocking')
        self.assertEqual(block.call_args.args[3:], (budget.LOOP_REASON, self.loop))

    def test_a_retained_run_settles_the_legacy_way(self):
        block, legacy, _publish = self.settle(False)
        block.assert_not_called()
        self.assertEqual(legacy.call_args.args[3], self.loop)

    def test_a_settled_loop_is_spent_until_its_reading_changes(self):
        self.assertTrue(budget.spent_root({**ROOT, 'technical_blocker': budget.LOOP_REASON}))
        settled = {**ROOT, 'state': 'complete', 'settled_reason': budget.LOOP_REASON, 'settled_revision_id': 'rev-9'}
        self.assertTrue(budget.spent_root(settled), 'a climb does not request it again')
        self.assertFalse(budget.spent_root({**settled, 'settled_revision_id': None}), 'reopened by feedback')
        self.assertFalse(budget.spent_root(ROOT))

    def test_a_budget_settlement_still_publishes_as_before(self):
        self.assertIn("block(db,row,unit,'interpretation_budget_exhausted',spent)", inspect.getsource(budget.settle))


class IdentityRejectionsAreNeverPublishedUncertain(unittest.TestCase):
    def test_identity_and_structural_rejections_are_guarded_and_disputes_of_detail_are_not(self):
        issues = [{'target': 'entity:roca', 'code': 'identity', 'property': 'record', 'origin': 'semantic'},
                  {'target': 'entity:dup', 'code': 'duplicate_existing_identity', 'property': 'existingKey', 'origin': 'structural'},
                  {'target': 'entity:r1', 'code': 'invalid_containment', 'property': 'parentId', 'origin': 'structural'},
                  {'target': 'entity:c', 'code': 'identity', 'property': 'parentId', 'origin': 'semantic'},
                  {'target': 'entity:r32', 'code': 'containment', 'property': 'parentId', 'origin': 'semantic'},
                  {'target': 'claim:c1', 'code': 'unsupported_value', 'property': 'value', 'origin': 'semantic'},
                  {'target': 'graph', 'code': 'identity', 'property': 'record', 'origin': 'semantic'}]
        self.assertEqual(budget.guarded_targets(issues), {'entity:roca', 'entity:dup', 'entity:r1'})

    def test_a_settled_publication_withholds_guarded_records(self):
        source = inspect.getsource(__import__('rockingest_engine.interpretation_publish', fromlist=['publish']).publish)
        self.assertIn('|guarded_targets(open_findings(db,row[\'id\']))', source)

    def test_a_climb_held_only_by_withheld_records_says_identity_unresolved(self):
        from rockingest_engine import climb_assembly

        def settled(db, version, subjects, *, approval_optional=False, why=None):
            why.update({'s-roca': {'withheld'}, 's-busy': {'open'}, 's-both': {'withheld', 'capture'}})
            return frozenset({'s-done'})
        with patch('rockingest_engine.climb_readiness.settled_subjects', side_effect=settled):
            self.assertEqual(climb_assembly.processing_holds(object(), 'v', ['s-done', 's-roca']), ['identity_unresolved:s-roca'])
            self.assertEqual(climb_assembly.processing_holds(object(), 'v', ['s-roca', 's-busy', 's-both']),
                             ['identity_unresolved:s-roca', 'required_processing_pending'])
            self.assertEqual(climb_assembly.processing_holds(object(), 'v', ['s-done']), [])


class EveryPaidRoundAsksFirst(unittest.TestCase):
    def test_review_repair_and_diagnosis_are_checked_before_the_budget_and_parked_on_commit(self):
        source = inspect.getsource(interpretation)
        ask = source.index('with connect() as db:loop=review_loop(db,row)')
        self.assertLess(ask, source.index('with connect() as db:spent=exhausted(db,row,packet,unit=unit,graph=graph)'))
        self.assertLess(source.index("settle_loop(db,row,unit,result['reviewLoop'])"), source.index("settle(db,row,unit,result['budgetSettled'])"))
        self.assertEqual(set(budget.LOOP_KINDS), {'review_interpretation', 'repair_interpretation', 'diagnose_interpretation'})


if __name__ == '__main__':
    unittest.main()
