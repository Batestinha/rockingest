"""In a person's epoch, only the person's own rounds count toward REOPEN_ROUNDS (sidecar-e7, 2026-11-21: tonight's seven
identity-class roots, all past 60 lifetime rounds; an assembly technical climb recheck replaced Penoita's planned repair
and identity-handoff repairs took rounds, so five of seven hit the cap with their bindings unpublished)."""
import datetime
import inspect
import unittest

from rockingest_engine import interpretation, interpretation_budget as budget

SINCE = datetime.datetime(2026, 11, 21, 22, 57, tzinfo=datetime.timezone.utc)


class Root:
    """The reads review_loop makes: the round counts, the newest reviews, the epoch's opening audit and the newest repairs
    (none here: test_validation_loop covers them)."""

    def __init__(self, total, epoch, other, person, reviews=()):
        self.counts = {'total': total, 'epoch': epoch, 'other': other}
        self.person = person
        self.reviews = list(reviews)

    def execute(self, sql, params=()):
        if 'count(*) total' in sql or ' all_total' in sql:  # the round counts (19g2: advancing recovery rounds left out)
            rows = [self.counts]
        elif "u.kind='review_interpretation'" in sql:
            rows = self.reviews
        elif "action='interpretation.claim_recheck_requested'" in sql:
            rows = [{'?column?': 1}] if self.person else []
        elif "u.kind='repair_interpretation'" in sql:
            rows = []
        else:
            raise AssertionError(sql[:60])
        return type('Result', (), {'fetchone': lambda self: rows[0] if rows else None, 'fetchall': lambda self: rows})()


ROW = {'id': 'f0befdd8-08fa-551f-af8a-755920a694ed', 'budget_from': SINCE}


class APersonsEpochKeepsItsRounds(unittest.TestCase):
    def test_the_identity_class_shape_keeps_going(self):
        # A person's recheck on a root past 60 rounds; then, in its epoch: an assembly technical climb recheck's review
        # (climbContext), an identity-handoff repair (handoffFrom), the person's review closed unrun by that handoff
        # (replacedByIdentityHandoff) and one round of the person's own work. Before: epoch 4 -> capped.
        self.assertIsNone(budget.review_loop(Root(total=69, epoch=4, other=3, person=True), ROW))

    def test_the_persons_own_rounds_still_end_it(self):
        loop = budget.review_loop(Root(total=72, epoch=7, other=3, person=True), ROW)
        self.assertEqual((loop['reason'], loop['personRounds'], loop['otherRounds']), ('lifetime_rounds', 4, 3))

    def test_other_rounds_have_their_own_bound(self):
        loop = budget.review_loop(Root(total=80, epoch=9, other=budget.OTHER_EPOCH_ROUNDS, person=True), ROW)
        self.assertEqual((loop['reason'], loop['otherRounds']), ('lifetime_rounds', budget.OTHER_EPOCH_ROUNDS))

    def test_a_repetition_needs_three_reviews_of_the_persons_own_epoch(self):
        # Capuchos 60965838: two reviews before the person's recheck raised "p13: use 4461eb47"; the epoch's first review
        # restates it (the binding). Before: repeated_findings closed the repair that applies it before any call.
        before = SINCE - datetime.timedelta(hours=1)
        finding = [{'target': 'entity:p13', 'code': 'identity'}]
        older = [{'completed_at': before - datetime.timedelta(minutes=m), 'findings': finding} for m in (1, 2)]
        own = {'completed_at': SINCE + datetime.timedelta(minutes=5), 'findings': finding}
        self.assertIsNone(budget.review_loop(Root(total=70, epoch=2, other=1, person=True, reviews=[own, *older]), ROW))
        three = [{'completed_at': SINCE + datetime.timedelta(minutes=m), 'findings': finding} for m in (9, 7, 5)]
        self.assertEqual(budget.review_loop(Root(total=70, epoch=3, other=0, person=True, reviews=three), ROW)['reason'],
                         'repeated_findings', 'three of its own still stop it')
        self.assertEqual(budget.review_loop(Root(total=70, epoch=2, other=1, person=False, reviews=[own, *older]), ROW)['reason'],
                         'repeated_findings', 'without a person epoch: as before')

    def test_no_change_without_a_persons_epoch(self):
        self.assertEqual(budget.review_loop(Root(total=69, epoch=4, other=3, person=False), ROW)['reason'], 'lifetime_rounds')
        self.assertIsNone(budget.review_loop(Root(total=69, epoch=3, other=3, person=False), ROW))
        self.assertIsNotNone(budget.review_loop(Root(total=69, epoch=4, other=0, person=False), ROW))
        self.assertIsNone(budget.review_loop(Root(total=30, epoch=9, other=0, person=True), ROW), 'under 60: no cap either way')

    def test_an_epoch_without_budget_from_is_no_persons(self):
        self.assertFalse(budget.person_epoch(Root(0, 0, 0, person=True), {'id': ROW['id'], 'budget_from': None}))

    def test_what_is_not_the_persons_own_round(self):
        for marker in ("u.input ? 'climbContext'", "u.input ? 'handoffFrom'", 'replacedByIdentityHandoff',
                       'replacedByClimbRecovery', 'replacedByPersonRecheck', 'NOT EXISTS(SELECT 1 FROM agent_attempts'):
            self.assertIn(marker, budget.NOT_PERSON_ROUND)
        self.assertIn('NOT_PERSON_ROUND', inspect.getsource(budget.review_loop))

    def test_an_assembly_recheck_waits_for_the_persons_planned_work(self):
        source = inspect.getsource(interpretation.request_claim_recheck)
        guard = source.index('if person_epoch(db, row):')
        self.assertLess(source.index('if technical:'), guard)
        self.assertLess(guard, source.index('checkpoint_eligible(pending[0])'), 'before any checkpoint or replacement')
        self.assertIn("raise ValueError('recheck_work_in_progress')", source[guard:guard + 700])


if __name__ == '__main__':
    unittest.main()
