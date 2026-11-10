"""An approved fact may receive new correction feedback, never a forged approval."""
import copy
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from rockingest_engine import review
from rockingest_engine.db import connect, uid
import test_engine as fixtures
from test_engine import ACTOR
import test_reviewed_delivery as revision_fixtures


class ReviewAmendments(unittest.TestCase):
    setUpClass = classmethod(lambda cls: fixtures.PersistenceTests.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: fixtures.PersistenceTests.tearDownClass.__func__(cls))
    fixture = revision_fixtures.RevisionTests.fixture
    candidate = revision_fixtures.RevisionTests.candidate
    prepare = revision_fixtures.RevisionTests.prepare
    commit = revision_fixtures.RevisionTests.commit

    def approved(self):
        fixture = self.fixture()
        fact = self.candidate(fixture)
        prepared, authorization = self.prepare(fixture, fact)
        self.commit(fixture, prepared, authorization)
        return fixture, fact, prepared, authorization

    def body(self, fixture, fact, decision='corrected'):
        value = copy.deepcopy(fact['value'])
        value['raw']['uncertaintyMetres'] = 50
        return {'requestId': uid(), 'runId': fixture['version'], 'decisions': [{
            'subjectKey': fact['subject_key'], 'field': fact['field'],
            'factSha256': fact['fact_sha256'], 'evidenceSha256': fact['evidence_sha256'],
            'decision': decision, 'value': value, 'note': 'SYNTHETIC reviewer correction: recheck the source.'}]}

    def test_correction_preserves_approved_fact_receipt_and_history(self):
        fixture, fact, approved, authorization = self.approved()
        body = self.body(fixture, fact)
        with connect() as db:
            original = db.execute('SELECT * FROM decisions WHERE request_id=%s', (approved['id'],)).fetchone()
            delivery = db.execute('SELECT * FROM deliveries WHERE id=%s', (approved['id'],)).fetchone()
            prepared = review.prepare(db, ACTOR, fixture['source'], body)
            self.assertIsNone(prepared['payload'])
            self.assertIsNone(prepared['payloadSha256'])
        with patch('rockingest_engine.review.schedule_next'), patch('rockingest_engine.interpretation.enabled', return_value=False):
            with connect() as db:
                receipt = review.commit(db, ACTOR, fixture['source'], prepared['id'], None)
                self.assertEqual(review.commit(db, ACTOR, fixture['source'], prepared['id'], None), receipt)
        with connect() as db:
            self.assertEqual(db.execute('SELECT * FROM facts WHERE id=%s', (fact['id'],)).fetchone(), fact)
            self.assertEqual(db.execute('SELECT * FROM decisions WHERE id=%s', (original['id'],)).fetchone(), original)
            self.assertEqual(db.execute('SELECT * FROM deliveries WHERE id=%s', (approved['id'],)).fetchone(), delivery)
            amendment = db.execute('SELECT * FROM decisions WHERE request_id=%s', (prepared['id'],)).fetchone()
            self.assertEqual(amendment['decision'], 'corrected')
            self.assertEqual(amendment['value'], body['decisions'][0]['value'])
            self.assertEqual(receipt['deliveryIds'], [])
            self.assertEqual(db.execute("SELECT count(*) n FROM units WHERE version_id=%s AND kind='correct'", (fact['version_id'],)).fetchone()['n'], 1)
            proof = review.proof(db, {'idempotencyKey': approved['id'], 'payloadSha256': approved['payloadSha256'],
                                      'authorizationId': authorization['id']})
            self.assertEqual(proof['approvingUserId'], ACTOR)
            self.assertEqual(proof['factCount'], 1)

    def test_duplicate_approval_and_rejection_still_require_revocation(self):
        fixture, fact, _, _ = self.approved()
        for decision in ('approved', 'rejected'):
            with self.subTest(decision=decision), self.assertRaises(HTTPException) as raised:
                with connect() as db:
                    review.prepare(db, ACTOR, fixture['source'], self.body(fixture, fact, decision))
            self.assertEqual(raised.exception.detail['error'], 'fact_already_approved')

    def test_correction_does_not_reopen_a_still_approved_fact(self):
        fixture, fact, _, _ = self.approved()
        with connect() as db:
            amendment = review.prepare(db, ACTOR, fixture['source'], self.body(fixture, fact))
        with patch('rockingest_engine.review.schedule_next'), patch('rockingest_engine.interpretation.enabled', return_value=False):
            with connect() as db:
                review.commit(db, ACTOR, fixture['source'], amendment['id'], None)
        for decision in ('approved', 'rejected'):
            with self.subTest(decision=decision), self.assertRaises(HTTPException) as raised:
                with connect() as db:
                    review.prepare(db, ACTOR, fixture['source'], self.body(fixture, fact, decision))
            self.assertEqual(raised.exception.detail['error'], 'fact_already_approved')

    def test_a_concurrent_decision_invalidates_a_prepared_correction(self):
        fixture, fact, _, _ = self.approved()
        with connect() as db:
            first = review.prepare(db, ACTOR, fixture['source'], self.body(fixture, fact))
            second = review.prepare(db, ACTOR, fixture['source'], self.body(fixture, fact))
        with patch('rockingest_engine.review.schedule_next'), patch('rockingest_engine.interpretation.enabled', return_value=False):
            with connect() as db:
                review.commit(db, ACTOR, fixture['source'], first['id'], None)
            with self.assertRaises(HTTPException) as raised:
                with connect() as db:
                    review.commit(db, ACTOR, fixture['source'], second['id'], None)
            self.assertEqual(raised.exception.detail['error'], 'review_decision_changed')
        with connect() as db:
            self.assertIsNone(db.execute('SELECT 1 FROM decisions WHERE request_id=%s', (second['id'],)).fetchone())
