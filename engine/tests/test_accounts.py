"""Official-client account jobs use a live, bounded worker queue."""
import unittest

import test_engine as fixtures
from rockingest_engine import accounts
from rockingest_engine.db import APP,connect,enqueue,uid


class AccountQueueTests(unittest.TestCase):
    setUpClass=classmethod(lambda cls:fixtures.PersistenceTests.setUpClass.__func__(cls))
    tearDownClass=classmethod(lambda cls:fixtures.PersistenceTests.tearDownClass.__func__(cls))

    def setUp(self):
        with connect() as db:
            db.execute("INSERT INTO settings(id,configuration,paused) VALUES(1,'{}',false) ON CONFLICT(id) DO UPDATE SET paused=false")

    def test_login_and_catalog_requests_share_the_live_official_client_queue(self):
        with connect() as db:
            for kind in ('login','catalog','test'):
                identifier=accounts.task(db,uid(),kind,{})
                workflow=db.execute('SELECT queue_name,status FROM dbos.workflow_status WHERE workflow_uuid=%s',('account:'+identifier,)).fetchone()
                self.assertEqual(workflow,{'queue_name':'inference','status':'ENQUEUED'})
            db.rollback()

    def test_startup_recovers_only_unstarted_legacy_account_work_preserving_its_input(self):
        with connect() as db:
            identifier=accounts.task(db,uid(),'login',{})
            key='account:'+identifier
            db.execute("UPDATE dbos.workflow_status SET queue_name='extract' WHERE workflow_uuid=%s",(key,))
            before=db.execute('SELECT * FROM dbos.workflow_status WHERE workflow_uuid=%s',(key,)).fetchone()
            self.assertEqual(accounts.route_pending_tasks(db),[{'workflow_uuid':key}])
            after=db.execute('SELECT * FROM dbos.workflow_status WHERE workflow_uuid=%s',(key,)).fetchone()
            self.assertEqual(after,{**before,'queue_name':'inference'})
            self.assertEqual(accounts.route_pending_tasks(db),[])
            self.assertEqual(db.execute('SELECT state FROM account_tasks WHERE id=%s',(identifier,)).fetchone()['state'],'queued')
            db.rollback()

    def test_recovery_does_not_move_running_cancelled_or_unrelated_workflows(self):
        with connect() as db:
            for state,status in (('running','PENDING'),('cancelled','ENQUEUED'),('connected','SUCCESS')):
                identifier=accounts.task(db,uid(),'login',{})
                db.execute('UPDATE account_tasks SET state=%s WHERE id=%s',(state,identifier))
                db.execute("UPDATE dbos.workflow_status SET queue_name='extract',status=%s WHERE workflow_uuid=%s",(status,'account:'+identifier))
            unrelated='test-unrelated:'+uid()
            enqueue(db,'unit',unrelated,['fixture',0],queue='extract')
            before=db.execute("SELECT workflow_uuid,queue_name,status FROM dbos.workflow_status WHERE application_name=%s ORDER BY workflow_uuid",(APP,)).fetchall()
            self.assertEqual(accounts.route_pending_tasks(db),[])
            self.assertEqual(db.execute("SELECT workflow_uuid,queue_name,status FROM dbos.workflow_status WHERE application_name=%s ORDER BY workflow_uuid",(APP,)).fetchall(),before)
            db.rollback()

    def test_legacy_account_recovery_waits_for_release_hold_to_be_released(self):
        with connect() as db:
            identifier=accounts.task(db,uid(),'login',{})
            key='account:'+identifier
            db.execute("UPDATE dbos.workflow_status SET queue_name='extract' WHERE workflow_uuid=%s",(key,))
            db.execute('UPDATE settings SET paused=true WHERE id=1')
            self.assertEqual(accounts.route_pending_tasks(db),[])
            self.assertEqual(db.execute('SELECT queue_name FROM dbos.workflow_status WHERE workflow_uuid=%s',(key,)).fetchone()['queue_name'],'extract')
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            self.assertEqual(accounts.route_pending_tasks(db),[{'workflow_uuid':key}])
            db.rollback()
