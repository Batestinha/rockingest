"""Native receipt capacity and bounded followups; isolated synthetic sources."""
import json
import unittest
from unittest.mock import patch

from psycopg.types.json import Jsonb

import test_engine as fixtures
import test_interpretation_v2 as interpretations
from rockingest_engine import blobs, interpretation as engine, knowledge as k, review_batches as batches
from rockingest_engine.db import add_unit, canonical, connect, uid


class ReviewBatchTests(unittest.TestCase):
    def test_climb_dependencies_precede_optional_attributes_without_dropping_checks(self):
        graph = {'entities': [{'id':'rock','parentId':'sector'}, {'id':'sector','parentId':None},
                              {'id':'climb','parentId':'rock'}],
                 'claims': [{'id':'grade','field':'grade'}, {'id':'where','field':'location_description'},
                            {'id':'style','field':'discipline'}]}
        targets = ['claim:grade','coverage:source','entity:climb','entity:rock','entity:sector',
                   'claim:where','claim:style','feature:photo','feature:line']
        before = list(targets)
        ordered = batches.ordered_targets(graph, targets)
        self.assertEqual(ordered[:3], ['entity:sector','entity:rock','entity:climb'])
        self.assertLess(ordered.index('claim:where'), ordered.index('claim:grade'))
        self.assertLess(ordered.index('claim:style'), ordered.index('claim:grade'))
        self.assertLess(ordered.index('feature:line'), ordered.index('claim:grade'))
        self.assertLess(ordered.index('coverage:source'), ordered.index('claim:grade'))
        self.assertCountEqual(ordered, targets)
        self.assertEqual(targets, before)

    def test_successful_116_check_handoff_does_not_keep_stale_five_check_cap(self):
        self.assertEqual(batches.batch_size(19, 5, 116, 116, True), 19)

    def test_successful_small_receipts_grow_gradually(self):
        self.assertEqual(batches.batch_size(19, 5, 5, 5, True), 10)

    def test_incomplete_receipt_uses_observed_capacity(self):
        self.assertEqual(batches.batch_size(76, 5, 116, 40, True), 40)

    def test_no_progress_or_no_checks_reduces_the_batch(self):
        self.assertEqual(batches.batch_size(19, 8, 8, 0, False), 4)
        self.assertEqual(batches.batch_size(19, 8, 8, 0, True), 4)
        self.assertEqual(batches.batch_size(19, 1, 1, 0, False), 1)
        self.assertEqual(batches.batch_size(0, 8, 8, 8, True), 0)

    def test_only_one_consecutive_partial_followup_is_preferred(self):
        first = batches.followup({}, 'first', True, 10)
        second = batches.followup({'reviewFollowup': first}, 'second', True, 10)
        third = batches.followup({'reviewFollowup': second}, 'third', True, 10)
        self.assertTrue(first['preferred'])
        self.assertFalse(second['preferred'])
        self.assertTrue(third['preferred'])  # After its ordinary queue turn.
        self.assertFalse(batches.followup({}, 'failed', False, 0)['preferred'])

    def test_preference_requires_the_exact_successful_predecessor_and_recovery_lane(self):
        data = {'lane': 'recovery', 'reviewFollowup': batches.followup({}, 'previous', True, 4)}
        previous = {'kind': 'review_interpretation', 'outcome': 'completed', 'unit_id': 'previous'}
        self.assertTrue(batches.preferred_review(data, previous))
        self.assertFalse(batches.preferred_review(data, {**previous, 'unit_id': 'other'}))
        self.assertFalse(batches.preferred_review(data, {**previous, 'outcome': 'failed'}))
        self.assertFalse(batches.preferred_review({**data, 'lane': 'advance'}, previous))


