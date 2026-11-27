"""Operation modes (user decision 2026-11-20): who reviews what; isolated PostgreSQL only."""
import collections
import copy
import json
import time
import unittest
from unittest.mock import patch

from psycopg.types.json import Jsonb

from rockingest_engine import auto_publish, climb_assembly as assembly, climb_assessment as assessment
from rockingest_engine import climb_proposals as proposals, climb_work as work, fact_revisions, operation_modes as modes
from rockingest_engine import review_learning
from rockingest_engine.db import audit, connect, uid
import test_climb_proposals as proposal_tests  # a module, so its TestCase is not collected again here


class OperationModeTests(unittest.TestCase):
    fixture = proposal_tests.ProposalReviewTests.fixture
    add_fact = proposal_tests.ProposalReviewTests.add_fact
    receive_pending_partial = proposal_tests.ProposalReviewTests.receive_pending_partial
    open_fact = proposal_tests.ProposalReviewTests.open_fact
    build = proposal_tests.ProposalReviewTests.build
    omissions = proposal_tests.ProposalReviewTests.omissions
    persist = proposal_tests.ProposalReviewTests.persist
    offered = proposal_tests.ProposalReviewTests.offered
    switch = proposal_tests.ProposalReviewTests.switch

    @classmethod
    def setUpClass(cls):
        proposal_tests.ProposalReviewTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        proposal_tests.ProposalReviewTests.tearDownClass.__func__(cls)

    def setUp(self):
        self.addCleanup(self.switch, False)
        self.addCleanup(self.mode, 'review_doubts')

    def mode(self, value):
        with connect() as db:
            db.execute('UPDATE settings SET operation_mode=%s WHERE id=1', (value,))

    def predicates(self, f):
        with connect() as db:
            return db.execute(f'''SELECT {modes.approves_sql()} approves,{modes.unattended_sql()} unattended
                FROM sources s WHERE s.id=%s''', (f['source'],)).fetchone()

    def doubtful(self, f, field, value):
        """A ready reading the checks could not settle: only a person, or automatic mode, approves it.

        The revision is sealed by ``open_fact`` before the doubt is known. The delivered payload is that
        revision, so the doubt has to be in it, and its hash has to move with it, or the mark never appears.
        """
        fact = self.open_fact(f, field, value, f['observation'])
        with connect() as db:
            db.execute('UPDATE facts SET uncertain=true WHERE id=%s', (fact['id'],))
            payload = db.execute('SELECT payload FROM source_fact_revisions WHERE id=%s', (fact['delivery_revision_id'],)).fetchone()['payload']
            payload['uncertain'] = True
            sha = fact_revisions.wire_digest(payload)
            db.execute('UPDATE source_fact_revisions SET payload=%s,sha256=%s WHERE id=%s', (Jsonb(payload), sha, fact['delivery_revision_id']))
            db.execute('UPDATE facts SET fact_sha256=%s WHERE id=%s', (sha, fact['id']))
        return fact

    def test_the_mode_decides_which_climbs_wait_for_a_person(self):
        f = self.fixture()
        with connect() as db:
            self.assertEqual(modes.current(db), 'review_doubts', 'Rockingest keeps working as before until switched')
            self.assertIsNone(proposals.mode(db, f['version']), 'With proposal review off, Raw Fact review applies')
        self.switch(True)
        expected = {'review_all': ('source', 'source'), 'review_doubts': ('doubts', 'source'),
                    'automatic': (None, None)}
        for mode, (automatic_source, manual_source) in expected.items():
            self.mode(mode)
            with self.subTest(mode=mode), connect() as db:
                db.execute('UPDATE sources SET auto_publish=NULL WHERE id=%s', (f['source'],))
                self.assertEqual(proposals.mode(db, f['version']), automatic_source)
                db.execute('UPDATE sources SET auto_publish=false WHERE id=%s', (f['source'],))
                self.assertEqual(proposals.mode(db, f['version']), manual_source)
        self.mode('automatic')
        with patch.object(modes, 'DOUBTS_MARKED', False), connect() as db:
            db.execute('UPDATE sources SET auto_publish=NULL WHERE id=%s', (f['source'],))
            self.assertEqual(proposals.mode(db, f['version']), modes.UNVERIFIED,
                             'Without the mark, automatic mode still holds an unverified reading')
        with connect() as db:
            db.execute('UPDATE sources SET auto_publish=NULL WHERE id=%s', (f['source'],))

    def test_approval_and_unattended_processing_follow_the_mode(self):
        f = self.fixture()
        cases = {('review_doubts', None): (True, True), ('review_doubts', False): (False, False),
                 ('review_all', None): (False, True), ('review_all', False): (False, False),
                 ('automatic', None): (True, True), ('automatic', False): (True, True)}
        for (mode, setting), (approves, unattended) in cases.items():
            self.mode(mode)
            with connect() as db:
                db.execute('UPDATE sources SET auto_publish=%s WHERE id=%s', (setting, f['source']))
            with self.subTest(mode=mode, setting=setting):
                row = self.predicates(f)
                # Review all approves nothing itself, but processing is not review: it keeps running.
                self.assertEqual((row['approves'], row['unattended']), (approves, unattended))
        with connect() as db:
            db.execute('UPDATE sources SET auto_publish=NULL WHERE id=%s', (f['source'],))

    def test_automatic_mode_approves_verified_readings_and_holds_unverified_ones_until_marked(self):
        f = self.fixture(named=False)
        name = self.doubtful(f, 'name', 'Unverified reading of the climb')
        grade = self.open_fact(f, 'grade', '6a')  # verified, but its source approves nothing itself
        with connect() as db:
            db.execute('UPDATE sources SET climb_workflow=%s,auto_publish=false WHERE id=%s', (work.POLICY, f['source']))
            version = db.execute('SELECT * FROM versions WHERE id=%s', (f['version'],)).fetchone()
            subjects = [f['subject']]
            self.assertFalse(auto_publish.review_context(db, version, subjects), 'The source approves nothing itself')
        self.switch(True)
        self.mode('automatic')
        # The shipped flag delivers markable doubts. Patching it off is the previous hold.
        with patch.object(modes, 'DOUBTS_MARKED', False):
            with connect() as db:
                self.assertEqual(proposals.mode(db, f['version']), modes.UNVERIFIED)
                found = {r['id'] for r in auto_publish.clean_facts(db, f['version'], subjects=subjects)}
                self.assertIn(grade['id'], found, 'Every source is approved automatically')
                self.assertNotIn(name['id'], found, 'An unverified reading waits until the apps can mark it')
                self.assertEqual(db.execute('SELECT count(*) n FROM decisions WHERE fact_id=%s', (name['id'],)).fetchone()['n'], 0)
            version, rows, owner, candidate = self.build(f, modes.UNVERIFIED)
            self.assertIn(proposals.UNVERIFIED_HELD, candidate['errors'], 'The whole climb waits, saying why')
            self.assertNotIn(proposals.OPEN_FACTS, candidate['errors'], 'Nobody is asked to review it')
            with connect() as db, patch.object(assessment, 'omissions', return_value=self.omissions(f, candidate['missing'])):
                assembly.persist_candidate(db, version, candidate, rows, owner)
                self.assertTrue(proposals.review_held(db, f['version'], f['source'], candidate))
                self.assertIsNone(db.execute("SELECT 1 FROM climb_outbox WHERE version_id=%s AND climb_id=%s AND state<>'superseded'",
                                             (f['version'], candidate['id'])).fetchone(), 'Nothing unverified leaves as a plain value')
        with connect() as db:
            self.assertIsNone(proposals.mode(db, f['version']))
            self.assertIn(name['id'], {r['id'] for r in auto_publish.clean_facts(db, f['version'], subjects=subjects)})
            self.assertTrue(auto_publish.review_context(db, version, subjects))
            approved = db.execute('SELECT delivery_revision_id FROM facts WHERE id=%s', (name['id'],)).fetchone()['delivery_revision_id']
        version, rows, owner, candidate = self.build(f, None)
        self.assertFalse({proposals.OPEN_FACTS, proposals.UNVERIFIED_HELD} & set(candidate['errors']))
        self.assertIn(str(approved), candidate['evidenceRevisionIds'])
        original = copy.deepcopy(candidate)
        with connect() as db, patch.object(assessment, 'omissions', return_value=self.omissions(f, candidate['missing'])):
            assembly.persist_candidate(db, version, candidate, rows, owner)
            self.assertFalse(proposals.review_held(db, f['version'], f['source'], candidate))
            outbox = db.execute("SELECT * FROM climb_outbox WHERE version_id=%s AND climb_id=%s AND state<>'superseded'",
                                (f['version'], candidate['id'])).fetchone()
            self.assertEqual(db.execute('SELECT count(*) n FROM climb_proposals WHERE version_id=%s', (f['version'],)).fetchone()['n'], 0)
        self.assertIsNotNone(outbox, 'The climb is imported without a proposal')
        named = next(record for record in outbox['payload']['records']
                     if (record.get('fields') or {}).get('name') == 'Unverified reading of the climb')
        self.assertEqual(named.get('unverified'), [{'field': 'name', 'reason': 'DOUBTFUL'}])
        self.assertEqual(outbox['payload']['assembly'].get('humanReview'), 'REQUIRED')
        self.assertEqual(assembly.compiler('validate', outbox['payload']), outbox['payload'])
        downgraded = {**outbox['payload'], 'assembly': {**outbox['payload']['assembly'], 'humanReview': 'SETTLED'}}
        with connect() as db, self.assertRaisesRegex(ValueError, 'climb_assembly_binding'):
            assembly.queue(db, version, downgraded, owner)
        with connect() as db, db.transaction(force_rollback=True), patch.object(
                assessment, 'omissions', return_value=self.omissions(f, original['missing'])):
            db.execute("UPDATE climb_outbox SET state='superseded',error_code='climb_rules_refused' WHERE id=%s", (outbox['id'],))
            audit(db, None, 'rocksuite.climb_delivery.superseded', outbox['id'], {'detail': json.dumps({
                'error': 'climb_rules_refused', 'reason': 'unverified_readings_disabled'})})
            for _ in range(2):
                assembly.persist_candidate(db, version, copy.deepcopy(original), rows, owner)
            fresh = db.execute("""SELECT id,payload FROM climb_outbox WHERE assembly_id=%s AND state='pending'""",
                               (outbox['assembly_id'],)).fetchall()
            self.assertEqual(len(fresh), 1)
            self.assertNotEqual(fresh[0]['id'], outbox['id'])
            self.assertEqual(fresh[0]['payload']['records'], outbox['payload']['records'])
            self.assertEqual(fresh[0]['payload']['assembly']['humanReview'], 'REQUIRED')
        with connect() as db:
            automatic = {str(r['request_id']) for r in db.execute('SELECT request_id FROM decisions WHERE fact_id=ANY(%s::uuid[])',
                                                                 ([str(name['id']), str(grade['id'])],)).fetchall()}
            self.assertEqual(db.execute("""SELECT count(*) n FROM decision_requests WHERE source_id=%s AND input->>'kind'='proposal'""",
                                        (f['source'],)).fetchone()['n'], 0, 'Nobody approved a proposal')
        # The fixture's own facts were approved by a person earlier; what automatic mode approved is cited as SYSTEM.
        cited = {a['requestId']: a['kind'] for a in outbox['payload']['approvals']}
        self.assertTrue(automatic and automatic <= set(cited))
        self.assertEqual({cited[r] for r in automatic}, {'SYSTEM'})

    def test_automatic_mode_paces_only_what_no_review_mode_would_approve(self):
        f = self.fixture(named=False)
        grade = self.open_fact(f, 'grade', '6b')
        with connect() as db:
            self.assertTrue(all(x['ordinary'] for x in auto_publish.clean_facts(db, f['version'], subjects=[f['subject']])),
                            'Nothing is paced outside automatic mode')
            db.execute('UPDATE sources SET auto_publish=false WHERE id=%s', (f['source'],))
        self.mode('automatic')
        with connect() as db:
            found = auto_publish.clean_facts(db, f['version'], subjects=[f['subject']])
            self.assertEqual([x['id'] for x in found if not x['ordinary']], [grade['id']], 'Only automatic mode would approve it')
            ordinary = [x for x in found if x['ordinary']]
            spent = collections.deque([(time.monotonic(), auto_publish.WAKE_BUDGET)])
            with patch.object(auto_publish, '_woken', spent):
                self.assertEqual(auto_publish.paced(db, f['version'], found), ordinary, 'A spent budget holds the rest back')
            with patch.object(auto_publish, '_woken', collections.deque()):
                self.assertEqual(sorted(x['id'] for x in auto_publish.paced(db, f['version'], found)), sorted(x['id'] for x in found))
            preview = modes.switch(db, 'automatic', 'Preview', uid())
            mine = [r for r in preview['bySource'] if r['source_id'] == f['source']]
            self.assertEqual(len(mine), 1)
            self.assertGreaterEqual(mine[0]['readings'], 1)
            db.execute('UPDATE sources SET auto_publish=NULL WHERE id=%s', (f['source'],))

    def test_review_all_gates_every_climb_and_approves_nothing_itself(self):
        f = self.fixture()
        self.open_fact(f, 'grade', '6a')  # a clean reading review_doubts would approve unattended
        self.switch(True)
        self.mode('review_all')
        with connect() as db:
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s', (work.POLICY, f['source']))
            version = db.execute('SELECT * FROM versions WHERE id=%s', (f['version'],)).fetchone()
            self.assertFalse(auto_publish.review_context(db, version, [f['subject']]))
            self.assertEqual(proposals.mode(db, f['version']), 'source')
        candidate, proposal_id, outbox, _ = self.persist(f, 'source')
        self.assertIsNone(outbox, 'Even a source approving automatically waits for a person')
        self.assertIn(proposals.UNREVIEWED_RECORDS, candidate['errors'])
        self.assertEqual(self.offered(proposal_id)['state'], 'awaiting_review')

    def test_the_switch_previews_without_writing_and_applies_once(self):
        f = self.fixture(named=False)
        self.open_fact(f, 'name', 'Open reading', f['observation'])
        self.switch(True)
        _, proposal_id, _, _ = self.persist(f, 'doubts')
        self.assertEqual(self.offered(proposal_id)['state'], 'awaiting_review')
        request_id = uid()
        with connect() as db:
            with self.assertRaises(ValueError):
                modes.switch(db, 'everything', 'typo', request_id)
            with self.assertRaises(ValueError):
                modes.switch(db, 'automatic', ' ', request_id)
            preview = modes.switch(db, 'automatic', 'User asked for automatic mode', request_id)
            self.assertEqual((preview['from'], preview['to'], preview['applied']), ('review_doubts', 'automatic', False))
            self.assertGreaterEqual(preview['proposalsAwaitingReview'], 1)
        with connect() as db:
            self.assertEqual(modes.current(db), 'review_doubts', 'A preview writes nothing')
            self.assertEqual(self.offered(proposal_id)['state'], 'awaiting_review')
            applied = modes.switch(db, 'automatic', 'User asked for automatic mode', request_id, apply=True)
        self.assertTrue(applied['applied'])
        with connect() as db:
            self.assertEqual(modes.current(db), 'automatic')
            self.assertEqual(self.offered(proposal_id)['state'], 'superseded', 'Nobody reviews it any more')
            audit = db.execute("SELECT details FROM audit WHERE action='operation_mode.switched' AND details->>'requestId'=%s",
                               (request_id,)).fetchall()
            self.assertEqual([(a['details']['from'], a['details']['to']) for a in audit], [('review_doubts', 'automatic')])
            again = modes.switch(db, 'automatic', 'Again', uid(), apply=True)
            self.assertEqual(db.execute("SELECT count(*) n FROM audit WHERE action='operation_mode.switched' AND details->>'requestId'=%s",
                                        (again['requestId'],)).fetchone()['n'], 0, 'Switching to the current mode changes nothing')

    def test_an_unknown_mode_is_refused_by_the_database(self):
        with connect() as db, self.assertRaises(Exception):
            db.execute("UPDATE settings SET operation_mode='human_review' WHERE id=1")

    def _author(self, f, fact, attempts):
        """One understand attempt per id, all of them authors of this fact."""
        with connect() as db:
            db.execute("INSERT INTO interpretation_runs(version_id,recipe) VALUES(%s,'fixture') ON CONFLICT DO NOTHING", (f['version'],))
            root = uid()
            db.execute('''INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal)
                VALUES(%s,%s,%s,%s,'[]',1)''', (root, f['version'], 'receipt:' + str(root), 'a' * 64))
            choice = {'provider': 'fixture', 'accessType': 'subscription', 'model': 'fixture-model', 'reasoningSettings': {}}
            for attempt_id in attempts:
                work_id = uid()
                db.execute('''INSERT INTO units(id,version_id,kind,input_key,input,receipt)
                    VALUES(%s,%s,'understand',%s,'{}',%s)''',
                           (work_id, f['version'], str(work_id), Jsonb({'provider': {'attemptId': str(attempt_id)}})))
                db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,
                    settings_revision,reasoning_settings,prompt_sha256,state,selection,finished_at)
                    VALUES(%s,%s,1,'understand',%s,'fixture','fixture-model',1,'{}','fixture-prompt','succeeded',%s,now())''',
                           (attempt_id, work_id, uid(), Jsonb({'choice': choice})))
                revision = uid()
                db.execute('''INSERT INTO interpretation_revisions(id,interpretation_id,work_id,graph_blob,validation)
                    VALUES(%s,%s,%s,%s,'[]')''', (revision, root, work_id, 'b' * 64))
                db.execute('''INSERT INTO interpretation_publications(interpretation_id,target,dependency_sha256,fact_id,revision_id)
                    VALUES(%s,%s,'c',%s,%s)''', (root, 'claim:' + str(attempt_id), fact['id'], revision))

    def _delivered(self, f, record_id, evidence_ids):
        outbox_id, assembly_id, revision_id = uid(), uid(), uid()
        payload = {'contract': 'rocksuite.source-contribution.v2', 'schemaVersion': '2', 'idempotencyKey': str(outbox_id),
                   'sourceId': str(f['source']), 'sourceDocumentId': str(f['version']), 'climbId': 'synthetic-climb',
                   'revision': '1', 'revisionId': str(revision_id), 'operation': 'UPSERT',
                   'records': [{'id': record_id, 'evidenceIds': [str(item) for item in evidence_ids]}]}
        sha = fact_revisions.wire_digest(payload)
        receipt = {'contract': 'rocksuite.climb-receipt.v1', 'idempotencyKey': str(outbox_id), 'payloadSha256': sha,
                   'climbId': 'synthetic-climb', 'revisionId': str(revision_id)}
        with connect() as db:
            db.execute('''INSERT INTO climb_assemblies(id,version_id,climb_id,subject_id,dependency_sha256,candidate,state)
                VALUES(%s,%s,'synthetic-climb',%s,'d','{}','ready')''', (assembly_id, f['version'], f['subject']))
            db.execute('''INSERT INTO climb_outbox(id,assembly_id,source_id,version_id,climb_id,revision,payload,payload_sha256,state,receipt)
                VALUES(%s,%s,%s,%s,'synthetic-climb',1,%s,%s,'delivered',%s)''',
                       (outbox_id, assembly_id, f['source'], f['version'], Jsonb(payload), sha, Jsonb(receipt)))
        return assembly_id

    def test_a_review_receipt_credits_only_the_single_authoring_attempt(self):
        f = self.fixture()
        name = f['fact']
        grade = self.open_fact(f, 'grade', '6a')
        author = uid()
        self._author(f, name, [author])
        self._author(f, grade, [uid(), uid()])
        record_id = 'pending-review-climb'
        assembly_id = self._delivered(f, record_id, [name['delivery_revision_id'], grade['delivery_revision_id']])
        actor = uid()
        accepted = {'requestId': str(assembly_id), 'recordId': record_id, 'revision': 2, 'actorId': str(actor),
                    'fields': [{'field': 'name', 'delivered': 'Synthetic climb', 'accepted': 'Synthetic climb', 'changed': False},
                               {'field': 'grade', 'delivered': '6a', 'accepted': '6a', 'changed': False}]}
        with connect() as db:
            self.assertEqual(review_learning.apply_receipt(db, accepted), 1, 'One author is credited; two authors are not')
            self.assertEqual(review_learning.apply_receipt(db, accepted), 0, 'The same receipt does not count twice')
            rows = db.execute('''SELECT attempt_id,kind,passed,details FROM model_routing_evidence
                WHERE kind='human_review' AND details->>'facetKey' LIKE %s''', ('fact:' + str(name['id']) + ':%',)).fetchall()
            self.assertEqual([(str(row['attempt_id']), row['kind'], row['passed']) for row in rows], [(str(author), 'human_review', True)])
            self.assertEqual(db.execute("SELECT count(*) n FROM model_routing_evidence WHERE kind='human_review' AND details->>'facetKey' LIKE %s",
                                        ('fact:' + str(grade['id']) + ':%',)).fetchone()['n'], 0)
            changed = {**accepted, 'revision': 3, 'fields': [
                {'field': 'name', 'delivered': 'Synthetic climb', 'accepted': 'Corrected name', 'changed': True}]}
            self.assertEqual(review_learning.apply_receipt(db, changed), 1)
            rejected = db.execute('''SELECT passed FROM model_routing_evidence
                WHERE kind='human_review' AND details->>'facetKey' LIKE %s AND passed=false''',
                                  ('fact:' + str(name['id']) + ':%',)).fetchall()
            self.assertEqual(len(rejected), 1)
            decision = db.execute('''SELECT d.note,d.decision,q.input FROM decisions d
                JOIN decision_requests q ON q.id=d.request_id WHERE d.fact_id=%s AND d.decision='rejected' ''', (name['id'],)).fetchone()
            self.assertEqual(decision['note'], 'Rockdev review did not accept this reading')
            self.assertNotIn('system', decision['input'])
            self.assertNotIn('sourceText', str(decision['input']))


if __name__ == '__main__':
    unittest.main()
