"""Official-client account jobs use a live, bounded worker queue."""
import copy
import unittest
from unittest.mock import Mock, patch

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


class AccountIdentityTests(unittest.TestCase):
    def account(self, identifier='fixture', **overrides):
        return {'id': identifier, 'provider': 'openai', 'access_type': 'subscription',
                'credential_file': '/private/commissioned/credentials.json',
                'capabilities': {'credentialFingerprintSuffix': 'fixture1'}, **overrides}

    def database(self, connections, paused=False):
        row = {'revision': 7, 'paused': paused, 'configuration': {'connections': connections}}
        db = Mock()
        db.execute.return_value.fetchone.return_value = row
        return db, row

    def test_login_retains_provider_email_when_catalog_is_unavailable(self):
        identity = {'email': 'connected@example.org', 'source': 'provider', 'plan': 'plus'}
        account = self.account()
        with patch.object(accounts, 'openai_session_identity', return_value=identity), \
                patch.object(accounts, 'catalog', side_effect=RuntimeError('catalog_unavailable')):
            result = accounts.login_capabilities(account)
        self.assertEqual(result['accountIdentity'], identity)
        self.assertEqual(result['accountIdentityLookup']['credentialFingerprintSuffix'], 'fixture1')
        self.assertNotIn('models', result)

    def test_catalog_without_email_cannot_erase_the_session_email(self):
        with patch.object(accounts, 'openai_session_identity', return_value={'email': 'connected@example.org', 'source': 'provider'}), \
                patch.object(accounts, 'catalog', return_value={'models': ['fixture'], 'accountIdentity': {'email': None}}):
            result = accounts.login_capabilities(self.account())
        self.assertEqual(result['accountIdentity']['email'], 'connected@example.org')
        self.assertEqual(result['models'], ['fixture'])

    def test_backfill_is_bounded_idempotent_and_never_calls_the_provider(self):
        connections = [self.account(str(i)) for i in range(21)]
        db, row = self.database(connections)
        with patch.object(accounts, 'openai_session_identity', return_value={'email': 'connected@example.org', 'source': 'provider'}), \
                patch.object(accounts, 'catalog', side_effect=AssertionError('No catalog or model call')), \
                patch.object(accounts, 'save') as save:
            self.assertEqual(len(accounts.backfill_identities(db)), 20)
            self.assertEqual(accounts.backfill_identities(db), ['20'])
            self.assertEqual(accounts.backfill_identities(db), [])
        self.assertEqual(save.call_count, 2)
        self.assertTrue(all(a['capabilities']['accountIdentity']['email'] == 'connected@example.org' for a in connections))

    def test_missing_provider_email_is_not_invented_or_retried_until_recommissioned(self):
        connection = self.account()
        db, _ = self.database([connection])
        with patch.object(accounts, 'openai_session_identity', return_value={'email': None, 'source': 'provider'}) as read, \
                patch.object(accounts, 'save'):
            self.assertEqual(accounts.backfill_identities(db), ['fixture'])
            self.assertEqual(accounts.backfill_identities(db), [])
            self.assertNotIn('accountIdentity', connection['capabilities'])
            connection['capabilities']['credentialFingerprintSuffix'] = 'fixture2'
            self.assertEqual(accounts.backfill_identities(db), ['fixture'])
            self.assertEqual(read.call_count, 2)

    def test_preserves_existing_emails_disconnected_accounts_and_non_openai_connections(self):
        existing = self.account('existing', capabilities={'accountIdentity': {'email': 'saved@example.org', 'source': 'provider'}})
        connections = [existing, self.account('disconnected', credential_file=None),
                       self.account('api', access_type='api'), self.account('other', provider='anthropic')]
        before = copy.deepcopy(connections)
        db, _ = self.database(connections)
        with patch.object(accounts, 'openai_session_identity', side_effect=AssertionError('Must not read credentials')), \
                patch.object(accounts, 'save') as save:
            self.assertEqual(accounts.backfill_identities(db), [])
            self.assertEqual(connections, before)
            save.assert_not_called()

    def test_backfill_waits_for_release_hold(self):
        db, _ = self.database([self.account()], paused=True)
        with patch.object(accounts, 'openai_session_identity') as read, patch.object(accounts, 'save') as save:
            self.assertEqual(accounts.backfill_identities(db), [])
            read.assert_not_called()
            save.assert_not_called()