class ReviewBatchPersistenceTests(unittest.TestCase):
    setUpClass = classmethod(lambda cls: fixtures.PersistenceTests.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: fixtures.PersistenceTests.tearDownClass.__func__(cls))
    fixture = interpretations.InterpretationPersistenceTests.fixture

    def setUp(self):
        with connect() as db:
            db.execute("INSERT INTO settings(id,configuration,paused) VALUES(1,'{}',true) ON CONFLICT(id) DO UPDATE SET paused=true,interpretation_recipe=NULL")

    def queued_remainder(self, db):
        identifier, original, packet, graph = self.fixture()
        root = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()
        revision = uid()
        db.execute('''INSERT INTO interpretation_revisions(id,interpretation_id,work_id,graph_blob,validation)
            VALUES(%s,%s,%s,%s,'[]')''', (revision, identifier, original, blobs.put(canonical(graph))))
        db.execute("UPDATE interpretation_units SET revision_id=%s,state='verifying',activated_at=now() WHERE id=%s", (revision, identifier))
        db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s", (original,))
        root = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()
        deps = k.dependencies(graph, packet)
        prior = engine.work(db, root, 'review_interpretation', packet, _prepared_handoff=packet,
                            targets=sorted(deps), checkBatchSize=1, cycle='initial')
        receipt = {'assessment': {'checks': [{'target': t, 'status': 'accepted', 'reason': 'Synthetic source check.'}
                                            for t in deps], 'findings': [], 'dispositions': []},
                   'progress': {'advanced': True, 'newlyVerified': len(deps)}}
        db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s', (Jsonb(receipt), prior))
        first = sorted(deps)[0]
        db.execute('''INSERT INTO interpretation_checks(interpretation_id,target,dependency_sha256,revision_id,work_id,status,evidence)
            VALUES(%s,%s,%s,%s,%s,'accepted','{}')''', (identifier, first, deps[first], revision, prior))
        remaining = sorted(set(deps) - {first})
        pending = engine.work(db, root, 'review_interpretation', packet, _prepared_handoff=packet,
                              targets=remaining[:1], checkBatchSize=1, findings=[], cycle=str(prior))
        return root, prior, pending, graph, packet, deps

    def test_forward_adoption_expands_only_unattempted_queue_and_preserves_authority(self):
        with connect() as db:
            root, prior, pending, graph, packet, deps = self.queued_remainder(db)
            before = db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s', (root['id'],)).fetchall()
            old_input = db.execute('SELECT input FROM units WHERE id=%s', (pending,)).fetchone()['input']
            self.assertEqual(batches.refresh(db, root['version_id']), 1)
            old = db.execute('SELECT * FROM units WHERE id=%s', (pending,)).fetchone()
            new = db.execute('SELECT * FROM units WHERE id=%s', (old['receipt']['replacedByReviewBatch'],)).fetchone()
            self.assertFalse(old['receipt']['acceptedCoverage'])
            self.assertEqual(old['input'], old_input)
            self.assertEqual(len(new['input']['targets']), len(deps) - 1)
            self.assertTrue(new['input']['reviewFollowup']['preferred'])
            self.assertEqual(new['input']['reviewFollowup']['afterWorkId'], str(prior))
            self.assertEqual(engine.graph_for(db, root), graph)
            self.assertEqual(db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s', (root['id'],)).fetchall(), before)
            self.assertEqual(db.execute('SELECT count(*) n FROM facts WHERE version_id=%s', (root['version_id'],)).fetchone()['n'], 0)
            self.assertEqual(batches.refresh(db, root['version_id']), 0)
            db.rollback()

    def test_new_review_checks_physical_identity_before_optional_grade(self):
        with connect() as db:
            root, _, _, graph, packet, deps = self.queued_remainder(db)
            before = db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s', (root['id'],)).fetchall()
            identifier = engine.work(db, root, 'review_interpretation', packet, _prepared_handoff=packet,
                                     targets=sorted(deps), cycle=uid())
            data = db.execute('SELECT input FROM units WHERE id=%s', (identifier,)).fetchone()['input']
            self.assertEqual(data['targets'][:2], ['entity:c','entity:3'])
            self.assertCountEqual(data['targets'], deps)
            self.assertEqual(engine.graph_for(db, root), graph)
            self.assertEqual(db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s', (root['id'],)).fetchall(), before)
            db.rollback()

    def test_admission_reorders_only_unpaid_unscoped_requests_without_granting_checks(self):
        for mode in ('unstarted','paid','plan'):
            with self.subTest(mode=mode), connect() as db:
                root, _, pending, graph, packet, deps = self.queued_remainder(db)
                original = db.execute('SELECT input FROM units WHERE id=%s', (pending,)).fetchone()['input']
                data = {**original, 'targets':sorted(deps), 'cycle':uid()}
                data.pop('reviewOrderingPolicy', None)
                if mode == 'plan':data.update(scope=sorted(deps), repairPlan=[])
                legacy = add_unit(db, root['version_id'], 'review_interpretation', uid(), data)
                if mode == 'paid':
                    db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,
                        settings_revision,reasoning_settings,prompt_sha256,state)
                        VALUES(%s,%s,0,'fixture',%s,'fixture','fixture',1,'{}',%s,'succeeded')''',
                               (uid(),legacy,uid(),'a'*64))
                before = db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s', (root['id'],)).fetchall()
                with patch.object(engine,'handoff_context',side_effect=lambda db,row,packet,**kw:packet):
                    replacements = engine.refresh_pending_handoffs(db, root['version_id'], legacy)
                saved = db.execute('SELECT * FROM units WHERE id=%s', (legacy,)).fetchone()
                self.assertEqual(saved['input'], data)
                if mode == 'unstarted':
                    replacement = db.execute('SELECT input FROM units WHERE id=%s', (replacements[str(legacy)],)).fetchone()['input']
                    self.assertEqual(replacement['targets'][:2], ['entity:c','entity:3'])
                    self.assertCountEqual(replacement['targets'], data['targets'])
                    self.assertFalse(saved['receipt']['acceptedCoverage'])
                else:
                    self.assertEqual(replacements, {})
                    self.assertIsNone(saved['receipt'])
                self.assertEqual(engine.graph_for(db, root), graph)
                self.assertEqual(db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s', (root['id'],)).fetchall(), before)
                self.assertEqual(db.execute('SELECT count(*) n FROM facts WHERE version_id=%s', (root['version_id'],)).fetchone()['n'], 0)
                db.rollback()

    def test_legacy_and_noncanonical_references_remain_outside_batch_adoption(self):
        with connect() as db:
            root, prior, pending, *_ = self.queued_remainder(db)

            def set_reference(units, field, value):
                db.execute('''UPDATE units SET input=jsonb_set(input, ARRAY[%s::text], %s)
                    WHERE id=ANY(%s::uuid[])''', (field, Jsonb(value), units))

            for field, original, units in (('cycle', str(prior), [pending]),
                                           ('rootId', str(root['id']), [prior, pending])):
                for value in (None, 'initial', original.replace('-', ''), '{' + original + '}',
                              original.upper(), original + '\n'):
                    if value == original:
                        continue
                    with self.subTest(field=field, value=value):
                        set_reference(units, field, value)
                        self.assertEqual(batches.refresh(db, root['version_id']), 0)
                set_reference(units, field, original)
            self.assertEqual(batches.refresh(db, root['version_id']), 1)
            db.rollback()

    def test_dispatched_attempted_and_executed_requests_are_not_rewritten(self):
        for mode in ('dispatched', 'attempted', 'executed', 'native_attempt'):
            with self.subTest(mode=mode), connect() as db:
                root, _, pending, *_ = self.queued_remainder(db)
                if mode == 'dispatched':
                    db.execute("UPDATE units SET workflow_id='already-owned' WHERE id=%s", (pending,))
                elif mode == 'attempted':
                    db.execute('UPDATE units SET attempt=1 WHERE id=%s', (pending,))
                elif mode == 'executed':
                    db.execute("INSERT INTO execution_spans(id,unit_id,version_id,attempt,stage) VALUES(%s,%s,%s,0,'verification')", (uid(), pending, root['version_id']))
                else:
                    db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,
                        settings_revision,reasoning_settings,prompt_sha256,state)
                        VALUES(%s,%s,0,'fixture',%s,'fixture','fixture',1,'{}',%s,'succeeded')''',
                               (uid(), pending, uid(), 'a' * 64))
                self.assertEqual(batches.refresh(db, root['version_id']), 0)
                self.assertIsNone(db.execute('SELECT receipt FROM units WHERE id=%s', (pending,)).fetchone()['receipt'])
                db.rollback()

    def test_semantic_findings_keep_the_existing_correction_path(self):
        with connect() as db:
            root, _, pending, *_ = self.queued_remainder(db)
            engine.save_findings(db, root, root['revision_id'],
                                 [k.finding('coverage:t1', 'record', 'missing_information', 'Synthetic omitted source content.')], 'semantic')
            self.assertEqual(batches.refresh(db, root['version_id']), 0)
            self.assertIsNone(db.execute('SELECT receipt FROM units WHERE id=%s', (pending,)).fetchone()['receipt'])
            db.rollback()

    def test_receipts_without_progress_do_not_acquire_a_preference(self):
        with connect() as db:
            root, prior, pending, *_ = self.queued_remainder(db)
            db.execute("UPDATE units SET receipt=jsonb_set(receipt,'{progress,advanced}','false') WHERE id=%s", (prior,))
            self.assertEqual(batches.refresh(db, root['version_id']), 0)
            self.assertIsNone(db.execute('SELECT receipt FROM units WHERE id=%s', (pending,)).fetchone()['receipt'])
            db.rollback()

    def test_changed_candidate_revision_does_not_reuse_an_old_native_capacity_turn(self):
        with connect() as db:
            root, _, pending, graph, *_ = self.queued_remainder(db)
            revision = uid()
            db.execute('''INSERT INTO interpretation_revisions(id,interpretation_id,parent_id,work_id,graph_blob,validation)
                VALUES(%s,%s,%s,%s,%s,'[]')''', (revision, root['id'], root['revision_id'], pending, blobs.put(canonical(graph))))
            db.execute('UPDATE interpretation_units SET revision_id=%s WHERE id=%s', (revision, root['id']))
            self.assertEqual(batches.refresh(db, root['version_id']), 0)
            self.assertIsNone(db.execute('SELECT receipt FROM units WHERE id=%s', (pending,)).fetchone()['receipt'])
            db.rollback()

    def test_partial_native_commit_learns_capacity_and_marks_its_bounded_followup(self):
        with connect() as db:
            root, prior, pending, _, packet, deps = self.queued_remainder(db)
            db.execute('DELETE FROM interpretation_checks WHERE interpretation_id=%s', (root['id'],))
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s", (pending,))
            db.execute('UPDATE units SET receipt=NULL,completed_at=NULL WHERE id=%s', (prior,))
            unit = db.execute('SELECT * FROM units WHERE id=%s', (prior,)).fetchone()
            version = db.execute('SELECT * FROM versions WHERE id=%s', (root['version_id'],)).fetchone()
            result = {'assessment': {'checks': [{'target': t, 'status': 'accepted', 'reason': 'Synthetic source check.'}
                                                for t in sorted(deps)[:2]], 'findings': [], 'dispositions': []}}
            with patch.object(engine, 'handoff_context', side_effect=lambda db, row, packet, **kw: packet):
                engine.commit(db, unit, version, result)
            next_unit = db.execute("SELECT * FROM units WHERE input->>'rootId'=%s AND receipt IS NULL AND id<>%s ORDER BY ordinal DESC LIMIT 1", (str(root['id']), prior)).fetchone()
            self.assertEqual(next_unit['input']['checkBatchSize'], 2)
            self.assertEqual(len(next_unit['input']['targets']), 2)
            self.assertTrue(next_unit['input']['reviewFollowup']['preferred'])
            self.assertEqual(len(engine.check_status(db, root, engine.graph_for(db, root), packet)[1]), 2)
            db.rollback()
