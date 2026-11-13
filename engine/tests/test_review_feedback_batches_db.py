"""Identical per-fact objections share native work without sharing approvals."""
import unittest
import json
from unittest.mock import patch

from psycopg.types.json import Jsonb

from rockingest_engine import blobs, knowledge as k, interpretation as engine, review_feedback_batches
from rockingest_engine.db import add_unit, audit, connect, digest, stable_id, uid
from test_engine import ACTOR, PersistenceTests
from test_interpretation_v2 import InterpretationPersistenceTests


class FeedbackBatchTests(unittest.TestCase):
    setUpClass = classmethod(lambda cls: PersistenceTests.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: PersistenceTests.tearDownClass.__func__(cls))
    setUp = InterpretationPersistenceTests.setUp
    tearDown = InterpretationPersistenceTests.tearDown
    fixture = InterpretationPersistenceTests.fixture
    execute = InterpretationPersistenceTests.execute
    next_work = InterpretationPersistenceTests.next_work
    accepted = InterpretationPersistenceTests.accepted

    def disposition_review(self):
        identifier, work, packet, graph = self.fixture()
        self.execute(work, graph)
        review = self.next_work(identifier)
        self.execute(str(review['id']), self.accepted(review))
        with connect() as db:
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()
            source = db.execute('SELECT source_id FROM versions WHERE id=%s', (row['version_id'],)).fetchone()
            row = {**row, 'source_id': source['source_id'], 'work_id': work, 'page_id': packet['anchors'][0]['pageId']}
            request = self.request(db, row)
            feedback = self.feedback(db, row, request)
            engine.apply_feedback(db, row['version_id'])
        repair = self.next_work(identifier)
        delta = {'baseRevision': repair['input']['revisionId'],
                 **{'upsert' + key.title(): [] for key in k.COLLECTIONS},
                 **{'remove' + key.title(): [] for key in k.COLLECTIONS}}
        self.execute(str(repair['id']), delta)
        review = self.next_work(identifier)
        self.assertEqual(review['kind'], 'review_interpretation')
        self.assertEqual(review['input']['targets'], [])
        self.assertEqual(len(review['input']['findings']), 1)
        self.assertEqual(review['input']['findings'][0]['target'], 'graph')
        return row, feedback, review

    def test_unchanged_repair_still_gets_independent_feedback_disposition(self):
        row, feedback, review = self.disposition_review()
        with connect() as db:
            before = db.execute('SELECT * FROM decisions WHERE request_id IS NOT NULL AND fact_id=ANY(SELECT jsonb_array_elements_text(targets)::uuid FROM feedback WHERE id=%s)', (feedback,)).fetchall()
        finding = review['input']['findings'][0]
        result = self.execute(str(review['id']), self.accepted(review, [{'id': finding['id'], 'status': 'not_applicable',
            'reason': 'The original current candidate does not contain the obsolete subject.'}]))
        self.assertIn('assessment', result, 'An open finding is not empty review work')
        with connect() as db:
            engine.apply_feedback(db, row['version_id'])
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s', (row['id'],)).fetchone()['state'], 'complete')
            self.assertEqual(db.execute('SELECT state FROM feedback WHERE id=%s', (feedback,)).fetchone()['state'], 'ready_for_review')
            self.assertEqual(engine.findings(db, row['id']), [])
            self.assertEqual(db.execute('SELECT * FROM decisions WHERE request_id IS NOT NULL AND fact_id=ANY(SELECT jsonb_array_elements_text(targets)::uuid FROM feedback WHERE id=%s)', (feedback,)).fetchall(), before)
        self.assertIsNone(self.next_work(str(row['id'])))

    def test_unresolved_disposition_keeps_feedback_open(self):
        row, feedback, review = self.disposition_review()
        finding = review['input']['findings'][0]
        result = self.execute(str(review['id']), self.accepted(review, [{'id': finding['id'], 'status': 'unresolved',
            'reason': 'The current candidate still needs correction against the original.'}]))
        self.assertIn('assessment', result)
        with connect() as db:
            engine.apply_feedback(db, row['version_id'])
            self.assertEqual(db.execute('SELECT state FROM feedback WHERE id=%s', (feedback,)).fetchone()['state'], 'processing')
            self.assertEqual(len(engine.findings(db, row['id'])), 1)
        self.assertEqual(self.next_work(str(row['id']))['kind'], 'repair_interpretation')

    def test_no_findings_and_no_checks_keeps_the_no_call_fast_path(self):
        row = self.root()
        with connect() as db:
            packet = json.loads(blobs.read(row['evidence_blob']))
            identifier = engine.work(db, row, 'review_interpretation', packet, targets=[], findings=[])
            unit = db.execute('SELECT * FROM units WHERE id=%s', (identifier,)).fetchone()
        with patch('rockingest_engine.provider.invoke', side_effect=AssertionError('Empty review must not call a provider')):
            self.assertEqual(engine.perform(unit, {'configuration': {}}), {'retainedCheckCompletion': True})

    def root(self):
        identifier, work, packet, graph = self.fixture()
        self.execute(work, graph)
        with connect() as db:
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (identifier,)).fetchone()
            source = db.execute('SELECT source_id FROM versions WHERE id=%s', (row['version_id'],)).fetchone()
            self.finish(db, row)
        return {**row, 'source_id': source['source_id'], 'work_id': work, 'page_id': packet['anchors'][0]['pageId']}

    def finish(self, db, row):
        db.execute("""UPDATE units SET receipt='{}',completed_at=now()
            WHERE input->>'interpretationId'=%s AND receipt IS NULL""", (str(row['id']),))
        db.execute("UPDATE interpretation_units SET state='complete',completed_at=now() WHERE id=%s", (row['id'],))

    def request(self, db, row, actor=ACTOR):
        identifier = uid()
        db.execute("""INSERT INTO decision_requests(id,source_id,actor_id,input_sha256,input,state)
            VALUES(%s,%s,%s,%s,'{}','committed')""", (identifier, row['source_id'], actor, 'c' * 64))
        return identifier

    def feedback(self, db, row, request=None, *, prompt='Do not restore the obsolete subject.', actor=ACTOR, target=None):
        fact = uid()
        fingerprint = digest(fact)
        db.execute("""INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,
            field,value,citation,fact_sha256,evidence_sha256,ready)
            VALUES(%s,%s,%s,%s,%s,'route','Old route','grade_system','"FRENCH"','{}',%s,%s,true)""",
            (fact, row['version_id'], row['page_id'], row['work_id'], uid(), fingerprint, 'b' * 64))
        identifier = stable_id(request, fact, 'feedback') if request else uid()
        if request:
            db.execute("""INSERT INTO decisions(id,request_id,fact_id,actor_id,decision,fact_sha256,evidence_sha256,value,note)
                VALUES(%s,%s,%s,%s,'rejected',%s,%s,'"FRENCH"',%s)""",
                (stable_id(request, fact), request, fact, actor, fingerprint, 'b' * 64, prompt))
        db.execute('INSERT INTO feedback(id,version_id,actor_id,prompt,targets) VALUES(%s,%s,%s,%s,%s)',
                   (identifier, row['version_id'], actor, prompt, Jsonb([fact])))
        if target:
            db.execute('''INSERT INTO interpretation_publications(interpretation_id,target,dependency_sha256,fact_id,revision_id)
                VALUES(%s,%s,%s,%s,%s)''', (row['id'], target, 'd' * 64, fact, row['revision_id']))
        return identifier

    def pending(self, db, row):
        return db.execute("SELECT * FROM feedback WHERE version_id=%s AND state='processing' ORDER BY created_at,id",
                          (row['version_id'],)).fetchall()

    def repairs(self, db, row):
        return db.execute("""SELECT * FROM units WHERE version_id=%s AND input ? 'feedbackId' ORDER BY ordinal""",
                          (row['version_id'],)).fetchall()

    def bindings(self, db, identifier):
        return db.execute("SELECT * FROM audit WHERE action='interpretation.feedback_bound' AND resource_id=%s ORDER BY id",
                          (identifier,)).fetchall()

    def test_one_request_rereads_once_and_keeps_every_receipt_and_decision(self):
        row = self.root()
        with connect() as db:
            request = self.request(db, row)
            identifiers = [self.feedback(db, row, request) for _ in range(3)]
            before = db.execute('SELECT * FROM decisions WHERE request_id=%s ORDER BY id', (request,)).fetchall()
            original_request = db.execute('SELECT * FROM decision_requests WHERE id=%s', (request,)).fetchone()
            engine.apply_feedback(db, row['version_id'])
            repairs = self.repairs(db, row)
            self.assertEqual(len(repairs), 1)
            self.assertEqual(set(repairs[0]['input']['feedbackIds']), set(identifiers))
            self.assertEqual([f['target'] for f in engine.findings(db, row['id'])], ['graph'])
            for identifier in identifiers:
                bindings = self.bindings(db, identifier)
                self.assertEqual(len(bindings), 1)
                self.assertEqual(bindings[0]['details']['workId'], str(repairs[0]['id']))
                self.assertEqual(bindings[0]['details']['feedbackCount'], 3)
            self.assertEqual(len(self.pending(db, row)), 3, 'Binding is not completion or human approval')
            engine.apply_feedback(db, row['version_id'])
            self.assertEqual(self.repairs(db, row), repairs, 'A running reread keeps its exact input')
            self.finish(db, row)
            engine.apply_feedback(db, row['version_id'])
            self.assertEqual(self.pending(db, row), [])
            self.assertEqual(len(self.repairs(db, row)), 1)
            self.assertEqual(db.execute('SELECT * FROM decisions WHERE request_id=%s ORDER BY id', (request,)).fetchall(), before)
            self.assertEqual(db.execute('SELECT * FROM decision_requests WHERE id=%s', (request,)).fetchone(), original_request)
            self.assertEqual(db.execute('SELECT count(*) n FROM deliveries WHERE version_id=%s', (row['version_id'],)).fetchone()['n'], 0)

    def assert_separate(self, kind):
        row = self.root()
        with connect() as db:
            request = None if kind == 'standalone' else self.request(db, row)
            first = self.feedback(db, row, request)
            second_request = self.request(db, row) if kind == 'request' else request
            second = self.feedback(db, row, second_request, prompt='Read the printed grade again.' if kind == 'prompt' else 'Do not restore the obsolete subject.')
            self.assertEqual(len(review_feedback_batches.batches(db, row['version_id'], self.pending(db, row))), 2)
            engine.apply_feedback(db, row['version_id'])
            self.assertEqual(len(self.repairs(db, row)), 1)
            self.assertEqual(sum(bool(self.bindings(db, i)) for i in (first, second)), 1)
            self.finish(db, row)
            engine.apply_feedback(db, row['version_id'])
            self.assertEqual(len(self.repairs(db, row)), 2, 'Separate requests still get separate native work')

    def test_same_text_in_different_requests_stays_separate(self):
        self.assert_separate('request')

    def test_different_instructions_in_one_request_stay_separate(self):
        self.assert_separate('prompt')

    def test_standalone_feedback_does_not_gain_a_batch_from_matching_text(self):
        self.assert_separate('standalone')

    def test_graph_and_published_targets_all_reach_the_native_reread(self):
        row = self.root()
        with connect() as db:
            request = self.request(db, row)
            graph = self.feedback(db, row, request)
            claim = self.feedback(db, row, request, target='claim:grade3')
            entity = self.feedback(db, row, request, target='entity:3')
            engine.apply_feedback(db, row['version_id'])
            self.assertEqual(len(self.repairs(db, row)), 1)
            self.assertEqual({f['target'] for f in engine.findings(db, row['id'])}, {'graph', 'claim:grade3', 'entity:3'})
            for identifier, target in [(graph, 'graph'), (claim, 'claim:grade3'), (entity, 'entity:3')]:
                self.assertEqual(self.bindings(db, identifier)[0]['details']['targets'], [target])

    def test_different_reading_sets_do_not_join_or_block_an_independent_group(self):
        row = self.root()
        with connect() as db:
            request = self.request(db, row)
            narrow = self.feedback(db, row, request, target='claim:grade3')
            broad = self.feedback(db, row, request)
            # A legacy fact without native producer provenance still needs the
            # page fallback; newer derivatives retain their exact producer.
            db.execute('''UPDATE facts SET unit_id=(SELECT unit_id FROM pages WHERE id=%s)
                WHERE id=(SELECT targets->>0 FROM feedback WHERE id=%s)::uuid''', (row['page_id'], broad))
            extra = uid()
            db.execute('''INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal)
                VALUES(%s,%s,'extra',%s,%s,2)''', (extra, row['version_id'], row['evidence_blob'], Jsonb([row['page_id']])))
            self.assertEqual(len(review_feedback_batches.batches(db, row['version_id'], self.pending(db, row))), 2)
            engine.apply_feedback(db, row['version_id'])
            self.assertEqual(len(self.repairs(db, row)), 1)
            self.assertEqual(len(self.bindings(db, narrow)), 1)
            self.assertEqual(self.bindings(db, broad), [], 'Every affected reading must be ready before binding')

    def test_derived_fact_uses_its_producer_without_reopening_other_page_readings(self):
        row = self.root()
        with connect() as db:
            request = self.request(db, row)
            first, second = [self.feedback(db, row, request) for _ in range(2)]
            unrelated = uid()
            db.execute('''INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal)
                VALUES(%s,%s,'unrelated-context',%s,%s,2)''',
                (unrelated, row['version_id'], row['evidence_blob'], Jsonb([row['page_id']])))
            batches = review_feedback_batches.batches(db, row['version_id'], self.pending(db, row))
            self.assertEqual(len(batches), 1)
            self.assertEqual([r['id'] for r in batches[0]['affected']], [row['id']])
            engine.apply_feedback(db, row['version_id'])
            self.assertEqual(len(self.repairs(db, row)), 1)
            self.assertEqual(set(self.repairs(db, row)[0]['input']['feedbackIds']), {first, second})
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s', (unrelated,)).fetchone()['state'], 'pending')

    def test_excluded_producer_is_acknowledged_without_recreating_its_candidate(self):
        row = self.root()
        with connect() as db:
            request = self.request(db, row)
            identifier = self.feedback(db, row, request)
            before = db.execute('SELECT * FROM decisions WHERE request_id=%s', (request,)).fetchall()
            db.execute("UPDATE interpretation_units SET state='excluded' WHERE id=%s", (row['id'],))
            engine.apply_feedback(db, row['version_id'])
            bindings = self.bindings(db, identifier)
            self.assertEqual(len(bindings), 1)
            self.assertTrue(bindings[0]['details']['excludedReading'])
            self.assertIsNone(bindings[0]['details']['workId'])
            self.assertEqual(self.repairs(db, row), [])
            self.assertEqual(engine.findings(db, row['id']), [])
            engine.apply_feedback(db, row['version_id'])
            state = db.execute('SELECT state,summary FROM feedback WHERE id=%s', (identifier,)).fetchone()
            self.assertEqual(state['state'], 'ready_for_review')
            self.assertIn('excluded readings remain excluded', state['summary'])
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s', (row['id'],)).fetchone()['state'], 'excluded')
            self.assertEqual(db.execute('SELECT * FROM decisions WHERE request_id=%s', (request,)).fetchall(), before)
            self.assertEqual(self.bindings(db, identifier), bindings)

    def test_existing_binding_can_finish_when_its_native_reading_was_excluded(self):
        row = self.root()
        with connect() as db:
            identifier = self.feedback(db, row)
            audit(db, ACTOR, 'interpretation.feedback_bound', identifier, {'interpretationId': str(row['id']), 'targets': ['graph']})
            before = self.bindings(db, identifier)
            db.execute("UPDATE interpretation_units SET state='excluded' WHERE id=%s", (row['id'],))
            engine.apply_feedback(db, row['version_id'])
            self.assertEqual(db.execute('SELECT state FROM feedback WHERE id=%s', (identifier,)).fetchone()['state'], 'ready_for_review')
            self.assertEqual(self.bindings(db, identifier), before)
            self.assertEqual(self.repairs(db, row), [])

    def test_foreign_producer_reading_does_not_override_same_version_page_scope(self):
        row, foreign = self.root(), self.root()
        with connect() as db:
            identifier = self.feedback(db, row)
            # A malformed producer reference must not target another source.
            db.execute("UPDATE units SET input=input||%s WHERE id=%s",
                       (Jsonb({'interpretationId': str(foreign['id'])}), row['work_id']))
            batch = review_feedback_batches.batches(db, row['version_id'], self.pending(db, row))[0]
            self.assertEqual([r['id'] for r in batch['affected']], [row['id']])

    def test_excluded_binding_still_waits_for_unfinished_native_work(self):
        row = self.root()
        with connect() as db:
            identifier = self.feedback(db, row)
            audit(db, ACTOR, 'interpretation.feedback_bound', identifier, {'interpretationId': str(row['id']), 'targets': ['graph']})
            work = add_unit(db, row['version_id'], 'repair_interpretation', 'retained-running-feedback',
                            {'interpretationId': str(row['id']), 'feedbackId': identifier})
            db.execute("UPDATE interpretation_units SET state='excluded' WHERE id=%s", (row['id'],))
            engine.apply_feedback(db, row['version_id'])
            self.assertEqual(db.execute('SELECT state FROM feedback WHERE id=%s', (identifier,)).fetchone()['state'], 'processing')
            self.assertIsNone(db.execute('SELECT receipt FROM units WHERE id=%s', (work,)).fetchone()['receipt'])

    def test_already_bound_and_running_feedback_is_never_expanded(self):
        row = self.root()
        with connect() as db:
            request = self.request(db, row)
            first, second, third = [self.feedback(db, row, request) for _ in range(3)]
            work = add_unit(db, row['version_id'], 'repair_interpretation', 'legacy-feedback',
                            {'interpretationId': str(row['id']), 'feedbackId': first, 'instructions': 'original retained input'})
            audit(db, ACTOR, 'interpretation.feedback_bound', first, {'interpretationId': str(row['id']), 'targets': ['graph']})
            db.execute("UPDATE interpretation_units SET state='repairing' WHERE id=%s", (row['id'],))
            before_work = db.execute('SELECT * FROM units WHERE id=%s', (work,)).fetchone()
            before_binding = self.bindings(db, first)
            engine.apply_feedback(db, row['version_id'])
            self.assertEqual(self.repairs(db, row), [before_work])
            self.assertEqual(self.bindings(db, second), [])
            self.finish(db, row)
            engine.apply_feedback(db, row['version_id'])
            self.assertEqual(self.bindings(db, first), before_binding)
            repairs = self.repairs(db, row)
            self.assertEqual(len(repairs), 2)
            self.assertEqual(set(repairs[1]['input']['feedbackIds']), {second, third})
            self.assertEqual(repairs[0]['input'], before_work['input'])

    def test_mismatched_actor_cannot_join_a_decision_request(self):
        row = self.root()
        with connect() as db:
            request = self.request(db, row)
            self.feedback(db, row, request)
            changed = self.feedback(db, row, request)
            db.execute('UPDATE feedback SET actor_id=%s WHERE id=%s', (uid(), changed))
            self.assertEqual(len(review_feedback_batches.batches(db, row['version_id'], self.pending(db, row))), 2)


if __name__ == '__main__':
    unittest.main()
