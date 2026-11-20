"""Human review of climb import proposals (user decision 2026-11-19); isolated PostgreSQL only."""
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from rockingest_engine import auto_publish, climb_assembly as assembly, climb_assessment as assessment
from rockingest_engine import climb_proposal_review as decisions, climb_proposals as proposals, climb_work as work
from rockingest_engine import fact_revisions, review
from rockingest_engine.db import connect, digest, stable_id, uid
import test_climb_delivery as delivery  # a module, so its TestCase is not collected again here
from test_engine import ACTOR


class ProposalReviewTests(unittest.TestCase):
    # The delivery fixtures, without running every delivery test again in this module.
    fixture = delivery.ClimbDeliveryTests.fixture
    add_fact = delivery.ClimbDeliveryTests.add_fact
    receive_pending_partial = delivery.ClimbDeliveryTests.receive_pending_partial

    @classmethod
    def setUpClass(cls):
        delivery.ClimbDeliveryTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        delivery.ClimbDeliveryTests.tearDownClass.__func__(cls)

    def setUp(self):
        self.addCleanup(self.switch, False)

    def switch(self, on):
        with connect() as db:
            db.execute('UPDATE settings SET proposal_review=%s WHERE id=1', (on,))

    def open_fact(self, f, field, value, observation=None):
        """A ready reading no person or automatic review has decided."""
        citation = {'sourceDocumentId': f['version'], 'pageId': f['page'], 'pageNumber': 1, 'sourceText': 'Synthetic open reading',
                    'imageUrl': None, 'locator': {}, 'evidenceSha256': f['sha']}
        with connect() as db:
            fact_id = uid()
            db.execute('''INSERT INTO facts(id,version_id,page_id,unit_id,subject_key,subject_kind,subject_name,field,value,citation,
                fact_sha256,evidence_sha256,ready,recipe) VALUES(%s,%s,%s,%s,%s,%s,'Synthetic climb',%s,%s,%s,%s,%s,true,'synthetic')''',
                       (fact_id, f['version'], f['page'], f['unit'], f['subject'], f.get('subject_kind', 'problem'), field, Jsonb(value),
                        Jsonb(citation), digest(fact_id), f['sha']))
            observation = observation or fact_revisions.observation_id(db, f['source'], f['subject'], field + ':' + fact_id)
            fact_revisions.materialize(db, db.execute('SELECT * FROM facts WHERE id=%s', (fact_id,)).fetchone(),
                                       subject_id=f['subject'], observation=observation)
            return db.execute('SELECT * FROM facts WHERE id=%s', (fact_id,)).fetchone()

    def test_a_climbs_readers_scope_by_its_subjects_exactly_as_the_whole_read_filtered(self):
        """2026-11-20: the readers find a climb's facts from its subjects' bindings instead of every fact of the source.
        A subject read is the whole read restricted to those subjects; a string that is not a subject's exact id
        (upper case, not an id) matches nothing, as the text comparison it replaces did."""
        f = self.fixture(); other = self.fixture(f)
        self.open_fact(f, 'grade', {'system': 'font', 'value': '6A'})
        self.open_fact(other, 'grade', {'system': 'font', 'value': '7A'})
        def ids(rows): return sorted((str(r['revision_id']), r['payload']['sourceSubjectId']) for r in rows)
        with connect() as db:
            for reader in (assembly.approved_rows, proposals.proposed_rows, proposals.review_rows):
                everything = ids(reader(db, f['version'], None))
                for subjects in ([f['subject']], [f['subject'], other['subject']], [other['subject']]):
                    self.assertEqual(ids(reader(db, f['version'], subjects)), [r for r in everything if r[1] in subjects],
                                     (reader.__name__, subjects))
                    self.assertTrue(ids(reader(db, f['version'], subjects)) or reader is assembly.approved_rows)
                for subjects in ([f['subject'].upper()], ['not-a-subject'], []):
                    self.assertEqual(reader(db, f['version'], subjects), [], (reader.__name__, subjects))
            self.assertEqual(assembly.subject_scope([f['subject'].upper(), 'x', f['subject']])[1], [f['subject']])
            # The approved read keeps removed facts: migration 065's index serves its subject scope.
            self.assertEqual(db.execute("SELECT pg_get_indexdef(indexrelid) d FROM pg_index WHERE indexrelid='facts_subject_current'::regclass").fetchone()['d'],
                             'CREATE INDEX facts_subject_current ON public.facts USING btree (subject_key) WHERE (NOT superseded)')
            # Migration 066: the two other indexes built live on 2026-11-20, exactly as there.
            for name, definition in (('decisions_request_created', 'CREATE INDEX decisions_request_created ON public.decisions USING btree (request_id) INCLUDE (created_at)'),
                                     ('decision_requests_human', "CREATE INDEX decision_requests_human ON public.decision_requests USING btree (id) WHERE (NOT (input ? 'system'::text))")):
                self.assertEqual(db.execute('SELECT pg_get_indexdef(%s::regclass) d', (name,)).fetchone()['d'], definition)
            self.assertIsNone(assembly.subject_scope(None)[1])

    def build(self, f, mode):
        """The climb as complete() assembles it under proposal review, ready to persist."""
        with connect() as db:
            rows = proposals.review_rows(db, f['version'])
            # complete() re-checks these by id under the version lock; a different selection
            # there would make every completion see changed inputs and never finish.
            for subjects in (None, [f['subject']]):
                full = proposals.review_rows(db, f['version'], subjects)
                light = proposals.review_rows(db, f['version'], subjects, revision_ids=True)
                self.assertEqual(sorted(str(r['revision_id']) for r in light), sorted(str(r['revision_id']) for r in full))
            version = db.execute('SELECT * FROM versions WHERE id=%s', (f['version'],)).fetchone()
        owner = {'sourceId': f['source'], 'records': [], 'boundaryRecords': [], 'aliases': [], 'heads': [], 'imports': []}
        raw = [{'sequence': i + 1, 'receivedAt': r['created_at'].isoformat(), 'fact': {**r['payload'], 'approval': {'kind': 'fact_decision'}}}
               for i, r in enumerate(rows)]
        candidates = assembly.compiler('assemble', {'sourceId': f['source'], 'rows': raw, 'snapshot': owner,
            'settledSubjectIds': sorted({r['payload']['sourceSubjectId'] for r in rows}), 'pendingMediaSubjects': [], 'photos': []})
        candidate = next(c for c in candidates if c['subjectId'] == f['subject'])
        candidate['evidenceRevisionIds'] = sorted(str(r['revision_id']) for r in rows
                                                  if r['payload']['sourceSubjectId'] in candidate['dependencies'])
        candidate['mediaSha256'] = fact_revisions.wire_digest([])
        candidate['proposalMode'] = mode
        with connect() as db:
            proposals.mark(candidate, rows, db, f['version'])
        return version, rows, owner, candidate

    def omissions(self, f, elements):
        """The same independent absence checks each time, as retained receipts are."""
        return [{'element': element, 'reason': 'Synthetic independently verified absence', 'sourceDocumentId': f['version'],
                 'sourceSha256': f['sha'], 'assessmentId': stable_id(f['version'], 'absence', element), 'evidenceSha256': f['sha']}
                for element in elements]

    def seal(self, db, f, owner, outbox):
        """The owner's seal request, with the climb's retained absence checks."""
        with patch.object(assessment, 'omissions', return_value=outbox['payload']['records'][0]['fields']['climb']['omissions']):
            self.receive_pending_partial(db, f['version'], owner)

    def persist(self, f, mode):
        version, rows, owner, candidate = self.build(f, mode)
        omissions = self.omissions(f, candidate['missing'])
        with connect() as db, patch.object(assessment, 'omissions', return_value=omissions):
            assembly.persist_candidate(db, version, candidate, rows, owner)
            identifier = stable_id(version['id'], candidate['id'], candidate['dependencySha256'], assembly.RECIPE)
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s', (work.POLICY, f['source']))
            work.discover(db, f['version'])
            job = db.execute('SELECT * FROM climb_work WHERE subject_id=%s', (f['subject'],)).fetchone()
            proposal = proposals.refresh(db, version, job, candidate, identifier, rows, owner)
            outbox = db.execute('SELECT * FROM climb_outbox WHERE version_id=%s AND climb_id=%s AND state<>%s',
                                (f['version'], candidate['id'], 'superseded')).fetchone()
        return candidate, proposal, outbox, owner

    def offered(self, proposal_id):
        with connect() as db:
            return db.execute('SELECT * FROM climb_proposals WHERE id=%s', (proposal_id,)).fetchone()

    def decide(self, f, rows, decision='approved', prompt=None):
        body = {'requestId': uid(), 'runId': f['version'], 'decision': decision,
                'proposals': [{'proposalId': str(r['id']), 'reviewSha256': r['review_sha256']} for r in rows],
                **({'feedback': {'prompt': prompt}} if prompt else {})}
        with connect() as db:
            prepared = decisions.prepare(db, ACTOR, f['source'], body)
        authorization = None
        if prepared['payload']:
            authorization = {'schemaVersion': 1, 'contract': 'platform.approved-delivery.v1', 'id': uid(),
                             'payloadSha256': prepared['payloadSha256'], 'idempotencyKey': body['requestId'],
                             'approvingUserId': ACTOR, 'destination': 'rockdb', 'applicationKey': 'climbing-ingest'}
        with connect() as db:
            return body, prepared, decisions.commit(db, ACTOR, f['source'], body['requestId'], authorization)

    def test_an_open_reading_holds_the_climb_until_a_person_approves_its_proposal(self):
        f = self.fixture(named=False)
        name = self.open_fact(f, 'name', 'Open reading of the climb', f['observation'])
        self.switch(True)
        candidate, proposal_id, outbox, owner = self.persist(f, 'doubts')
        self.assertIsNone(outbox, 'A climb depending on an open reading never enters the outbox')
        self.assertIn(proposals.OPEN_FACTS, candidate['errors'])
        offered = self.offered(proposal_id)
        self.assertEqual(offered['state'], 'awaiting_review')
        self.assertEqual([item['factId'] for item in offered['summary']['openFacts']], [str(name['id'])])
        self.assertEqual(offered['summary']['climb']['name'], 'Open reading of the climb')
        with connect() as db:
            self.assertEqual(db.execute("SELECT count(*) n FROM decisions WHERE fact_id=%s", (name['id'],)).fetchone()['n'], 0,
                             'Offering a proposal approves nothing')
            listed = decisions.listing(db, f['source'])
            self.assertEqual([i['id'] for i in listed['items']], [str(proposal_id)])
            shown = decisions.detail(db, str(proposal_id))
            self.assertTrue(shown['records'])
            self.assertIn('open', {e['approval'] for e in shown['evidence']})
        body, prepared, receipt = self.decide(f, [offered])
        self.assertEqual(prepared['payload']['contract'], decisions.CONTRACT)
        self.assertEqual([fact['revisionId'] for fact in prepared['payload']['facts']], [str(name['delivery_revision_id'])])
        with connect() as db:
            decided = db.execute('SELECT * FROM decisions WHERE fact_id=%s', (name['id'],)).fetchone()
            self.assertEqual((decided['decision'], str(decided['actor_id']), str(decided['request_id'])), ('approved', ACTOR, body['requestId']))
            self.assertEqual(self.offered(proposal_id)['state'], 'approved')
        candidate, _, outbox, owner = self.persist(f, 'doubts')
        self.assertIsNotNone(outbox, 'The approved climb assembles from approved rows and enters the outbox')
        human = [a for a in outbox['payload']['approvals'] if a['requestId'] == body['requestId']]
        self.assertEqual([(a['kind'], a['actorId']) for a in human], [('HUMAN', ACTOR)])
        with connect() as db:
            self.seal(db, f, owner, outbox)  # the seal verifies the proposal approval

    def test_a_source_without_automatic_approval_needs_every_changed_record_reviewed(self):
        f = self.fixture()
        with connect() as db:
            db.execute('UPDATE sources SET auto_publish=false WHERE id=%s', (f['source'],))
        self.switch(True)
        candidate, proposal_id, outbox, _ = self.persist(f, 'source')
        self.assertIsNone(outbox, 'Approved facts alone do not import a record nobody reviewed')
        self.assertIn(proposals.UNREVIEWED_RECORDS, candidate['errors'])
        offered = self.offered(proposal_id)
        self.assertEqual(sorted(offered['summary']['unreviewedRecordIds']), sorted(r['id'] for r in candidate['records']))
        self.assertEqual(offered['summary']['openFacts'], [])
        body, prepared, _ = self.decide(f, [offered])
        self.assertEqual(prepared['payload']['facts'], [])
        candidate, _, outbox, owner = self.persist(f, 'source')
        self.assertIsNotNone(outbox)
        with connect() as db:
            self.assertEqual(proposals.uncovered(db, f['source'], candidate['records']), [])
            self.seal(db, f, owner, outbox)
        # A neighbour in the same sector: context a person already approved stays approved.
        self.switch(False)  # the fixture approves its facts the former way
        sibling = self.fixture(f)
        self.switch(True)
        sibling_candidate, sibling_proposal, sibling_outbox, _ = self.persist(sibling, 'source')
        self.assertIsNone(sibling_outbox)
        unreviewed = self.offered(sibling_proposal)['summary']['unreviewedRecordIds']
        self.assertIn(sibling_candidate['id'], unreviewed)
        self.assertLess(len(unreviewed), len(sibling_candidate['records']), 'Shared approved context is not reviewed again')

    def test_a_changed_proposal_is_refused_and_fact_review_is_retired(self):
        f = self.fixture(named=False)
        self.open_fact(f, 'name', 'First reading', f['observation'])
        self.switch(True)
        _, proposal_id, _, _ = self.persist(f, 'doubts')
        offered = self.offered(proposal_id)
        stale = {'requestId': uid(), 'runId': f['version'], 'decision': 'approved',
                 'proposals': [{'proposalId': str(proposal_id), 'reviewSha256': '0' * 64}]}
        with connect() as db:
            with self.assertRaises(HTTPException) as refused:
                decisions.prepare(db, ACTOR, f['source'], stale)
            self.assertEqual(refused.exception.detail['error'], 'proposal_changed')
        with connect() as db:
            with self.assertRaises(HTTPException) as retired:
                review.prepare(db, ACTOR, f['source'], {'requestId': uid(), 'runId': f['version'], 'decisions': []})
            self.assertEqual(retired.exception.status_code, 410)
        self.assertEqual(self.offered(proposal_id)['state'], offered['state'])

    def test_sending_back_waits_for_the_correction_and_then_offers_the_proposal_again(self):
        f = self.fixture(named=False)
        name = self.open_fact(f, 'name', 'Disputed reading', f['observation'])
        self.switch(True)
        _, proposal_id, _, _ = self.persist(f, 'doubts')
        self.decide(f, [self.offered(proposal_id)], 'sent_back', 'The guide names this climb differently on page 12')
        with connect() as db:
            feedback = db.execute('SELECT * FROM feedback WHERE targets ? %s', (str(name['id']),)).fetchone()
            self.assertIn('page 12', feedback['prompt'])
            self.assertEqual(db.execute('SELECT count(*) n FROM decisions WHERE fact_id=%s', (name['id'],)).fetchone()['n'], 0)
        self.assertEqual(self.offered(proposal_id)['state'], 'sent_back')
        self.persist(f, 'doubts')
        self.assertEqual(self.offered(proposal_id)['state'], 'sent_back', 'It waits while the correction runs')
        with connect() as db:
            db.execute("UPDATE feedback SET state='ready_for_review',summary='The reading was kept' WHERE id=%s", (feedback['id'],))
        self.persist(f, 'doubts')
        again = self.offered(proposal_id)
        self.assertEqual(again['state'], 'awaiting_review', 'A finished correction never leaves the climb waiting')
        self.assertEqual(again['summary']['returnedWith'], ['The reading was kept'])

    def test_a_reviewer_edit_is_a_successor_reading_that_only_the_person_approves(self):
        f = self.fixture(named=False)
        name = self.open_fact(f, 'name', 'Misread name', f['observation'])
        self.switch(True)
        _, proposal_id, _, _ = self.persist(f, 'doubts')
        offered = self.offered(proposal_id)
        with connect() as db:
            result = decisions.edit(db, ACTOR, f['source'], str(proposal_id), {'requestId': uid(), 'reviewSha256': offered['review_sha256'],
                                    'edits': [{'factId': str(name['id']), 'value': 'Corrected name', 'note': 'Printed on page 3'}]})
        self.assertEqual(result['state'], 'reassembling')
        edited = result['edited'][0]['factId']
        with connect() as db:
            created = db.execute('SELECT * FROM facts WHERE id=%s', (edited,)).fetchone()
            self.assertEqual((created['recipe'], created['value'], created['ready']), (proposals.REVIEWER_RECIPE, 'Corrected name', True))
            self.assertTrue(db.execute('SELECT superseded FROM facts WHERE id=%s', (name['id'],)).fetchone()['superseded'])
            revision = db.execute('SELECT * FROM source_fact_revisions WHERE id=%s', (created['delivery_revision_id'],)).fetchone()
            self.assertEqual(str(revision['observation_id']), f['observation'])
            self.assertNotIn(str(created['id']), {str(r['id']) for r in auto_publish.clean_facts(db, f['version'])},
                             'No automatic review approves a person\'s edit')
        self.assertEqual(self.offered(proposal_id)['state'], 'superseded')
        candidate, reassembled, outbox, _ = self.persist(f, 'doubts')
        self.assertIsNone(outbox)
        shown = self.offered(reassembled)
        self.assertEqual(shown['summary']['climb']['name'], 'Corrected name')
        self.assertEqual([i['factId'] for i in shown['summary']['openFacts']], [edited])
        self.decide(f, [shown])
        _, _, outbox, _ = self.persist(f, 'doubts')
        self.assertEqual(outbox['payload']['records'][0]['fields']['name'], 'Corrected name')

    def test_an_open_reading_with_unfinished_work_is_not_offered_to_a_person(self):
        f = self.fixture(named=False)
        self.open_fact(f, 'name', 'Reading still being checked', f['observation'])
        unready = self.open_fact(f, 'description', 'Still being read')
        with connect() as db:
            db.execute('UPDATE facts SET ready=false WHERE id=%s', (unready['id'],))
        self.switch(True)
        candidate, proposal_id, outbox, _ = self.persist(f, 'doubts')
        self.assertIsNone(outbox)
        self.assertIn('required_processing_pending', candidate['errors'])
        self.assertIsNone(proposal_id, 'A person is asked only once nothing but their decision remains')

    def test_a_prepared_decision_left_behind_goes_stale_and_never_pauses_the_source(self):
        f = self.fixture(named=False)
        self.open_fact(f, 'name', 'Reading', f['observation'])
        self.switch(True)
        _, proposal_id, _, _ = self.persist(f, 'doubts')
        offered = self.offered(proposal_id)
        body = {'requestId': uid(), 'runId': f['version'], 'decision': 'approved',
                'proposals': [{'proposalId': str(proposal_id), 'reviewSha256': offered['review_sha256']}]}
        with connect() as db:
            decisions.prepare(db, ACTOR, f['source'], body)
            db.execute("UPDATE decision_requests SET created_at=now()-interval '11 minutes' WHERE id=%s", (body['requestId'],))
            self.assertEqual(proposals.expire_prepared(db), 1)
            self.assertEqual(db.execute('SELECT state FROM decision_requests WHERE id=%s', (body['requestId'],)).fetchone()['state'], 'stale')
        with connect() as db:
            with self.assertRaises(HTTPException):
                decisions.commit(db, ACTOR, f['source'], body['requestId'], None)
        self.assertEqual(self.offered(proposal_id)['state'], 'awaiting_review', 'The person simply approves again')

    def test_with_proposal_review_off_fact_review_and_delivery_are_unchanged(self):
        f = self.fixture()
        with connect() as db:
            self.assertIsNone(proposals.mode(db, f['version']))
        _, _, outbox, _ = self.persist(f, None)
        self.assertIsNotNone(outbox)


