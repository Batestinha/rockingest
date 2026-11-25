import os
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from psycopg.types.json import Jsonb
from rockingest_engine import climb_requirements, fairness_budget, interpretation_schedule, line_recovery_schedule as line
from rockingest_engine.db import add_unit, audit, connect, uid
from rockingest_engine.yielded_recovery import RETRIED


class LineRecoveryOrder(unittest.TestCase):
    def test_priority_respects_seats_lane_floor_and_paid_replays(self):
        now = datetime.now(timezone.utc)
        def unit(key, kind, lane):
            return {'id': key, 'version_id': 'guide', 'kind': kind, 'ordinal': 1,
                    'input': {'rootId': key, 'lane': lane}, 'eligible_at': now}
        shared = unit('shared', 'repair_interpretation', 'recovery')
        direct = unit('direct', 'review_interpretation', 'recovery')
        read = unit('first', 'understand', 'advance')
        candidates = [read, direct, shared]
        ranked = {'line_waiters': {'shared': list('abcdefg'), 'direct': ['h']}, 'held': {}, 'now': now.timestamp()}
        def pick(**kw):
            return interpretation_schedule.choose(candidates, {}, ranked=ranked, **kw)
        self.assertIs(pick(), shared)
        self.assertIs(pick(starved={'advance'}), read)
        direct['retained_result_retry'] = True
        self.assertIs(pick(), direct)
        direct['retained_result_retry'] = False
        ranked.update(hold_long=True, long_running=True, durations={'kind': {'repair_interpretation': 400}})
        self.assertIs(pick(), direct)
        ranked.update(line_waiters={})
        self.assertIsNone(line.choose(candidates, ranked))


@unittest.skipUnless(os.environ.get('ENGINE_DATABASE_URL') == 'postgres://postgres@127.0.0.1/rockingest_test',
                     'isolated PostgreSQL required')
