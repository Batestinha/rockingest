"""A review and repair loop stops before another paid round, across epochs, and settles without publishing identity rejections (2026-11-20)."""
import datetime
import inspect
import os
import unittest
from urllib.parse import urlsplit
from uuid import uuid4
from unittest.mock import patch

from rockingest_engine import interpretation, interpretation_budget as budget

T0 = datetime.datetime(2026, 11, 20, 10, tzinfo=datetime.timezone.utc)


def at(hours):
    return T0 + datetime.timedelta(hours=hours)


def review(*findings):
    return [{'target': t, 'code': c} for t, c in findings]


class Db:
    """Answers review_loop's two reads: the root's round counts and its newest informative reviews."""
    def __init__(self, reviews=(), total=0, epoch=0, all_total=None, person=False, other=0):
        self.reviews, self.total, self.epoch, self.sql = list(reviews), total, epoch, []
        self.all_total, self.person, self.other = (total if all_total is None else all_total), person, other

    def execute(self, sql, params=None):
        self.sql.append((sql, params))
        me = self
        person = "action='interpretation.claim_recheck_requested'" in sql  # a person's epoch only where asked

        class R:
            def fetchone(self):
                if person:
                    return {'?column?': 1} if me.person else None
                return {'total': me.total, 'epoch': me.epoch, 'other': me.other, 'all_total': me.all_total}

            def fetchall(self):
                if "u.kind='repair_interpretation'" in sql:  # recovery_validation_loop: no repairs in these roots
                    return []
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


class AdvancingRecoveryRoundsAreProgress(unittest.TestCase):
    """Cabo 0c4bbaf1 (2026-11-22 12:15Z): 61 rounds, 42 of them recovery rounds that advanced; the 61st was refused."""
    def test_a_converging_recovery_series_past_sixty_rounds_keeps_running(self):
        self.assertIsNone(budget.review_loop(Db([], total=19, epoch=19, all_total=61), ROOT))

    def test_a_series_that_does_not_advance_still_stops_at_the_bound(self):
        loop = budget.review_loop(Db([], total=budget.LIFETIME_ROUNDS, epoch=budget.REOPEN_ROUNDS), ROOT)
        self.assertEqual((loop['reason'], loop['advancingRounds']), ('lifetime_rounds', 0))

    def test_every_root_stops_at_the_absolute_ceiling(self):
        loop = budget.review_loop(Db([], total=5, epoch=5, all_total=budget.ABSOLUTE_ROUNDS), ROOT)
        self.assertEqual((loop['reason'], loop['advancingRounds']), ('absolute_rounds', budget.ABSOLUTE_ROUNDS - 5))
        self.assertIsNone(budget.review_loop(Db([], total=5, epoch=5, all_total=budget.ABSOLUTE_ROUNDS - 1), ROOT))

    def test_a_persons_recheck_epoch_still_bounds_its_own_rounds(self):
        own = budget.REOPEN_ROUNDS
        loop = budget.review_loop(Db([], total=budget.LIFETIME_ROUNDS, epoch=own, person=True), ROOT)
        self.assertEqual((loop['reason'], loop['personEpoch']), ('lifetime_rounds', True))
        self.assertIsNone(budget.review_loop(Db([], total=budget.LIFETIME_ROUNDS, epoch=own - 1, person=True), ROOT))
        self.assertIsNone(budget.review_loop(Db([], total=5, epoch=own - 1, all_total=budget.ABSOLUTE_ROUNDS, person=True), ROOT),
                          "a person's own recheck is still tried past the ceiling")

    def test_the_counts_leave_advancing_rounds_out(self):
        db = Db([], total=1, epoch=1)
        budget.review_loop(db, ROOT)
        counts = db.sql[1][0] if 'count(*)' in db.sql[1][0] else db.sql[0][0]
        self.assertEqual(counts.count('NOT ' + budget.ADVANCING_ROUND), 3)


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class AdvancingRoundsOnRealSql(unittest.TestCase):
    def setUp(self):
        import psycopg
        from psycopg.rows import dict_row
        from psycopg.types.json import Jsonb
        url = urlsplit(os.environ['ENGINE_DATABASE_URL'])
        self.assertIn(url.hostname, ('localhost', '127.0.0.1', 'database-test'))
        self.db = psycopg.connect(os.environ['ENGINE_DATABASE_URL'], row_factory=dict_row)
        self.addCleanup(self.db.close)
        self.db.execute('''CREATE TEMP TABLE units(id uuid PRIMARY KEY,kind text,input jsonb,receipt jsonb,completed_at timestamptz);
            CREATE TEMP TABLE audit(id bigserial,resource_id text,action text,details jsonb,created_at timestamptz DEFAULT now());
            CREATE TEMP TABLE agent_attempts(unit_id uuid);''')
        self.root, self.Jsonb = str(uuid4()), Jsonb

    def round(self, kind, receipt, **extra):
        unit = str(uuid4())
        self.db.execute('INSERT INTO units VALUES(%s,%s,%s,%s,now())',
                        (unit, kind, self.Jsonb({'interpretationId': self.root, 'lane': 'recovery', **extra}), self.Jsonb(receipt)))
        self.db.execute('INSERT INTO agent_attempts VALUES(%s)', (unit,))
        return unit

    def test_advancing_reviews_and_their_repairs_are_not_counted(self):
        advanced = {'assessment': {'checks': [{'target': 'x'}]}, 'progress': {'advanced': True, 'resolved': 2, 'regressions': 0, 'newlyVerified': 1}}
        for _ in range(40):
            review = self.round('review_interpretation', advanced, climbContext={})
            self.round('repair_interpretation', {'patch': {}}, cycle=review)
        for _ in range(10):
            self.round('review_interpretation', {'assessment': {'checks': [{'target': 'y'}]}, 'progress': {'advanced': False, 'resolved': 0}})
        self.round('review_interpretation', {'progress': {'advanced': True, 'resolved': 'two', 'regressions': 0}})
        self.round('repair_interpretation', {'patch': {}}, cycle='requirements-v1')
        row = {'id': self.root, 'budget_from': None}
        self.assertIsNone(budget.review_loop(self.db, row))
        counts = self.db.execute('''SELECT count(*) FILTER (WHERE NOT ''' + budget.ADVANCING_ROUND + ''') total, count(*) all_total
            FROM units u WHERE u.input->>'interpretationId'=%s''', (self.root,)).fetchone()
        self.assertEqual((counts['total'], counts['all_total']), (12, 92), 'an odd receipt value counts, it never fails the read')


