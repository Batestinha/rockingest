"""Operation modes (user decision 2026-11-20): who reviews what; isolated PostgreSQL only."""
import collections
import time
import unittest
from unittest.mock import patch

from rockingest_engine import auto_publish, climb_assembly as assembly, climb_assessment as assessment
from rockingest_engine import climb_proposals as proposals, climb_work as work, operation_modes as modes
from rockingest_engine.db import connect, uid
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
        """A ready reading the checks could not settle: only a person, or automatic mode, approves it."""
        fact = self.open_fact(f, field, value, f['observation'])
        with connect() as db:
            db.execute('UPDATE facts SET uncertain=true WHERE id=%s', (fact['id'],))
        return fact

    def test_the_mode_decides_which_climbs_wait_for_a_person(self):
        f = self.fixture()
        with connect() as db:
            self.assertEqual(modes.current(db), 'review_doubts', 'Rockingest keeps working as before until switched')
            self.assertIsNone(proposals.mode(db, f['version']), 'With proposal review off, Raw Fact review applies')
        self.switch(True)
        expected = {'review_all': ('source', 'source'), 'review_doubts': ('doubts', 'source'),
                    'automatic': (modes.UNVERIFIED, modes.UNVERIFIED)}
        for mode, (automatic_source, manual_source) in expected.items():
            self.mode(mode)
            with self.subTest(mode=mode), connect() as db:
                db.execute('UPDATE sources SET auto_publish=NULL WHERE id=%s', (f['source'],))
                self.assertEqual(proposals.mode(db, f['version']), automatic_source)
                db.execute('UPDATE sources SET auto_publish=false WHERE id=%s', (f['source'],))
                self.assertEqual(proposals.mode(db, f['version']), manual_source)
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
        with connect() as db:
            self.assertEqual(proposals.mode(db, f['version']), modes.UNVERIFIED)
            found = {r['id'] for r in auto_publish.clean_facts(db, f['version'], subjects=subjects)}
            self.assertIn(grade['id'], found, 'Every source is approved automatically')
            self.assertNotIn(name['id'], found, 'An unverified reading waits until the apps can mark it')
            self.assertTrue(auto_publish.review_context(db, version, subjects))
            decided = db.execute('SELECT * FROM decisions WHERE fact_id=%s', (grade['id'],)).fetchone()
            self.assertEqual(decided['note'], 'Automatic: ' + modes.AUTOMATIC_REASON, 'Told apart from clean-fact approvals')
            request = db.execute('SELECT * FROM decision_requests WHERE id=%s', (decided['request_id'],)).fetchone()
            self.assertEqual(request['input'], {'system': modes.AUTOMATIC_REASON}, 'No person approved it')
            self.assertEqual(db.execute('SELECT count(*) n FROM decisions WHERE fact_id=%s', (name['id'],)).fetchone()['n'], 0)
        version, rows, owner, candidate = self.build(f, modes.UNVERIFIED)
        self.assertIn(proposals.UNVERIFIED_HELD, candidate['errors'], 'The whole climb waits, saying why')
        self.assertNotIn(proposals.OPEN_FACTS, candidate['errors'], 'Nobody is asked to review it')
        with connect() as db, patch.object(assessment, 'omissions', return_value=self.omissions(f, candidate['missing'])):
            assembly.persist_candidate(db, version, candidate, rows, owner)
            self.assertNotIn(proposals.OPEN_FACTS, candidate['errors'])
            self.assertTrue(proposals.review_held(db, f['version'], f['source'], candidate))
            self.assertIsNone(db.execute("SELECT 1 FROM climb_outbox WHERE version_id=%s AND climb_id=%s AND state<>'superseded'",
                                         (f['version'], candidate['id'])).fetchone(), 'Nothing unverified leaves as a plain value')
        # Once the owner and both apps can show a value as unverified, it flows automatically too.
        with patch.object(modes, 'DOUBTS_MARKED', True):
            with connect() as db:
                self.assertIsNone(proposals.mode(db, f['version']))
                self.assertIn(name['id'], {r['id'] for r in auto_publish.clean_facts(db, f['version'], subjects=subjects)})
                self.assertTrue(auto_publish.review_context(db, version, subjects))
                approved = db.execute('SELECT delivery_revision_id FROM facts WHERE id=%s', (name['id'],)).fetchone()['delivery_revision_id']
            version, rows, owner, candidate = self.build(f, None)
            self.assertFalse({proposals.OPEN_FACTS, proposals.UNVERIFIED_HELD} & set(candidate['errors']))
            self.assertIn(str(approved), candidate['evidenceRevisionIds'])
            with connect() as db, patch.object(assessment, 'omissions', return_value=self.omissions(f, candidate['missing'])):
                assembly.persist_candidate(db, version, candidate, rows, owner)
                self.assertFalse(proposals.review_held(db, f['version'], f['source'], candidate))
                outbox = db.execute("SELECT * FROM climb_outbox WHERE version_id=%s AND climb_id=%s AND state<>'superseded'",
                                    (f['version'], candidate['id'])).fetchone()
                self.assertEqual(db.execute('SELECT count(*) n FROM climb_proposals WHERE version_id=%s', (f['version'],)).fetchone()['n'], 0)
            self.assertIsNotNone(outbox, 'The climb is imported without a proposal')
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


if __name__ == '__main__':
    unittest.main()
