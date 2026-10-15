import copy
import unittest
from unittest.mock import patch

import jsonschema

from rockingest_engine import recovery, review_feedback, semantics, workflows
from rockingest_engine.db import add_unit, canonical, connect, uid
import test_engine
from test_recovery import constructed_page


ISSUE = 'Attribute the seasonal conditions to the named sectors, not only the area.'


class ReviewFeedbackTests(unittest.TestCase):
    def data(self):
        return review_feedback.carry({}, {'accepted': False, 'issues': [ISSUE]})

    def assessment(self, status='resolved', accepted=True, issues=None):
        return {'accepted': accepted, 'issues': issues or [], 'reviewedIssues': [{
            'id': self.data()['reviewObligations'][0]['id'], 'status': status,
            'reason': 'The target sentence is attributed to its named sector.'}]}

    def test_subdivision_retains_native_objections_and_exact_coverage(self):
        full = 'Sector A receives winter sunlight.\n'*70
        data = {**self.data(), 'text': full, 'candidateBlob': 'a'*64, 'repairRound': 3}
        original = copy.deepcopy(data)
        children = recovery.text_children(data, full)
        self.assertEqual(''.join(c['text'] for c in children), full)
        for child in children:
            self.assertEqual(child['reviewObligations'], data['reviewObligations'])
            self.assertNotIn('candidateBlob', child)
            grandchildren = recovery.text_children(child, full)
            self.assertEqual(len(grandchildren), 2)
            self.assertTrue(all(g['reviewObligations'] == data['reviewObligations'] for g in grandchildren))
        self.assertEqual(data, original)

    def test_child_reviewer_cannot_silently_accept_without_accounting_for_findings(self):
        unit = {'id': uid(), 'attempt': 0, 'input': {
            **self.data(), 'candidateBlob': 'a'*64, 'textScope': {'start': 0, 'end': 15}}}
        with patch('rockingest_engine.blobs.read', return_value=canonical({'entities': []})), patch(
                'rockingest_engine.provider.invoke', return_value={'output': {'accepted': True, 'issues': []}}):
            with self.assertRaises(jsonschema.ValidationError):
                semantics.review(unit, constructed_page(), {})

    def test_full_disposition_receipt_and_prior_findings_reach_native_review(self):
        unit = {'id': uid(), 'attempt': 0, 'input': {**self.data(), 'candidateBlob': 'a'*64}}
        result = {'output': self.assessment(), 'provider': {'fixture': True}}
        with patch('rockingest_engine.blobs.read', return_value=canonical({'entities': []})), patch(
                'rockingest_engine.provider.invoke', return_value=result) as invoke:
            self.assertEqual(semantics.review(unit, constructed_page(), {}), result)
        self.assertIn(ISSUE, invoke.call_args.args[1])
        self.assertEqual(invoke.call_args.args[2], semantics.FEEDBACK_REVIEW_SCHEMA)
        self.assertEqual(invoke.call_args.args[0], 'topo_verification')

    def test_missing_duplicate_unknown_and_empty_dispositions_are_rejected(self):
        valid = self.assessment()
        for entries in ([], valid['reviewedIssues']*2,
                        [{**valid['reviewedIssues'][0], 'id': 'unknown'}],
                        [{**valid['reviewedIssues'][0], 'reason': ' '} ]):
            with self.subTest(entries=entries), self.assertRaisesRegex(ValueError, 'obligations_incomplete'):
                review_feedback.validate(self.data(), {**valid, 'reviewedIssues': entries})

    def test_unresolved_finding_cannot_be_accepted_or_dropped_from_next_repair(self):
        for accepted, issues in ((True, [ISSUE]), (False, ['Something else'])):
            with self.subTest(accepted=accepted), self.assertRaisesRegex(ValueError, 'obligations_unresolved'):
                review_feedback.validate(self.data(), self.assessment('unresolved', accepted, issues))
        pending = review_feedback.carry(self.data(), self.assessment('unresolved', False, [ISSUE]))
        self.assertEqual(pending['reviewObligations'], self.data()['reviewObligations'])

    def test_resolved_and_sibling_findings_leave_pending_set_but_new_findings_remain(self):
        for status in ('resolved', 'not_applicable'):
            current = self.assessment(status, False, ['A newly discovered hazard is missing.'])
            next_data = review_feedback.carry(self.data(), current)
            self.assertEqual([o['issue'] for o in next_data['reviewObligations']], current['issues'])
            self.assertEqual(current['reviewedIssues'][0]['status'], status)

    def test_legacy_rejection_does_not_discard_inherited_findings(self):
        data = review_feedback.carry(self.data(), {'accepted': False, 'issues': ['A missing parent', ISSUE]})
        self.assertEqual([o['issue'] for o in data['reviewObligations']], [ISSUE, 'A missing parent'])


class ReviewFeedbackPersistenceTests(unittest.TestCase):
    setUpClass = classmethod(test_engine.PersistenceTests.setUpClass.__func__)
    tearDownClass = classmethod(test_engine.PersistenceTests.tearDownClass.__func__)
    source = test_engine.PersistenceTests.source
    ready_fact = test_engine.PersistenceTests.ready_fact

    def test_native_rejection_creates_children_with_feedback_and_no_ready_facts(self):
        source, fact = self.ready_fact()
        text = 'History: Early climbers approached by the old path.\n'*50
        with connect() as db:
            db.execute('UPDATE pages SET text=%s,web_evidence=NULL WHERE id=%s', (text, fact['page_id']))
            data = {'pageId': str(fact['page_id']), 'text': text, 'repairRound': 2}
            identifier = add_unit(db, fact['version_id'], 'verify', uid(), data)
            unit = db.execute('SELECT * FROM units WHERE id=%s', (identifier,)).fetchone()
            version = db.execute('SELECT * FROM versions WHERE id=%s', (fact['version_id'],)).fetchone()
            source_row = db.execute('SELECT * FROM sources WHERE id=%s', (version['source_id'],)).fetchone()
            result = {'assessment': {'accepted': False, 'issues': [ISSUE]}, 'responseBlob': 'a'*64}
            workflows.commit_result(db, unit, source_row, version, result)
            self.assertTrue(result['splitTextEvidence'])
            children = db.execute('SELECT * FROM units WHERE id=ANY(%s::uuid[])', (result['childUnits'],)).fetchall()
            self.assertEqual(len(children), 2)
            for child in children:
                self.assertEqual([o['issue'] for o in child['input']['reviewObligations']], [ISSUE])
                self.assertIsNone(child['receipt'])
                self.assertIsNone(db.execute('SELECT id FROM facts WHERE unit_id=%s', (child['id'],)).fetchone())
            self.assertIsNone(db.execute('SELECT complete_at FROM versions WHERE id=%s', (fact['version_id'],)).fetchone()['complete_at'])

    def test_intermediate_evidence_repair_keeps_pending_semantic_findings(self):
        source, fact = self.ready_fact()
        with connect() as db:
            data = review_feedback.carry({'pageId': str(fact['page_id'])}, {'accepted': False, 'issues': [ISSUE]})
            identifier = add_unit(db, fact['version_id'], 'correct', uid(), data)
            unit = db.execute('SELECT * FROM units WHERE id=%s', (identifier,)).fetchone()
            workflows.schedule_repair(db, unit, data, ['extraction_quote_not_in_evidence'])
            child = db.execute('SELECT * FROM units WHERE input_key=%s', ('repair:'+identifier,)).fetchone()
            self.assertEqual(child['input']['reviewObligations'], data['reviewObligations'])
            self.assertEqual(child['input']['issues'], ['extraction_quote_not_in_evidence'])
