"""Durable page waits and targeted assembly against independently checked guidebook readings."""
import os
import unittest
from unittest.mock import patch

from psycopg.types.json import Jsonb

from rockingest_engine import climb_recovery, climb_requirements as requirements, omission_reassessment as answers
from rockingest_engine import recovery_stalls, yielded_recovery as waits
from rockingest_engine.climb_omission_evidence import SHARED_PHOTO_POLICY
from rockingest_engine.db import add_unit, audit, connect, enqueue, uid


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL') == 'postgres://postgres@127.0.0.1/rockingest_test',
                     'isolated PostgreSQL required')
class ReadingFollowThrough(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from test_engine import PersistenceTests
        PersistenceTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        from test_engine import PersistenceTests
        PersistenceTests.tearDownClass.__func__(cls)

    def setUp(self):
        self.db = self.enterContext(connect())
        self.enterContext(self.db.transaction(force_rollback=True))
        self.source, self.version, self.root = uid(), uid(), uid()
        self.db.execute("""INSERT INTO sources(id,identity,kind,display_name,climb_workflow)
            VALUES(%s,%s,'file','Guide','requirements-v1')""", (self.source, self.source))
        self.db.execute('INSERT INTO versions(id,source_id,number) VALUES(%s,%s,1)', (self.version, self.source))
        self.db.execute("INSERT INTO interpretation_runs(version_id,recipe,state) VALUES(%s,'fixture','active')", (self.version,))
        self.db.execute("""INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal,state)
            VALUES(%s,%s,'page:48','fixture','[]',1,'repairing')""", (self.root, self.version))
        self.key = uid()
        self.assess = add_unit(self.db, self.version, 'climb_assess', self.key,
                               {'climb': {'id': 'Climb A', 'kind': 'CLIMB'}, 'elements': ['line']})

    def climb(self, name='Climb A', member=None, kind='line', slice_hash='slice'):
        work = uid()
        self.db.execute("""INSERT INTO climb_work(id,source_id,version_id,subject_id,climb_id,state,generation,
            queued_generation,completed_generation,blocker) VALUES(%s,%s,%s,%s,%s,'blocked',3,3,3,'["pending_work:line"]')""",
            (work, self.source, self.version, uid(), name))
        req = requirements.require(self.db, self.version, name, 'omission:' + kind,
            {'question': {'dependencySha256': 'dependency'}, 'slice': slice_hash, **({'climbId': member} if member else {})},
            work_ids=[self.assess])
        requirements.attach(self.db, work, 3, [req])
        return work, req

    def deferred(self, name='', member='', kind='line'):
        scope = {'assessmentId': self.assess, 'climbId': name, 'member': member, 'kinds': ['omission:' + kind]}
        with patch('rockingest_engine.interpretation.request_claim_recheck', side_effect=ValueError(waits.BUSY)):
            climb_recovery.recheck(self.db, self.root, ['line'], 'found on page 48', self.assess, omission=scope)
        return scope

    def test_old_yield_survives_audit_traffic_and_hands_off_once_after_the_page_is_idle(self):
        work, req = self.climb()
        self.db.execute("""INSERT INTO audit(id,action,resource_id,details) VALUES(-90001,%s,%s,%s)""",
            (waits.YIELDED, self.root, Jsonb({'code': waits.BUSY, 'key': 'page-48', 'requestId': self.assess})))
        busy = add_unit(self.db, self.version, 'repair_interpretation', 'other-climb', {'interpretationId': self.root})
        self.db.execute("INSERT INTO climb_reading_backfill VALUES('page',%s)", (self.root,))
        answers.backfill(self.db)
        self.assertEqual(waits.maintain(self.db), [])
        self.assertEqual(recovery_stalls.waiting_requirements(self.db, [req]), {req['id']})
        self.db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s", (busy,))
        self.assertEqual(waits.maintain(self.db), [work])
        self.assertEqual(waits.maintain(self.db), [])
        self.assertIsNone(self.db.execute('SELECT receipt FROM climb_requirements WHERE id=%s', (req['id'],)).fetchone()['receipt'])
        self.assertFalse(self.db.execute('SELECT 1 FROM climb_reading_backfill WHERE reading_id=%s', (self.root,)).fetchone())

    def test_only_a_real_repeat_deferral_rearms_with_its_own_consumer_and_evidence(self):
        work, req = self.climb('A', 'p1')
        neighbour, other = self.climb('B', 'p2')
        _, photo = self.climb('A', 'p1', kind='photograph')
        for generation in range(3, 8):
            self.deferred('A', 'p1')
            self.deferred('A', 'p1')
            self.assertEqual(recovery_stalls.waiting_requirements(self.db, [req, other, photo]), {req['id']})
            self.assertEqual(waits.maintain(self.db), [work])
            self.assertEqual(waits.maintain(self.db), [], 'unrelated idle states cannot re-arm a wake')
            self.db.execute('UPDATE climb_work SET completed_generation=generation,queued_generation=generation WHERE id=%s', (work,))
            requirements.attach(self.db, work, generation + 1, [req])
        self.assertEqual(self.db.execute('SELECT generation FROM climb_work WHERE id=%s', (neighbour,)).fetchone()['generation'], 3)

    def test_wait_survives_late_binding_rollout_and_coalesces_with_an_existing_ticket(self):
        self.deferred('Climb A')
        self.assertEqual(waits.maintain(self.db), [])
        work, _ = self.climb()
        self.db.execute("UPDATE sources SET climb_rollout_subjects='{}' WHERE id=%s", (self.source,))
        self.assertEqual(waits.maintain(self.db), [])
        self.db.execute("UPDATE sources SET climb_rollout_subjects=NULL WHERE id=%s", (self.source,))
        self.db.execute('UPDATE climb_work SET generation=9,queued_generation=4 WHERE id=%s', (work,))
        self.assertEqual(waits.maintain(self.db), [])
        self.assertFalse(self.db.execute('SELECT 1 FROM climb_recovery_waits WHERE root_id=%s', (self.root,)).fetchone())
        self.assertEqual(self.db.execute('SELECT generation FROM climb_work WHERE id=%s', (work,)).fetchone()['generation'], 9)

    def test_historical_edges_completed_native_requests_and_foreign_source_versions_do_not_wake(self):
        work, _ = self.climb()
        audit(self.db, None, waits.YIELDED, self.root, {'code': waits.BUSY, 'key': 'k', 'requestId': self.assess})
        audit(self.db, None, 'interpretation.claim_recheck_requested', self.root, {'requestId': self.assess, 'workId': uid()})
        waits.restore(self.db, [self.root])
        self.assertFalse(self.db.execute('SELECT 1 FROM climb_recovery_waits WHERE root_id=%s', (self.root,)).fetchone())
        self.deferred()
        with self.db.transaction(force_rollback=True):
            self.db.execute('UPDATE versions SET current=false WHERE id=%s', (self.version,))
            self.assertEqual(waits.maintain(self.db), [])
        self.db.execute('UPDATE climb_work SET generation=4,queued_generation=4,completed_generation=4 WHERE id=%s', (work,))
        self.assertEqual(waits.maintain(self.db), [])

    def test_running_completion_gets_a_successor_and_settled_interest_leaves_its_neighbour(self):
        work, req = self.climb('A', 'p1')
        _, other = self.climb('B', 'p2')
        self.deferred('A', 'p1')
        self.deferred('B', 'p2')
        requirements.finish(self.db, other['id'], 'absent', receipt={'verificationId': uid()})
        self.assertEqual(recovery_stalls.waiting_requirements(self.db, [req, other]), {req['id']})
        self.db.execute("UPDATE climb_work SET state='running',generation=4,queued_generation=4 WHERE id=%s", (work,))
        self.assertEqual(waits.maintain(self.db), [work])
        self.assertEqual(self.db.execute('SELECT generation FROM climb_work WHERE id=%s', (work,)).fetchone()['generation'], 5)

    def test_an_exclusively_locked_page_stays_queued_while_other_history_is_restored(self):
        # Native preparation holds its own transaction across the replay.
        source, version, busy_root = uid(), uid(), uid()
        with connect() as seed:
            seed.execute("""INSERT INTO sources(id,identity,kind,display_name,climb_workflow)
                VALUES(%s,%s,'file','Locked page fixture','requirements-v1')""", (source, source))
            seed.execute('INSERT INTO versions(id,source_id,number) VALUES(%s,%s,1)', (version, source))
            seed.execute("INSERT INTO interpretation_runs(version_id,recipe,state) VALUES(%s,'fixture','active')", (version,))
            seed.execute("""INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal,state)
                VALUES(%s,%s,'busy','fixture','[]',1,'repairing')""", (busy_root, version))
            reading = add_unit(seed, version, 'climb_assess', 'old', {'climb': {'id': 'B'}, 'elements': ['line']})
            requirements.require(seed, version, 'B', 'omission:line', {}, work_ids=[reading])
            audit(seed, None, waits.YIELDED, busy_root, {'code': waits.BUSY, 'requestId': reading})
        self.climb()
        audit(self.db, None, waits.YIELDED, self.root, {'code': waits.BUSY, 'requestId': self.assess})
        agreed = [{'element': 'line', 'status': 'ABSENT'}]
        verifier = self.finish_readings(agreed, agreed)
        self.db.execute('DELETE FROM climb_omission_answers WHERE verification_id=%s', (verifier,))
        self.db.execute("INSERT INTO climb_reading_backfill VALUES('page',%s),('page',%s),('verifier',%s)",
                        (busy_root, self.root, verifier))
        with connect() as native:
            native.execute('SELECT id FROM interpretation_units WHERE id=%s FOR UPDATE', (busy_root,))
            self.db.execute("SET LOCAL lock_timeout='200ms'")
            answers.backfill(self.db)
            self.assertTrue(self.db.execute('SELECT 1 FROM climb_reading_backfill WHERE reading_id=%s', (busy_root,)).fetchone())
            self.assertTrue(self.db.execute('SELECT 1 FROM climb_recovery_waits WHERE root_id=%s', (self.root,)).fetchone())
            self.assertTrue(self.db.execute('SELECT 1 FROM climb_omission_answers WHERE verification_id=%s', (verifier,)).fetchone())
        answers.backfill(self.db)
        self.assertFalse(self.db.execute('SELECT 1 FROM climb_reading_backfill WHERE reading_id=%s', (busy_root,)).fetchone())
        self.assertTrue(self.db.execute('SELECT 1 FROM climb_recovery_waits WHERE root_id=%s', (busy_root,)).fetchone())

    def test_legacy_group_verifier_and_individual_verifier_find_the_original_assessment(self):
        first, _ = self.climb('Climb A')
        second, _ = self.climb('B', 'p2')
        third, _ = self.climb('C', 'p3')
        verify = add_unit(self.db, self.version, 'climb_verify_absence', self.key, {})
        audit(self.db, None, waits.YIELDED, self.root, {'code': waits.BUSY, 'key': 'k1', 'requestId': verify})
        audit(self.db, None, waits.YIELDED, self.root, {'code': waits.BUSY, 'key': 'k2', 'requestId': uid(),
              'sharedOmission': {'assessmentId': self.assess, 'climbId': 'p2', 'kinds': ['omission:line']}})
        waits.restore(self.db, [self.root])
        self.assertCountEqual(waits.maintain(self.db), [first, second])
        self.assertEqual(self.db.execute('SELECT generation FROM climb_work WHERE id=%s', (third,)).fetchone()['generation'], 3)

    def finish_readings(self, proposal, verdict, *, shared=False, mismatch=False):
        def receipt(entries):
            return {'dependencySha256': 'dependency', 'evidenceSha256': 'slice', 'assessments': entries}
        verify = add_unit(self.db, self.version, 'climb_verify_absence', self.key,
                          {'questionPolicy': SHARED_PHOTO_POLICY if shared else 'ordinary'})
        for unit, data in ((self.assess, receipt(proposal)), (verify, {**receipt(verdict), 'absenceVerified': not shared,
                                                      'evidenceSha256': 'replaced' if mismatch else 'slice'})):
            self.db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s', (Jsonb(data), unit))
        answers.remember(self.db, verify)
        return verify

    def test_verifier_before_requirement_creates_one_normal_ticket_and_preserves_proof_gates(self):
        agreed = [{'element': 'line', 'status': 'ABSENT'}]
        self.finish_readings(agreed, agreed)
        work, req = self.climb()
        self.assertEqual(answers.reassess(self.db), f'complete-climb:{work}:4')
        self.assertIsNone(answers.reassess(self.db))
        self.assertIsNone(self.db.execute('SELECT receipt FROM climb_requirements WHERE id=%s', (req['id'],)).fetchone()['receipt'])
        event = self.db.execute('SELECT status,name,queue_name,priority FROM dbos.workflow_status WHERE workflow_uuid=%s',
                                (f'complete-climb:{work}:4',)).fetchone()
        self.assertEqual(event, {'status': 'ENQUEUED', 'name': 'complete_climb', 'queue_name': 'climbs', 'priority': -1})

    def test_shared_answers_promote_only_an_existing_matching_ticket(self):
        work, _ = self.climb('A', 'p1')
        self.climb('B', 'p2')
        self.climb('C', 'p3', slice_hash='obsolete')
        job = f'complete-climb:{work}:5'
        enqueue(self.db, 'complete_climb', job, [work, 5], queue='climbs', priority=100)
        self.db.execute('UPDATE climb_work SET generation=8,queued_generation=5 WHERE id=%s', (work,))
        first = [{'element': 'line', 'climbId': x, 'status': 'ABSENT'} for x in ('p1', 'p2', 'p3')]
        verify = self.finish_readings(first, [first[0], {**first[1], 'status': 'PRESENT'}, first[2]], shared=True)
        self.db.execute('DELETE FROM climb_omission_answers WHERE verification_id=%s', (verify,))
        self.db.execute("INSERT INTO climb_reading_backfill VALUES('verifier',%s)", (verify,))
        answers.backfill(self.db)
        self.assertEqual(answers.reassess(self.db), job)
        self.assertEqual(self.db.execute('SELECT generation,queued_generation FROM climb_work WHERE id=%s', (work,)).fetchone(),
                         {'generation': 8, 'queued_generation': 5})

    def test_disagreement_changed_evidence_and_already_checked_sources_do_not_get_a_turn(self):
        work, _ = self.climb()
        absent = [{'element': 'line', 'status': 'ABSENT'}]
        self.finish_readings(absent, absent, mismatch=True)
        self.assertIsNone(answers.reassess(self.db))
        self.finish_readings([{'element': 'line', 'status': 'PRESENT'}], absent)
        self.assertIsNone(answers.reassess(self.db))
        self.finish_readings(absent, absent)
        with self.db.transaction(force_rollback=True):
            self.db.execute("UPDATE sources SET climb_rollout_subjects='{}' WHERE id=%s", (self.source,))
            self.assertIsNone(answers.reassess(self.db))
        audit(self.db, None, 'rocksuite.climb_work.completed', work, {'generation': 3, 'receiptCheckStartedAt': '2100-01-01T00:00:00Z'})
        self.assertIsNone(answers.reassess(self.db))
