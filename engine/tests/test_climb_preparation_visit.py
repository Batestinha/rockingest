"""The aged ordinary-source visit preserves release ordering and paid gates."""
from unittest.mock import patch

from rockingest_engine import climb_execution as execution, climb_requirements as requirements
from rockingest_engine.db import add_unit, connect, uid
import test_climb_delivery as fixtures


class PreparationVisitTests(fixtures.ClimbDeliveryTests):
    def _source(self, db, position, *, aged=True, hold=False):
        source, version, work, subject = (uid() for _ in range(4))
        db.execute("""INSERT INTO sources(id,identity,kind,display_name,climb_workflow,created_at)
            VALUES(%s,%s,'file','Synthetic preparation','requirements-v1',
                   timestamptz '2001-01-01' + make_interval(secs=>%s))""", (source,source,position))
        db.execute("INSERT INTO versions(id,source_id,number,current) VALUES(%s,%s,1,true)", (version,source))
        db.execute("""INSERT INTO climb_work(id,source_id,version_id,subject_id,state,blocker,generation,queued_generation,completed_generation)
            VALUES(%s,%s,%s,%s,'blocked','["pending_work:line","pending_work:photograph"]',1,1,1)""",
            (work,source,version,subject))
        unit = add_unit(db,version,'climb_assess','reviewed-proof',{'elements':['line','photograph']})
        if aged:
            db.execute("UPDATE units SET eligible_at=now()-interval '16 hours' WHERE id=%s",(unit,))
        req=requirements.require(db,version,subject,'omission:line',{'policy':'fixture'},work_ids=[unit])
        requirements.attach(db,work,1,[req])
        if hold:
            db.execute("INSERT INTO climb_source_rebuilds(id,source_id,reason) VALUES(%s,%s,'Preserve manual hold')",(uid(),source))
        return version,unit,source

    def _reset_visit(self, db):
        db.execute('DELETE FROM audit WHERE resource_id=%s AND action=%s',
                   (execution.PREPARATION_RESOURCE,execution.PREPARATION_VISIT))

    def test_preparation_rotates_only_fourth_fallback_and_retains_release_positions(self):
        with connect() as db:
            self._reset_visit(db)
            versions = [self._source(db,n) for n in range(7)]
        interviewed = []
        with patch('rockingest_engine.climb_release.units',return_value=[versions[1][1]]), \
             patch('rockingest_engine.db.dispatch_units',side_effect=lambda _db,version_id,**_:interviewed.append(str(version_id))):
            with connect() as db:
                execution.preparation(db)
                self.assertEqual(interviewed,[versions[n][0] for n in (1,0,2,4)])
                interviewed.clear()
                db.execute("UPDATE audit SET created_at=now()-interval '2 minutes' WHERE resource_id=%s",(execution.PREPARATION_RESOURCE,))
                db.commit()
                execution.preparation(db)
                self.assertEqual(interviewed,[versions[n][0] for n in (1,0,2,3)],
                                 'the ordinary incumbent returns even when a pass ran longer than the cooldown')
                db.execute("UPDATE audit SET created_at=now()-interval '2 minutes' WHERE resource_id=%s",(execution.PREPARATION_RESOURCE,))
                db.commit()
                interviewed.clear()
                execution.preparation(db)
                self.assertEqual(interviewed,[versions[n][0] for n in (1,0,2,5)])
        interviewed.clear()
        with patch('rockingest_engine.climb_release.units',return_value=[v[1] for v in versions[:4]]), \
             patch.object(execution,'preparation_visit',side_effect=AssertionError('release-tier visits cannot be displaced')), \
             patch('rockingest_engine.db.dispatch_units',side_effect=lambda _db,version_id,**_:interviewed.append(str(version_id))):
            with connect() as db:
                execution.preparation(db)
            self.assertEqual(interviewed,[v[0] for v in versions[:4]])
        with connect() as db:
            db.execute("UPDATE sources SET retired_at=now() WHERE id=ANY(%s::uuid[])",([v[2] for v in versions],))

    def test_visit_excludes_holds_native_inflight_and_out_of_scope_and_keeps_a_shared_durable_cursor(self):
        with connect() as db:
            self._reset_visit(db)
            held,waiting,running,not_aged,excluded,selected,next_source = [
                self._source(db,n,hold=n==0,aged=n!=3) for n in range(7)]
            for pair, state in ((waiting,'waiting'),(running,'running')):
                db.execute("""INSERT INTO provider_admissions(work_id,attempt,unit_attempt_at_request,task,needs_vision,
                    quality_first,route_offset,state) VALUES(%s,0,0,'topo_extraction',true,false,0,%s)""",(pair[1],state))
            db.execute("UPDATE sources SET climb_rollout_subjects=ARRAY[]::uuid[] WHERE id=%s",(excluded[2],))
        with connect() as first, connect() as competing:
            self.assertEqual(str(execution.preparation_visit(first,[])),selected[0])
            self.assertIsNone(execution.preparation_visit(competing,[]),'advisory lock fences a simultaneous visit')
        with connect() as restarted:
            self.assertIsNone(execution.preparation_visit(restarted,[]),'durable cooldown survives restart')
            restarted.execute("UPDATE audit SET created_at=now()-interval '2 minutes' WHERE resource_id=%s",(execution.PREPARATION_RESOURCE,))
        with connect() as restarted:
            self.assertEqual(str(execution.preparation_visit(restarted,[])),next_source[0])
            for version,unit,source in (held,waiting,running,not_aged,excluded,selected,next_source):
                self.assertIsNone(restarted.execute('SELECT workflow_id FROM units WHERE id=%s',(unit,)).fetchone()['workflow_id'])
                restarted.execute("UPDATE sources SET retired_at=now() WHERE id=%s",(source,))

    def test_rotated_source_uses_the_normal_dispatcher_and_keeps_one_native_ticket(self):
        from rockingest_engine import db as store
        with connect() as db:
            self._reset_visit(db)
            sources=[self._source(db,n) for n in range(5)]
        with patch('rockingest_engine.climb_release.units',return_value=[]), \
             patch('rockingest_engine.source_inference_order.blocked',return_value=False):
            with connect() as db:
                execution.preparation(db)
                version, unit, _ = sources[-1]
                expected=f'unit:{unit}:0'
                self.assertEqual(db.execute('SELECT workflow_id FROM units WHERE id=%s',(unit,)).fetchone()['workflow_id'],expected)
                self.assertEqual(db.execute('SELECT queue_name,status FROM dbos.workflow_status WHERE workflow_uuid=%s',
                                             (expected,)).fetchone(),{'queue_name':'inference','status':'ENQUEUED'})
            with connect() as later:
                store.dispatch_units(later,version,v2=True,ordering=False,climbs_only=True)
                self.assertEqual(later.execute('SELECT workflow_id FROM units WHERE id=%s',(unit,)).fetchone()['workflow_id'],expected)
                self.assertEqual(later.execute('SELECT count(*) n FROM dbos.workflow_status WHERE workflow_uuid=%s',
                                                (expected,)).fetchone()['n'],1)
                later.execute("UPDATE sources SET retired_at=now() WHERE id=ANY(%s::uuid[])",([v[2] for v in sources],))
