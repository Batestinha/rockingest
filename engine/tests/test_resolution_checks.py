"""Missing review proof must not provoke another source-data rewrite."""
import json
import unittest
from unittest.mock import patch

from psycopg.types.json import Jsonb

from rockingest_engine import blobs, interpretation as engine, knowledge as k, resolution_checks as recovery
from rockingest_engine.db import connect, uid
from test_interpretation_v2 import InterpretationPersistenceTests as Helpers


class ResolutionCheckTests(unittest.TestCase):
    setUpClass = classmethod(lambda cls: Helpers.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: Helpers.tearDownClass.__func__(cls))
    setUp = Helpers.setUp
    tearDown = Helpers.tearDown
    fixture = Helpers.fixture
    execute = Helpers.execute
    next_work = Helpers.next_work
    accepted = Helpers.accepted

    def pending_resolution(self, *, legacy=False, unresolved=False, rejected=False):
        root, work, packet, graph = self.fixture()
        self.execute(work, graph)
        review = self.next_work(root)
        self.execute(str(review['id']), self.accepted(review))
        with connect() as db:
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (root,)).fetchone()
            issue = k.finding('entity:3', 'record', 'identity', 'Independently verify this corrected identity.',
                              ['t1'], 'Keep the supported candidate; check it against the original.')
            engine.save_findings(db, row, row['revision_id'], [issue], 'semantic')
            finding = engine.findings(db, root)[0]
            identifier = engine.work(db, row, 'review_interpretation', packet,
                                     targets=['entity:3' if rejected else 'claim:grade3'],
                                     scope=['entity:3' if rejected else 'claim:grade3'], findings=[finding])
        review = self.next_work(root)
        self.assertEqual(str(review['id']), identifier)
        output = self.accepted(review, [{'id': finding['id'],
            'status': 'unresolved' if unresolved else 'resolved',
            'reason': 'The candidate already contains the source-supported correction.'}])
        if rejected:
            output['checks'][0].update(status='rejected', reason='A concrete source defect remains.')
        if legacy:
            with patch.object(recovery, 'recover', return_value=False):
                self.execute(identifier, output)
        else:
            self.execute(identifier, output)
        return root, review, finding

    def test_native_resolution_gets_real_missing_check_without_resolving_early(self):
        root, previous, finding = self.pending_resolution()
        followup = self.next_work(root)
        self.assertEqual(followup['kind'], 'review_interpretation')
        self.assertEqual(followup['input'][recovery.MARKER]['reviewWorkId'], str(previous['id']))
        self.assertIn('entity:3', followup['input']['targets'])
        self.assertIn('t1', followup['input']['evidenceScope'])
        with connect() as db:
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (root,)).fetchone()
            self.assertEqual(str(row['revision_id']), previous['input']['revisionId'])
            self.assertNotEqual(row['state'], 'complete')
            self.assertIn(finding['id'], {f['id'] for f in engine.findings(db, root)})
            entity_check = db.execute("SELECT work_id FROM interpretation_checks WHERE interpretation_id=%s AND target='entity:3'",
                                      (root,)).fetchone()
            self.assertNotEqual(entity_check['work_id'], followup['id'])
        self.execute(str(followup['id']), self.accepted(followup, [
            {'id': finding['id'], 'status': 'resolved', 'reason': 'Independently checked the original.'}]))
        with connect() as db:
            self.assertFalse(engine.findings(db, root))
            self.assertEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s', (root,)).fetchone()['state'], 'complete')

    def test_unresolved_native_finding_keeps_ordinary_correction(self):
        root, _, _ = self.pending_resolution(unresolved=True)
        followup = self.next_work(root)
        self.assertIn(followup['kind'], ['repair_interpretation', 'diagnose_interpretation'])
        self.assertNotIn(recovery.MARKER, followup['input'])

    def test_actual_rejection_cannot_be_recast_as_only_missing_proof(self):
        root, _, _ = self.pending_resolution(rejected=True)
        followup = self.next_work(root)
        self.assertIn(followup['kind'], ['repair_interpretation', 'diagnose_interpretation'])
        self.assertNotIn(recovery.MARKER, followup['input'])
        with connect() as db:
            self.assertTrue(engine.findings(db, root))
            self.assertNotEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s', (root,)).fetchone()['state'], 'complete')

    def test_refresh_adopts_only_unattempted_legacy_handoff_and_preserves_authority(self):
        root, previous, finding = self.pending_resolution(legacy=True)
        old = self.next_work(root)
        with connect() as db:
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (root,)).fetchone()
            revisions = db.execute('SELECT * FROM interpretation_revisions WHERE interpretation_id=%s ORDER BY id', (root,)).fetchall()
            checks = db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target', (root,)).fetchall()
            self.assertEqual(recovery.refresh(db, row['version_id']), 1)
            self.assertEqual(recovery.refresh(db, row['version_id']), 0)
            preserved = db.execute('SELECT * FROM units WHERE id=%s', (old['id'],)).fetchone()
            self.assertEqual(preserved['input'], old['input'])
            self.assertIn('replacedByResolutionCheck', preserved['receipt'])
            self.assertFalse(preserved['receipt']['acceptedCoverage'])
            self.assertEqual(revisions, db.execute('SELECT * FROM interpretation_revisions WHERE interpretation_id=%s ORDER BY id', (root,)).fetchall())
            self.assertEqual(checks, db.execute('SELECT * FROM interpretation_checks WHERE interpretation_id=%s ORDER BY target', (root,)).fetchall())
            self.assertEqual([f['id'] for f in engine.findings(db, root)], [finding['id']])
        self.assertEqual(self.next_work(root)['kind'], 'review_interpretation')

    def test_refresh_does_not_reevaluate_an_unchanged_unit_that_needs_no_check(self):
        root, _, _ = self.pending_resolution(unresolved=True)
        followup = self.next_work(root)
        recovery._NOT_NEEDED.clear()
        with connect() as db:
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (root,)).fetchone()
            with patch.object(recovery, 'recover', wraps=recovery.recover) as evaluated:
                # Production re-validated the same graphs on every 5 s maintenance tick.
                self.assertEqual(recovery.refresh(db, row['version_id']), 0)
                self.assertEqual(recovery.refresh(db, row['version_id']), 0)
                self.assertEqual([str(c.kwargs['replaced']['id']) for c in evaluated.call_args_list], [str(followup['id'])])
                issue = k.finding('claim:grade3', 'value', 'grade', 'Check the printed grade.', ['t1'], 'Keep the printed grade.')
                engine.save_findings(db, row, row['revision_id'], [issue], 'semantic')
                recovery.refresh(db, row['version_id'])
                self.assertEqual(evaluated.call_count, 2, 'Changed findings are evaluated again')
            db.rollback()

    def test_refresh_preserves_paid_retry_and_administrative_pause(self):
        root, _, _ = self.pending_resolution(legacy=True)
        old = self.next_work(root)
        with connect() as db:
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (root,)).fetchone()
            self.assertEqual(recovery.refresh(db, row['version_id']), 0)
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,
                settings_revision,reasoning_settings,prompt_sha256,state)
                VALUES(%s,%s,0,'fact_correction',%s,'fixture','fixture',1,'{}','fixture','failed')''',
                       (uid(), old['id'], uid()))
            self.assertEqual(recovery.refresh(db, row['version_id']), 0)
            self.assertEqual(db.execute('SELECT input,receipt FROM units WHERE id=%s', (old['id'],)).fetchone(),
                             {'input': old['input'], 'receipt': None})

    def test_legacy_cycle_labels_are_skipped_without_rewriting_or_failing(self):
        root, previous, _ = self.pending_resolution(legacy=True)
        old = self.next_work(root)
        with connect() as db:
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (root,)).fetchone()
            cycles = [None, '', 'source-contract-v1:' + root, 'not-a-uuid']
            uppercase_cycle = str(previous['id']).upper()
            if uppercase_cycle != str(previous['id']):
                cycles.append(uppercase_cycle)
            for cycle in cycles:
                data = {**old['input'], 'cycle': cycle}
                db.execute('UPDATE units SET input=%s WHERE id=%s', (Jsonb(data), old['id']))
                self.assertEqual(recovery.refresh(db, row['version_id']), 0)
                self.assertEqual(db.execute('SELECT input,receipt FROM units WHERE id=%s', (old['id'],)).fetchone(),
                                 {'input': data, 'receipt': None})
            db.execute('UPDATE units SET input=%s WHERE id=%s', (Jsonb(old['input']), old['id']))
            self.assertEqual(recovery.refresh(db, row['version_id']), 1)

    def test_missing_check_recovery_cannot_repeat_itself_forever(self):
        root, _, finding = self.pending_resolution()
        followup = self.next_work(root)
        self.execute(str(followup['id']), {'checks': [], 'findings': [], 'dispositions': [
            {'id': finding['id'], 'status': 'resolved', 'reason': 'Still omitted the required check.'}]})
        next_step = self.next_work(root)
        self.assertIn(next_step['kind'], ['repair_interpretation', 'diagnose_interpretation'])
        with connect() as db:
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (root,)).fetchone()
            self.assertEqual(recovery.refresh(db, row['version_id']), 0)
            self.assertTrue(engine.findings(db, root))
            self.assertNotEqual(row['state'], 'complete')

    def test_fresh_context_keeps_recovery_focused_and_other_checks_pending(self):
        root, work, packet, graph = self.fixture()
        self.execute(work, graph)
        first = self.next_work(root)
        with connect() as db:
            db.execute('UPDATE units SET receipt=%s WHERE id=%s',
                       (Jsonb({'fixtureScopedReplacement': True, 'acceptedCoverage': False}), first['id']))
            row = db.execute('SELECT * FROM interpretation_units WHERE id=%s', (root,)).fetchone()
            issue = k.finding('entity:3', 'record', 'identity', 'Verify the already corrected identity.', ['t1'])
            engine.save_findings(db, row, row['revision_id'], [issue], 'semantic')
            finding = engine.findings(db, root)[0]
            packet = json.loads(blobs.read(row['evidence_blob']))
            engine.work(db, row, 'review_interpretation', packet, _prepared_handoff=packet, targets=['claim:grade3'],
                        scope=['claim:grade3'], findings=[finding])
        review = self.next_work(root)
        output = self.accepted(review, [{'id': finding['id'], 'status': 'resolved',
                                        'reason': 'The candidate already contains the correction.'}])
        fresh = {**json.loads(blobs.read(review['input']['evidenceBlob'])), 'fixtureContextRevision': 'fresh'}
        with patch.object(engine, 'handoff_context', return_value=fresh):
            self.execute(str(review['id']), output)
        followup = self.next_work(root)
        self.assertEqual(followup['input']['targets'], ['entity:3'])
        self.execute(str(followup['id']), self.accepted(followup, [
            {'id': finding['id'], 'status': 'resolved', 'reason': 'Checked the original independently.'}]))
        remainder = self.next_work(root)
        self.assertIsNotNone(remainder)
        self.assertIn('coverage:t1', remainder['input']['targets'])
        with connect() as db:
            self.assertFalse(engine.findings(db, root))
            self.assertNotEqual(db.execute('SELECT state FROM interpretation_units WHERE id=%s', (root,)).fetchone()['state'], 'complete')
