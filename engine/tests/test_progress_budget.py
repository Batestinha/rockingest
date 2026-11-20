"""Progress credit, independent review and durable bounded source recovery."""
from unittest import TestCase
from unittest.mock import patch

from psycopg.types.json import Jsonb

import test_interpretation_v2 as fixtures
from rockingest_engine import interpretation as engine, interpretation_budget as budget
from rockingest_engine.completion_policy import POLICY, block
from rockingest_engine.db import audit, connect, uid


class ProgressBudgetTests(TestCase):
    setUpClass = classmethod(lambda cls: fixtures.InterpretationPersistenceTests.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: fixtures.InterpretationPersistenceTests.tearDownClass.__func__(cls))
    setUp = fixtures.InterpretationPersistenceTests.setUp
    tearDown = fixtures.InterpretationPersistenceTests.tearDown
    fixture = fixtures.InterpretationPersistenceTests.fixture
    execute = fixtures.InterpretationPersistenceTests.execute
    next_work = fixtures.InterpretationPersistenceTests.next_work
    accepted = fixtures.InterpretationPersistenceTests.accepted

    def fresh(self):
        identifier, work, packet, graph = self.fixture()
        with connect() as db:
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()
            db.execute('UPDATE interpretation_runs SET behavior_revision=%s WHERE version_id=%s', (POLICY, row['version_id']))
        self.execute(work, graph)
        return identifier, work, packet, graph

    def spend(self, work, count, *, reused=False, error=None):
        with connect() as db:
            start = db.execute('SELECT coalesce(max(attempt),-1)+1 n FROM agent_attempts WHERE unit_id=%s', (work,)).fetchone()['n']
            original = db.execute('SELECT id FROM agent_attempts WHERE unit_id=%s ORDER BY attempt LIMIT 1', (work,)).fetchone()
            for attempt in range(start, start+count):
                db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,
                    settings_revision,reasoning_settings,prompt_sha256,state,error_code,reused_from_id,finished_at)
                    VALUES(%s,%s,%s,'fact_correction',%s,'test','fixture',1,'{}',%s,%s,%s,%s,now())''',
                    (uid(), work, attempt, uid(), 'a'*64, 'failed' if error else 'succeeded', error,
                     original['id'] if reused else None))

    def decision(self, identifier, packet, kind='repair_interpretation', status=None):
        with connect() as db:
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()
            if status is None:
                return budget.exhausted(db, row, packet, unit={'kind': kind})
            with patch.object(engine, 'check_status', return_value=status):
                return budget.exhausted(db, row, packet, unit={'kind': kind})

    def progress(self, identifier, *, advanced=True, verified=1, resolved=0, regressions=0):
        with connect() as db:
            audit(db, None, 'interpretation.review', identifier,
                  {'progress': {'advanced': advanced, 'newlyVerified': verified, 'resolved': resolved, 'regressions': regressions}})

    def loop_round(self, identifier):
        """The root's next round, with the lifetime cap at zero: a root whose rounds over all its epochs reached it."""
        work = self.next_work(identifier)
        with connect() as db:
            unit = db.execute('SELECT * FROM units WHERE id=%s', (work['id'],)).fetchone()
            version = db.execute('SELECT * FROM versions WHERE id=%s', (unit['version_id'],)).fetchone()
        with patch.object(budget, 'LIFETIME_ROUNDS', 0), patch.object(budget, 'REOPEN_ROUNDS', 0), \
                patch('rockingest_engine.provider.invoke') as invoke:
            result = engine.perform(unit, {'configuration': {}})
            with connect() as db:
                engine.commit(db, unit, version, result)
        invoke.assert_not_called()
        from rockingest_engine.completion_policy import settle_blocked
        with connect() as db:
            settle_blocked(db, version['id'])
        return result

    def mode(self, mode):
        with connect() as db:
            budget.switch_settlement_mode(db, mode, 'fixture', str(uid()))

    def test_a_review_loop_is_held_before_its_next_paid_round_then_settled_once_marked(self):
        identifier, _work, _packet, _graph = self.fresh()
        published = """SELECT count(*) n FROM interpretation_publications p JOIN facts f ON f.id=p.fact_id
            WHERE p.interpretation_id=%s AND NOT f.superseded AND NOT f.removed"""
        with connect() as db:
            before = db.execute(published, (identifier,)).fetchone()['n']
        result = self.loop_round(identifier)
        self.assertEqual(result['reviewLoop']['reason'], 'lifetime_rounds')
        with connect() as db:
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()
            self.assertEqual((row['state'], row['settled_reason'], row['settled_revision_id']),
                             ('complete', 'held:' + budget.LOOP_REASON, None), 'hold until marked (the default)')
            self.assertEqual(db.execute(published, (identifier,)).fetchone()['n'], before, 'nothing more is published')
            self.assertTrue(budget.spent_root(row))
            self.assertTrue(db.execute("SELECT 1 FROM audit WHERE resource_id=%s AND action='interpretation.source_review_held'",
                                       (identifier,)).fetchone())
        self.assertIsNone(self.next_work(identifier), 'a held root queues no further round')
        # Once the apps mark unverified values, switching to settle settles every held reading in the next pass.
        self.mode('settle'); self.addCleanup(self.mode, 'hold')
        from rockingest_engine.completion_policy import settle_blocked
        with connect() as db:
            settle_blocked(db, row['version_id'])
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()
            self.assertEqual((row['state'], row['settled_reason'], row['settled_revision_id']),
                             ('complete', budget.LOOP_REASON, row['revision_id']))

    def test_a_queued_review_loop_is_held_by_the_sweep_without_waiting_for_its_turn(self):
        identifier, _work, _packet, _graph = self.fresh()
        queued = self.next_work(identifier)
        budget._swept.update(at=None, after=None)
        with patch.object(budget, 'LIFETIME_ROUNDS', 0), patch.object(budget, 'REOPEN_ROUNDS', 0), \
                patch('rockingest_engine.provider.invoke') as invoke:
            with connect() as db:
                ended = budget.maintain_review_loops(db, clock=lambda: 0)
                again = budget.maintain_review_loops(db, clock=lambda: 1)
        invoke.assert_not_called()
        self.assertEqual((ended, again), ([identifier], []), 'paced')
        with connect() as db:
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()
            self.assertEqual((row['state'], row['settled_reason']), ('complete', 'held:' + budget.LOOP_REASON))
            receipt = db.execute('SELECT receipt FROM units WHERE id=%s', (queued['id'],)).fetchone()['receipt']
            self.assertEqual(receipt['technicalBlocker'], budget.LOOP_REASON, 'its queued round is closed, never paid for')
            self.assertTrue(db.execute("SELECT 1 FROM audit WHERE resource_id=%s AND action='interpretation.source_review_held'",
                                       (identifier,)).fetchone())

    def test_a_held_root_is_never_reopened_by_an_upgrade_pass_or_its_climbs(self):
        import json as _json
        from rockingest_engine import blobs
        identifier, _work, _packet, _graph = self.fresh()
        self.next_work(identifier)
        budget._swept.update(at=None, after=None)
        with patch.object(budget, 'LIFETIME_ROUNDS', 0), patch.object(budget, 'REOPEN_ROUNDS', 0), \
                patch('rockingest_engine.provider.invoke'):
            with connect() as db:
                self.assertEqual(budget.maintain_review_loops(db, clock=lambda: 0), [identifier])
        with connect() as db:
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()
            packet, graph = _json.loads(blobs.read(row["evidence_blob"])), engine.graph_for(db, row)
            self.assertEqual(row["settled_reason"], "held:" + budget.LOOP_REASON)
            # A pass that marks it verifying first (image review support, identity comparisons) is undone too.
            db.execute("UPDATE interpretation_units SET state='verifying' WHERE id=%s", (identifier,))
            self.assertIsNone(engine.next_review(db, row, packet, graph, cycle='climbing-field-meanings-v2'))
            self.assertIsNone(engine.queue_repair(db, row, packet, graph, cycle='requirements-v1'))
            self.assertEqual(db.execute('''SELECT count(*) n FROM units WHERE input->>'interpretationId'=%s AND receipt IS NULL''',
                                        (identifier,)).fetchone()['n'], 0, 'no round queued')
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()['state'], 'complete')
            self.assertTrue(db.execute("SELECT 1 FROM audit WHERE resource_id=%s AND action='interpretation.held_review_skipped'",
                                       (identifier,)).fetchone())
            self.assertEqual(db.execute('SELECT settled_reason FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()['settled_reason'],
                             'held:' + budget.LOOP_REASON, 'held again, though the flip had cleared it')
            # Any path that queues a round goes through work(): an automatic recheck too (17:08, 2026-11-20).
            self.assertIsNone(engine.work(db, row, 'review_interpretation', packet, targets=[], cycle='image-review'))
            self.assertIsNone(engine.request_claim_recheck(db, identifier, [], 'RockSuite assembly found unresolved information',
                                                           'automatic-1', technical=True))
            self.assertEqual(db.execute('''SELECT count(*) n FROM units WHERE input->>'interpretationId'=%s AND receipt IS NULL''',
                                        (identifier,)).fetchone()['n'], 0, 'nothing queued by an automatic recheck')
            # A pass that moved it off complete and queued nothing is held again by the sweep's restore.
            db.execute("UPDATE interpretation_units SET state='verifying' WHERE id=%s", (identifier,))
            self.assertEqual(engine.restore_held(db), [identifier])
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()['state'], 'complete')
            # An explicit reopening releases it.
            reopened = engine.next_review(db, row, packet, graph, cycle='reopen:held:interpretation_review_loop')
            self.assertIsNotNone(reopened)
            # Leave no queued round for the next test's sweep.
            db.execute("UPDATE units SET receipt='{\"test\": \"closed\"}' WHERE id=%s", (reopened,))

    def test_a_persons_recheck_releases_a_held_root(self):
        identifier, _work, _packet, _graph = self.fresh()
        self.next_work(identifier)
        budget._swept.update(at=None, after=None)
        with patch.object(budget, 'LIFETIME_ROUNDS', 0), patch.object(budget, 'REOPEN_ROUNDS', 0), \
                patch('rockingest_engine.provider.invoke'):
            with connect() as db:
                self.assertEqual(budget.maintain_review_loops(db, clock=lambda: 0), [identifier])
        with connect() as db:
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()
            claims = [c['id'] for c in engine.graph_for(db, row).get('claims') or []][:1]
            self.assertTrue(claims, 'the fixture reading has a claim to recheck')
            queued = engine.request_claim_recheck(db, identifier, ['claim:' + claims[0]], 'This boulder is drawn on page 3.', 'person-1')
            self.assertIsNotNone(queued, 'a person asked: new work')
            self.assertIsNone(engine.held_marker(db, identifier), 'released, said as a reopening')
            db.execute("UPDATE units SET receipt='{\"test\": \"closed\"}' WHERE id=%s", (queued,))

    def test_a_settled_reading_never_publishes_what_its_identity_check_rejected(self):
        self.mode('settle'); self.addCleanup(self.mode, 'hold')
        identifier, _work, _packet, _graph = self.fresh()
        review = self.next_work(identifier)
        self.execute(str(review['id']), {'checks': [{'target': t, 'status': 'rejected' if t in ('entity:c', 'claim:grade3') else 'accepted',
            'reason': 'Checked against the original source.'} for t in review['input']['targets']],
            'findings': [{'target': 'entity:c', 'property': 'record', 'code': 'identity', 'evidence': ['t1'],
                          'reason': 'Another reading gives this rock a different key.', 'resolution': 'Use the compared key.'},
                         {'target': 'claim:grade3', 'property': 'value', 'code': 'unsupported_value', 'evidence': ['t1'],
                          'reason': 'The grade is printed as 6c+, not 6c.', 'resolution': 'Read the grade again.'}],
            'dispositions': []})
        self.loop_round(identifier)
        published = """SELECT f.* FROM facts f JOIN interpretation_publications p ON p.fact_id=f.id
            WHERE p.interpretation_id=%s AND p.target=%s AND f.ready AND NOT f.superseded AND NOT f.removed"""
        with connect() as db:
            self.assertEqual(db.execute(published, (identifier, 'entity:c')).fetchall(), [], 'guarded: never published')
            self.assertFalse(db.execute(published, (identifier, 'claim:grade3')).fetchall(),
                             'a claim of a withheld rock goes with it')
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()
            self.assertEqual(row['settled_reason'], budget.LOOP_REASON)
            from rockingest_engine.interpretation import findings
            self.assertIn('entity:c', {f['target'] for f in findings(db, identifier)}, 'it stays an open finding')

    def test_actual_graph_scope_scales_allowance_beyond_two_source_blocks(self):
        identifier, work, packet, _ = self.fresh(); self.spend(work, 16)
        deps = {'claim:'+str(i): str(i) for i in range(106)}
        self.assertIsNone(self.decision(identifier, packet, status=(deps, {})))
        with connect() as db:
            record = db.execute('SELECT * FROM interpretation_budgets WHERE interpretation_id=%s', (identifier,)).fetchone()
            self.assertEqual(record['initial_limit'], 36); self.assertEqual(record['target_count'], 106)
        # Later scope shrinkage does not undo a committed allowance.
        self.assertIsNone(self.decision(identifier, packet))

    def test_final_repair_keeps_independent_verification_after_sixteen_calls(self):
        identifier, work, packet, _ = self.fresh(); self.spend(work, 16)
        self.assertIsNotNone(self.decision(identifier, packet))
        review = self.next_work(identifier)
        self.assertIsNone(self.decision(identifier, packet, 'review_interpretation'))
        self.execute(review['id'], self.accepted(review))
        with connect() as db:
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()
            self.assertEqual(row['state'], 'complete')
            self.assertEqual(budget.used(db, row), 16)
            self.assertEqual(db.execute('SELECT count(*) n FROM decisions').fetchone()['n'], 0)

    def test_reserved_reviews_are_bounded_and_repairs_cannot_spend_them(self):
        identifier, work, packet, _ = self.fresh(); self.spend(work, 16)
        for count in range(4):
            self.assertIsNotNone(self.decision(identifier, packet))
            self.assertIsNone(self.decision(identifier, packet, 'review_interpretation'))
            self.spend(work, 1)
        self.assertEqual(self.decision(identifier, packet, 'review_interpretation')['budget'], 20)

    def test_progress_credits_survive_replay_and_stop_after_two_extensions(self):
        identifier, work, packet, _ = self.fresh()
        deps = {'claim:'+str(i): str(i) for i in range(8)}; checks = {}
        self.decision(identifier, packet, status=(deps, checks)); self.spend(work, 16)
        for index in range(2):
            checks['claim:'+str(index)] = 'accepted'; self.progress(identifier)
            self.assertIsNone(self.decision(identifier, packet, status=(deps, checks)))
            self.assertIsNone(self.decision(identifier, packet, status=(deps, checks)))
            with connect() as db:
                record = db.execute('SELECT * FROM interpretation_budgets WHERE interpretation_id=%s', (identifier,)).fetchone()
                self.assertEqual(record['extensions'], index+1)
            self.spend(work, 8)
        checks['claim:2'] = 'accepted'; self.progress(identifier)
        self.assertEqual(self.decision(identifier, packet, status=(deps, checks))['workBudget'], 32)
        self.assertIsNone(self.decision(identifier, packet, 'review_interpretation', (deps, checks)))
        self.spend(work, 4)
        self.assertIsNotNone(self.decision(identifier, packet, 'review_interpretation', (deps, checks)))

    def test_stagnant_recent_reviews_cannot_spend_old_progress_again(self):
        identifier, work, packet, _ = self.fresh(); deps = {'claim:a': 'one'}
        self.decision(identifier, packet, status=(deps, {})); self.spend(work, 16)
        self.progress(identifier)
        for _ in range(2): self.progress(identifier, advanced=False, verified=0)
        self.assertIsNotNone(self.decision(identifier, packet, status=(deps, {'claim:a': 'accepted'})))

    def test_regressions_do_not_earn_extra_calls(self):
        identifier, work, packet, _ = self.fresh(); deps = {'claim:a': 'one'}
        self.decision(identifier, packet, status=(deps, {})); self.spend(work, 16)
        self.progress(identifier, regressions=1)
        self.assertIsNotNone(self.decision(identifier, packet, status=(deps, {'claim:a': 'accepted'})))

    def test_reused_outputs_and_account_waits_do_not_consume_new_native_allowance(self):
        identifier, work, packet, _ = self.fresh(); self.spend(work, 1)
        self.spend(work, 20, reused=True); self.spend(work, 3, error='agent_credential_busy')
        with connect() as db:
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()
            self.assertEqual(budget.used(db, row), 1)

    def test_other_source_work_cannot_block_a_roots_available_native_budget(self):
        identifier, work, packet, _ = self.fresh()
        self.decision(identifier, packet)
        with connect() as owner:
            row = owner.execute('SELECT * FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()
            before = owner.execute('SELECT * FROM interpretation_budgets WHERE interpretation_id=%s', (identifier,)).fetchone()
            owner.execute('SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE', (row['version_id'],))
            with connect(statement_timeout_ms=150) as contender:
                self.assertIsNone(budget.exhausted(contender, row, packet, unit={'kind': 'review_interpretation'}))
            self.assertEqual(owner.execute('SELECT * FROM interpretation_budgets WHERE interpretation_id=%s', (identifier,)).fetchone(), before)
            self.assertEqual(budget.used(owner, row), 0)

    def test_other_source_work_cannot_bypass_an_exhausted_native_budget(self):
        identifier, work, packet, _ = self.fresh()
        self.spend(work, 20)
        expected = self.decision(identifier, packet, 'review_interpretation')
        self.assertIsNotNone(expected)
        with connect() as owner:
            row = owner.execute('SELECT * FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()
            owner.execute('SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE', (row['version_id'],))
            with connect(statement_timeout_ms=150) as contender:
                self.assertEqual(budget.exhausted(contender, row, packet, unit={'kind': 'review_interpretation'}), expected)
            self.assertEqual(budget.used(owner, row), 20)

    def test_interpretation_lock_contention_defers_without_spending_or_failing_native_work(self):
        from rockingest_engine.inference_admission import Deferred
        from rockingest_engine.recovery import execution_wait
        identifier, work, packet, _ = self.fresh()
        self.decision(identifier, packet)
        with connect() as owner:
            row = owner.execute('SELECT * FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()
            before = owner.execute('SELECT * FROM interpretation_budgets WHERE interpretation_id=%s', (identifier,)).fetchone()
            owner.execute('SELECT id FROM interpretation_units WHERE id=%s FOR UPDATE', (identifier,))
            with connect(statement_timeout_ms=150) as contender:
                try:
                    budget.exhausted(contender, row, packet, unit={'kind': 'review_interpretation'})
                except Exception as error:
                    self.assertIsInstance(error, Deferred, 'A root lock is a wait, not a database execution failure')
                    self.assertTrue(execution_wait(str(error)))
                else:
                    self.fail('A locked interpretation cannot admit a native call')
            after = owner.execute('SELECT * FROM interpretation_budgets WHERE interpretation_id=%s', (identifier,)).fetchone()
            self.assertEqual(after, before)
            self.assertEqual(budget.used(owner, row), 0)
        self.assertIsNone(self.decision(identifier, packet, 'review_interpretation'))

    def test_blocked_legacy_work_resumes_once_with_history_and_checks_retained(self):
        identifier, work, packet, _ = self.fresh(); self.spend(work, 16)
        review = self.next_work(identifier)
        with connect() as db:
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()
            block(db, row, review, 'interpretation_budget_exhausted', {'calls':16,'budget':16})
            old_receipt = db.execute('SELECT receipt FROM units WHERE id=%s', (review['id'],)).fetchone()['receipt']
            self.assertEqual(budget.recover(db, row['version_id']), [identifier])
            self.assertEqual(budget.recover(db, row['version_id']), [])
            after = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()
            self.assertIsNone(after['technical_blocker']); self.assertEqual(after['budget_from'], row['budget_from'])
            self.assertEqual(budget.used(db, after), 16)
            self.assertEqual(db.execute('SELECT receipt FROM units WHERE id=%s', (review['id'],)).fetchone()['receipt'], old_receipt)
        renewed = self.next_work(identifier); self.assertNotEqual(renewed['id'], review['id'])
        self.execute(renewed['id'], self.accepted(renewed))
        with connect() as db:self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()['state'],'complete')

    def test_failed_bounded_recovery_cannot_reopen_itself(self):
        identifier, work, packet, _ = self.fresh(); review = self.next_work(identifier); self.spend(work, 16)
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            block(db,row,review,'interpretation_budget_exhausted'); budget.recover(db,row['version_id'])
        renewed=self.next_work(identifier)
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            block(db,row,renewed,'interpretation_budget_exhausted')
            self.assertEqual(budget.recover(db,row['version_id']),[])

    def test_superseded_interpretation_is_not_revived_by_a_retained_budget_block(self):
        identifier,work,packet,_=self.fresh();review=self.next_work(identifier)
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            block(db,row,review,'interpretation_budget_exhausted')
            db.execute("UPDATE interpretation_units SET state='excluded' WHERE id=%s",(identifier,))
            self.assertEqual(budget.recover(db,row['version_id']),[])
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()['state'],'excluded')

    def test_blocked_source_status_does_not_claim_an_automatic_retry_is_scheduled(self):
        from rockingest_engine.views import overview
        identifier,work,packet,_=self.fresh();review=self.next_work(identifier)
        with connect() as db:
            row=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(identifier,)).fetchone()
            block(db,row,review,'interpretation_budget_exhausted')
            source=db.execute('SELECT source_id FROM versions WHERE id=%s',(row['version_id'],)).fetchone()['source_id']
            item=next(s for s in overview(db)['items'] if s['sourceId']==str(source))
            self.assertEqual(item['activity'],'Some source checks are blocked; other work may continue')
            issue=next(i for i in item['progress']['issues'] if i['code']=='interpretation_budget_exhausted')
            self.assertIsNone(issue['retryAt']);self.assertFalse(item['progress']['automatedComplete'])

    def test_epoch_survives_work_ids_but_explicit_feedback_can_create_new_work(self):
        identifier, work, packet, _ = self.fresh(); self.spend(work, 16)
        self.assertIsNotNone(self.decision(identifier, packet))
        with connect() as db:db.execute('UPDATE interpretation_units SET budget_from=clock_timestamp() WHERE id=%s',(identifier,))
        self.assertIsNone(self.decision(identifier, packet))
        with connect() as db:self.assertEqual(db.execute('SELECT count(*) n FROM interpretation_budgets WHERE interpretation_id=%s',(identifier,)).fetchone()['n'],2)

    def test_no_model_completion_can_run_even_after_spending_all_calls(self):
        identifier, work, packet, _ = self.fresh(); self.spend(work, 60)
        review = self.next_work(identifier); review['input']['targets'] = []
        with patch('rockingest_engine.provider.invoke',side_effect=AssertionError('no provider call')):
            result=engine.perform(review,{'configuration':{}})
        self.assertTrue(result['retainedCheckCompletion'])

    def test_graph_expansion_cannot_create_unbounded_budget(self):
        identifier, work, packet, _ = self.fresh()
        deps={'claim:'+str(i):str(i) for i in range(1000)}
        self.assertIsNone(self.decision(identifier, packet, status=(deps,{})))
        self.spend(work,44)
        self.assertIsNotNone(self.decision(identifier,packet,'review_interpretation',(deps,{})))