class LineRecoveryBindings(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from test_engine import PersistenceTests
        PersistenceTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        from test_engine import PersistenceTests
        PersistenceTests.tearDownClass.__func__(cls)

    def test_current_direct_and_scoped_shared_waiters_and_independent_review(self):
        with connect() as db:
            source, version, root, revision, assessment = [uid() for _ in range(5)]
            db.execute("""INSERT INTO sources(id,identity,kind,display_name,climb_workflow)
                VALUES(%s,%s,'file','Guide','requirements-v1')""", (source, source))
            db.execute("INSERT INTO versions(id,source_id,number) VALUES(%s,%s,1)", (version, source))
            db.execute("INSERT INTO interpretation_runs(version_id,recipe,state) VALUES(%s,'fixture','active')", (version,))
            db.execute("""INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal,state,revision_id)
                VALUES(%s,%s,'pdf:1','fixture','[]',1,'repairing',%s)""", (root, version, revision))
            def unit(kind, rev):
                data = {'rootId': root, 'revisionId': rev}
                identifier = add_unit(db, version, kind, rev, data)
                return {'id': identifier, 'input': data, 'version_id': version, 'kind': kind}
            repair = unit('repair_interpretation', revision)
            def climb(printed, bound):
                work, subject = uid(), uid()
                db.execute("""INSERT INTO climb_work(id,source_id,version_id,subject_id,state,generation,
                    queued_generation,completed_generation,blocker) VALUES(%s,%s,%s,%s,'blocked',3,3,3,%s)""",
                    (work, source, version, subject, Jsonb(['pending_work:line'])))
                req = climb_requirements.require(db, version, printed, 'omission:line', {'climbId': printed}, work_ids=bound)
                climb_requirements.attach(db, work, 3, [req])
                return work, req
            def yielded(printed, key, assess=assessment, kinds=('omission:line',)):
                audit(db, None, line.YIELDED, root, {'key': key, 'code': line.BUSY,
                      'sharedOmission': {'climbId': printed, 'assessmentId': assess, 'kinds': kinds}})
            direct, _ = climb('p1', [repair['id']])
            shared, req = climb('p2', [assessment, repair['id']])
            neighbour, _ = climb('p3', [assessment])
            wrong_slice, _ = climb('p4', [uid()])
            other_gate, _ = climb('p5', [repair['id']])
            extra = climb_requirements.require(db, version, 'second gate', 'native', {})
            climb_requirements.attach(db, other_gate, 3, [extra])
            yielded('p2', 'a')
            yielded('p2', 'duplicate')
            yielded('p3', 'photo', kinds=['omission:photograph'])
            yielded('p4', 'old-slice')
            other = unit('repair_interpretation', uid())
            def waits(*units):
                return line.waiters(db, list(units))
            self.assertEqual(waits(repair, other), {repair['id']: sorted([direct, shared])})
            # Dispatch the qualifying repair through the normal queue, leaving the
            # requirements pending. The fixture has no evidence blobs to refresh.
            with db.transaction(force_rollback=True):
                db.execute("UPDATE sources SET retired_at=now() WHERE id<>%s", (source,))
                db.execute("""INSERT INTO settings(id,configuration,paused) VALUES(1,'{}',false)
                    ON CONFLICT(id) DO UPDATE SET paused=false""")
                with (patch.object(interpretation_schedule, 'admission_reason', return_value=None),
                      patch.object(interpretation_schedule, 'starved_lanes', return_value=set()),
                      patch('rockingest_engine.root_value.enabled', return_value=True),
                      patch('rockingest_engine.inference_lanes.interpretation_slots', return_value=1),
                      patch('rockingest_engine.interpretation.refresh_pending_handoffs', return_value={})):
                    interpretation_schedule.schedule(db)
                admission = db.execute("""SELECT details FROM audit WHERE resource_id=%s AND action=%s
                    AND details->>'floor'=%s""", (fairness_budget.RESOURCE, fairness_budget.PICK, line.FLOOR)).fetchone()
                self.assertEqual(admission['details']['qualifiedUnitId'], repair['id'])
                self.assertEqual(admission['details']['climbWorkIds'], sorted([direct, shared]))
                job = db.execute("""SELECT q.status FROM units u JOIN dbos.workflow_status q ON q.workflow_uuid=u.workflow_id
                    WHERE u.id=%s AND q.queue_name='inference'""", (repair['id'],)).fetchone()
                self.assertEqual(job['status'], 'ENQUEUED')
                self.assertIsNone(db.execute("SELECT receipt FROM climb_requirements WHERE id=%s", (req['id'],)).fetchone()['receipt'])
                self.assertFalse(line.available(db))
            yielded('p3', 'line')
            self.assertEqual(waits(repair), {repair['id']: sorted([direct, shared, neighbour])})
            audit(db, None, RETRIED, root, {'key':'line', 'woken':[neighbour]})
            self.assertEqual(waits(repair), {repair['id']: sorted([direct, shared])})
            db.execute("UPDATE climb_work SET completed_generation=4 WHERE id=%s", (shared,))
            self.assertEqual(waits(repair), {repair['id']: [direct]})
            db.execute("UPDATE sources SET climb_rollout_subjects='{}' WHERE id=%s", (source,))
            self.assertEqual(waits(repair), {})
            db.execute("UPDATE sources SET climb_rollout_subjects=NULL WHERE id=%s", (source,))
            db.execute("UPDATE units SET retry_at=now()+interval '1 hour' WHERE id=%s", (repair['id'],))
            self.assertEqual(waits(repair), {})
            db.execute("UPDATE units SET retry_at=NULL,completed_at=now(),receipt='{}' WHERE id=%s", (repair['id'],))
            revised = uid()
            db.execute("""INSERT INTO interpretation_revisions(id,interpretation_id,work_id,graph_blob,validation)
                VALUES(%s,%s,%s,'fixture','{}')""", (revised, root, repair['id']))
            db.execute("UPDATE interpretation_units SET state='verifying',revision_id=%s WHERE id=%s", (revised, root))
            review = unit('review_interpretation', revised)
            self.assertEqual(waits(review, repair), {review['id']: [direct]})
            db.execute("INSERT INTO climb_source_rebuilds(id,source_id,actor_id,reason) VALUES(%s,%s,%s,'fixture')",
                       (uid(), source, uid()))
            self.assertEqual(waits(review), {})
            self.assertTrue(line.available(db))
            fairness_budget.record(db, line.FLOOR, review, {'climbWorkIds': [direct]})
            self.assertFalse(line.available(db))
            db.rollback()