class ReviewDigestTests(unittest.TestCase):
    def test_a_gap_checked_again_with_the_same_result_needs_no_new_review(self):
        gap = {'element': 'photograph', 'reason': 'The guide has no photograph of it', 'assessmentId': 'a'}
        self.assertEqual(proposals.review_digest({'id': 'c', 'fields': {'climb': {'omissions': [gap]}}}),
                         proposals.review_digest({'id': 'c', 'fields': {'climb': {'omissions': [{**gap, 'assessmentId': 'b'}]}}}))

    def test_bookkeeping_never_reopens_a_review(self):
        record = {'id': 'r', 'fields': {'name': 'A', 'revision': 3}, 'evidenceIds': ['x'], 'replaces': [{'key': 'k', 'revision': 1}]}
        moved = {'id': 'r', 'fields': {'name': 'A', 'revision': 4}, 'evidenceIds': ['y'], 'replaces': []}
        self.assertEqual(proposals.review_digest(record), proposals.review_digest(moved))
        self.assertNotEqual(proposals.review_digest(record), proposals.review_digest({**moved, 'fields': {'name': 'B'}}))

    def test_references_to_accepted_records_need_no_review(self):
        self.assertEqual(set(proposals.reviewed_records([{'id': 'new', 'fields': {}}, {'id': 'old', 'referenceRevision': 2, 'fields': {}}])), {'new'})

    def test_only_review_blockers_offer_a_proposal(self):
        self.assertTrue(proposals.only_review([proposals.OPEN_FACTS, proposals.UNREVIEWED_RECORDS]))
        self.assertFalse(proposals.only_review([proposals.OPEN_FACTS, 'pending_work:access']))
        self.assertFalse(proposals.only_review([]))

    def test_with_proposal_review_on_a_source_waits_only_while_a_proposal_does(self):
        from rockingest_engine.views import queue_section
        progress = {'automatedComplete': True, 'facts': {'ready': 7, 'awaitingVerification': 0, 'reviewed': 0}}
        self.assertEqual(queue_section({**progress, 'proposals': {'awaiting': 2}}), 'ready_for_review')
        self.assertEqual(queue_section({**progress, 'proposals': {'awaiting': 0}}), 'reviewed')
        self.assertEqual(queue_section(progress), 'ready_for_review', 'Fact review keeps its rule while proposal review is off')

    def test_the_signed_envelope_has_exactly_its_fields(self):
        payload = {'schemaVersion': 2, 'contract': decisions.CONTRACT, 'sourceSystem': 'CLIMBING_INGEST', 'sourceId': uid(),
                   'sourceDocumentId': uid(), 'ingestionRunId': uid(), 'sourceSha256': '0' * 64, 'idempotencyKey': uid(),
                   'submittedByUserId': ACTOR, 'facts': [],
                   'proposals': [{'proposalId': uid(), 'climbId': 'c', 'reviewSha256': '1' * 64, 'records': [{'id': 'c', 'reviewSha256': '2' * 64}]}]}
        decisions.validate_envelope(payload)
        with self.assertRaises(ValueError):
            decisions.validate_envelope({**payload, 'extra': True})
        with self.assertRaises(ValueError):
            decisions.validate_envelope({**payload, 'proposals': []})