class TheBoundSettlesLikeAnExhaustedBudget(unittest.TestCase):
    loop = {'reason': 'lifetime_rounds', 'rounds': 146, 'epochRounds': 24, 'lifetimeRounds': 60}

    def settle(self, enabled, mode='settle'):
        with patch('rockingest_engine.completion_policy.enabled', return_value=enabled), \
                patch.object(budget, 'settlement_mode', return_value=mode), \
                patch('rockingest_engine.completion_policy.hold_root') as self.hold_root, \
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

    def test_a_retained_run_settles_the_legacy_way_or_holds(self):
        block, legacy, _publish = self.settle(False)
        block.assert_not_called()
        self.assertEqual(legacy.call_args.args[3], self.loop)
        block, legacy, publish = self.settle(False, mode='hold')
        legacy.assert_not_called(); publish.assert_not_called()
        self.assertEqual(self.hold_root.call_args.args[2], budget.LOOP_REASON)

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
                             ['identity_unresolved:s-both', 'identity_unresolved:s-roca', 'required_processing_pending'],
                             'a withheld record stays visible beside unfinished work')
            self.assertEqual(climb_assembly.processing_holds(object(), 'v', ['s-done']), [])


class HoldUntilMarked(unittest.TestCase):
    """The user, 2026-11-20: a reading that cannot finish publishes nothing unverified until the apps mark it."""

    class Db:
        def __init__(self, mode_row=None, released=()):
            self.mode_row, self.released, self.sql = mode_row, list(released), []

        def execute(self, sql, params=None):
            self.sql.append((sql, params))
            me = self

            class R:
                def fetchone(self):
                    return me.mode_row

                def fetchall(self):
                    return me.released
            return R()

    def test_hold_until_a_switch_row_says_settle_and_the_latest_row_decides(self):
        self.assertEqual(budget.settlement_mode(self.Db()), 'hold')
        self.assertEqual(budget.settlement_mode(self.Db({'details': {'mode': 'settle'}})), 'settle')
        self.assertEqual(budget.settlement_mode(self.Db({'details': {'mode': 'anything'}})), 'hold')
        db = self.Db()
        budget.settlement_mode(db)
        self.assertEqual(db.sql[0][1], (budget.SETTLEMENT_MODE_RESOURCE, budget.SETTLEMENT_MODE), 'its own indexed resource')

    def test_settling_a_root_holds_it_without_publishing(self):
        from rockingest_engine import completion_policy
        writes = []

        class Db:
            def execute(self, sql, params=None):
                writes.append((sql, params))
        with patch.object(budget, 'settlement_mode', return_value='hold'), \
                patch('rockingest_engine.completion_policy.wake_requiring', return_value=2) as wake, \
                patch('rockingest_engine.interpretation.finish_verified') as finish, \
                patch('rockingest_engine.interpretation_publish.reconcile') as reproject, \
                patch('rockingest_engine.interpretation_publish.publish') as publish, \
                patch('rockingest_engine.db.audit') as audit:
            completion_policy.settle_root(Db(), ROOT, 'interpretation_budget_exhausted')
        reproject.assert_not_called(); publish.assert_not_called()
        self.assertEqual(finish.call_args.kwargs, {'verified': False})
        self.assertIsNone(finish.call_args.args[1]['settled_revision_id'], 'a settled revision would publish them')
        self.assertEqual(writes[-1][1], ('held:interpretation_budget_exhausted', 'root-1'))
        self.assertEqual(audit.call_args.args[2], 'interpretation.source_review_held')
        self.assertEqual(audit.call_args.args[4]['climbsWoken'], 2, 'its climbs are told')
        wake.assert_called_once()
        held = {**ROOT, 'state': 'complete', 'settled_reason': 'held:interpretation_review_loop'}
        self.assertTrue(budget.held_reading(held))
        self.assertTrue(budget.spent_root(held), 'a climb does not request it again')
        self.assertFalse(budget.spent_root({**held, 'state': 'verifying'}), 'reopened by feedback')

    def test_a_legacy_exhausted_budget_holds_too(self):
        with patch.object(budget, 'settlement_mode', return_value='hold'), \
                patch('rockingest_engine.completion_policy.enabled', return_value=False), \
                patch('rockingest_engine.completion_policy.hold_root') as hold, \
                patch('rockingest_engine.interpretation_publish.publish') as publish:
            budget.settle(object(), {**ROOT, 'version_id': 'v'}, {'id': 'unit-7'}, {'calls': 40, 'budget': 40})
        publish.assert_not_called()
        self.assertEqual(hold.call_args.args[2], 'interpretation_budget_exhausted')

    def test_switching_needs_who_and_why_and_settle_releases_every_held_reading(self):
        with self.assertRaises(ValueError):
            budget.switch_settlement_mode(self.Db(), 'settle', '', 'request')
        with self.assertRaises(ValueError):
            budget.switch_settlement_mode(self.Db(), 'park', 'e7', 'request')
        with patch('rockingest_engine.db.audit') as audit:
            self.assertEqual(budget.switch_settlement_mode(self.Db(), 'hold', 'e7', 'request-1'), 0)
            self.assertEqual(audit.call_args.args[2:], (budget.SETTLEMENT_MODE, budget.SETTLEMENT_MODE_RESOURCE,
                                                        {'mode': 'hold', 'by': 'e7', 'requestId': 'request-1'}))
            db = self.Db(released=[{'id': 'root-1', 'version_id': 'v1'}, {'id': 'root-2', 'version_id': 'v1'}])
            self.assertEqual(budget.switch_settlement_mode(db, 'settle', 'e7', 'request-2'), 2)
        release = db.sql[0]
        self.assertIn("state='blocked',technical_blocker=substr(settled_reason,%s)", release[0])
        self.assertEqual(release[1], (len(budget.HELD_PREFIX) + 1, budget.HELD_PREFIX), 'held readings settle in the next pass')

    def test_held_readings_are_reopened_by_a_routing_fix_like_settled_ones(self):
        from rockingest_engine import completion_policy
        self.assertIn("[*reasons, *('held:' + r for r in reasons)]", inspect.getsource(completion_policy.reopen_settled))

    def test_a_climb_says_what_holds_it(self):
        from rockingest_engine import climb_assembly
        reasons = {'s-held': {'held:root-1'}, 's-id': {'withheld', 'facts'}, 's-both': {'held:root-1', 'withheld'},
                   's-busy': {'held:root-2', 'open'}, 's-facts': {'facts'}}

        def settled(db, version, subjects, *, approval_optional=False, why=None):
            why.update(reasons)
            return frozenset()
        with patch('rockingest_engine.climb_readiness.settled_subjects', side_effect=settled):
            holds = lambda *s: climb_assembly.processing_holds(object(), 'v', list(s))
            self.assertEqual(holds('s-held'), ['source_review_held:root-1'])
            self.assertEqual(holds('s-id'), ['identity_unresolved:s-id'], 'an unapproved fact beside it does not hide it (f2)')
            self.assertEqual(holds('s-both'), ['identity_unresolved:s-both', 'source_review_held:root-1'])
            self.assertEqual(holds('s-busy'), ['required_processing_pending', 'source_review_held:root-2'])
            self.assertEqual(holds('s-facts'), ['required_processing_pending'])


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL'), 'isolated PostgreSQL required')
class AHeldRootTellsItsClimbs(unittest.TestCase):
    def setUp(self):
        import psycopg
        from psycopg.rows import dict_row
        url = urlsplit(os.environ['ENGINE_DATABASE_URL'])
        self.assertIn(url.hostname, ('localhost', '127.0.0.1', 'database-test'))
        self.assertEqual(url.path, '/rockingest_test')
        self.db = psycopg.connect(os.environ['ENGINE_DATABASE_URL'], row_factory=dict_row)
        self.addCleanup(self.db.close)
        self.db.execute('''CREATE TEMP TABLE climb_work(id uuid PRIMARY KEY,version_id uuid,state text,generation integer,
              completed_generation integer,queued_generation integer,updated_at timestamptz);
            CREATE TEMP TABLE climb_requirements(id uuid PRIMARY KEY,version_id uuid,input jsonb);
            CREATE TEMP TABLE climb_dependencies(work_id uuid,requirement_id uuid,generation integer);''')

    def climb(self, version, root, state='blocked', generation=3):
        from psycopg.types.json import Jsonb
        work, requirement = str(uuid4()), str(uuid4())
        self.db.execute('INSERT INTO climb_work VALUES(%s,%s,%s,%s,%s,%s,now())', (work, version, state, generation, generation, generation))
        self.db.execute('INSERT INTO climb_requirements VALUES(%s,%s,%s)', (requirement, version, Jsonb({'rootId': root})))
        self.db.execute('INSERT INTO climb_dependencies VALUES(%s,%s,%s)', (work, requirement, generation))
        return work

    def test_the_climbs_requiring_the_held_root_are_judged_again(self):
        from rockingest_engine.completion_policy import wake_requiring
        version, root = str(uuid4()), str(uuid4())
        waiting, imported, other = self.climb(version, root), self.climb(version, root, state='imported'), self.climb(version, str(uuid4()))
        self.assertEqual(wake_requiring(self.db, {'id': root, 'version_id': version}), 1)
        generations = {r['id']: r['generation'] for r in self.db.execute('SELECT id::text,generation FROM climb_work').fetchall()}
        self.assertEqual((generations[waiting], generations[imported], generations[other]), (4, 3, 3))


class EveryPaidRoundAsksFirst(unittest.TestCase):
    def test_review_repair_and_diagnosis_are_checked_before_the_budget_and_parked_on_commit(self):
        source = inspect.getsource(interpretation)
        ask = source.index('with connect() as db:loop=review_loop(db,row)')
        self.assertLess(ask, source.index('with connect() as db:spent=exhausted(db,row,packet,unit=unit,graph=graph)'))
        self.assertLess(source.index("settle_loop(db,row,unit,result['reviewLoop'])"), source.index("settle(db,row,unit,result['budgetSettled'])"))
        self.assertEqual(set(budget.LOOP_KINDS), {'review_interpretation', 'repair_interpretation', 'diagnose_interpretation'})


if __name__ == '__main__':
    unittest.main()
